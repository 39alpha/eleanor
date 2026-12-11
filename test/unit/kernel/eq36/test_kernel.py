from eq36.inputs.common import DataFileCurve
import contextlib
import functools
import io
import warnings
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import mock

import numpy as np
import pytest
from eq36.commands import Eq3Error, Eq36TimeoutError, RunCode
from eq36.inputs import InputFormat
from eq36.inputs.common import BasisSwitch, ComponentFraction, Suppress
from eq36.inputs.enums import (
    ActivityModel,
    BackupFile,
    CalculationalMode,
    CorrectorMode,
    Eq3AdvancedPickup,
    Eq6AdvancedPickup,
    KineticMode,
    PhaseBoundarySearch,
    PhScale,
    PhysicalSystem,
    PickupFile,
    PrintActivityRatios,
    PrintConcentrations,
    PrintMassBalances,
    PrintPitzer,
    PrintReactions,
    PrintSaturation,
    SolidSolutions,
    TabFile,
    Toggle,
    ValueConstraint,
)
from eq36.inputs.eq3 import BalanceOn, BasisConstraint, Couple, Eh, Eq3Problem, LogFO2, Pe, Valued
from eq36.inputs.eq6 import (
    AqueousSpeciesReactant,
    ConstantTemperature,
    FluidMixingTemperature,
    ElementAmount,
    Eq6Problem,
    FixedFugacity,
    Intervals,
    PureMineral,
    Reactant,
    Relative,
    RunParameters,
    SuppressAll,
    TemperatureLinearInTime,
    TemperatureLinearInXi,
)
from eq36.inputs.eq6 import (
    GasReactant as Eq6GasReactant,
)
from eq36.inputs.eq6 import (
    SolidSolutionReactant as Eq6SolidSolutionReactant,
)
from eq36.inputs.eq6 import (
    SpecialReactant as Eq6SpecialReactant,
)
from eq36.outputs import Data1, ReportedError, parse_eq3, parse_eq6
from eq36.outputs.data1 import AqueousSpecies
from eq36.outputs.pickup import RawBottomHalf
from msgspec.structs import replace
from pytest_mock import MockerFixture

import eleanor.equilibrium_space as es
import eleanor.variable_space as vs
from eleanor.config.kernel import KernelConfig
from eleanor.constraints.point_builder import PointBuilder
from eleanor.exceptions import EleanorError
from eleanor.kernel.eq36.kernel import (
    FILTER_CONDITIONS,
    Eq36Kernel,
    _matches_query,
    _require_float,
    convert_step,
)
from eleanor.kernel.eq36.settings import (
    FILTER_OPERATIONS,
    IOPG_1,
    IOPG_2,
    IOPR_1,
    IOPR_2,
    IOPR_3,
    IOPR_4,
    IOPR_5,
    IOPR_6,
    IOPR_7,
    IOPR_8,
    IOPR_9,
    IOPR_10,
    IOPT_1,
    IOPT_2,
    IOPT_3,
    IOPT_4,
    IOPT_5,
    IOPT_6,
    IOPT_7,
    IOPT_9,
    IOPT_10,
    IOPT_11,
    IOPT_12,
    IOPT_13,
    IOPT_14,
    IOPT_15,
    IOPT_16,
    IOPT_17,
    IOPT_18,
    IOPT_19,
    IOPT_20,
    JTEMP,
    Eq3Settings,
    Eq6Settings,
    Eq36Settings,
)
from eleanor.kernel.exceptions import EleanorKernelError, EleanorKernelWarning
from eleanor.kernel.settings import KernelSettings
from eleanor.order import Order
from eleanor.parameters import Parameter
from eleanor.query import compile_query
from eleanor.variable_space import (
    AqueousReactant,
    Element,
    ElementReactant,
    FixedGasReactant,
    GasReactant,
    MineralReactant,
    SolidSolutionReactant,
    SolidSolutionReactantEndMembers,
    SpecialReactant,
    SpecialReactantComposition,
    Species,
    Suppression,
    SuppressionException,
)

FIXTURES = Path(__file__).resolve().parents[3] / "data" / "eq36_parsers"

PICKUP = RawBottomHalf(format=InputFormat.MENU, text="* Start of the bottom half of the input file\n")


def _settings(with_eq6: bool = True) -> Eq36Settings:
    return Eq36Settings(
        model=IOPG_1.B_DOT,
        charge_balance="Cl-",
        eq3_config=Eq3Settings(),
        eq6_config=Eq6Settings() if with_eq6 else None,
    )


def _make_point(
    settings: Eq36Settings,
    *,
    suppressions: list[vs.Suppression] | None = None,
    water_mass: float = 1.0,
    temperature: float = 25.0,
    pressure: float = 10.0,
    species: list[vs.Species] | None = None,
    elements: list[vs.Element] | None = None,
    mineral_reactants: list[MineralReactant] | None = None,
    solid_solution_reactants: list[SolidSolutionReactant] | None = None,
    special_reactants: list[SpecialReactant] | None = None,
    element_reactants: list[ElementReactant] | None = None,
    aqueous_reactants: list[AqueousReactant] | None = None,
    gas_reactants: list[GasReactant] | None = None,
    fixed_gas_reactants: list[FixedGasReactant] | None = None,
) -> vs.Point:
    return vs.Point(
        kernel=KernelConfig(kind="eq36", settings=settings),
        water_mass=np.float64(water_mass),
        temperature=np.float64(temperature),
        pressure=np.float64(pressure),
        species=species or [],
        elements=elements or [],
        suppressions=suppressions or [],
        mineral_reactants=mineral_reactants or [],
        solid_solution_reactants=solid_solution_reactants or [],
        special_reactants=special_reactants or [],
        element_reactants=element_reactants or [],
        aqueous_reactants=aqueous_reactants or [],
        gas_reactants=gas_reactants or [],
        fixed_gas_reactants=fixed_gas_reactants or [],
    )


def _o2(value: float = -60.0) -> list[Species]:
    return [Species(name="O2(g)", value=np.float64(value))]


class _DummyCurve:
    def __init__(self, in_domain: bool = True, pressure: float = 10.0) -> None:
        self._in_domain = in_domain
        self._pressure = pressure

    def in_domain(self, _temperature: object) -> bool:
        return self._in_domain

    def __call__(self, _temperature: object) -> float:
        return self._pressure


class _NamedStringIO(io.StringIO):
    name: str

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


@pytest.fixture
def kernel() -> Eq36Kernel:
    return Eq36Kernel()


@pytest.fixture
def setup_kernel() -> Eq36Kernel:
    kernel = Eq36Kernel()
    kernel._setup = True
    return kernel


@pytest.fixture
def data1(mocker: MockerFixture) -> Data1:
    data1 = mocker.create_autospec(Data1, instance=True)
    data1.get_strict_basis_species.return_value = None
    data1.aqueous_species = {}
    return data1


@pytest.fixture
def dump_eq3(mocker: MockerFixture) -> mock.MagicMock:
    return mocker.patch("eleanor.kernel.eq36.kernel.dump_eq3")


@pytest.fixture
def dump_eq6(mocker: MockerFixture) -> mock.MagicMock:
    return mocker.patch("eleanor.kernel.eq36.kernel.dump_eq6")


def _eq3_problem(dump: mock.MagicMock) -> Eq3Problem:
    dump.assert_called_once()
    (problem,) = dump.call_args.args[0].problems
    return problem


def _eq6_problem(dump: mock.MagicMock) -> Eq6Problem:
    dump.assert_called_once()
    (problem,) = dump.call_args.args[0].problems
    return problem


# -- basics -------------------------------------------------------------------


def test_is_soft_exit_accepts_code_60_and_rejects_other_nonzero(kernel: Eq36Kernel) -> None:
    assert kernel.is_soft_exit(60)
    assert not kernel.is_soft_exit(2)


def test_get_atomic_weight_requires_setup_and_reads_first_data1(kernel: Eq36Kernel) -> None:
    with pytest.raises(EleanorError):
        _ = kernel.get_atomic_weight("Na")

    kernel._setup = True
    kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), SimpleNamespace(elements={"Na": 22.99}))])
    assert kernel.get_atomic_weight("Na") == 22.99
    assert kernel.get_atomic_weight("Cl") is None


def test_get_molar_mass_requires_setup_returns_computed_value_and_returns_none_for_unknown(
    kernel: Eq36Kernel,
) -> None:
    with pytest.raises(EleanorError):
        _ = kernel.get_molar_mass("H2O")

    sentinel = np.float64(18.015)
    data1 = SimpleNamespace(molar_mass=mock.Mock(return_value=sentinel))
    kernel._setup = True
    kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), data1)])

    assert kernel.get_molar_mass("H2O") == sentinel
    data1.molar_mass.assert_called_once_with("H2O", None)

    data1.molar_mass.side_effect = KeyError("unknown")
    assert kernel.get_molar_mass("Unknown") is None


def test_get_molar_mass_forwards_mole_fractions_and_propagates_value_error(setup_kernel: Eq36Kernel) -> None:
    fractions = mock.sentinel.fractions
    sentinel = np.float64(18.015)
    data1 = SimpleNamespace(molar_mass=mock.Mock(return_value=sentinel))
    setup_kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), data1)])

    assert setup_kernel.get_molar_mass("SOLID1", fractions) == sentinel
    data1.molar_mass.assert_called_once_with("SOLID1", fractions)

    data1.molar_mass.side_effect = ValueError("mole_fractions is required to get the molar_mass of a solid solution")
    with pytest.raises(ValueError, match="mole_fractions is required"):
        _ = setup_kernel.get_molar_mass("SOLID1", None)


# -- resolve_kernel_settings --------------------------------------------------


def _stub_mineral() -> MineralReactant:
    return MineralReactant(name="stub", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))


def test_resolve_kernel_settings_permits_solids_and_sets_titration_when_reactants_present(
    kernel: Eq36Kernel,
) -> None:
    point = _make_point(_settings(with_eq6=True), mineral_reactants=[_stub_mineral()])

    resolved = kernel.resolve_kernel_settings(point)

    assert resolved.eq3_config.iopt_4 == IOPT_4.PERMIT_SOLID_SOLUTIONS
    assert resolved.eq6_config is not None
    assert resolved.eq6_config.iopt_4 == IOPT_4.PERMIT_SOLID_SOLUTIONS
    assert resolved.eq6_config.iopt_1 == IOPT_1.TITRATION_SYS


def test_resolve_kernel_settings_with_all_and_named_suppressions_warns_and_keeps_defaults(
    kernel: Eq36Kernel,
) -> None:
    suppressions = [
        Suppression(type="solid solution", name=None, exceptions=[]),
        Suppression(type="solid solutions", name="SS1", exceptions=[]),
    ]
    point = _make_point(_settings(with_eq6=True), suppressions=suppressions)

    with pytest.warns(EleanorKernelWarning, match="all solid solutions are suppressed") as caught:
        resolved = kernel.resolve_kernel_settings(point)

    assert len(caught) == 1
    assert resolved.eq3_config.iopt_4 == IOPT_4.IGNORE_SOLID_SOLUTIONS
    assert resolved.eq6_config is not None
    assert resolved.eq6_config.iopt_4 == IOPT_4.IGNORE_SOLID_SOLUTIONS


def test_resolve_kernel_settings_rejects_solid_solution_exemptions(kernel: Eq36Kernel) -> None:
    suppressions = [Suppression(type="solid solution", name=None, exceptions=[SuppressionException(name="stub")])]
    point = _make_point(_settings(with_eq6=True), suppressions=suppressions)

    with pytest.raises(NotImplementedError):
        _ = kernel.resolve_kernel_settings(point)


def test_resolve_kernel_settings_without_eq6_only_updates_eq3(kernel: Eq36Kernel) -> None:
    point = _make_point(_settings(with_eq6=False), mineral_reactants=[_stub_mineral()])

    resolved = kernel.resolve_kernel_settings(point)

    assert resolved.eq3_config.iopt_4 == IOPT_4.PERMIT_SOLID_SOLUTIONS
    assert resolved.eq6_config is None


def test_resolve_kernel_settings_rejects_unexpected_settings_type(kernel: Eq36Kernel) -> None:
    point = _make_point(_settings())
    point.kernel.settings = KernelSettings()

    with pytest.raises(TypeError):
        _ = kernel.resolve_kernel_settings(point)


