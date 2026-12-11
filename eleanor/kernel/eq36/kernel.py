import contextlib
import io
import os
import warnings
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TextIO, Unpack, cast, override

import numpy as np
from eq36 import Eq36Error, RunCode, eq3nr, eq6
from eq36.inputs import dump_eq3, dump_eq6
from eq36.inputs.common import BasisSwitch, ComponentFraction, DataFileCurve, Suppress
from eq36.inputs.enums import (
    ActivityModel,
    ActivityOptions,
    BackupFile,
    CalculationalMode,
    CorrectorMode,
    Eq3AdvancedPickup,
    Eq3DebugOptions,
    Eq3ModelOptions,
    Eq6AdvancedPickup,
    Eq6DebugOptions,
    Eq6ModelOptions,
    KineticMode,
    PhaseBoundarySearch,
    PhScale,
    PhysicalSystem,
    PickupFile,
    PickupFormat,
    PrintActivityRatios,
    PrintConcentrations,
    PrintMassBalances,
    PrintOptions,
    PrintPitzer,
    PrintReactions,
    PrintSaturation,
    SolidSolutions,
    TabFile,
    Toggle,
    ValueConstraint,
)
from eq36.inputs.eq3 import (
    BalanceOn,
    BasisConstraint,
    Couple,
    Eh,
    Eq3Input,
    Eq3Numerics,
    Eq3Problem,
    LogFO2,
    O2Line,
    Pe,
    Valued,
)
from eq36.inputs.eq6 import (
    AqueousSpeciesReactant,
    ConstantTemperature,
    ElementAmount,
    Eq6Input,
    Eq6Numerics,
    Eq6Problem,
    FixedFugacity,
    FluidMixingTemperature,
    GasReactant,
    Intervals,
    PureMineral,
    Reactant,
    Relative,
    RunParameters,
    SolidSolutionReactant,
    SpecialReactant,
    SuppressAll,
    TemperatureLinearInTime,
    TemperatureLinearInXi,
)
from eq36.outputs import Data1, Eq6Step, ParserError, ReportedError, parse_eq3, parse_eq6, read_data1
from eq36.outputs.models import SolidPhase
from eq36.outputs.pickup import RawBottomHalf

import eleanor.equilibrium_space as es
import eleanor.util as tool_room
import eleanor.variable_space as vs
from eleanor.constraints.point_builder import PointBuilder
from eleanor.equilibrium_space import AqueousSpecies, Element, EndMember, Gas, PureSolid, RedoxReaction, SolidSolution
from eleanor.exceptions import EleanorError
from eleanor.kernel.eq36.constraints import TemperatureRangeConstraint, TPCurveConstraint
from eleanor.kernel.eq36.settings import FILTER_OPERATIONS, IOPR_8, IOPT_1, IOPT_4, JTEMP, Eq36Settings
from eleanor.kernel.eq36.util import curve_intersects, read_pickup_lines, safe_log10
from eleanor.kernel.exceptions import EleanorKernelError, EleanorKernelWarning
from eleanor.kernel.interface import AbstractKernel
from eleanor.order import Order
from eleanor.query import CompiledQuery, compile_query, evaluate
from eleanor.typing import EleanorKwargs, StrPath
from eleanor.util import guard_is_instance, require_float


def _require_float(value: object, field_name: str) -> np.float64:
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ["-inf", "inf", "+inf", "-infinity", "infinity", "+infinity"]:
            return np.float64(value)
        msg = f"{field_name} must be a floating-point number"
        raise EleanorError(msg)
    return require_float(value, field_name)