# -- find_data1 ---------------------------------------------------------------


def test_find_data1_filters_candidates_and_returns_exact_pressure_match(kernel: Eq36Kernel) -> None:
    kernel._data1s = cast(
        list[tuple[Path, Data1]],
        [
            (Path("outside"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=False, pressure=10.0))),
            (Path("wrong"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=7.5))),
            (Path("right"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0))),
        ],
    )
    point = _make_point(_settings(), temperature=25.0, pressure=10.0)

    filepath, _ = kernel.find_data1(point)

    assert filepath == Path("right")


def test_find_data1_raises_when_no_curve_matches_temperature_pressure(kernel: Eq36Kernel) -> None:
    kernel._data1s = cast(
        list[tuple[Path, Data1]],
        [(Path("wrong"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=9.0)))],
    )
    point = _make_point(_settings(), temperature=25.0, pressure=10.0)

    with pytest.raises(EleanorKernelError):
        _ = kernel.find_data1(point)


def test_find_data1_multiple_matches_verbose_warns_and_returns_first(kernel: Eq36Kernel) -> None:
    first = (Path("first"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0)))
    second = (Path("second"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0)))
    kernel._data1s = cast(list[tuple[Path, Data1]], [first, second])
    point = _make_point(_settings(), temperature=25.0, pressure=10.0)

    with pytest.warns(EleanorKernelWarning) as caught:
        found = kernel.find_data1(point, verbose=True)

    assert found == first
    assert found[1] is first[1]
    assert len(caught) == 1
    assert str(caught[0].message) == (
        "multiple data1 files pass through temperature 25.0 and pressure 10.0; choosing first"
    )


# -- run ----------------------------------------------------------------------


def test_run_eq3_only_finds_data1_and_sets_eq3_timestamps(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    settings = _settings(with_eq6=False)
    point = _make_point(settings)
    found_data1 = SimpleNamespace()
    eq3_result = SimpleNamespace(stage="eq3")

    resolve = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    find_data1 = mocker.patch.object(kernel, "find_data1", return_value=(Path("/tmp/found/run.d1"), found_data1))
    write_eq3_input = mocker.patch.object(kernel, "write_eq3_input", return_value="problem.3i")
    eq3nr = mocker.patch("eleanor.kernel.eq36.kernel.eq3nr")
    read_eq3_output = mocker.patch.object(Eq36Kernel, "read_eq3_output", return_value=eq3_result)
    eq6 = mocker.patch("eleanor.kernel.eq36.kernel.eq6")
    read_pickup_lines = mocker.patch("eleanor.kernel.eq36.kernel.read_pickup_lines")
    read_eq6_output = mocker.patch.object(Eq36Kernel, "read_eq6_output")
    read_data1 = mocker.patch("eleanor.kernel.eq36.kernel.read_data1")

    output = kernel.run(point, verbose=True)

    resolve.assert_called_once_with(point)
    find_data1.assert_called_once_with(point, verbose=True)
    assert settings.data1_file == Path("/tmp/found/run.d1")
    write_eq3_input.assert_called_once_with(point, found_data1, verbose=True)
    eq3nr.assert_called_once_with(Path("/tmp/found/run.d1"), "problem.3i", timeout=settings.timeout)
    read_eq3_output.assert_called_once_with("problem.3o")
    eq6.assert_not_called()
    read_pickup_lines.assert_not_called()
    read_eq6_output.assert_not_called()
    read_data1.assert_not_called()
    assert output == [eq3_result]
    assert eq3_result.start_date <= eq3_result.complete_date


def test_run_eq3_eq6_uses_preconfigured_data1_and_stamps_eq6_points(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    settings = _settings(with_eq6=True)
    settings.data1_file = Path("/tmp/configured/run.d1")
    point = _make_point(settings)
    loaded_data1 = SimpleNamespace()
    eq3_result = SimpleNamespace(stage="eq3")
    eq6_results = [SimpleNamespace(stage="eq6-a"), SimpleNamespace(stage="eq6-b")]

    resolve = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    find_data1 = mocker.patch.object(kernel, "find_data1")
    read_data1 = mocker.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=loaded_data1)
    write_eq3_input = mocker.patch.object(kernel, "write_eq3_input", return_value="problem.3i")
    eq3nr = mocker.patch("eleanor.kernel.eq36.kernel.eq3nr")
    read_eq3_output = mocker.patch.object(Eq36Kernel, "read_eq3_output", return_value=eq3_result)
    read_pickup_lines = mocker.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=PICKUP)
    write_eq6_input = mocker.patch.object(kernel, "write_eq6_input", return_value="problem.6i")
    eq6 = mocker.patch("eleanor.kernel.eq36.kernel.eq6")
    read_eq6_output = mocker.patch.object(Eq36Kernel, "read_eq6_output", return_value=eq6_results)

    output = kernel.run(point, verbose=True)

    resolve.assert_called_once_with(point)
    find_data1.assert_not_called()
    read_data1.assert_called_once_with(Path("/tmp/configured/run.d1"))
    write_eq3_input.assert_called_once_with(point, loaded_data1, verbose=True)
    eq3nr.assert_called_once_with(Path("/tmp/configured/run.d1"), "problem.3i", timeout=settings.timeout)
    read_eq3_output.assert_called_once_with("problem.3o")
    read_pickup_lines.assert_called_once_with()
    write_eq6_input.assert_called_once_with(point, pickup=PICKUP, verbose=True)
    eq6.assert_called_once_with(Path("/tmp/configured/run.d1"), "problem.6i", timeout=settings.timeout)
    read_eq6_output.assert_called_once_with("problem.6o", track_path=settings.track_path)
    assert output == [eq3_result, *eq6_results]
    assert eq3_result.start_date <= eq3_result.complete_date
    for result in eq6_results:
        assert result.start_date <= result.complete_date


def test_run_reraises_eleanor_exception_without_wrapping(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    point = _make_point(_settings())
    error = EleanorKernelError("known kernel failure", code=30)
    _ = mocker.patch.object(kernel, "resolve_kernel_settings", side_effect=error)

    with pytest.raises(EleanorKernelError) as excinfo:
        _ = kernel.run(point)

    assert excinfo.value is error


@pytest.mark.parametrize(
    ("stage", "error", "code"),
    [
        ("eq3nr", Eq3Error("eq3nr - bad input"), 30),
        ("eq6", Eq36TimeoutError("eq6 timed out", cmd="eq6", timeout=1.0), 90),
    ],
)
def test_run_converts_eq36_errors_to_kernel_errors_with_their_codes(
    kernel: Eq36Kernel, mocker: MockerFixture, stage: str, error: Exception, code: int
) -> None:
    settings = _settings(with_eq6=True)
    settings.data1_file = Path("/tmp/configured/run.d1")
    point = _make_point(settings)

    _ = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_data1")
    _ = mocker.patch.object(kernel, "write_eq3_input", return_value="problem.3i")
    _ = mocker.patch("eleanor.kernel.eq36.kernel.eq3nr")
    _ = mocker.patch.object(Eq36Kernel, "read_eq3_output", return_value=SimpleNamespace(stage="eq3"))
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=PICKUP)
    _ = mocker.patch.object(kernel, "write_eq6_input", return_value="problem.6i")
    _ = mocker.patch("eleanor.kernel.eq36.kernel.eq6")
    _ = mocker.patch(f"eleanor.kernel.eq36.kernel.{stage}", side_effect=error)

    with pytest.raises(EleanorKernelError) as excinfo:
        _ = kernel.run(point)

    assert excinfo.value.code == code
    assert str(excinfo.value) == str(error)
    assert excinfo.value.__cause__ is error


def test_run_wraps_unexpected_exceptions_with_generic_eleanor_exception(
    kernel: Eq36Kernel, mocker: MockerFixture
) -> None:
    point = _make_point(_settings())
    cause = RuntimeError("unexpected failure")
    _ = mocker.patch.object(kernel, "resolve_kernel_settings", side_effect=cause)

    with pytest.raises(EleanorError, match="an unexpected error occurred") as excinfo:
        _ = kernel.run(point)

    assert excinfo.value.__cause__ is cause


# -- copy_data, setup, validate_order and constrain -----------------------------


def test_copy_data_uses_existing_data1_file_without_find_data1(
    kernel: Eq36Kernel, mocker: MockerFixture, tmp_path: Path
) -> None:
    settings = _settings()
    point = _make_point(settings)
    root = tmp_path.resolve()
    source = root / "source" / "testdata.d1"
    source.parent.mkdir()
    _ = source.write_text("data1")
    target = root / "target"
    target.mkdir()
    settings.data1_file = source

    resolve = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    find_data1 = mocker.patch.object(kernel, "find_data1")

    kernel.copy_data(point, dir=target)

    resolve.assert_called_once_with(point)
    find_data1.assert_not_called()
    assert (target / "testdata.d1").read_text() == "data1"


def test_copy_data_finds_data1_when_missing_and_updates_settings(
    kernel: Eq36Kernel, mocker: MockerFixture, tmp_path: Path
) -> None:
    settings = _settings()
    point = _make_point(settings)
    root = tmp_path.resolve()
    source = root / "found" / "fresh.d1"
    source.parent.mkdir()
    _ = source.write_text("fresh")
    target = root / "target"
    target.mkdir()

    resolve = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    find_data1 = mocker.patch.object(kernel, "find_data1", return_value=(source, SimpleNamespace()))

    kernel.copy_data(point, dir=target, verbose=True)

    resolve.assert_called_once_with(point)
    find_data1.assert_called_once_with(point, verbose=True)
    # With no data1 dir configured there is nothing to relativize against, so the
    # absolute path is recorded and the copy lands flat in the target directory.
    assert settings.data1_file == source
    assert (target / "fresh.d1").read_text() == "fresh"


def _order(mocker: MockerFixture, temperature: object, pressure: object) -> Order:
    order = mocker.create_autospec(Order, instance=True)
    order.kernel = KernelConfig(kind="eq6", settings=_settings())
    order.temperature = Parameter.load(temperature)
    order.pressure = Parameter.load(pressure)
    return cast(Order, order)


def test_setup_filters_data1_files_that_intersect_target_domain(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    order = _order(mocker, {"min": 1.0, "max": 2.0}, {"min": 3.0, "max": 4.0})
    rejected = SimpleNamespace(tp_curve=mock.sentinel.rejected_curve)
    accepted = SimpleNamespace(tp_curve=mock.sentinel.accepted_curve)

    wd = mocker.patch(
        "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
        return_value=contextlib.nullcontext(),
    )
    find_files = mocker.patch(
        "eleanor.kernel.eq36.kernel.tool_room.find_files",
        return_value=([], [Path("first.d1"), Path("second.d1")]),
    )
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_data1", side_effect=[rejected, accepted])
    intersects = mocker.patch("eleanor.kernel.eq36.kernel.curve_intersects", side_effect=[False, True])

    kernel.setup(order, data1_dir=".")

    wd.assert_called_once_with(Path.cwd())
    assert kernel._data1_dir == Path.cwd()
    find_files.assert_called_once_with(".d1")
    assert intersects.call_args_list == [
        mock.call(rejected.tp_curve, (1.0, 2.0), (3.0, 4.0)),
        mock.call(accepted.tp_curve, (1.0, 2.0), (3.0, 4.0)),
    ]
    assert kernel._setup
    assert kernel._data1s == [(Path("second.d1").absolute(), accepted)]


@pytest.mark.parametrize(
    ("temperature", "expected_range", "expected_names"),
    [
        ({"mean": 25.0, "min": 20.0, "max": 30.0}, (20.0, 30.0), ["cold"]),
        ({"mean": 250.0, "stddev": 10.0, "min": 200.0}, (200.0, np.inf), ["hot"]),
        ({"mean": 25.0, "stddev": 1.0}, (-np.inf, np.inf), ["cold", "hot"]),
    ],
)
def test_setup_narrows_the_data1_search_to_a_normal_temperature_bounds(
    kernel: Eq36Kernel,
    mocker: MockerFixture,
    temperature: dict[str, float],
    expected_range: tuple[float, float],
    expected_names: list[str],
) -> None:
    """A bounded normal temperature narrows the data1 search; an untruncated one does not."""

    def data1_covering(low: float, high: float) -> SimpleNamespace:
        return SimpleNamespace(tp_curve=SimpleNamespace(domain=(low, high)))

    def intersects(
        curve: SimpleNamespace,
        temperature_range: tuple[float, float],
        _pressure_range: tuple[float, float],
    ) -> bool:
        (low, high), (temp_min, temp_max) = curve.domain, temperature_range
        return not (high < temp_min or temp_max < low)

    order = _order(mocker, temperature, {"min": 3.0, "max": 4.0})
    found = {"cold": data1_covering(0.0, 50.0), "hot": data1_covering(200.0, 600.0)}

    _ = mocker.patch(
        "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
        return_value=contextlib.nullcontext(),
    )
    _ = mocker.patch(
        "eleanor.kernel.eq36.kernel.tool_room.find_files",
        return_value=([], [Path("cold.d1"), Path("hot.d1")]),
    )
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_data1", side_effect=[found["cold"], found["hot"]])
    intersects_mock = mocker.patch("eleanor.kernel.eq36.kernel.curve_intersects", side_effect=intersects)

    kernel.setup(order, data1_dir=".")

    assert intersects_mock.call_args_list == [
        mock.call(data1.tp_curve, expected_range, (3.0, 4.0)) for data1 in found.values()
    ]
    assert kernel._data1s == [(Path(f"{name}.d1").absolute(), found[name]) for name in expected_names]


def test_setup_raises_when_order_is_none(kernel: Eq36Kernel) -> None:
    with pytest.raises(EleanorError, match=r"order provided to Eq36Kernel\.setup"):
        kernel.setup(cast(Order, cast(object, None)), data1_dir=".")


def test_validate_order_raises_kernel_has_not_been_setup(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    order = mocker.create_autospec(Order, instance=True)
    order.kernel = KernelSettings()
    order.temperature = Parameter.load(100.0)
    order.pressure = Parameter.load(20.0)

    with pytest.raises(EleanorError):
        kernel.validate_order(order)

    assert not kernel._setup
    assert kernel._data1s == []


def test_validate_order_raises_when_no_data1_curves_intersect_target_domain(
    kernel: Eq36Kernel, mocker: MockerFixture
) -> None:
    order = _order(mocker, 10.0, 30.0)
    rejected = SimpleNamespace(tp_curve=mock.sentinel.curve)

    _ = mocker.patch(
        "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
        return_value=contextlib.nullcontext(),
    )
    _ = mocker.patch("eleanor.kernel.eq36.kernel.tool_room.find_files", return_value=([], [Path("only.d1")]))
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=rejected)
    _ = mocker.patch("eleanor.kernel.eq36.kernel.curve_intersects", return_value=False)

    kernel.setup(order, data1_dir=".")
    with pytest.raises(EleanorError):
        kernel.validate_order(order)

    assert kernel._setup
    assert kernel._data1s == []


def test_constrain_adds_temperature_and_tp_constraints_in_order(
    setup_kernel: Eq36Kernel, mocker: MockerFixture
) -> None:
    """Constraints go through ``add_constraint`` so their own parameters reach the registry and the valuation."""
    order = _order(mocker, {"min": 100, "max": 200}, {"min": 1, "max": 800})
    curves = [mock.sentinel.first_curve, mock.sentinel.second_curve]
    setup_kernel._data1s = cast(
        list[tuple[Path, Data1]],
        [(Path(f"{i}.d1"), SimpleNamespace(tp_curve=curve)) for i, curve in enumerate(curves)],
    )
    point_builder = mocker.create_autospec(PointBuilder, instance=True)
    point_builder.order = order

    trange = mocker.patch("eleanor.kernel.eq36.kernel.TemperatureRangeConstraint", return_value="TRANGE")
    tpcurve = mocker.patch("eleanor.kernel.eq36.kernel.TPCurveConstraint", return_value="TPCURVE")

    out = setup_kernel.constrain(point_builder)

    assert out is point_builder
    assert [call.args[0] for call in point_builder.add_constraint.call_args_list] == ["TRANGE", "TPCURVE"]
    trange.assert_called_once_with(order.temperature, curves)
    tpcurve.assert_called_once_with(order.temperature, order.pressure, curves)


# -- write_eq3_input ----------------------------------------------------------


def test_write_eq3_input_requires_setup_before_writing(kernel: Eq36Kernel, data1: Data1) -> None:
    point = _make_point(_settings())

    with pytest.raises(EleanorKernelError):
        _ = kernel.write_eq3_input(point, data1=data1)


def test_write_eq3_input_rejects_unconstrained_redox_species(setup_kernel: Eq36Kernel, data1: Data1) -> None:
    settings = _settings()
    settings.redox_species = "pe"
    point = _make_point(settings, species=[Species(name="H+", value=np.float64(-7.0))])

    with pytest.raises(EleanorKernelError, match="is unconstrained"):
        _ = setup_kernel.write_eq3_input(point, data1=data1)


def test_write_eq3_input_fo2_redox_requires_an_o2_species(setup_kernel: Eq36Kernel, data1: Data1) -> None:
    settings = _settings()
    settings.redox_species = "fO2"
    point = _make_point(settings, species=[Species(name="fO2", value=np.float64(-60.0))])

    with pytest.raises(EleanorKernelError, match="cannot find redox species"):
        _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))


@pytest.mark.parametrize(
    ("redox_species", "species", "expected"),
    [
        ("fO2", Species(name="O2(g)", value=np.float64(-60.0)), LogFO2(log_bars=-60.0)),
        ("O2(g)", Species(name="O2(g)", value=np.float64(-60.0)), LogFO2(log_bars=-60.0)),
        ("pe", Species(name="pe", value=np.float64(4.0)), Pe(value=4.0)),
        ("eh", Species(name="eh", value=np.float64(0.25)), Eh(volts=0.25)),
        ("Fe+3", Species(name="Fe+3", value=np.float64(-5.0)), Couple(species="Fe+3")),
    ],
)
def test_write_eq3_input_maps_the_redox_constraint(
    setup_kernel: Eq36Kernel,
    data1: Data1,
    dump_eq3: mock.MagicMock,
    redox_species: str,
    species: Species,
    expected: object,
) -> None:
    settings = _settings()
    settings.redox_species = redox_species
    point = _make_point(settings, species=[species])

    _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))

    assert _eq3_problem(dump_eq3).redox == expected


def test_write_eq3_input_maps_the_problem_conditions(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    settings = _settings()
    settings.charge_balance = "Na+"
    point = _make_point(
        settings,
        temperature=150.0,
        pressure=4.76,
        water_mass=0.5,
        species=[*_o2(), Species(name="H+", value=np.float64(-7.0))],
        suppressions=[
            Suppression(name="Quartz", type=None, exceptions=[]),
            Suppression(name=None, type="minerals", exceptions=[]),
        ],
    )
    handle = _NamedStringIO("problem.3i")

    path = setup_kernel.write_eq3_input(point, data1=data1, file=handle)

    problem = _eq3_problem(dump_eq3)
    assert path == "problem.3i"
    assert dump_eq3.call_args.args[1] is handle
    assert problem.title == "problem.3i"
    assert problem.temperature == 150.0
    assert problem.pressure == DataFileCurve()
    assert problem.electrical_balance == BalanceOn(species="Na+")
    assert problem.aqueous_scale_factor == 0.5
    assert problem.alter_suppress == (Suppress(species="Quartz"),)
    assert problem.basis_species == (
        BasisConstraint(species="H+", constraint=Valued(kind=ValueConstraint.LOG_ACTIVITY, value=-7.0)),
    )


def test_write_eq3_input_constrains_element_basis_species_by_molality(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    point = _make_point(_settings(), species=_o2(), elements=[Element(name="Na", log_molality=np.float64(-3.0))])
    data1.get_strict_basis_species.return_value = AqueousSpecies(
        name="Na+", molar_mass=22.98977, composition={"Na": 1}, charge=1
    )

    _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))

    problem = _eq3_problem(dump_eq3)
    data1.get_strict_basis_species.assert_called_once_with("Na")
    assert problem.special_basis_switches == ()
    (constraint,) = problem.basis_species
    assert constraint.species == "Na+"
    assert constraint.constraint == Valued(kind=ValueConstraint.MOLALITY, value=pytest.approx(1e-3))


def test_write_eq3_input_applies_the_basis_map(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    settings = _settings()
    settings.basis_map = {"Na+": "NaOH(aq)"}
    point = _make_point(settings, species=_o2(), elements=[Element(name="Na", log_molality=np.float64(-3.0))])
    data1.get_strict_basis_species.return_value = AqueousSpecies(
        name="Na+", molar_mass=22.98977, composition={"Na": 1}, charge=1
    )
    data1.aqueous_species = {
        "NaOH(aq)": AqueousSpecies(
            name="NaOH(aq)", molar_mass=39.99711, composition={"Na": 1, "O": 1, "H": 1}, charge=0
        )
    }

    _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))

    problem = _eq3_problem(dump_eq3)
    assert problem.special_basis_switches == (BasisSwitch(original="Na+", replacement="NaOH(aq)"),)
    assert [c.species for c in problem.basis_species] == ["NaOH(aq)"]


def test_write_eq3_input_raises_when_element_has_no_basis_species(setup_kernel: Eq36Kernel, data1: Data1) -> None:
    point = _make_point(_settings(), species=_o2(), elements=[Element(name="Na", log_molality=np.float64(-3.0))])

    with pytest.raises(Exception, match="no basis species found for Na"):
        _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))


def test_write_eq3_input_raises_when_the_switched_basis_species_is_missing(
    setup_kernel: Eq36Kernel, data1: Data1
) -> None:
    settings = _settings()
    settings.basis_map = {"Na+": "NaOH(aq)"}
    point = _make_point(settings, species=_o2(), elements=[Element(name="Na", log_molality=np.float64(-3.0))])
    data1.get_strict_basis_species.return_value = AqueousSpecies(
        name="Na+", molar_mass=22.98977, composition={"Na": 1}, charge=1
    )

    with pytest.raises(Exception, match="cannot find aqueous species 'NaOH\\(aq\\)'"):
        _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))