def _lt(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    return bool(_require_float(value, value_name) < _require_float(condition, condition_name))


def _le(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    return bool(_require_float(value, value_name) <= _require_float(condition, condition_name))


def _eq(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    if isinstance(value, type(condition)) and isinstance(condition, type(value)):
        return value == condition

    return float(_require_float(value, value_name)) == float(_require_float(condition, condition_name))


def _ne(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    if isinstance(value, type(condition)) and isinstance(condition, type(value)):
        return value != condition

    return float(_require_float(value, value_name)) != float(_require_float(condition, condition_name))


def _ge(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    return bool(_require_float(value, value_name) >= _require_float(condition, condition_name))


def _gt(value: object, condition: object, value_name: str, condition_name: str) -> bool:
    return bool(_require_float(value, value_name) > _require_float(condition, condition_name))


FILTER_CONDITIONS = {
    "lt": _lt,
    "le": _le,
    "eq": _eq,
    "ne": _ne,
    "ge": _ge,
    "gt": _gt,
}


def _matches_query(query: CompiledQuery) -> Callable[[es.Point], bool]:

    def condition(point: es.Point) -> bool:
        rows = list(evaluate(query, point))
        if len(rows) != 1:
            msg = f"kernel.filter query should return exactly one row, got {len(rows)}"
            raise EleanorKernelError(msg)
        mapping = rows[0]

        for column in query.compiled_columns:
            name, meta = column.spec.name, column.spec.meta
            ops = FILTER_OPERATIONS.intersection(meta.keys())
            if len(ops) != 1:
                accepted_ops = ", ".join(f"{op!r}" for op in dict.fromkeys(FILTER_CONDITIONS))
                msg = f"kernel.filter.column {name!r} meta must include exactly one of: {accepted_ops}"
                raise EleanorKernelError(msg)

            op, *_ = ops
            condition = FILTER_CONDITIONS[op]
            value_name = f"kernel.filter value for column {name!r}"
            condition_name = f"kernel.filter {op!r} threshold for column {name!r}"
            if not condition(mapping[name], meta[op], value_name, condition_name):
                return False

        return True

    return condition


class Eq36Kernel(AbstractKernel):
    _setup: bool
    _data1s: list[tuple[Path, Data1]]
    _data1_dir: Path | None

    def __init__(self) -> None:
        self._setup = False
        self._data1s = []
        self._data1_dir = None

    @override
    def is_soft_exit(self, code: int) -> bool:
        return code in {0, 60}

    @override
    def validate_order(self, order: Order) -> None:
        if not self._setup:
            msg = "eleanor.kernel.eq36.Kernel must be setup before validating order"
            raise EleanorKernelError(msg)

        if len(self._data1s) == 0:
            msg = """The temperature and pressure ranges provided in the problem specification do not
                overlap with any of the temperature-pressure curves specified in the provided data1 files."""
            raise EleanorError(msg)

    def _relative_to_data1_dir(self, filename: Path, verbose: bool = False) -> Path:
        if self._data1_dir is not None:
            with contextlib.suppress(ValueError):
                return filename.relative_to(self._data1_dir)

            if verbose:
                msg = f"failed to resolve data1 file {filename!r} relative to the data1 directory; using absolute path"
                warnings.warn(msg, EleanorKernelWarning, stacklevel=1)

        return self._absolute_under_data1_dir(filename)

    def _absolute_under_data1_dir(self, filename: Path) -> Path:
        root = self._data1_dir if self._data1_dir is not None else Path.cwd()
        base = filename if filename.is_absolute() else root / filename
        return Path(os.path.normpath(base))

    @override
    def copy_data(
        self,
        vs_point: vs.Point,
        *args: object,
        dir: StrPath = ".",
        **kwargs: Unpack[EleanorKwargs],
    ) -> None:
        dir = Path(dir).absolute()
        verbose = kwargs.get("verbose", False)
        settings = self.resolve_kernel_settings(vs_point)
        if settings.data1_file is None:
            filepath, _ = self.find_data1(vs_point, verbose=verbose)
            settings.data1_file = self._relative_to_data1_dir(filepath, verbose=verbose)

        src = self._absolute_under_data1_dir(settings.data1_file)

        dst = dir / (
            self._relative_to_data1_dir(src)
            if self._data1_dir is not None and self._data1_dir in src.parents
            else settings.data1_file.name
        )
        dst = Path(os.path.normpath(dst))

        if src != dst:
            dst.parent.mkdir(parents=True, exist_ok=True)
            _ = src.copy(dst)

    @override
    def get_atomic_weight(self, element: str) -> np.float64 | None:
        if not self._setup or len(self._data1s) == 0:
            msg = "cannot get atomic masses until the kernel is setup"
            raise EleanorError(msg)
        _, data1 = self._data1s[0]
        weight = data1.elements.get(element)
        return np.float64(weight) if weight is not None else None

    @override
    def get_molar_mass(
        self,
        species_name: str,
        mole_fractions: dict[str, np.float64] | None = None,
    ) -> np.float64 | None:
        if not self._setup or len(self._data1s) == 0:
            msg = "cannot get molar masses until the kernel is setup"
            raise EleanorError(msg)

        _, data1 = self._data1s[0]
        try:
            return np.float64(data1.molar_mass(species_name, mole_fractions))
        except KeyError:
            return None

    @override
    def prepare_setup_args(self, *args: object) -> dict[str, object]:
        if not args:
            msg = "data1_dir argument is required"
            raise EleanorError(msg)

        data1_dir, *_ = args
        if not isinstance(data1_dir, (str, Path)):
            msg = f"data1_dir argument must be a str or path; got {type(data1_dir).__name__}"
            raise EleanorError(msg)

        return {"data1_dir": data1_dir}

    @override
    def setup(
        self,
        order: Order,
        *,
        data1_dir: object = None,
        **kwargs: object,
    ) -> None:
        guard_is_instance(order, Order, f"order provided to {type(self).__name__}.setup")

        if not isinstance(order.kernel.settings, Eq36Settings):
            msg = f"order is not configured for the eq36 kernel, got {type(order.kernel.settings).__name__}"
            raise EleanorKernelError(msg)

        if not isinstance(data1_dir, (str, Path)):
            msg = f"data1_dir must be a str or Path, got {type(data1_dir).__name__}"
            raise EleanorError(msg)
        data1_dir = Path(data1_dir)

        if not data1_dir.is_absolute():
            global_data1_dir = os.environ.get("ELEANOR_EQ36_DATA1_DIR")
            if not data1_dir.exists() and global_data1_dir is not None:
                data1_dir = Path(global_data1_dir) / data1_dir

        data1_dir = data1_dir.resolve()

        self._setup = False
        self._data1_dir = data1_dir
        self._data1s = []

        temp_range = order.temperature.range()
        press_range = order.pressure.range()

        with tool_room.WorkingDirectory(data1_dir):
            _, data1_files, *_ = tool_room.find_files(".d1")
            for file in data1_files:
                filepath = file.absolute()
                data1 = read_data1(filepath)
                if curve_intersects(data1.tp_curve, temp_range, press_range):
                    self._data1s.append((filepath, data1))

        self._setup = True

    def resolve_kernel_settings(self, vs_point: vs.Point) -> Eq36Settings:
        if not isinstance(vs_point.kernel.settings, Eq36Settings):
            msg = f"the provided problem.kernel has type {type(vs_point.kernel.settings)} expected {Eq36Settings}"
            raise TypeError(msg)

        settings = vs_point.kernel.settings

        suppress_all_solid_solutions = False
        suppress_named_solid_solutions = False
        for suppression in vs_point.suppressions:
            if suppression.type in ["solid solution", "solid solutions"]:
                if len(suppression.exceptions) != 0:
                    msg = "solid solution exemptions are not yet supported"
                    raise NotImplementedError(msg)
                if suppression.name is None:
                    suppress_all_solid_solutions = True
                elif suppress_all_solid_solutions:
                    suppress_named_solid_solutions = True

        if suppress_all_solid_solutions and suppress_named_solid_solutions:
            msg = "all solid solutions are suppressed, and some are explicitly suppressed by name"
            warnings.warn(msg, EleanorKernelWarning, stacklevel=1)

        if not suppress_all_solid_solutions:
            settings.eq3_config.iopt_4 = IOPT_4.PERMIT_SOLID_SOLUTIONS
            if settings.eq6_config is not None:
                settings.eq6_config.iopt_4 = IOPT_4.PERMIT_SOLID_SOLUTIONS

        if vs_point.has_reactants() and settings.eq6_config is not None:
            settings.eq6_config.iopt_1 = IOPT_1.TITRATION_SYS

        vs_point.kernel.settings = settings

        return vs_point.kernel.settings

    @override
    def constrain(self, point_builder: PointBuilder) -> PointBuilder:
        if not self._setup:
            msg = "kernel is not setup; cannot constraint orders"
            raise EleanorKernelError(msg)

        curves = [data1.tp_curve for _, data1 in self._data1s]

        point_builder.add_constraint(
            TemperatureRangeConstraint(
                point_builder.order.temperature,
                curves,
            )
        )

        point_builder.add_constraint(
            TPCurveConstraint(
                point_builder.order.temperature,
                point_builder.order.pressure,
                curves,
            )
        )

        return point_builder

    def find_data1(self, vs_point: vs.Point, verbose: bool = False) -> tuple[Path, Data1]:
        temp: np.float64 = vs_point.temperature
        press: np.float64 = vs_point.pressure

        d1s: list[tuple[Path, Data1]] = []
        for filepath, data1 in self._data1s:
            if data1.tp_curve.in_domain(temp) and data1.tp_curve(temp) == press:
                d1s.append((filepath, data1))

        if len(d1s) == 0:
            msg = f"failed to find a data1 file with temperature {temp} and pressure {press}"
            raise EleanorKernelError(msg)
        if len(d1s) > 1 and verbose:
            # DGM: For now we just take the first data1, but we could randomly choose. Ideally, all of the thermodynamic
            #      parameters in the files should be identical.
            msg = f"multiple data1 files pass through temperature {temp} and pressure {press}; choosing first"
            warnings.warn(msg, EleanorKernelWarning, stacklevel=1)

        return d1s[0]

    @override
    def run(
        self,
        vs_point: vs.Point,
        *args: object,
        **kwargs: Unpack[EleanorKwargs],
    ) -> list[es.Point]:
        verbose = kwargs.get("verbose", False)
        try:
            settings = self.resolve_kernel_settings(vs_point)
            if settings.data1_file is None:
                data1_filepath, data1 = self.find_data1(vs_point, verbose=verbose)
                settings.data1_file = self._relative_to_data1_dir(data1_filepath, verbose=verbose)
            else:
                data1_filepath = self._absolute_under_data1_dir(settings.data1_file)
                data1 = read_data1(data1_filepath)

            start_date = datetime.now()
            eq3_input_path = self.write_eq3_input(vs_point, data1, verbose=verbose)
            _ = eq3nr(data1_filepath, eq3_input_path, timeout=settings.timeout)
            eq3_results = self.read_eq3_output("problem.3o")
            complete_date = datetime.now()
            eq3_results.start_date, eq3_results.complete_date = start_date, complete_date

            if settings.eq6_config is None:
                eq6_results: list[es.Point] = []
            else:
                start_date = datetime.now()
                pickup = read_pickup_lines()
                eq6_input_path = self.write_eq6_input(vs_point, pickup=pickup, verbose=verbose)
                _ = eq6(data1_filepath, eq6_input_path, timeout=settings.timeout)
                eq6_results = self.read_eq6_output("problem.6o", track_path=settings.track_path)
                complete_date = datetime.now()
                for point in eq6_results:
                    point.start_date, point.complete_date = start_date, complete_date

            points = [eq3_results, *eq6_results]

            if settings.filter:
                query = compile_query(es.Point, settings.filter)
                points = list(filter(_matches_query(query), points))

            return points
        except EleanorError:
            raise
        except Eq36Error as err:
            raise EleanorKernelError(*err.args, code=err.code) from err
        except Exception as err:
            msg = "an unexpected error occurred"
            raise EleanorError(msg) from err

    def write_eq3_input(
        self,
        vs_point: vs.Point,
        data1: Data1,
        file: StrPath | TextIO | None = None,
        verbose: bool = False,
    ) -> str:
        if not self._setup:
            msg = "kernel is not setup; cannot write eq3 input file"
            raise EleanorKernelError(msg)

        settings = cast(Eq36Settings, vs_point.kernel.settings)
        if settings.redox_species.lower() != "o2 line" and not vs_point.has_species_constraint(settings.redox_species):
            if settings.redox_species == "fO2" and vs_point.has_species_constraint("O2(g)"):
                pass
            else:
                msg = f"eq3/6 redox species ({settings.redox_species}) is unconstrained"
                raise EleanorKernelError(msg)

        if file is None:
            file = Path("problem.3i")

        if isinstance(file, (str, Path)):
            with Path(file).open("w") as handle:
                return self.write_eq3_input(vs_point, data1, file=handle, verbose=verbose)

        if settings.redox_species in {"fO2", "O2(g)"}:
            log_fo2 = vs_point.get_species("O2(g)")
            if log_fo2 is None:
                msg = f"cannot find redox species {settings.redox_species!r}"
                raise EleanorKernelError(msg)
            redox = LogFO2(log_bars=log_fo2.value)
        elif settings.redox_species == "pe":
            pe = vs_point.get_species("pe")
            if pe is None:
                msg = f"cannot find redox species {settings.redox_species!r}"
                raise EleanorKernelError(msg)
            redox = Pe(value=pe.value)
        elif settings.redox_species == "eh":
            eh = vs_point.get_species("eh")
            if eh is None:
                msg = f"cannot find redox species {settings.redox_species!r}"
                raise EleanorKernelError(msg)
            redox = Eh(volts=eh.value)
        elif settings.redox_species.lower() == "o2 line":
            redox = O2Line()
        else:
            redox = Couple(species=settings.redox_species)

        basis_species: list[BasisConstraint] = []
        h_plus = vs_point.get_species("H+")
        if h_plus is not None:
            basis_species.append(
                BasisConstraint(
                    species="H+",
                    constraint=Valued(
                        kind=ValueConstraint.LOG_ACTIVITY,
                        value=h_plus.value,
                    ),
                )
            )

        for element in vs_point.elements:
            species = data1.get_strict_basis_species(element.name)
            if species is None:
                msg = f"no basis species found for {element.name}"
                raise Exception(msg)

            if species.name in settings.basis_map:
                basis_species_name = species.name
                switched_basis_species_name = settings.basis_map[basis_species_name]
                species = data1.aqueous_species.get(switched_basis_species_name)
                if species is None:
                    msg = (
                        f"cannot find aqueous species {switched_basis_species_name!r} "
                        + f"for basis switch on {basis_species_name!r} "
                        + f"for element {element.name}"
                    )
                    raise Exception(msg)

            basis_species.append(
                BasisConstraint(
                    species=species.name,
                    constraint=Valued(
                        kind=ValueConstraint.MOLALITY,
                        value=10**element.log_molality,
                    ),
                )
            )

        alter_suppress = tuple(Suppress(species=x.name) for x in vs_point.suppressions if x.name is not None)

        problem = Eq3Problem(
            title=f"{Path(file.name).name}",
            special_basis_switches=tuple(
                BasisSwitch(original=old, replacement=new) for old, new in settings.basis_map.items()
            ),
            temperature=vs_point.temperature,
            pressure=DataFileCurve(),
            electrical_balance=BalanceOn(species=settings.charge_balance),
            redox=redox,
            basis_species=tuple(basis_species),
            alter_suppress=alter_suppress,
            model_options=Eq3ModelOptions(
                advanced_pickup=Eq3AdvancedPickup(settings.eq3_config.iopt_19),
                auto_basis_switching=Toggle(settings.eq3_config.iopt_11),
                pickup_file=PickupFile.WRITE,
                solid_solutions=SolidSolutions(settings.eq3_config.iopt_4),
            ),
            activity_options=ActivityOptions(
                model=ActivityModel(settings.model),
                ph_scale=PhScale(settings.eq3_config.iopg_2),
            ),
            print_options=PrintOptions(
                activity_ratios=PrintActivityRatios(settings.eq3_config.iopr_5),
                concentrations=PrintConcentrations(settings.eq3_config.iopr_4),
                fugacities=settings.eq3_config.iopr_8 == IOPR_8.PRINT_FUGACITIES,
                hard_core_diameters=bool(settings.eq3_config.iopr_3),
                mass_balance_percentages=PrintMassBalances(settings.eq3_config.iopr_6),
                mean_activity_coefficients=bool(settings.eq3_config.iopr_9),
                pickup_format=PickupFormat.SAME_AS_INPUT,
                pitzer_coefficients=PrintPitzer(settings.eq3_config.iopr_10),
                reactions=PrintReactions(settings.eq3_config.iopr_2),
                saturation_indices=PrintSaturation(settings.eq3_config.iopr_7),
                species=bool(settings.eq3_config.iopr_1),
            ),
            debug_options=Eq3DebugOptions(),
            numerics=Eq3Numerics(),
            aqueous_scale_factor=vs_point.water_mass,
        )

        dump_eq3(Eq3Input(problems=(problem,)), file)

        return file.name

    def write_eq6_input(
        self,
        vs_point: vs.Point,
        pickup: RawBottomHalf,
        file: StrPath | TextIO | None = None,
        verbose: bool = False,
    ) -> str:
        settings = cast(Eq36Settings, vs_point.kernel.settings)
        if settings.eq6_config is None:
            msg = "no eq6_config provided"
            raise ValueError(msg)

        if settings.redox_species.lower() != "o2 line" and not vs_point.has_species_constraint(settings.redox_species):
            if settings.redox_species == "fO2" and vs_point.has_species_constraint("O2(g)"):
                pass
            else:
                msg = f"eq3/6 redox species ({settings.redox_species}) is unconstrained"
                raise EleanorKernelError(msg)

        if file is None:
            file = Path("problem.6i")

        if isinstance(file, (str, Path)):
            with Path(file).open("w") as handle:
                return self.write_eq6_input(vs_point, file=handle, pickup=pickup, verbose=verbose)

        match settings.eq6_config.jtemp:
            case JTEMP.CONSTANT_T:
                temperature = ConstantTemperature(celsius=vs_point.temperature)
            case JTEMP.LINEAR_WITH_XI:
                temperature = TemperatureLinearInXi(base=vs_point.temperature, derivative=settings.eq6_config.ttk1)
            case JTEMP.LINEAR_WITH_TIME:
                temperature = TemperatureLinearInTime(base=vs_point.temperature, derivative=settings.eq6_config.ttk1)
            case JTEMP.FLUID_MIXING:
                temperature = FluidMixingTemperature(
                    fluid1=vs_point.temperature,
                    fluid2=settings.eq6_config.ttk2,
                    mass_ratio_factor=settings.eq6_config.ttk1,
                )

        reactants: list[Reactant] = []
        reactants.extend(
            Reactant(
                name=r.name,
                kind=PureMineral(),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.mineral_reactants
        )
        reactants.extend(
            Reactant(
                name=r.name,
                kind=SolidSolutionReactant(
                    end_members=tuple(
                        ComponentFraction(
                            name=em.name,
                            fraction=em.fraction,
                        )
                        for em in r.end_members
                    )
                ),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.solid_solution_reactants
        )
        reactants.extend(
            Reactant(
                name=r.name,
                kind=SpecialReactant(
                    molar_volume=0.0,
                    composition=tuple(
                        ElementAmount(
                            element=e.element,
                            moles=e.count,
                        )
                        for e in r.composition
                    ),
                ),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.special_reactants
        )
        reactants.extend(
            Reactant(
                name=r.name,
                kind=SpecialReactant(
                    molar_volume=0.0,
                    composition=(
                        ElementAmount(
                            element=r.name,
                            moles=1.0,
                        ),
                    ),
                ),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.element_reactants
        )
        reactants.extend(
            Reactant(
                name=r.name,
                kind=AqueousSpeciesReactant(),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.aqueous_reactants
        )
        reactants.extend(
            Reactant(
                name=r.name,
                kind=GasReactant(),
                moles_remaining=10**r.log_moles,
                forward_rate=Relative(rate=r.titration_rate),
            )
            for r in vs_point.gas_reactants
        )

        # Write mineral suppressions
        exceptions: list[vs.SuppressionException] = []
        suppress_all_minerals = False
        for suppression in vs_point.suppressions:
            if suppression.type is None and suppression.name is None:
                msg = "suppressions must have a type, a name or both"
                raise EleanorKernelError(msg)

            if suppression.name is not None and suppression.exceptions:
                msg = "cannot add suppression exceptions for a named suppression"
                raise EleanorKernelError(msg)

            if suppression.type is None:
                pass
            elif suppression.type in ["mineral", "minerals"]:
                if suppression.name is None:
                    suppress_all_minerals = True
                exceptions.extend(suppression.exceptions)
            elif suppression.type in ["solid solution", "solid solutions"]:
                pass
            else:
                msg = f"unsupported suppression type {suppression.type}"
                raise EleanorKernelError(msg)

        fixed_fugacities = tuple(
            FixedFugacity(
                gas=r.name,
                moles_to_add=10**r.log_moles,
                log_fugacity=r.log_fugacity,
            )
            for r in vs_point.fixed_gas_reactants
        )

        problem = Eq6Problem(
            title=f"{Path(file.name).name}",
            temperature=temperature,
            bottom_half=pickup,
            pressure=DataFileCurve(),
            reactants=tuple(reactants),
            fixed_fugacities=fixed_fugacities,
            subset_suppressions=(SuppressAll(),) if suppress_all_minerals else (),
            suppression_exceptions=tuple(e.name for e in exceptions),
            run=RunParameters(
                aw_min=settings.eq6_config.aw_min,
                aw_max=settings.eq6_config.aw_max,
                eh_min=settings.eq6_config.eh_min,
                eh_max=settings.eq6_config.eh_max,
                log_fo2_min=settings.eq6_config.log_fo2_min,
                log_fo2_max=settings.eq6_config.log_fo2_max,
                ph_min=settings.eq6_config.ph_min,
                ph_max=settings.eq6_config.ph_max,
                time_start=settings.eq6_config.time_min,
                time_max=settings.eq6_config.time_max,
                xi_start=settings.eq6_config.xi_min,
                xi_max=settings.eq6_config.xi_max,
                max_steps=10000,
            ),
            print_intervals=Intervals(
                aw=settings.eq6_config.aw_print_interval,
                eh=settings.eq6_config.eh_print_interval,
                log_fo2=settings.eq6_config.log_fo2_print_interval,
                log_time=settings.eq6_config.log_time_print_interval,
                log_xi=settings.eq6_config.log_xi_print_interval,
                ph=settings.eq6_config.ph_print_interval,
                time=settings.eq6_config.time_print_interval,
                xi=settings.eq6_config.xi_print_interval,
                steps=settings.eq6_config.steps_print_interval,
            ),
            plot_intervals=Intervals(steps=10000),
            model_options=Eq6ModelOptions(
                advanced_pickup=Eq6AdvancedPickup(settings.eq6_config.iopt_20),
                auto_basis_switching=Toggle(settings.eq6_config.iopt_11),
                auto_basis_switching_after_nr=Toggle(settings.eq6_config.iopt_12),
                backup_file=BackupFile(settings.eq6_config.iopt_16),
                calculational_mode=CalculationalMode(settings.eq6_config.iopt_13),
                clear_es_end=bool(settings.eq6_config.iopt_7),
                clear_es_initial=bool(settings.eq6_config.iopt_6),
                clear_es_input=bool(settings.eq6_config.iopt_5),
                clear_prs_end=bool(settings.eq6_config.iopt_10),
                clear_prs_input=bool(settings.eq6_config.iopt_9),
                corrector_mode=CorrectorMode(settings.eq6_config.iopt_14),
                kinetic_mode=KineticMode(settings.eq6_config.iopt_2),
                phase_boundaries=PhaseBoundarySearch(settings.eq6_config.iopt_3),
                physical_system=PhysicalSystem(settings.eq6_config.iopt_1),
                pickup_file=PickupFile(settings.eq6_config.iopt_17),
                solid_solutions=SolidSolutions(settings.eq6_config.iopt_4),
                suppress_redox=bool(settings.eq6_config.iopt_15),
                tab_file=TabFile(settings.eq6_config.iopt_18),
            ),
            print_options=PrintOptions(
                activity_ratios=PrintActivityRatios(settings.eq6_config.iopr_5),
                concentrations=PrintConcentrations(settings.eq6_config.iopr_4),
                fugacities=settings.eq6_config.iopr_8 == IOPR_8.PRINT_FUGACITIES,
                hard_core_diameters=bool(settings.eq6_config.iopr_3),
                mass_balance_percentages=PrintMassBalances(settings.eq6_config.iopr_6),
                mean_activity_coefficients=bool(settings.eq6_config.iopr_9),
                pickup_format=PickupFormat.SAME_AS_INPUT,
                pitzer_coefficients=PrintPitzer(settings.eq6_config.iopr_10),
                reactions=PrintReactions(settings.eq6_config.iopr_2),
                saturation_indices=PrintSaturation(settings.eq6_config.iopr_7),
                species=bool(settings.eq6_config.iopr_1),
            ),
            debug_options=Eq6DebugOptions(),
            numerics=Eq6Numerics(),
        )

        dump_eq6(Eq6Input(problems=(problem,)), file)

        return file.name

    @staticmethod
    def read_eq3_output(file: StrPath | io.TextIOWrapper) -> es.Point:
        try:
            result = parse_eq3(file).problems[0].steps[0]
        except ParserError as err:
            raise EleanorKernelError(*err.args, code=91) from err

        if isinstance(result, ReportedError):
            raise EleanorKernelError(result.msg, code=RunCode.EQ3_ERROR)

        if result.redox_properties is None or len(result.redox_properties) == 0:
            msg = "eq3 output has no redox properties"
            raise EleanorKernelError(msg)
        ph_scale, *_ = [r for r in result.redox_properties if r.scale.startswith("NBS")] or [result.redox_properties[0]]

        if result.oxygen_fugacity is None:
            msg = "eq3 output has no oxygen fugacity"
            raise EleanorKernelError(msg)

        custom_properties: dict[str, np.float64] = {
            "mole_fraction_water": np.float64(result.aqueous_properties.mole_fraction_water),
            "log_gamma_water": np.float64(result.aqueous_properties.log_activity_coefficient_water),
            "log_stoichiometric_ionic_strength": safe_log10(result.aqueous_properties.stoichiometric_ionic_strength),
            "ionic_asymmetry": np.float64(result.aqueous_properties.ionic_asymmetry),
            "stoichiometric_ionic_asymmetry": np.float64(result.aqueous_properties.stoichiometric_ionic_asymmetry),
            "osmotic_coefficient": np.float64(result.aqueous_properties.osmotic_coefficient),
            "stoichiometric_osmotic_coefficient": np.float64(
                result.aqueous_properties.stoichiometric_osmotic_coefficient
            ),
            "log_sum_molalities": safe_log10(result.aqueous_properties.sum_of_molalities),
            "log_sum_stoichiometric_molalities": safe_log10(result.aqueous_properties.sum_of_stoichiometric_molalities),
            "solute_fraction": np.float64(result.aqueous_properties.solute_fraction),
            "solvent_fraction": np.float64(result.aqueous_properties.solvent_fraction),
            "charge_imbalance": np.float64(result.electrical_balance_totals.charge_imbalance),
            "anions": np.float64(result.electrical_balance_totals.anions),
            "cations": np.float64(result.electrical_balance_totals.cations),
            "total_charge": np.float64(result.electrical_balance_totals.total_charge),
            "mean_charge": np.float64(result.electrical_balance_totals.mean_charge),
        }

        if ph_scale.pe is not None:
            custom_properties["pe"] = np.float64(ph_scale.pe)
        if ph_scale.Ah is not None:
            custom_properties["Ah"] = np.float64(ph_scale.Ah)
        if result.pch is not None:
            custom_properties["pcH"] = np.float64(result.pch)
        if result.phcl is not None:
            custom_properties["pHCl"] = np.float64(result.phcl)
        if result.aqueous_properties.volumetric_properties is not None:
            custom_properties["solution_volume"] = np.float64(result.aqueous_properties.volumetric_properties.volume)
        if result.extended_alkalinity is not None:
            custom_properties["extended_alkalinity"] = np.float64(result.extended_alkalinity.eq_per_kg_h2o)

        return es.Point(
            stage="eq3",
            temperature=np.float64(result.conditions.temperature),
            pressure=np.float64(result.conditions.pressure),
            ph=np.float64(ph_scale.ph),
            log_fo2=np.float64(result.oxygen_fugacity.log_fo2),
            eh=np.float64(ph_scale.Eh if ph_scale.Eh is not None else np.nan),
            log_activity_water=np.float64(result.aqueous_properties.log_activity_water),
            log_ionic_strength=safe_log10(result.aqueous_properties.ionic_strength),
            solute_mass=np.float64(result.aqueous_properties.solute_mass),
            solvent_mass=np.float64(result.aqueous_properties.solvent_mass),
            solution_mass=np.float64(result.aqueous_properties.solution_mass),
            tds=np.float64(result.aqueous_properties.tds_mg_kg),
            elements=[
                Element(
                    name=e.name,
                    log_molality=safe_log10(e.molality),
                    mass_fraction=1e-6 * np.float64(e.mass_fraction),
                )
                for e in result.elemental_composition
            ],
            aqueous_species=[
                AqueousSpecies(
                    name=s.name,
                    log_molality=np.float64(s.log_molality),
                    log_activity=np.float64(s.log_activity),
                    log_gamma=np.float64(s.log_gamma),
                )
                for s in result.aqueous_species
            ],
            pure_solids=[
                PureSolid(
                    name=s.name,
                    log_qk=np.float64(s.log_qk),
                    affinity=np.float64(s.affinity),
                )
                for s in result.pure_solid_saturation_states or []
                if not np.isnan(s.log_qk) and not np.isnan(s.affinity)
            ],
            solid_solutions=[
                SolidSolution(
                    name=s.name,
                    log_qk=np.float64(s.log_qk),
                    affinity=np.float64(s.affinity),
                    end_members=[
                        EndMember(
                            name=em.name,
                            log_qk=np.float64(em.log_qk),
                            affinity=np.float64(em.affinity),
                        )
                        for em in s.end_members
                        if not np.isnan(em.log_qk) and not np.isnan(em.affinity)
                    ],
                )
                for s in result.hypothetical_solid_solution_saturation_states or []
                if not np.isnan(s.log_qk) and not np.isnan(s.affinity)
            ],
            gases=[
                Gas(
                    name=g.name,
                    log_fugacity=np.float64(g.log_fugacity),
                )
                for g in result.fugacities or []
            ],
            redox_reactions=[
                RedoxReaction(
                    couple=r.couple if isinstance(r.couple, str) else f"{r.couple[0]}/{r.couple[1]}",
                    eh=np.float64(r.Eh),
                    pe=np.float64(r.pe),
                    log_fo2=np.float64(r.log_fo2),
                    ah=np.float64(r.Ah),
                )
                for r in result.redox_reactions
            ],
            custom_properties=cast("dict[str, object]", custom_properties),
        )

    @staticmethod
    def read_eq6_output(file: StrPath | io.TextIOWrapper, track_path: bool = False) -> list[es.Point]:
        try:
            steps = parse_eq6(file).problems[0].steps
        except ParserError as err:
            raise EleanorKernelError(*err.args, code=91) from err

        if track_path:
            return [convert_step(step) for step in steps]
        return [convert_step(steps[-1])]


def selected_phase_summary(step: Eq6Step) -> list[SolidPhase]:
    return step.summary_of_solid_phases_es or step.summary_of_solid_phases_es_prs or []


def pure_solids_from_step(step: Eq6Step) -> list[PureSolid]:
    pure_solids: dict[str, PureSolid] = {
        s.name: PureSolid(
            name=s.name,
            log_qk=np.float64(s.log_qk),
            affinity=np.float64(s.affinity),
            log_moles=np.float64("-inf"),
            log_mass=np.float64("-inf"),
            log_volume=np.float64("-inf"),
        )
        for s in step.pure_solid_saturation_states or []
    }

    try:
        for phase in selected_phase_summary(step):
            if phase.name.startswith("fix_f"):
                pure_solids[phase.name] = PureSolid(
                    name=phase.name,
                    log_qk=np.float64(0.0),
                    affinity=np.float64(0.0),
                    log_moles=np.float64("-inf"),
                    log_mass=np.float64("-inf"),
                    log_volume=np.float64("-inf"),
                )

            if not phase.end_members:
                pure_solids[phase.name].log_moles = np.float64(phase.log_moles)
                pure_solids[phase.name].log_mass = safe_log10(phase.mass)
                pure_solids[phase.name].log_volume = safe_log10(phase.volume)
    except KeyError as err:
        name = err.args[0]
        msg = f"failed to get pure solids from eq6 step: {name!r} appears in phase summary but not saturation states"
        raise EleanorKernelError(msg) from err

    return [s for s in pure_solids.values() if not np.isnan(s.log_qk) and not np.isnan(s.affinity)]


def solid_solutions_from_step(step: Eq6Step) -> list[SolidSolution]:
    solid_solutions: dict[str, SolidSolution] = {
        s.name: SolidSolution(
            name=s.name,
            log_qk=np.float64(s.log_qk),
            affinity=np.float64(s.affinity),
            log_moles=np.float64("-inf"),
            log_mass=np.float64("-inf"),
            log_volume=np.float64("-inf"),
            end_members=[],
        )
        for s in step.solid_solution_saturation_states or []
    }

    end_members: dict[str, dict[str, EndMember]] = {
        s.name: {
            em.name: EndMember(
                name=em.name,
                log_qk=np.float64(em.log_qk),
                affinity=np.float64(em.affinity),
                log_moles=np.float64(-np.inf),
                log_mass=np.float64(-np.inf),
                log_volume=np.float64(-np.inf),
            )
            for em in s.end_members
        }
        for s in step.solid_solution_product_phases or []
    }

    try:
        for phase in selected_phase_summary(step):
            if phase.end_members:
                solid_solutions[phase.name].log_moles = np.float64(phase.log_moles)
                solid_solutions[phase.name].log_mass = safe_log10(phase.mass)
                solid_solutions[phase.name].log_volume = safe_log10(phase.volume)
                for em in phase.end_members:
                    end_members[phase.name][em.name].log_moles = np.float64(em.log_moles)
                    end_members[phase.name][em.name].log_mass = safe_log10(em.mass)
                    end_members[phase.name][em.name].log_volume = safe_log10(em.volume)
                solid_solutions[phase.name].end_members = [
                    em
                    for em in end_members[phase.name].values()
                    if not np.isnan(em.log_qk) and not np.isnan(em.affinity)
                ]
    except KeyError as err:
        name = err.args[0]
        msg = f"failed to get solid solutions from eq6 step: {name!r} appears in phase summary but not product phases"
        raise EleanorKernelError(msg) from err

    return [s for s in solid_solutions.values() if not np.isnan(s.log_qk) and not np.isnan(s.affinity)]


def convert_step(step: Eq6Step | ReportedError) -> es.Point:
    if isinstance(step, ReportedError):
        raise EleanorKernelError(step.msg, code=RunCode.EQ6_ERROR)

    if step.redox_properties is None or len(step.redox_properties) == 0:
        msg = "eq6 output has no redox properties"
        raise EleanorKernelError(msg)
    ph_scale, *_ = [r for r in step.redox_properties if r.scale.startswith("NBS")] or [step.redox_properties[0]]

    if step.oxygen_fugacity is None:
        msg = "eq6 output has no oxygen fugacity"
        raise EleanorKernelError(msg)

    if step.aqueous_properties is None:
        msg = "eq6 output has no aqueous properties"
        raise EleanorKernelError(msg)

    custom_properties: dict[str, np.float64] = {
        "mole_fraction_water": np.float64(step.aqueous_properties.mole_fraction_water),
        "log_gamma_water": np.float64(step.aqueous_properties.log_activity_coefficient_water),
        "log_stoichiometric_ionic_strength": safe_log10(step.aqueous_properties.stoichiometric_ionic_strength),
        "ionic_asymmetry": np.float64(step.aqueous_properties.ionic_asymmetry),
        "stoichiometric_ionic_asymmetry": np.float64(step.aqueous_properties.stoichiometric_ionic_asymmetry),
        "osmotic_coefficient": np.float64(step.aqueous_properties.osmotic_coefficient),
        "stoichiometric_osmotic_coefficient": np.float64(step.aqueous_properties.stoichiometric_osmotic_coefficient),
        "log_sum_molalities": safe_log10(step.aqueous_properties.sum_of_molalities),
        "log_sum_stoichiometric_molalities": safe_log10(step.aqueous_properties.sum_of_stoichiometric_molalities),
        "solute_fraction": np.float64(step.aqueous_properties.solute_fraction),
        "solvent_fraction": np.float64(step.aqueous_properties.solvent_fraction),
    }

    if ph_scale.pe is not None:
        custom_properties["pe"] = np.float64(ph_scale.pe)
    if ph_scale.Ah is not None:
        custom_properties["Ah"] = np.float64(ph_scale.Ah)
    if step.pch is not None:
        custom_properties["pcH"] = np.float64(step.pch)
    if step.phcl is not None:
        custom_properties["pHCl"] = np.float64(step.phcl)
    if step.solid_mass_balance is not None:
        custom_properties["solid_mass_created"] = np.float64(step.solid_mass_balance.mass_created)
        custom_properties["solid_mass_destroyed"] = np.float64(step.solid_mass_balance.mass_destroyed)
        custom_properties["solid_mass_change"] = np.float64(step.solid_mass_balance.mass_change)
        custom_properties["solid_volume_created"] = np.float64(step.solid_mass_balance.volume_created)
        custom_properties["solid_volume_destroyed"] = np.float64(step.solid_mass_balance.volume_destroyed)
        custom_properties["solid_volume_change"] = np.float64(step.solid_mass_balance.volume_change)
    if step.aqueous_solution_charge_balance is not None:
        custom_properties["actual_charge_imbalance"] = np.float64(
            step.aqueous_solution_charge_balance.actual_charge_imbalance_eq
        )
        custom_properties["expected_charge_imbalance"] = np.float64(
            step.aqueous_solution_charge_balance.expected_charge_imbalance_eq
        )
        custom_properties["charge_discrepancy"] = np.float64(step.aqueous_solution_charge_balance.charge_discrepancy_eq)
        custom_properties["sigma"] = np.float64(step.aqueous_solution_charge_balance.sigma_equivalents_eq)
        custom_properties["relative_charge_discrepancy"] = np.float64(
            step.aqueous_solution_charge_balance.relative_charge_discrepancy
        )
    if step.extended_alkalinity is not None:
        custom_properties["extended_alkalinity"] = np.float64(step.extended_alkalinity.eq_per_kg_h2o)
    if step.aqueous_properties.volumetric_properties is not None:
        custom_properties["solution_volume"] = np.float64(step.aqueous_properties.volumetric_properties.volume)

    # DGM: This is a temporary placeholder. The new parsers do not parse overall
    #      affinity, so we are explicitly setting to avoid KeyErrors down the
    #      line.
    custom_properties["overall_affinity"] = np.float64(0.0)

    return es.Point(
        stage="eq6",
        log_xi=safe_log10(step.conditions.xi),
        temperature=np.float64(step.conditions.temperature),
        pressure=np.float64(step.conditions.pressure),
        ph=np.float64(ph_scale.ph),
        eh=np.float64(ph_scale.Eh if ph_scale.Eh is not None else np.nan),
        log_fo2=np.float64(step.oxygen_fugacity.log_fo2),
        log_activity_water=np.float64(step.aqueous_properties.log_activity_water),
        log_ionic_strength=safe_log10(step.aqueous_properties.ionic_strength),
        solute_mass=np.float64(step.aqueous_properties.solute_mass),
        solvent_mass=np.float64(step.aqueous_properties.solvent_mass),
        solution_mass=np.float64(step.aqueous_properties.solution_mass),
        tds=np.float64(step.aqueous_properties.tds_mg_kg),
        elements=[
            Element(
                name=e.name,
                log_molality=safe_log10(e.molality),
                mass_fraction=1e-6 * np.float64(e.mass_fraction),
            )
            for e in step.elemental_composition or []
        ],
        aqueous_species=[
            AqueousSpecies(
                name=s.name,
                log_molality=np.float64(s.log_molality),
                log_activity=np.float64(s.log_activity),
                log_gamma=np.float64(s.log_gamma),
            )
            for s in step.aqueous_species or []
        ],
        pure_solids=pure_solids_from_step(step),
        solid_solutions=solid_solutions_from_step(step),
        gases=[
            Gas(
                name=g.name,
                log_fugacity=np.float64(g.log_fugacity),
            )
            for g in step.fugacities or []
        ],
        reactants=[
            es.Reactant(
                name=r.name,
                affinity=np.float64(0.0),
                relative_rate=np.float64(0.0),
                log_moles_reacted=safe_log10(r.delta_moles),
                log_moles_remaining=safe_log10(r.moles),
                log_mass_reacted=safe_log10(r.delta_mass),
                log_mass_remaining=safe_log10(r.mass),
            )
            for r in step.reactants or []
        ],
        redox_reactions=[
            RedoxReaction(
                couple=r.couple if isinstance(r.couple, str) else f"{r.couple[0]}/{r.couple[1]}",
                eh=np.float64(r.Eh),
                pe=np.float64(r.pe),
                log_fo2=np.float64(r.log_fo2),
                ah=np.float64(r.Ah),
            )
            for r in step.redox_reactions or []
        ],
        reactant_mass_reacted=np.float64(step.reactant_mass_destroyed or 0.0),
        reactant_mass_remaining=np.float64(step.reactant_mass_remaining or 0.0),
        custom_properties=cast("dict[str, object]", custom_properties),
    )