def test_write_eq3_input_maps_the_activity_model(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    settings = _settings()
    settings.model = IOPG_1.PITZER
    settings.eq3_config.iopg_2 = IOPG_2.MESMER_PH
    point = _make_point(settings, species=_o2())

    _ = setup_kernel.write_eq3_input(point, data1=data1, file=_NamedStringIO("problem.3i"))

    activity = _eq3_problem(dump_eq3).activity_options
    assert activity.model == ActivityModel.PITZER
    assert activity.ph_scale == PhScale.MESMER


def _write_eq3_problem(kernel: Eq36Kernel, data1: Data1, dump: mock.MagicMock, settings: Eq36Settings) -> Eq3Problem:
    dump.reset_mock()
    _ = kernel.write_eq3_input(_make_point(settings, species=_o2()), data1=data1, file=_NamedStringIO("problem.3i"))
    return _eq3_problem(dump)


@pytest.mark.parametrize(
    ("attr", "value", "field", "expected"),
    [
        ("iopt_4", IOPT_4.PERMIT_SOLID_SOLUTIONS, "solid_solutions", SolidSolutions.PERMIT),
        ("iopt_11", IOPT_11.PRE_NR_BASIS_SWITCH, "auto_basis_switching", Toggle.ON),
        ("iopt_19", IOPT_19.SIXI_FLUID_1_AS_FLUID_MIX, "advanced_pickup", Eq3AdvancedPickup.FLUID_MIXING),
    ],
)
def test_write_eq3_input_maps_each_model_option(
    setup_kernel: Eq36Kernel,
    data1: Data1,
    dump_eq3: mock.MagicMock,
    attr: str,
    value: object,
    field: str,
    expected: object,
) -> None:
    """Changing one option changes exactly the matching pyeq36 field."""
    baseline = _write_eq3_problem(setup_kernel, data1, dump_eq3, _settings()).model_options
    settings = _settings()
    setattr(settings.eq3_config, attr, value)

    options = _write_eq3_problem(setup_kernel, data1, dump_eq3, settings).model_options

    assert options == replace(baseline, **{field: expected})


def test_write_eq3_input_default_model_options(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    options = _write_eq3_problem(setup_kernel, data1, dump_eq3, _settings()).model_options

    assert options.solid_solutions == SolidSolutions.IGNORE
    assert options.auto_basis_switching == Toggle.OFF
    assert options.advanced_pickup == Eq3AdvancedPickup.NORMAL
    assert options.pickup_file == PickupFile.WRITE


PRINT_OPTION_CASES = [
    ("iopr_1", IOPR_1.PRINT_DATA_FILE_SP, "species", True),
    ("iopr_2", IOPR_2.PRINT_RXNS_LOGK, "reactions", PrintReactions.LOG_K),
    ("iopr_3", IOPR_3.PRINT_HARD_DIAMETERS, "hard_core_diameters", True),
    ("iopr_4", IOPR_4.CUT_NEG8, "concentrations", PrintConcentrations.ABOVE_1E_8),
    ("iopr_5", IOPR_5.PRINT_CAT_AN_RATIOS, "activity_ratios", PrintActivityRatios.CATIONS_ANIONS),
    ("iopr_6", IOPR_6.PRINT_ALL_SP_MASS_BAL, "mass_balance_percentages", PrintMassBalances.ALL),
    ("iopr_7", IOPR_7.DONT_PRINT_AFFINITIES, "saturation_indices", PrintSaturation.NONE),
    ("iopr_9", IOPR_9.PRINT_MEAN_ACTIVITY_COE, "mean_activity_coefficients", True),
    ("iopr_10", IOPR_10.DETAILED_PITZER_INTERACT_COE, "pitzer_coefficients", PrintPitzer.DETAILED),
]


@pytest.mark.parametrize(
    ("attr", "value", "field", "expected"),
    [*PRINT_OPTION_CASES, ("iopr_8", IOPR_8.PRINT_FUGACITIES, "fugacities", True)],
)
def test_write_eq3_input_maps_each_print_option(
    setup_kernel: Eq36Kernel,
    data1: Data1,
    dump_eq3: mock.MagicMock,
    attr: str,
    value: object,
    field: str,
    expected: object,
) -> None:
    """Changing one option changes exactly the matching pyeq36 field."""
    baseline = _write_eq3_problem(setup_kernel, data1, dump_eq3, _settings()).print_options
    settings = _settings()
    setattr(settings.eq3_config, attr, value)

    options = _write_eq3_problem(setup_kernel, data1, dump_eq3, settings).print_options

    assert options == replace(baseline, **{field: expected})


def test_write_eq3_input_does_not_print_fugacities_by_default(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock
) -> None:
    assert not _write_eq3_problem(setup_kernel, data1, dump_eq3, _settings()).print_options.fugacities


def test_write_eq3_input_string_path_opens_the_file(
    setup_kernel: Eq36Kernel, data1: Data1, dump_eq3: mock.MagicMock, mocker: MockerFixture
) -> None:
    handle = _NamedStringIO("wrapped.3i")
    open_mock = mocker.patch.object(Path, "open", return_value=contextlib.nullcontext(handle))

    path = setup_kernel.write_eq3_input(_make_point(_settings(), species=_o2()), data1=data1, file="wrapped.3i")

    open_mock.assert_called_once_with("w")
    assert path == "wrapped.3i"
    assert dump_eq3.call_args.args[1] is handle


@pytest.mark.usefixtures("dump_eq3")
def test_write_eq3_input_none_file_defaults_to_problem_3i(
    setup_kernel: Eq36Kernel, data1: Data1, mocker: MockerFixture
) -> None:
    handle = _NamedStringIO("problem.3i")
    open_mock = mocker.patch.object(Path, "open", return_value=contextlib.nullcontext(handle))

    path = setup_kernel.write_eq3_input(_make_point(_settings(), species=_o2()), data1=data1, file=None)

    open_mock.assert_called_once_with("w")
    assert path == "problem.3i"


def test_write_eq3_input_renders_a_menu_input_file(setup_kernel: Eq36Kernel, data1: Data1) -> None:
    point = _make_point(_settings(), species=[*_o2(), Species(name="H+", value=np.float64(-7.0))])
    handle = _NamedStringIO("problem.3i")

    _ = setup_kernel.write_eq3_input(point, data1=data1, file=handle)

    output = handle.getvalue()
    assert output.startswith("|---")
    assert "| Title" in output
    assert "H+" in output


# -- write_eq6_input ----------------------------------------------------------


def test_write_eq6_input_requires_eq6_config(kernel: Eq36Kernel) -> None:
    point = _make_point(_settings(with_eq6=False))

    with pytest.raises(ValueError, match="no eq6_config provided"):
        _ = kernel.write_eq6_input(point, pickup=PICKUP)


def test_write_eq6_input_rejects_unconstrained_redox_species(kernel: Eq36Kernel) -> None:
    settings = _settings()
    settings.redox_species = "pe"
    point = _make_point(settings, species=[Species(name="H+", value=np.float64(-7.0))])

    with pytest.raises(EleanorKernelError, match="is unconstrained"):
        _ = kernel.write_eq6_input(point, pickup=PICKUP)


def test_write_eq6_input_does_not_require_a_species_for_the_o2_line(
    kernel: Eq36Kernel, dump_eq6: mock.MagicMock
) -> None:
    settings = _settings()
    settings.redox_species = "O2 line"
    point = _make_point(settings)

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))

    dump_eq6.assert_called_once()


@pytest.mark.parametrize(
    "reactants",
    [
        "mineral_reactants",
        "solid_solution_reactants",
        "special_reactants",
        "element_reactants",
        "aqueous_reactants",
        "gas_reactants",
        "fixed_gas_reactants",
    ],
)
def test_write_eq6_input_surfaces_attribute_errors_for_invalid_reactants(kernel: Eq36Kernel, reactants: str) -> None:
    point = _make_point(_settings(), species=_o2(), **{reactants: [object()]})  # pyright: ignore[reportArgumentType]

    with pytest.raises(AttributeError):
        _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))


def test_write_eq6_input_maps_every_reactant_kind(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    point = _make_point(
        _settings(),
        species=_o2(),
        mineral_reactants=[
            MineralReactant(name="Calcite", log_moles=np.float64(0.0), titration_rate=np.float64(1.0)),
        ],
        solid_solution_reactants=[
            SolidSolutionReactant(
                name="olivine-ss",
                log_moles=np.float64(-1.0),
                titration_rate=np.float64(2.0),
                end_members=[
                    SolidSolutionReactantEndMembers(name="forsterite", fraction=np.float64(0.6)),
                    SolidSolutionReactantEndMembers(name="fayalite", fraction=np.float64(0.4)),
                ],
            ),
        ],
        special_reactants=[
            SpecialReactant(
                name="SR",
                log_moles=np.float64(1.0),
                titration_rate=np.float64(3.0),
                composition=[
                    SpecialReactantComposition(element="Na", count=1),
                    SpecialReactantComposition(element="Cl", count=1),
                ],
            ),
        ],
        element_reactants=[ElementReactant(name="Na", log_moles=np.float64(-2.0), titration_rate=np.float64(4.0))],
        aqueous_reactants=[AqueousReactant(name="Na+", log_moles=np.float64(-3.0), titration_rate=np.float64(5.0))],
        gas_reactants=[GasReactant(name="CO2(g)", log_moles=np.float64(-4.0), titration_rate=np.float64(6.0))],
    )

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))

    assert _eq6_problem(dump_eq6).reactants == (
        Reactant(name="Calcite", kind=PureMineral(), moles_remaining=1.0, forward_rate=Relative(rate=1.0)),
        Reactant(
            name="olivine-ss",
            kind=Eq6SolidSolutionReactant(
                end_members=(
                    ComponentFraction(name="forsterite", fraction=0.6),
                    ComponentFraction(name="fayalite", fraction=0.4),
                )
            ),
            moles_remaining=pytest.approx(0.1),
            forward_rate=Relative(rate=2.0),
        ),
        Reactant(
            name="SR",
            kind=Eq6SpecialReactant(
                molar_volume=0.0,
                composition=(ElementAmount(element="Na", moles=1.0), ElementAmount(element="Cl", moles=1.0)),
            ),
            moles_remaining=pytest.approx(10.0),
            forward_rate=Relative(rate=3.0),
        ),
        Reactant(
            name="Na",
            kind=Eq6SpecialReactant(molar_volume=0.0, composition=(ElementAmount(element="Na", moles=1.0),)),
            moles_remaining=pytest.approx(1e-2),
            forward_rate=Relative(rate=4.0),
        ),
        Reactant(
            name="Na+",
            kind=AqueousSpeciesReactant(),
            moles_remaining=pytest.approx(1e-3),
            forward_rate=Relative(rate=5.0),
        ),
        Reactant(
            name="CO2(g)",
            kind=Eq6GasReactant(),
            moles_remaining=pytest.approx(1e-4),
            forward_rate=Relative(rate=6.0),
        ),
    )


def test_write_eq6_input_maps_fixed_gas_reactants_to_fixed_fugacities(
    kernel: Eq36Kernel, dump_eq6: mock.MagicMock
) -> None:
    fixed_gas = FixedGasReactant(name="O2(g)", log_moles=np.float64(0.0), log_fugacity=np.float64(-50.0))
    point = _make_point(_settings(), species=_o2(), fixed_gas_reactants=[fixed_gas])

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))

    problem = _eq6_problem(dump_eq6)
    assert problem.reactants == ()
    assert problem.fixed_fugacities == (FixedFugacity(gas="O2(g)", moles_to_add=1.0, log_fugacity=-50.0),)


def test_write_eq6_input_maps_the_problem_conditions(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    point = _make_point(_settings(), species=_o2(), temperature=150.0, pressure=4.76)
    handle = _NamedStringIO("problem.6i")

    path = kernel.write_eq6_input(point, pickup=PICKUP, file=handle)

    problem = _eq6_problem(dump_eq6)
    assert path == "problem.6i"
    assert dump_eq6.call_args.args[1] is handle
    assert problem.title == "problem.6i"
    assert problem.temperature == ConstantTemperature(celsius=150.0)
    assert problem.pressure == DataFileCurve()
    assert problem.bottom_half is PICKUP


@pytest.mark.parametrize(
    ("jtemp", "expected"),
    [
        (JTEMP.CONSTANT_T, ConstantTemperature(celsius=150.0)),
        (JTEMP.LINEAR_WITH_XI, TemperatureLinearInXi(base=150.0, derivative=2.5)),
        (JTEMP.LINEAR_WITH_TIME, TemperatureLinearInTime(base=150.0, derivative=2.5)),
        (JTEMP.FLUID_MIXING, FluidMixingTemperature(fluid1=150.0, fluid2=25.0, mass_ratio_factor=2.5)),
    ],
)
def test_write_eq6_input_maps_the_temperature_option(
    kernel: Eq36Kernel, dump_eq6: mock.MagicMock, jtemp: JTEMP, expected: object
) -> None:
    settings = _settings()
    assert settings.eq6_config is not None
    settings.eq6_config.jtemp = jtemp
    settings.eq6_config.ttk1 = np.float64(2.5)
    settings.eq6_config.ttk2 = np.float64(25.0)
    point = _make_point(settings, species=_o2(), temperature=150.0)

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))

    assert _eq6_problem(dump_eq6).temperature == expected


@pytest.mark.parametrize(
    ("suppressions", "subset_suppressions", "exceptions"),
    [
        ([], (), ()),
        (
            [Suppression(type="minerals", name=None, exceptions=[SuppressionException(name="Quartz")])],
            (SuppressAll(),),
            ("Quartz",),
        ),
        ([Suppression(type="minerals", name=None, exceptions=[])], (SuppressAll(),), ()),
        ([Suppression(type="minerals", name="Hematite", exceptions=[])], (), ()),
        (
            [
                Suppression(type=None, name="Calcite", exceptions=[]),
                Suppression(type="solid solutions", name=None, exceptions=[]),
            ],
            (),
            (),
        ),
    ],
)
def test_write_eq6_input_maps_mineral_suppressions(
    kernel: Eq36Kernel,
    dump_eq6: mock.MagicMock,
    suppressions: list[Suppression],
    subset_suppressions: tuple[object, ...],
    exceptions: tuple[str, ...],
) -> None:
    point = _make_point(_settings(), species=_o2(), suppressions=suppressions)

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))

    problem = _eq6_problem(dump_eq6)
    assert problem.subset_suppressions == subset_suppressions
    assert problem.suppression_exceptions == exceptions


@pytest.mark.parametrize(
    "suppression",
    [
        Suppression(type=None, name=None, exceptions=[]),
        Suppression(type="unexpected", name=None, exceptions=[]),
        Suppression(type=None, name="Calcite", exceptions=[SuppressionException(name="Quartz")]),
        Suppression(type="minerals", name="Hematite", exceptions=[SuppressionException(name="Quartz")]),
        Suppression(type="solid solutions", name="Feldspar_ss", exceptions=[SuppressionException(name="Albite")]),
    ],
)
def test_write_eq6_input_rejects_invalid_suppressions(kernel: Eq36Kernel, suppression: Suppression) -> None:
    point = _make_point(_settings(), species=_o2(), suppressions=[suppression])

    with pytest.raises(EleanorKernelError):
        _ = kernel.write_eq6_input(point, pickup=PICKUP, file=_NamedStringIO("problem.6i"))


def _write_eq6_problem(kernel: Eq36Kernel, dump: mock.MagicMock, settings: Eq36Settings) -> Eq6Problem:
    dump.reset_mock()
    _ = kernel.write_eq6_input(_make_point(settings, species=_o2()), pickup=PICKUP, file=_NamedStringIO("problem.6i"))
    return _eq6_problem(dump)


def test_write_eq6_input_default_run_parameters(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    problem = _write_eq6_problem(kernel, dump_eq6, _settings())

    assert problem.run.xi_start == 0.0
    assert problem.run.xi_max == 100.0
    assert problem.run.max_steps == 10000
    assert problem.plot_intervals == Intervals(steps=10000)


def test_write_eq6_input_maps_the_run_parameters(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    settings = _settings()
    assert settings.eq6_config is not None
    config = settings.eq6_config
    config.xi_min, config.xi_max = np.float64(0.5), np.float64(50.0)
    config.time_min, config.time_max = np.float64(1.0), np.float64(2.0)
    config.ph_min, config.ph_max = np.float64(3.0), np.float64(4.0)
    config.eh_min, config.eh_max = np.float64(-0.5), np.float64(0.5)
    config.log_fo2_min, config.log_fo2_max = np.float64(-70.0), np.float64(-1.0)
    config.aw_min, config.aw_max = np.float64(0.1), np.float64(0.9)

    problem = _write_eq6_problem(kernel, dump_eq6, settings)

    assert problem.run == RunParameters(
        xi_start=0.5,
        xi_max=50.0,
        time_start=1.0,
        time_max=2.0,
        ph_min=3.0,
        ph_max=4.0,
        eh_min=-0.5,
        eh_max=0.5,
        log_fo2_min=-70.0,
        log_fo2_max=-1.0,
        aw_min=0.1,
        aw_max=0.9,
        max_steps=10000,
    )


def test_write_eq6_input_maps_the_print_intervals(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    settings = _settings()
    assert settings.eq6_config is not None
    config = settings.eq6_config
    config.xi_print_interval = np.float64(1.0)
    config.log_xi_print_interval = np.float64(2.0)
    config.time_print_interval = np.float64(3.0)
    config.log_time_print_interval = np.float64(4.0)
    config.ph_print_interval = np.float64(5.0)
    config.eh_print_interval = np.float64(6.0)
    config.log_fo2_print_interval = np.float64(7.0)
    config.aw_print_interval = np.float64(8.0)
    config.steps_print_interval = 9

    problem = _write_eq6_problem(kernel, dump_eq6, settings)

    assert problem.print_intervals == Intervals(
        xi=1.0, log_xi=2.0, time=3.0, log_time=4.0, ph=5.0, eh=6.0, log_fo2=7.0, aw=8.0, steps=9
    )


@pytest.mark.parametrize(
    ("attr", "value", "field", "expected"),
    [
        ("iopt_1", IOPT_1.FLOW_THROUGH_SYS, "physical_system", PhysicalSystem.FLOW_THROUGH),
        ("iopt_2", IOPT_2.TRUE_KINETICS, "kinetic_mode", KineticMode.TIME),
        ("iopt_3", IOPT_3.DONT_SEARCH_PHASE_BOUNDARIES, "phase_boundaries", PhaseBoundarySearch.NONE),
        ("iopt_4", IOPT_4.PERMIT_SOLID_SOLUTIONS, "solid_solutions", SolidSolutions.PERMIT),
        ("iopt_5", IOPT_5.CLEAR_SOLIDS, "clear_es_input", True),
        ("iopt_6", IOPT_6.CLEAR_SOLIDS_AT_INITIAL, "clear_es_initial", True),
        ("iopt_7", IOPT_7.CLEAR_SOLIDS_AT_END, "clear_es_end", True),
        ("iopt_9", IOPT_9.CLEAR_PRS_SOLIDS_FROM_INPUT, "clear_prs_input", True),
        ("iopt_10", IOPT_10.CLEAR_PRS_SOLIDS_AT_END, "clear_prs_end", True),
        ("iopt_11", IOPT_11.PRE_NR_BASIS_SWITCH, "auto_basis_switching", Toggle.ON),
        ("iopt_12", IOPT_12.POST_NR_BASIS_SWITCH, "auto_basis_switching_after_nr", Toggle.ON),
        ("iopt_13", IOPT_13.SUPER_ECONOMY, "calculational_mode", CalculationalMode.SUPER_ECONOMY),
        ("iopt_14", IOPT_14.NO_CORRECTORS, "corrector_mode", CorrectorMode.NONE),
        ("iopt_15", IOPT_15.SUPPRESS_REDOX, "suppress_redox", True),
        ("iopt_16", IOPT_16.WRITE_SEQUENTIAL_BACKUP_FILE, "backup_file", BackupFile.SEQUENTIAL),
        ("iopt_17", IOPT_17.DONT_WRITE_PICKUP, "pickup_file", PickupFile.NONE),
        ("iopt_18", IOPT_18.PREPEND_TAB, "tab_file", TabFile.PREPEND_TABX),
        ("iopt_20", IOPT_20.FLUID_MIXING_PICKUP, "advanced_pickup", Eq6AdvancedPickup.FLUID_MIXING),
    ],
)
def test_write_eq6_input_maps_each_model_option(
    kernel: Eq36Kernel,
    dump_eq6: mock.MagicMock,
    attr: str,
    value: object,
    field: str,
    expected: object,
) -> None:
    """Changing one option changes exactly the matching pyeq36 field."""
    baseline = _write_eq6_problem(kernel, dump_eq6, _settings()).model_options
    settings = _settings()
    setattr(settings.eq6_config, attr, value)

    options = _write_eq6_problem(kernel, dump_eq6, settings).model_options

    assert options == replace(baseline, **{field: expected})


@pytest.mark.parametrize(
    ("attr", "value", "field", "expected"),
    [*PRINT_OPTION_CASES, ("iopr_8", IOPR_8.DONT_PRINT_FUGACITIES, "fugacities", False)],
)
def test_write_eq6_input_maps_each_print_option(
    kernel: Eq36Kernel,
    dump_eq6: mock.MagicMock,
    attr: str,
    value: object,
    field: str,
    expected: object,
) -> None:
    """Changing one option changes exactly the matching pyeq36 field."""
    baseline = _write_eq6_problem(kernel, dump_eq6, _settings()).print_options
    settings = _settings()
    setattr(settings.eq6_config, attr, value)

    options = _write_eq6_problem(kernel, dump_eq6, settings).print_options

    assert options == replace(baseline, **{field: expected})


def test_write_eq6_input_prints_fugacities_by_default(kernel: Eq36Kernel, dump_eq6: mock.MagicMock) -> None:
    assert _write_eq6_problem(kernel, dump_eq6, _settings()).print_options.fugacities


def test_write_eq6_input_string_path_opens_the_file(
    kernel: Eq36Kernel, dump_eq6: mock.MagicMock, mocker: MockerFixture
) -> None:
    handle = _NamedStringIO("wrapped.6i")
    open_mock = mocker.patch.object(Path, "open", return_value=contextlib.nullcontext(handle))

    path = kernel.write_eq6_input(_make_point(_settings(), species=_o2()), pickup=PICKUP, file="wrapped.6i")

    open_mock.assert_called_once_with("w")
    assert path == "wrapped.6i"
    assert dump_eq6.call_args.args[1] is handle


@pytest.mark.usefixtures("dump_eq6")
def test_write_eq6_input_none_file_defaults_to_problem_6i(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    handle = _NamedStringIO("problem.6i")
    open_mock = mocker.patch.object(Path, "open", return_value=contextlib.nullcontext(handle))

    path = kernel.write_eq6_input(_make_point(_settings(), species=_o2()), pickup=PICKUP, file=None)

    open_mock.assert_called_once_with("w")
    assert path == "problem.6i"


def test_write_eq6_input_renders_a_menu_input_file_ending_with_the_pickup(kernel: Eq36Kernel) -> None:
    mineral = MineralReactant(name="Calcite", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))
    point = _make_point(_settings(), species=_o2(), mineral_reactants=[mineral])
    handle = _NamedStringIO("problem.6i")

    _ = kernel.write_eq6_input(point, pickup=PICKUP, file=handle)

    output = handle.getvalue()
    assert output.startswith("|---")
    assert "Calcite" in output
    assert output.endswith(PICKUP.text)


# -- read_eq3_output ----------------------------------------------------------


def _find(items: list[es.AqueousSpecies] | list[es.PureSolid], name: str) -> es.AqueousSpecies | es.PureSolid:
    return next(item for item in items if item.name == name)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (
            "200",
            {
                "temperature": 200.0,
                "nbs_pH": 2.5459,
                "pcH": 5.4936,
                "pHCl": 11.6085,
                "barite_log_qk": -4.38511,
                "barite_affinity": -9.49402,
            },
        ),
        (
            "250",
            {
                "temperature": 250.0,
                "nbs_pH": 2.5549,
                "pcH": 5.4936,
                "pHCl": 11.6373,
                "barite_log_qk": -4.51197,
                "barite_affinity": -10.80097,
            },
        ),
    ],
)
def test_read_eq3_output_reads_a_real_output(case: str, expected: dict[str, float]) -> None:
    point = Eq36Kernel.read_eq3_output(FIXTURES / case / "problem.3o")

    hydrogen = _find(point.aqueous_species, "H+")
    barite = _find(point.pure_solids, "barite")
    assert point.stage == "eq3"
    assert point.temperature == pytest.approx(expected["temperature"])
    assert point.pressure == pytest.approx(300.0)
    assert point.log_fo2 == pytest.approx(-3.0)
    assert point.ph == pytest.approx(expected["nbs_pH"])
    assert point.custom_properties["pcH"] == pytest.approx(expected["pcH"])
    assert point.custom_properties["pHCl"] == pytest.approx(expected["pHCl"])
    assert isinstance(hydrogen, es.AqueousSpecies)
    assert hydrogen.log_activity == pytest.approx(-expected["nbs_pH"])
    assert len(point.elements) == 16
    assert len(point.aqueous_species) == 132
    assert len(point.pure_solids) == 143
    assert len(point.solid_solutions) == 27
    assert len(point.gases) == 0
    assert len(point.redox_reactions) == 1
    assert isinstance(barite, es.PureSolid)
    assert barite.log_qk == pytest.approx(expected["barite_log_qk"])
    assert barite.affinity == pytest.approx(expected["barite_affinity"])


@pytest.mark.parametrize(
    ("case", "oxygen", "sodium"),
    [
        ("200", 0.887629, 2.29584e-05),
        ("250", 0.887629, 2.29584e-05),
    ],
)
def test_read_eq3_output_reads_element_mass_fractions_in_kg_per_kg_solution(
    case: str, oxygen: float, sodium: float
) -> None:
    point = Eq36Kernel.read_eq3_output(FIXTURES / case / "problem.3o")

    assert _find(point.elements, "O").mass_fraction == pytest.approx(oxygen)
    assert _find(point.elements, "Na").mass_fraction == pytest.approx(sodium)
    assert sum(element.mass_fraction for element in point.elements) == pytest.approx(1.0, rel=1e-3)


def test_read_eq3_output_without_hypothetical_solid_solutions() -> None:
    point = Eq36Kernel.read_eq3_output(FIXTURES / "no-hypothetical-solid-solutions.3o")

    assert point.solid_solutions == []
    assert point.gases == []


@pytest.mark.parametrize("reader", [Eq36Kernel.read_eq3_output, Eq36Kernel.read_eq6_output])
def test_readers_report_a_missing_output_file_as_a_parser_error(reader: object, tmp_path: Path) -> None:
    with pytest.raises(EleanorKernelError, match="failed to open output file") as excinfo:
        _ = reader(tmp_path / "missing.out")  # pyright: ignore[reportCallIssue]

    assert excinfo.value.code == 91


@pytest.mark.parametrize("reader", [Eq36Kernel.read_eq3_output, Eq36Kernel.read_eq6_output])
def test_readers_report_an_unparseable_output_file_as_a_parser_error(reader: object, tmp_path: Path) -> None:
    path = tmp_path / "garbage.out"
    _ = path.write_text("garbage\n")

    with pytest.raises(EleanorKernelError) as excinfo:
        _ = reader(path)  # pyright: ignore[reportCallIssue]

    assert excinfo.value.code == 91
    assert str(path) in str(excinfo.value)


def _patch_eq3_step(mocker: MockerFixture, step: object) -> None:
    output = SimpleNamespace(problems=[SimpleNamespace(steps=[step])])
    _ = mocker.patch("eleanor.kernel.eq36.kernel.parse_eq3", return_value=output)


def test_read_eq3_output_raises_a_reported_error(mocker: MockerFixture) -> None:
    _patch_eq3_step(mocker, ReportedError(msg="(EQ3NR/eq3nr) the input is wrong", filename=None, linenum=12))

    with pytest.raises(EleanorKernelError, match="the input is wrong") as excinfo:
        _ = Eq36Kernel.read_eq3_output("problem.3o")

    assert excinfo.value.code == RunCode.EQ3_ERROR


@pytest.mark.parametrize(
    ("couple", "expected"),
    [
        ("DEFAULT", "DEFAULT"),
        (("Fe+3", "Fe+2"), "Fe+3/Fe+2"),
    ],
)
def test_read_eq3_output_names_redox_couples(
    mocker: MockerFixture, couple: str | tuple[str, str], expected: str
) -> None:
    step = parse_eq3(FIXTURES / "200" / "problem.3o").problems[0].steps[0]
    reactions = [replace(step.redox_reactions[0], couple=couple)]
    _patch_eq3_step(mocker, replace(step, redox_reactions=reactions))

    point = Eq36Kernel.read_eq3_output("problem.3o")

    assert [r.couple for r in point.redox_reactions] == [expected]


def test_read_eq3_output_keeps_the_default_redox_couple() -> None:
    point = Eq36Kernel.read_eq3_output(FIXTURES / "200" / "problem.3o")

    assert [r.couple for r in point.redox_reactions] == ["DEFAULT"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"redox_properties": []}, "eq3 output has no redox properties"),
        ({"oxygen_fugacity": None}, "eq3 output has no oxygen fugacity"),
    ],
)
def test_read_eq3_output_rejects_incomplete_steps(
    mocker: MockerFixture, changes: dict[str, object], message: str
) -> None:
    step = parse_eq3(FIXTURES / "200" / "problem.3o").problems[0].steps[0]
    _patch_eq3_step(mocker, replace(step, **changes))

    with pytest.raises(EleanorKernelError, match=message):
        _ = Eq36Kernel.read_eq3_output("problem.3o")


def _with_nan[T](entries: list[T], name: str, field: str) -> list[T]:
    return [replace(entry, **{field: np.nan}) if entry.name == name else entry for entry in entries]


def test_read_eq3_output_drops_pure_solids_with_overflowed_affinities() -> None:
    """EQ3/6 print ``**********`` for an affinity that overflows, which pyeq36 reads as NaN."""
    point = Eq36Kernel.read_eq3_output(FIXTURES / "200" / "problem.3o")
    names = {s.name for s in point.pure_solids}

    assert "antigorite" not in names
    assert "amesite,7a" not in names
    assert not any(np.isnan(s.affinity) or np.isnan(s.log_qk) for s in point.pure_solids)


@pytest.mark.parametrize("field", ["log_qk", "affinity"])
def test_read_eq3_output_drops_solid_solutions_with_nan_saturation_states(mocker: MockerFixture, field: str) -> None:
    step = parse_eq3(FIXTURES / "200" / "problem.3o").problems[0].steps[0]
    states = step.hypothetical_solid_solution_saturation_states
    assert states is not None
    name = states[0].name
    _patch_eq3_step(mocker, replace(step, hypothetical_solid_solution_saturation_states=_with_nan(states, name, field)))

    point = Eq36Kernel.read_eq3_output("problem.3o")

    assert name not in {s.name for s in point.solid_solutions}
    assert len(point.solid_solutions) == len(states) - 1


@pytest.mark.parametrize("field", ["log_qk", "affinity"])
def test_read_eq3_output_drops_end_members_with_nan_saturation_states(mocker: MockerFixture, field: str) -> None:
    step = parse_eq3(FIXTURES / "200" / "problem.3o").problems[0].steps[0]
    states = step.hypothetical_solid_solution_saturation_states
    assert states is not None
    target = next(s for s in states if len(s.end_members) > 1)
    dropped = target.end_members[0].name
    changed = replace(target, end_members=_with_nan(target.end_members, dropped, field))
    _patch_eq3_step(
        mocker,
        replace(step, hypothetical_solid_solution_saturation_states=[changed if s is target else s for s in states]),
    )

    point = Eq36Kernel.read_eq3_output("problem.3o")

    solid_solution = next(s for s in point.solid_solutions if s.name == target.name)
    assert [em.name for em in solid_solution.end_members] == [em.name for em in target.end_members[1:]]
    assert len(point.solid_solutions) == len(states)


# -- read_eq6_output ----------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (
            "200",
            {
                "temperature": 200.0,
                "nbs_pH": 6.7168,
                "log_fo2": -51.259,
                "aqueous_count": 127,
                "solid_mass_created": 22.6757,
                "solid_mass_change": 2.6757,
            },
        ),
        (
            "250",
            {
                "temperature": 250.0,
                "nbs_pH": 6.3215,
                "log_fo2": -44.962,
                "aqueous_count": 128,
                "solid_mass_created": 22.6796,
                "solid_mass_change": 2.67958,
            },
        ),
    ],
)
def test_read_eq6_output_reads_the_last_step_of_a_real_output(case: str, expected: dict[str, float]) -> None:
    (point,) = Eq36Kernel.read_eq6_output(FIXTURES / case / "problem.6o")

    assert point.stage == "eq6"
    assert point.log_xi == pytest.approx(-0.9188868277797307)
    assert point.temperature == pytest.approx(expected["temperature"])
    assert point.pressure == pytest.approx(300.0)
    assert point.log_fo2 == pytest.approx(expected["log_fo2"])
    assert point.ph == pytest.approx(expected["nbs_pH"])
    assert len(point.elements) == 16
    assert len(point.aqueous_species) == expected["aqueous_count"]
    assert len(point.gases) == 11
    assert not any(species.name == "O2(g)" for species in point.aqueous_species)
    assert [reactant.name for reactant in point.reactants] == ["olivine-ss"]
    assert [solid.name for solid in point.pure_solids if np.isfinite(solid.log_moles)] == ["magnetite"]
    assert point.custom_properties["solid_mass_created"] == pytest.approx(expected["solid_mass_created"])
    assert point.custom_properties["solid_mass_change"] == pytest.approx(expected["solid_mass_change"])


@pytest.mark.parametrize(
    ("case", "oxygen", "sodium"),
    [
        ("200", 0.886787, 2.42546e-05),
        ("250", 0.886785, 2.42566e-05),
    ],
)
def test_read_eq6_output_reads_element_mass_fractions_in_kg_per_kg_solution(
    case: str, oxygen: float, sodium: float
) -> None:
    (point,) = Eq36Kernel.read_eq6_output(FIXTURES / case / "problem.6o")

    assert _find(point.elements, "O").mass_fraction == pytest.approx(oxygen)
    assert _find(point.elements, "Na").mass_fraction == pytest.approx(sodium)
    assert sum(element.mass_fraction for element in point.elements) == pytest.approx(1.0, rel=1e-3)


def test_read_eq6_output_with_suppressed_minerals_and_solid_solutions() -> None:
    (point,) = Eq36Kernel.read_eq6_output(FIXTURES / "suppressed-minerals-and-solid-solutions.6o")

    assert point.solid_solutions == []
    assert len(point.gases) == 11


@functools.cache
def _eq6_path(fixture: str) -> list[es.Point]:
    return Eq36Kernel.read_eq6_output(FIXTURES / fixture, track_path=True)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("200", {"steps": 424, "temperature": 200.0, "nbs_pH_first": 2.5459, "aqueous_first_count": 123}),
        ("250", {"steps": 375, "temperature": 250.0, "nbs_pH_first": 2.5549, "aqueous_first_count": 124}),
    ],
)
def test_read_eq6_output_reads_the_full_path_of_a_real_output(case: str, expected: dict[str, float]) -> None:
    path = _eq6_path(f"{case}/problem.6o")
    first, last = path[0], path[-1]

    assert len(path) == expected["steps"]
    assert all(point.stage == "eq6" for point in path)
    assert np.isneginf(first.log_xi)
    assert last.log_xi == pytest.approx(-0.9188868277797307)
    log_xis = [float(point.log_xi) for point in path]
    assert log_xis == sorted(log_xis)
    assert first.temperature == pytest.approx(expected["temperature"])
    assert first.pressure == pytest.approx(300.0)
    assert first.log_fo2 == pytest.approx(-3.0)
    assert first.ph == pytest.approx(expected["nbs_pH_first"])
    assert len(first.elements) == 16
    assert len(first.aqueous_species) == expected["aqueous_first_count"]
    assert len(first.gases) == 11
    assert len(first.pure_solids) == 143
    assert len(last.pure_solids) == 144
    assert len(first.solid_solutions) == 27
    assert len(last.solid_solutions) == 27
    assert [reactant.name for reactant in first.reactants] == ["olivine-ss"]


@pytest.mark.parametrize("case", ["200", "250"])
def test_read_eq6_output_first_step_matches_the_eq3_initial_state(case: str) -> None:
    eq3 = Eq36Kernel.read_eq3_output(FIXTURES / case / "problem.3o")
    eq6_first = _eq6_path(f"{case}/problem.6o")[0]

    assert eq6_first.temperature == pytest.approx(eq3.temperature)
    assert eq6_first.pressure == pytest.approx(eq3.pressure)
    assert eq6_first.log_fo2 == pytest.approx(eq3.log_fo2)
    assert eq6_first.ph == pytest.approx(eq3.ph)
    assert eq6_first.custom_properties["pHCl"] == pytest.approx(eq3.custom_properties["pHCl"])
    assert _find(eq6_first.aqueous_species, "H+").log_activity == pytest.approx(
        _find(eq3.aqueous_species, "H+").log_activity
    )


@pytest.mark.parametrize(
    ("case", "step", "pure_solids", "solid_solutions", "created", "destroyed", "change"),
    [
        ("200", 0, [], [], 0.0, 0.0, 0.0),
        ("200", 13, ["hematite"], [], 4.14981e-11, 2.44626e-07, -2.44584e-07),
        ("200", 97, ["hematite"], ["talc-ss"], 0.0041396, 0.0107527, -0.00661308),
        ("200", 107, ["hematite"], ["serpentine-ss", "talc-ss"], 0.0121262, 0.0166993, -0.00457313),
        ("200", 256, ["hematite", "magnetite"], ["serpentine-ss", "talc-ss"], 0.256186, 0.229253, 0.0269328),
        ("200", 270, ["magnetite"], ["serpentine-ss", "talc-ss"], 0.324796, 0.292082, 0.0327141),
        ("200", 332, ["magnetite"], ["serpentine-ss"], 2.46971, 2.17138, 0.298327),
        ("250", 0, [], [], 0.0, 0.0, 0.0),
        ("250", 7, ["hematite"], [], 2.27141e-11, 1.66461e-07, -1.66439e-07),
        ("250", 81, ["hematite"], ["serpentine-ss"], 0.00393931, 0.0102326, -0.00629332),
        ("250", 90, ["hematite"], ["serpentine-ss", "talc-ss"], 0.0109385, 0.0164508, -0.00551227),
        ("250", 219, ["hematite", "magnetite"], ["serpentine-ss", "talc-ss"], 0.246305, 0.221933, 0.0243718),
        ("250", 233, ["magnetite"], ["serpentine-ss", "talc-ss"], 0.314243, 0.284304, 0.029939),
        ("250", 301, ["magnetite"], ["serpentine-ss"], 2.59509, 2.28514, 0.309956),
    ],
)
def test_read_eq6_output_takes_precipitated_solids_from_the_es_summary(
    case: str,
    step: int,
    pure_solids: list[str],
    solid_solutions: list[str],
    created: float,
    destroyed: float,
    change: float,
) -> None:
    """The grand summary lists the reactants too, so it must never mark a phase as precipitated."""
    point = _eq6_path(f"{case}/problem.6o")[step]

    assert [s.name for s in point.pure_solids if np.isfinite(s.log_moles)] == pure_solids
    assert [s.name for s in point.solid_solutions if np.isfinite(s.log_moles)] == solid_solutions
    assert point.custom_properties["solid_mass_created"] == created
    assert point.custom_properties["solid_mass_destroyed"] == destroyed
    assert point.custom_properties["solid_mass_change"] == change


def test_read_eq6_output_gives_precipitated_solid_solutions_their_end_members() -> None:
    last = _eq6_path("200/problem.6o")[-1]
    serpentine = next(s for s in last.solid_solutions if s.name == "serpentine-ss")

    assert [em.name for em in serpentine.end_members] == ["chrysotile", "greenalite", "Mg-cronstedtite"]
    assert all(np.isfinite(em.log_moles) for em in serpentine.end_members)
    assert all(s.end_members == [] for s in last.solid_solutions if not np.isfinite(s.log_moles))


def test_read_eq6_output_drops_pure_solids_with_overflowed_affinities() -> None:
    """EQ3/6 print ``**********`` for an affinity that overflows, which pyeq36 reads as NaN."""
    path = _eq6_path("200/problem.6o")
    first = {s.name for s in path[0].pure_solids}
    last = {s.name for s in path[-1].pure_solids}

    assert "antigorite" not in first
    assert "amesite,7a" not in first
    assert "antigorite" in last
    assert "amesite,7a" not in last
    assert not any(np.isnan(s.affinity) or np.isnan(s.log_qk) for point in path for s in point.pure_solids)


def test_read_eq6_output_records_the_amount_of_a_fixed_fugacity_phase() -> None:
    path = _eq6_path("suppressed-minerals-and-solid-solutions.6o")
    fixed = next(s for s in path[-1].pure_solids if s.name == "fix_fN2(g)")

    assert len(path) == 23
    assert fixed.log_qk == 0.0
    assert fixed.affinity == 0.0
    assert fixed.log_moles == pytest.approx(1.9998)
    assert fixed.log_mass == pytest.approx(3.447142520548028)
    assert np.isneginf(fixed.log_volume)


AFFINITY_CASES = pytest.mark.parametrize(
    ("case", "first", "last"),
    [("200", 65.594, 1.762), ("250", 66.648, 1.1145)],
)


@pytest.mark.xfail(reason="pyeq36 does not yet read the reactant affinities and relative rates", strict=True)
@AFFINITY_CASES
def test_read_eq6_output_reads_the_reactant_affinities_and_relative_rates(case: str, first: float, last: float) -> None:
    path = _eq6_path(f"{case}/problem.6o")

    for point, affinity in ((path[0], first), (path[-1], last)):
        (reactant,) = point.reactants
        assert reactant.name == "olivine-ss"
        assert reactant.affinity == pytest.approx(affinity)
        assert reactant.relative_rate == pytest.approx(1.0)


@pytest.mark.xfail(reason="pyeq36 does not yet read the affinity of the overall irreversible reaction", strict=True)
@AFFINITY_CASES
def test_read_eq6_output_reads_the_overall_affinity(case: str, first: float, last: float) -> None:
    path = _eq6_path(f"{case}/problem.6o")

    assert path[0].custom_properties["overall_affinity"] == pytest.approx(first)
    assert path[-1].custom_properties["overall_affinity"] == pytest.approx(last)


@pytest.mark.parametrize(("track_path", "expected"), [(False, ["last"]), (True, ["first", "last"])])
def test_read_eq6_output_track_path_selects_the_steps_to_convert(
    mocker: MockerFixture, track_path: bool, expected: list[str]
) -> None:
    output = SimpleNamespace(problems=[SimpleNamespace(steps=["first", "last"])])
    _ = mocker.patch("eleanor.kernel.eq36.kernel.parse_eq6", return_value=output)
    convert = mocker.patch("eleanor.kernel.eq36.kernel.convert_step", side_effect=lambda step: step)

    points = Eq36Kernel.read_eq6_output("problem.6o", track_path=track_path)

    assert points == expected
    assert [call.args[0] for call in convert.call_args_list] == expected


@pytest.fixture(scope="module")
def last_eq6_step() -> object:
    return parse_eq6(FIXTURES / "200" / "problem.6o").problems[0].steps[-1]


def test_convert_step_reads_log_xi_of_zero_as_negative_infinity(last_eq6_step: object) -> None:
    step = replace(last_eq6_step, conditions=replace(last_eq6_step.conditions, xi=0.0, log_xi=-99999.0))

    assert np.isneginf(convert_step(step).log_xi)


def test_convert_step_raises_a_reported_error() -> None:
    with pytest.raises(EleanorKernelError, match="step size too small") as excinfo:
        _ = convert_step(ReportedError(msg="(EQ6/path) step size too small", filename=None, linenum=7))

    assert excinfo.value.code == RunCode.EQ6_ERROR


@pytest.mark.parametrize(
    ("couple", "expected"),
    [
        ("DEFAULT", "DEFAULT"),
        (("Fe+3", "Fe+2"), "Fe+3/Fe+2"),
    ],
)
def test_convert_step_names_redox_couples(last_eq6_step: object, couple: str | tuple[str, str], expected: str) -> None:
    reactions = [replace(last_eq6_step.redox_reactions[0], couple=couple)]

    point = convert_step(replace(last_eq6_step, redox_reactions=reactions))

    assert [r.couple for r in point.redox_reactions] == [expected]


def test_convert_step_keeps_the_default_redox_couple(last_eq6_step: object) -> None:
    assert [r.couple for r in convert_step(last_eq6_step).redox_reactions] == ["DEFAULT"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"redox_properties": None}, "eq6 output has no redox properties"),
        ({"redox_properties": []}, "eq6 output has no redox properties"),
        ({"oxygen_fugacity": None}, "eq6 output has no oxygen fugacity"),
        ({"aqueous_properties": None}, "eq6 output has no aqueous properties"),
    ],
)
def test_convert_step_rejects_incomplete_steps(last_eq6_step: object, changes: dict[str, object], message: str) -> None:
    with pytest.raises(EleanorKernelError, match=message):
        _ = convert_step(replace(last_eq6_step, **changes))


def test_convert_step_names_a_summarized_pure_solid_without_a_saturation_state(last_eq6_step: object) -> None:
    with pytest.raises(EleanorKernelError, match="'magnetite' appears in phase summary but not saturation states"):
        _ = convert_step(replace(last_eq6_step, pure_solid_saturation_states=[]))


@pytest.mark.parametrize("field", ["log_qk", "affinity"])
@pytest.mark.parametrize(
    ("states", "points"),
    [("pure_solid_saturation_states", "pure_solids"), ("solid_solution_saturation_states", "solid_solutions")],
)
def test_convert_step_drops_phases_with_nan_saturation_states(
    last_eq6_step: object, field: str, states: str, points: str
) -> None:
    entries = getattr(last_eq6_step, states)
    name = next(entry.name for entry in entries if entry.name not in {"magnetite", "serpentine-ss"})
    before = len(getattr(convert_step(last_eq6_step), points))

    point = convert_step(replace(last_eq6_step, **{states: _with_nan(entries, name, field)}))

    assert name not in {phase.name for phase in getattr(point, points)}
    assert len(getattr(point, points)) == before - 1


@pytest.mark.parametrize("field", ["log_qk", "affinity"])
def test_convert_step_drops_end_members_with_nan_saturation_states(last_eq6_step: object, field: str) -> None:
    phases = last_eq6_step.solid_solution_product_phases
    target = next(p for p in phases if p.name == "serpentine-ss")
    dropped = target.end_members[0].name
    changed = replace(target, end_members=_with_nan(target.end_members, dropped, field))

    point = convert_step(
        replace(last_eq6_step, solid_solution_product_phases=[changed if p is target else p for p in phases])
    )

    serpentine = next(s for s in point.solid_solutions if s.name == "serpentine-ss")
    assert [em.name for em in serpentine.end_members] == [em.name for em in target.end_members[1:]]
    assert np.isfinite(serpentine.log_moles)


# -- filters ------------------------------------------------------------------


def test_filter_operations_and_conditions_match() -> None:
    assert set(FILTER_OPERATIONS) == set(FILTER_CONDITIONS)


def _es_species(name: str, log_molality: float) -> mock.MagicMock:
    # ``name`` is reserved by the MagicMock constructor, so it is assigned afterwards.
    species = mock.MagicMock(log_molality=np.float64(log_molality))
    species.name = name
    return species


def _es_point(species: list[mock.MagicMock]) -> mock.MagicMock:
    return mock.MagicMock(aqueous_species=species)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("-inf", -np.inf), ("  INF ", np.inf), ("+infinity", np.inf), (3, 3.0), (-2.5, -2.5)],
)
def test_require_float_accepts_infinite_sentinels_and_numbers(value: object, expected: float) -> None:
    assert float(_require_float(value, "x")) == expected


@pytest.mark.parametrize("value", ["nan", "abc", None])
def test_require_float_rejects_everything_else_by_field_name(value: object) -> None:
    with pytest.raises(EleanorError, match="field_label must be a floating-point number"):
        _ = _require_float(value, "field_label")


def test_comparators_cover_numeric_and_typed_equality() -> None:
    lt, le, ge, gt = (FILTER_CONDITIONS[key] for key in ("lt", "le", "ge", "gt"))
    eq, ne = FILTER_CONDITIONS["eq"], FILTER_CONDITIONS["ne"]

    assert lt(np.float64(-8.0), -6, "v", "c")
    assert not lt(np.float64(-6.0), -6, "v", "c")
    assert le(np.float64(-6.0), -6, "v", "c")
    assert ge(np.float64(-6.0), -6, "v", "c")
    assert gt(np.float64(-5.0), -6, "v", "c")

    # Same-typed operands (e.g. the ``stage`` string) compare directly.
    assert eq("eq3", "eq3", "v", "c")
    assert not eq("eq3", "eq6", "v", "c")
    assert ne("eq3", "eq6", "v", "c")
    # Mixed numeric types fall through to float coercion.
    assert eq(np.float64(3.0), 3, "v", "c")


def test_comparators_report_offending_operand_by_name() -> None:
    with pytest.raises(EleanorError, match="value_label"):
        _ = FILTER_CONDITIONS["lt"]("not-a-number", -6, "value_label", "threshold_label")
    with pytest.raises(EleanorError, match="threshold_label"):
        _ = FILTER_CONDITIONS["lt"](np.float64(-6.0), "not-a-number", "value_label", "threshold_label")


def test_matches_query_keeps_and_rejects_points_by_threshold() -> None:
    query = compile_query(
        es.Point,
        {
            "row_scope": "order",
            "columns": [{"path": "self.aqueous_species[name=H2].log_molality", "meta": {"lt": -6}}],
        },
    )
    predicate = _matches_query(query)

    assert predicate(_es_point([_es_species("H2", -8.0)]))
    assert not predicate(_es_point([_es_species("H2", -3.5)]))


def test_matches_query_uses_on_missing_default_sentinel() -> None:
    query = compile_query(
        es.Point,
        {
            "row_scope": "order",
            "columns": [
                {
                    "path": "self.aqueous_species[name=H2].log_molality",
                    "on_missing": "null",
                    "default": "-inf",
                    "meta": {"lt": -6},
                },
            ],
        },
    )

    # No H2 present, so the column yields the '-inf' default, which is < -6.
    assert _matches_query(query)(_es_point([_es_species("Cl-", -1.0)]))


@pytest.mark.parametrize("species", [[_es_species("a", -1.0), _es_species("b", -2.0)], []])
def test_matches_query_requires_exactly_one_row(species: list[mock.MagicMock]) -> None:
    query = compile_query(
        es.Point,
        {
            "row_scope": "aqueous_species[*]",
            "columns": [{"path": "aqueous_species.log_molality", "meta": {"lt": -6}}],
        },
    )

    with pytest.raises(EleanorKernelError, match="exactly one row"):
        _ = _matches_query(query)(_es_point(species))


def test_matches_query_requires_exactly_one_operator_per_column() -> None:
    query = compile_query(es.Point, {"row_scope": "order", "columns": ["self.ph"]})

    with pytest.raises(EleanorKernelError, match="exactly one of"):
        _ = _matches_query(query)(mock.MagicMock(ph=np.float64(7.0)))


def test_run_applies_filter_to_combined_results(kernel: Eq36Kernel, mocker: MockerFixture) -> None:
    settings = _settings(with_eq6=True)
    settings.data1_file = Path("/tmp/configured/run.d1")
    settings.filter = {
        "row_scope": "order",
        "columns": [
            {
                "path": "self.aqueous_species[name=H2].log_molality",
                "on_missing": "null",
                "default": "-inf",
                "meta": {"lt": -6},
            },
        ],
    }
    point = _make_point(settings)

    kept_eq3 = _es_point([_es_species("H2", -8.0)])
    rejected_eq6 = _es_point([_es_species("H2", -3.0)])
    kept_absent_eq6 = _es_point([_es_species("Cl-", -1.0)])

    _ = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_data1")
    _ = mocker.patch.object(kernel, "write_eq3_input", return_value="problem.3i")
    _ = mocker.patch("eleanor.kernel.eq36.kernel.eq3nr")
    _ = mocker.patch.object(Eq36Kernel, "read_eq3_output", return_value=kept_eq3)
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=PICKUP)
    _ = mocker.patch.object(kernel, "write_eq6_input", return_value="problem.6i")
    _ = mocker.patch("eleanor.kernel.eq36.kernel.eq6")
    _ = mocker.patch.object(Eq36Kernel, "read_eq6_output", return_value=[rejected_eq6, kept_absent_eq6])

    output = kernel.run(point)

    assert output == [kept_eq3, kept_absent_eq6]
    assert output[0] is kept_eq3
    assert output[1] is kept_absent_eq6


# -- data1 paths --------------------------------------------------------------
#
# What the kernel stores, what it executes against, and where it archives the data1 file.


def _path_kernel(data1_dir: Path | None) -> Eq36Kernel:
    kernel = Eq36Kernel()
    kernel._setup = True
    kernel._data1_dir = data1_dir
    return kernel


def test_relative_to_data1_dir_relativizes_a_path_under_the_data1_dir() -> None:
    kernel = _path_kernel(Path("/opt/d1s"))
    assert kernel._relative_to_data1_dir(Path("/opt/d1s/sub/foo.d1")) == Path("sub/foo.d1")
    assert kernel._relative_to_data1_dir(Path("/opt/d1s/foo.d1")) == Path("foo.d1")


def test_relative_to_data1_dir_falls_back_to_absolute_outside_the_data1_dir() -> None:
    kernel = _path_kernel(Path("/opt/d1s"))
    assert kernel._relative_to_data1_dir(Path("/other/foo.d1")) == Path("/other/foo.d1")


def test_relative_to_data1_dir_warns_only_when_verbose() -> None:
    kernel = _path_kernel(Path("/opt/d1s"))

    with pytest.warns(EleanorKernelWarning, match="using absolute path") as caught:
        _ = kernel._relative_to_data1_dir(Path("/other/foo.d1"), verbose=True)
    assert len(caught) == 1

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _ = kernel._relative_to_data1_dir(Path("/other/foo.d1"))


def test_relative_to_data1_dir_without_a_data1_dir_returns_an_absolute_path() -> None:
    kernel = _path_kernel(None)
    assert kernel._relative_to_data1_dir(Path("foo.d1")) == Path("foo.d1").resolve()


def test_absolute_under_data1_dir_joins_relative_paths_to_the_data1_dir() -> None:
    kernel = _path_kernel(Path("/opt/d1s"))
    assert kernel._absolute_under_data1_dir(Path("sub/foo.d1")) == Path("/opt/d1s/sub/foo.d1")


def test_absolute_under_data1_dir_passes_absolute_paths_through() -> None:
    kernel = _path_kernel(Path("/opt/d1s"))
    assert kernel._absolute_under_data1_dir(Path("/other/foo.d1")) == Path("/other/foo.d1")


def test_absolute_under_data1_dir_without_a_data1_dir_resolves_against_the_cwd() -> None:
    kernel = _path_kernel(None)
    assert kernel._absolute_under_data1_dir(Path("foo.d1")) == Path("foo.d1").resolve()


@pytest.fixture
def box(tmp_path: Path) -> SimpleNamespace:
    """A data1 dir holding a nested and a top-level data1, a sibling tree, and a scratch dir."""
    root = tmp_path.resolve()
    d1s = root / "d1s"
    (d1s / "sub").mkdir(parents=True)
    _ = (d1s / "sub" / "foo.d1").write_text("nested")
    _ = (d1s / "top.d1").write_text("top")
    outside = root / "outside"
    outside.mkdir()
    _ = (outside / "far.d1").write_text("far")
    scratch = root / "scratch"
    scratch.mkdir()
    return SimpleNamespace(root=root, d1s=d1s, outside=outside, scratch=scratch)


def _copy_data(kernel: Eq36Kernel, settings: Eq36Settings, dir: Path, mocker: MockerFixture) -> None:
    _ = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    kernel.copy_data(_make_point(settings), dir=dir)


def test_copy_data_preserves_the_hierarchy_for_a_relative_data1_file(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    settings = _settings()
    settings.data1_file = Path("sub/foo.d1")

    _copy_data(_path_kernel(box.d1s), settings, box.scratch, mocker)

    assert (box.scratch / "sub" / "foo.d1").read_text() == "nested"


def test_copy_data_preserves_the_hierarchy_for_an_absolute_data1_file_under_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    settings = _settings()
    settings.data1_file = box.d1s / "sub" / "foo.d1"

    _copy_data(_path_kernel(box.d1s), settings, box.scratch, mocker)

    assert (box.scratch / "sub" / "foo.d1").read_text() == "nested"


def test_copy_data_flattens_an_absolute_data1_file_outside_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    settings = _settings()
    settings.data1_file = box.outside / "far.d1"

    _copy_data(_path_kernel(box.d1s), settings, box.scratch, mocker)

    assert (box.scratch / "far.d1").read_text() == "far"


def test_copy_data_flattens_a_relative_data1_file_that_escapes_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    """A ``..``-bearing data1 path is archived inside the target rather than beside it."""
    settings = _settings()
    settings.data1_file = Path("../outside/far.d1")

    _copy_data(_path_kernel(box.d1s), settings, box.scratch, mocker)

    assert (box.scratch / "far.d1").read_text() == "far"
    assert sorted(p.name for p in box.root.iterdir()) == ["d1s", "outside", "scratch"]


def test_copy_data_skips_the_copy_when_source_and_destination_coincide(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    settings = _settings()
    settings.data1_file = Path("top.d1")

    _copy_data(_path_kernel(box.d1s), settings, box.d1s, mocker)

    assert (box.d1s / "top.d1").read_text() == "top"


def test_copy_data_archives_a_symlinked_data1_at_its_recorded_relative_path(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    (box.d1s / "sub" / "link.d1").symlink_to(box.outside / "far.d1")
    settings = _settings()
    settings.data1_file = Path("sub/link.d1")

    _copy_data(_path_kernel(box.d1s), settings, box.scratch, mocker)

    assert (box.scratch / "sub" / "link.d1").read_text() == "far"


@contextlib.contextmanager
def _eq36_mocks(kernel: Eq36Kernel, settings: Eq36Settings, mocker: MockerFixture) -> Iterator[SimpleNamespace]:
    """Patch out the eq3/eq6 pipeline, yielding the eq3nr and eq6 execution mocks."""
    _ = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    _ = mocker.patch.object(kernel, "write_eq3_input", return_value="problem.3i")
    eq3nr = mocker.patch("eleanor.kernel.eq36.kernel.eq3nr")
    _ = mocker.patch.object(Eq36Kernel, "read_eq3_output", return_value=SimpleNamespace(stage="eq3"))
    _ = mocker.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=PICKUP)
    _ = mocker.patch.object(kernel, "write_eq6_input", return_value="problem.6i")
    eq6 = mocker.patch("eleanor.kernel.eq36.kernel.eq6")
    _ = mocker.patch.object(Eq36Kernel, "read_eq6_output", return_value=[SimpleNamespace(stage="eq6")])
    yield SimpleNamespace(eq3nr=eq3nr, eq6=eq6)


def test_run_records_a_relative_data1_file_but_executes_against_the_absolute_path(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    """eq3nr and eq6 run with the cwd set to a scratch directory, so a relative path would not resolve."""
    kernel = _path_kernel(box.d1s)
    settings = _settings(with_eq6=True)
    point = _make_point(settings)
    _ = mocker.patch.object(kernel, "find_data1", return_value=(box.d1s / "sub" / "foo.d1", SimpleNamespace()))

    with _eq36_mocks(kernel, settings, mocker) as mocks:
        _ = kernel.run(point)

    assert settings.data1_file == Path("sub/foo.d1")
    mocks.eq3nr.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.3i", timeout=settings.timeout)
    mocks.eq6.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.6i", timeout=settings.timeout)


def test_run_resolves_a_preconfigured_relative_data1_file_under_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    kernel = _path_kernel(box.d1s)
    settings = _settings(with_eq6=False)
    settings.data1_file = Path("sub/foo.d1")
    point = _make_point(settings)
    find_data1 = mocker.patch.object(kernel, "find_data1")
    read_data1 = mocker.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=SimpleNamespace())

    with _eq36_mocks(kernel, settings, mocker) as mocks:
        _ = kernel.run(point)

    find_data1.assert_not_called()
    read_data1.assert_called_once_with(box.d1s / "sub" / "foo.d1")
    mocks.eq3nr.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.3i", timeout=settings.timeout)
    assert settings.data1_file == Path("sub/foo.d1")


def test_run_warns_when_the_discovered_data1_falls_outside_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    kernel = _path_kernel(box.d1s)
    settings = _settings(with_eq6=False)
    point = _make_point(settings)
    _ = mocker.patch.object(kernel, "find_data1", return_value=(box.outside / "far.d1", SimpleNamespace()))

    with _eq36_mocks(kernel, settings, mocker), pytest.warns(EleanorKernelWarning) as caught:
        _ = kernel.run(point, verbose=True)

    assert [w.category for w in caught] == [EleanorKernelWarning]
    assert settings.data1_file == box.outside / "far.d1"


def test_copy_data_warns_when_the_discovered_data1_falls_outside_the_data1_dir(
    box: SimpleNamespace, mocker: MockerFixture
) -> None:
    kernel = _path_kernel(box.d1s)
    settings = _settings()
    point = _make_point(settings)
    _ = mocker.patch.object(kernel, "resolve_kernel_settings", return_value=settings)
    _ = mocker.patch.object(kernel, "find_data1", return_value=(box.outside / "far.d1", SimpleNamespace()))

    with pytest.warns(EleanorKernelWarning) as caught:
        kernel.copy_data(point, dir=box.scratch, verbose=True)

    assert [w.category for w in caught] == [EleanorKernelWarning]
    assert (box.scratch / "far.d1").read_text() == "far"
