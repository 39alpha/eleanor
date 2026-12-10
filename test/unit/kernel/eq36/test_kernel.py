import contextlib
import io
import warnings
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import cast
from unittest import TestCase, mock

import numpy as np
from eq36.outputs import Data1
from eq36.outputs.data1 import AqueousSpecies
from eq36.polynomials import PiecewisePolynomial, Polynomial

import eleanor.equilibrium_space as es
import eleanor.variable_space as vs
from eleanor.config.kernel import KernelConfig
from eleanor.constraints.point_builder import PointBuilder
from eleanor.exceptions import EleanorError
from eleanor.kernel.eq36.codes import RunCode
from eleanor.kernel.eq36.kernel import (
    FILTER_CONDITIONS,
    Eq36Kernel,
    _matches_query,
    _require_float,
)
from eleanor.kernel.eq36.settings import (
    FILTER_OPERATIONS,
    IOPG_1,
    IOPT_1,
    IOPT_4,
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
        suppressions=suppressions or [],
        species=species or [],
        elements=elements or [],
        mineral_reactants=mineral_reactants or [],
        solid_solution_reactants=solid_solution_reactants or [],
        special_reactants=special_reactants or [],
        element_reactants=element_reactants or [],
        aqueous_reactants=aqueous_reactants or [],
        gas_reactants=gas_reactants or [],
        fixed_gas_reactants=fixed_gas_reactants or [],
    )


class _DummyCurve:
    def __init__(self, in_domain=True, pressure=10.0) -> None:
        self._in_domain = in_domain
        self._pressure = pressure

    def in_domain(self, _T):
        return self._in_domain

    def __call__(self, _T):
        return self._pressure


class _NamedStringIO(io.StringIO):
    name: str

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


class TestEq36Kernel(TestCase):
    """
    Tests of selected branch behavior in eleanor.kernel.eq36.kernel.
    """

    def _data1(self) -> Data1:
        return Data1(
            activity_model="SEDH",
            elements={},
            aqueous_species={},
            minerals={},
            liquids={},
            gases={},
            solid_solutions={},
            tp_curve=PiecewisePolynomial(pieces=(Polynomial(domain=(0.0, 300.0), coeffs=(1.0,)),)),
        )

    def _settings(self, with_eq6=True) -> Eq36Settings:
        return Eq36Settings(
            model=IOPG_1.B_DOT,
            charge_balance="Cl-",
            eq3_config=Eq3Settings(),
            eq6_config=Eq6Settings() if with_eq6 else None,
        )

    def _config(self) -> KernelConfig:
        return KernelConfig(kind="eq6", settings=self._settings())

    def _kernel(self) -> Eq36Kernel:
        return Eq36Kernel()

    def test_is_soft_exit_accepts_code_60_and_rejects_other_nonzero(self) -> None:
        """
        Ensure soft-exit detection accepts code 60 and rejects unrelated nonzero codes.
        """
        kernel = self._kernel()
        self.assertTrue(kernel.is_soft_exit(60))
        self.assertFalse(kernel.is_soft_exit(2))

    def test_get_atomic_weight_requires_setup_and_reads_first_data1(self) -> None:
        """
        Ensure get_atomic_weight fails before setup and then reads from the first loaded data1 element map.
        """
        kernel = self._kernel()
        with self.assertRaises(EleanorError):
            kernel.get_atomic_weight("Na")

        kernel._setup = True
        kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), SimpleNamespace(elements={"Na": 22.99}))])
        self.assertEqual(kernel.get_atomic_weight("Na"), 22.99)
        self.assertIsNone(kernel.get_atomic_weight("Cl"))

    def test_get_molar_mass_requires_setup_returns_computed_value_and_returns_none_for_unknown(
        self,
    ) -> None:
        """
        Ensure get_molar_mass fails before setup, returns the data1 result for a known species,
        and returns None when the species is not found.
        """
        kernel = self._kernel()
        with self.assertRaises(EleanorError):
            kernel.get_molar_mass("H2O")

        sentinel = np.float64(18.015)
        data1 = SimpleNamespace(molar_mass=mock.Mock(return_value=sentinel))
        kernel._setup = True
        kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), data1)])

        self.assertEqual(kernel.get_molar_mass("H2O"), sentinel)
        data1.molar_mass.assert_called_once_with("H2O", None)

        data1.molar_mass.side_effect = KeyError("unknown")
        self.assertIsNone(kernel.get_molar_mass("Unknown"))

    def test_get_molar_mass_forwards_mole_fractions_and_propagates_value_error(
        self,
    ) -> None:
        """
        Ensure get_molar_mass forwards mole_fractions to data1 and lets ValueError propagate
        (e.g. when a solid solution is queried without supplying mole_fractions).
        """
        fractions = mock.sentinel.fractions
        sentinel = np.float64(18.015)
        data1 = SimpleNamespace(molar_mass=mock.Mock(return_value=sentinel))
        kernel = self._kernel()
        kernel._setup = True
        kernel._data1s = cast(list[tuple[Path, Data1]], [(Path("a.d1"), data1)])

        self.assertEqual(kernel.get_molar_mass("SOLID1", fractions), sentinel)
        data1.molar_mass.assert_called_once_with("SOLID1", fractions)

        data1.molar_mass.side_effect = ValueError(
            "mole_fractions is required to get the molar_mass of a solid solution"
        )
        with self.assertRaises(ValueError):
            kernel.get_molar_mass("SOLID1", None)

    def test_resolve_kernel_settings_permits_solids_and_sets_titration_when_reactants_present(
        self,
    ) -> None:
        """
        Ensure unsuppressed solid-solution runs permit solids and switch EQ6 to titration mode when reactants exist.
        """
        kernel = self._kernel()
        point = _make_point(
            self._settings(with_eq6=True),
            mineral_reactants=[
                MineralReactant(
                    name="stub",
                    log_moles=np.float64(0.0),
                    titration_rate=np.float64(1.0),
                )
            ],
        )

        resolved = kernel.resolve_kernel_settings(point)

        self.assertEqual(resolved.eq3_config.iopt_4, IOPT_4.PERMIT_SOLID_SOLUTIONS)
        assert resolved.eq6_config is not None
        self.assertEqual(resolved.eq6_config.iopt_4, IOPT_4.PERMIT_SOLID_SOLUTIONS)
        self.assertEqual(resolved.eq6_config.iopt_1, IOPT_1.TITRATION_SYS)

    def test_resolve_kernel_settings_with_all_and_named_suppressions_warns_and_keeps_defaults(
        self,
    ) -> None:
        """
        Ensure mixed all/named solid-solution suppressions emit warning and keep solid-solution suppression enabled.
        """
        kernel = self._kernel()
        suppressions = [
            Suppression(type="solid solution", name=None, exceptions=[]),
            Suppression(type="solid solutions", name="SS1", exceptions=[]),
        ]
        point = _make_point(self._settings(with_eq6=True), suppressions=suppressions)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            resolved = kernel.resolve_kernel_settings(point)

        self.assertEqual(resolved.eq3_config.iopt_4, IOPT_4.IGNORE_SOLID_SOLUTIONS)
        assert resolved.eq6_config is not None
        self.assertEqual(resolved.eq6_config.iopt_4, IOPT_4.IGNORE_SOLID_SOLUTIONS)

        self.assertEqual(len(caught), 1)
        self.assertIs(caught[0].category, EleanorKernelWarning)
        self.assertIn("all solid solutions are suppressed", str(caught[0].message))

    def test_resolve_kernel_settings_rejects_solid_solution_exemptions(self) -> None:
        """
        Ensure solid-solution suppression exceptions are rejected as unsupported.
        """
        kernel = self._kernel()
        suppressions = [
            Suppression(
                type="solid solution",
                name=None,
                exceptions=[SuppressionException(name="stub")],
            )
        ]
        point = _make_point(self._settings(with_eq6=True), suppressions=suppressions)

        with self.assertRaises(NotImplementedError):
            kernel.resolve_kernel_settings(point)

    def test_resolve_kernel_settings_without_eq6_only_updates_eq3(self) -> None:
        """
        Ensure unsuppressed solid-solution mode still updates EQ3 when EQ6 config is disabled.
        """
        kernel = self._kernel()
        point = _make_point(
            self._settings(with_eq6=False),
            mineral_reactants=[
                MineralReactant(
                    name="stub",
                    log_moles=np.float64(0.0),
                    titration_rate=np.float64(1.0),
                )
            ],
        )

        resolved = kernel.resolve_kernel_settings(point)

        self.assertEqual(resolved.eq3_config.iopt_4, IOPT_4.PERMIT_SOLID_SOLUTIONS)
        self.assertIsNone(resolved.eq6_config)

    def test_resolve_kernel_settings_rejects_unexpected_settings_type(self) -> None:
        """
        Ensure resolve_kernel_settings rejects points whose kernel settings are not eq36 Settings instances.
        """
        kernel = self._kernel()
        point = _make_point(self._settings())
        point.kernel.settings = KernelSettings()

        with self.assertRaises(TypeError):
            kernel.resolve_kernel_settings(point)

    def test_find_data1_filters_candidates_and_returns_exact_pressure_match(
        self,
    ) -> None:
        """
        Ensure find_data1 ignores curves outside domain/non-matching pressure and returns the matching data1.
        """
        kernel = self._kernel()
        kernel._data1s = cast(
            list[tuple[Path, Data1]],
            [
                (Path("outside"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=False, pressure=10.0))),
                (Path("wrong"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=7.5))),
                (Path("right"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0))),
            ],
        )
        point = _make_point(self._settings(), temperature=25.0, pressure=10.0)

        filepath, _ = kernel.find_data1(point)

        self.assertEqual(filepath, Path("right"))

    def test_find_data1_raises_when_no_curve_matches_temperature_pressure(self) -> None:
        """
        Ensure find_data1 raises when no data1 curve satisfies both temperature-domain and pressure equality checks.
        """
        kernel = self._kernel()
        kernel._data1s = cast(
            list[tuple[Path, Data1]],
            [(Path("wrong"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=9.0)))],
        )
        point = _make_point(self._settings(), temperature=25.0, pressure=10.0)

        with self.assertRaises(EleanorKernelError):
            kernel.find_data1(point)

    def test_find_data1_multiple_matches_verbose_warns_and_returns_first(self) -> None:
        """
        Ensure find_data1 emits verbose warning for multiple matches and returns the first match.
        """
        kernel = self._kernel()
        first = (Path("first"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0)))
        second = (Path("second"), SimpleNamespace(tp_curve=_DummyCurve(in_domain=True, pressure=10.0)))
        kernel._data1s = cast(list[tuple[Path, Data1]], [first, second])
        point = _make_point(self._settings(), temperature=25.0, pressure=10.0)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            found = kernel.find_data1(point, verbose=True)

        self.assertEqual(found, first)
        self.assertIs(found[1], first[1])
        self.assertEqual(len(caught), 1)
        self.assertIs(caught[0].category, EleanorKernelWarning)
        self.assertEqual(
            "multiple data1 files pass through temperature 25.0 and pressure 10.0; choosing first",
            str(caught[0].message),
        )

    def test_run_eq3_only_finds_data1_and_sets_eq3_timestamps(self) -> None:
        """
        Ensure run executes eq3-only flow, resolves missing data1 via find_data1, and stamps eq3 result timing.
        """
        kernel = self._kernel()
        settings = self._settings(with_eq6=False)
        point = _make_point(settings)
        found_data1 = SimpleNamespace()
        eq3_result = SimpleNamespace(stage="eq3")

        with (
            mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings) as resolve,
            mock.patch.object(
                kernel, "find_data1", return_value=(Path("/tmp/found/run.d1"), found_data1)
            ) as find_data1,
            mock.patch.object(kernel, "write_eq3_input", return_value="problem.3i") as write_eq3_input,
            mock.patch("eleanor.kernel.eq36.kernel.eq3") as eq3_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq3_output",
                return_value=eq3_result,
            ) as read_eq3_output,
            mock.patch("eleanor.kernel.eq36.kernel.eq6") as eq6_mock,
            mock.patch("eleanor.kernel.eq36.kernel.read_pickup_lines") as read_pickup_lines,
            mock.patch("eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq6_output") as read_eq6_output,
            mock.patch("eleanor.kernel.eq36.kernel.read_data1") as read_data1,
        ):
            output = kernel.run(point, verbose=True)

        resolve.assert_called_once_with(point)
        find_data1.assert_called_once_with(point, verbose=True)
        self.assertEqual(settings.data1_file, Path("/tmp/found/run.d1"))
        write_eq3_input.assert_called_once_with(point, found_data1, verbose=True)
        eq3_mock.assert_called_once_with(Path("/tmp/found/run.d1"), "problem.3i", timeout=settings.timeout)
        read_eq3_output.assert_called_once_with()
        eq6_mock.assert_not_called()
        read_pickup_lines.assert_not_called()
        read_eq6_output.assert_not_called()
        read_data1.assert_not_called()
        self.assertEqual(output, [eq3_result])
        self.assertLessEqual(eq3_result.start_date, eq3_result.complete_date)

    def test_run_eq3_eq6_uses_preconfigured_data1_and_stamps_eq6_points(self) -> None:
        """
        Ensure run loads preconfigured data1, executes eq3+eq6 flow, and stamps timing on each eq6 result point.
        """
        kernel = self._kernel()
        settings = self._settings(with_eq6=True)
        settings.data1_file = Path("/tmp").joinpath("configured", "run.d1")
        point = _make_point(settings)
        loaded_data1 = SimpleNamespace()
        eq3_result = SimpleNamespace(stage="eq3")
        eq6_results = [SimpleNamespace(stage="eq6-a"), SimpleNamespace(stage="eq6-b")]
        pickup_lines = ["pickup-a\n", "pickup-b\n"]

        with (
            mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings) as resolve,
            mock.patch.object(kernel, "find_data1") as find_data1,
            mock.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=loaded_data1) as read_data1,
            mock.patch.object(kernel, "write_eq3_input", return_value="problem.3i") as write_eq3_input,
            mock.patch("eleanor.kernel.eq36.kernel.eq3") as eq3_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq3_output",
                return_value=eq3_result,
            ) as read_eq3_output,
            mock.patch(
                "eleanor.kernel.eq36.kernel.read_pickup_lines",
                return_value=pickup_lines,
            ) as read_pickup_lines,
            mock.patch.object(kernel, "write_eq6_input", return_value="problem.6i") as write_eq6_input,
            mock.patch("eleanor.kernel.eq36.kernel.eq6") as eq6_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq6_output",
                return_value=eq6_results,
            ) as read_eq6_output,
        ):
            output = kernel.run(point, verbose=True)

        resolve.assert_called_once_with(point)
        find_data1.assert_not_called()
        read_data1.assert_called_once_with(Path("/tmp/configured/run.d1"))
        write_eq3_input.assert_called_once_with(point, loaded_data1, verbose=True)
        eq3_mock.assert_called_once_with(Path("/tmp/configured/run.d1"), "problem.3i", timeout=settings.timeout)
        read_eq3_output.assert_called_once_with()
        read_pickup_lines.assert_called_once_with()
        write_eq6_input.assert_called_once_with(point, pickup_lines=pickup_lines, verbose=True)
        eq6_mock.assert_called_once_with(Path("/tmp/configured/run.d1"), "problem.6i", timeout=settings.timeout)
        read_eq6_output.assert_called_once_with(track_path=settings.track_path)
        self.assertEqual(output, [eq3_result, *eq6_results])
        self.assertLessEqual(eq3_result.start_date, eq3_result.complete_date)
        for result in eq6_results:
            self.assertLessEqual(result.start_date, result.complete_date)

    def test_run_reraises_eleanor_exception_without_wrapping(self) -> None:
        """
        Ensure run re-raises EleanorError subclasses directly.
        """
        kernel = self._kernel()
        point = _make_point(self._settings())
        error = EleanorKernelError("known kernel failure", code=RunCode.EQ3_ERROR)

        with mock.patch.object(kernel, "resolve_kernel_settings", side_effect=error):
            with self.assertRaises(EleanorKernelError) as context:
                kernel.run(point)

        self.assertIs(context.exception, error)

    def test_run_wraps_unexpected_exceptions_with_generic_eleanor_exception(
        self,
    ) -> None:
        """
        Ensure run wraps unexpected exceptions with a generic EleanorError while preserving the original cause.
        """
        kernel = self._kernel()
        point = _make_point(self._settings())
        cause = RuntimeError("unexpected failure")

        with mock.patch.object(kernel, "resolve_kernel_settings", side_effect=cause):
            with self.assertRaises(EleanorError) as context:
                kernel.run(point)

        self.assertIn("an unexpected error occurred", str(context.exception))
        self.assertIs(context.exception.__cause__, cause)

    def test_write_switch_grid_eq3_includes_iopg_rows(self) -> None:
        """
        Ensure write_switch_grid prints the Eq3 IOPG rows.
        """
        kernel = self._kernel()
        handle = io.StringIO()

        kernel.write_switch_grid(handle, Eq3Settings())

        output = handle.getvalue()
        self.assertIn("iopg1-10=", output)
        self.assertIn("iopg11-20=", output)

    def test_write_switch_grid_eq6_omits_iopg_rows(self) -> None:
        """
        Ensure write_switch_grid omits Eq3-only IOPG rows for Eq6Config.
        """
        kernel = self._kernel()
        handle = io.StringIO()

        kernel.write_switch_grid(handle, Eq6Settings())

        output = handle.getvalue()
        self.assertNotIn("iopg1-10=", output)
        self.assertNotIn("iopg11-20=", output)

    def test_write_switch_grid_eq3_verbose_uses_make_verbose(self) -> None:
        """
        Ensure write_switch_grid calls Eq3 make_verbose in verbose mode and prints rows from the returned config.
        """
        kernel = self._kernel()
        base_cfg = Eq3Settings()
        verbose_cfg = Eq3Settings(iopt_1=IOPT_1.FLOW_THROUGH_SYS)
        expected_line = "  iopt1-10= {0: >5}{1: >5}{2: >5}{3: >5}{4: >5}{5: >5}{6: >5}{7: >5}{8: >5}{9: >5}".format(
            *verbose_cfg.iopt[:10]
        )
        handle = io.StringIO()

        with mock.patch.object(base_cfg, "make_verbose", return_value=verbose_cfg) as make_verbose:
            kernel.write_switch_grid(handle, base_cfg, verbose=True)

        make_verbose.assert_called_once_with()
        self.assertIn(expected_line, handle.getvalue())

    def test_copy_data_uses_existing_data1_file_without_find_data1(self) -> None:
        """
        Ensure copy_data uses preconfigured data1 path directly and skips find_data1 lookup.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(settings)

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "source" / "testdata.d1"
            source.parent.mkdir()
            _ = source.write_text("data1")
            target = root / "target"
            target.mkdir()
            settings.data1_file = source

            with (
                mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings) as resolve,
                mock.patch.object(kernel, "find_data1") as find_data1,
            ):
                kernel.copy_data(point, dir=target)

            resolve.assert_called_once_with(point)
            find_data1.assert_not_called()
            self.assertEqual((target / "testdata.d1").read_text(), "data1")

    def test_copy_data_finds_data1_when_missing_and_updates_settings(self) -> None:
        """
        Ensure copy_data resolves missing data1 path via find_data1 and forwards verbose flag.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(settings)

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "found" / "fresh.d1"
            source.parent.mkdir()
            _ = source.write_text("fresh")
            target = root / "target"
            target.mkdir()
            found = (source, SimpleNamespace())

            with (
                mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings) as resolve,
                mock.patch.object(kernel, "find_data1", return_value=found) as find_data1,
            ):
                kernel.copy_data(point, dir=target, verbose=True)

            resolve.assert_called_once_with(point)
            find_data1.assert_called_once_with(point, verbose=True)
            # With no data1 dir configured there is nothing to relativize against, so the
            # absolute path is recorded and the copy lands flat in the target directory.
            self.assertEqual(settings.data1_file, source)
            self.assertEqual((target / "fresh.d1").read_text(), "fresh")

    def test_setup_filters_data1_files_that_intersect_target_domain(self) -> None:
        """
        Ensure setup only retains data1 files whose tp-curves intersect the requested T/P domain.
        """
        kernel = self._kernel()
        order = mock.create_autospec(Order, instance=True)
        order.kernel = self._config()
        order.temperature = Parameter.load({"min": 1.0, "max": 2.0})
        order.pressure = Parameter.load({"min": 3.0, "max": 4.0})
        rejected = SimpleNamespace(tp_curve=mock.sentinel.rejected_curve)
        accepted = SimpleNamespace(tp_curve=mock.sentinel.accepted_curve)

        with (
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
                return_value=contextlib.nullcontext(),
            ) as wd_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.find_files",
                return_value=([], [Path("first.d1"), Path("second.d1")]),
            ) as find_files_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.read_data1",
                side_effect=[rejected, accepted],
            ),
            mock.patch(
                "eleanor.kernel.eq36.kernel.curve_intersects",
                side_effect=[False, True],
            ) as intersects_mock,
        ):
            kernel.setup(cast(Order, order), data1_dir=("."))

        wd_mock.assert_called_once_with(Path.cwd())
        self.assertEqual(kernel._data1_dir, Path.cwd())
        find_files_mock.assert_called_once_with(".d1")
        self.assertEqual(
            intersects_mock.call_args_list,
            [
                mock.call(rejected.tp_curve, (1.0, 2.0), (3.0, 4.0)),
                mock.call(accepted.tp_curve, (1.0, 2.0), (3.0, 4.0)),
            ],
        )
        self.assertTrue(kernel._setup)
        self.assertEqual(kernel._data1s, [(Path("second.d1").absolute(), accepted)])

    def test_setup_narrows_the_data1_search_to_a_normal_temperature_bounds(self) -> None:
        """A bounded normal temperature narrows the data1 search; an untruncated one does not."""

        def data1_covering(low: float, high: float) -> SimpleNamespace:
            """A data1 stand-in whose curve spans the temperatures from `low` to `high`."""
            return SimpleNamespace(tp_curve=SimpleNamespace(domain=(low, high)))

        def intersects(
            curve: SimpleNamespace,
            temperature_range: tuple[float, float],
            _pressure_range: tuple[float, float],
        ) -> bool:
            """Accept any curve that overlaps the temperature window."""
            (low, high), (temp_min, temp_max) = curve.domain, temperature_range
            return not (high < temp_min or temp_max < low)

        cases = [
            ({"mean": 25.0, "min": 20.0, "max": 30.0}, (20.0, 30.0), ["cold"]),
            ({"mean": 250.0, "stddev": 10.0, "min": 200.0}, (200.0, np.inf), ["hot"]),
            ({"mean": 25.0, "stddev": 1.0}, (-np.inf, np.inf), ["cold", "hot"]),
        ]
        for raw, expected_range, expected_names in cases:
            with self.subTest(temperature=raw):
                kernel = self._kernel()
                order = mock.create_autospec(Order, instance=True)
                order.kernel = self._config()
                order.temperature = Parameter.load(raw)
                order.pressure = Parameter.load({"min": 3.0, "max": 4.0})

                found = {"cold": data1_covering(0.0, 50.0), "hot": data1_covering(200.0, 600.0)}

                with (
                    mock.patch(
                        "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
                        return_value=contextlib.nullcontext(),
                    ),
                    mock.patch(
                        "eleanor.kernel.eq36.kernel.tool_room.find_files",
                        return_value=([], [Path("cold.d1"), Path("hot.d1")]),
                    ),
                    mock.patch(
                        "eleanor.kernel.eq36.kernel.read_data1",
                        side_effect=[found["cold"], found["hot"]],
                    ),
                    mock.patch(
                        "eleanor.kernel.eq36.kernel.curve_intersects",
                        side_effect=intersects,
                    ) as intersects_mock,
                ):
                    kernel.setup(cast(Order, order), data1_dir=".")

                self.assertEqual(
                    intersects_mock.call_args_list,
                    [mock.call(data1.tp_curve, expected_range, (3.0, 4.0)) for data1 in found.values()],
                )
                self.assertEqual(
                    kernel._data1s,
                    [(Path(f"{name}.d1").absolute(), found[name]) for name in expected_names],
                )

    def test_setup_raises_when_order_is_none(self) -> None:
        """
        Ensure setup raises EleanorError when called with an invalid order.
        """
        kernel = self._kernel()

        with self.assertRaisesRegex(EleanorError, "order provided to Eq36Kernel.setup"):
            kernel.setup(cast(Order, cast(object, None)), data1_dir=".")

    def test_validate_order_raises_kernel_has_not_been_setup(self) -> None:
        """
        Ensure validate_order raises when the kernel has not been setup.
        """
        kernel = self._kernel()
        order = mock.create_autospec(Order, instance=True)
        order.kernel = KernelSettings()
        order.temperature = Parameter.load(100.0)
        order.pressure = Parameter.load(20.0)
        rejected = SimpleNamespace(tp_curve=mock.sentinel.curve)

        with (
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
                return_value=contextlib.nullcontext(),
            ),
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.find_files",
                return_value=([], ["only.d1"]),
            ),
            mock.patch(
                "eleanor.kernel.eq36.kernel.os.path.realpath",
                side_effect=lambda path: path,
            ),
            mock.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=rejected),
            mock.patch("eleanor.kernel.eq36.kernel.curve_intersects", return_value=False),
        ):
            with self.assertRaises(EleanorError):
                kernel.validate_order(order)

        self.assertFalse(kernel._setup)
        self.assertEqual(kernel._data1s, [])

    def test_validate_order_raises_when_no_data1_curves_intersect_target_domain(
        self,
    ) -> None:
        """
        Ensure validate_order raises when no discovered data1 file supports the requested temperature/pressure domain.
        """
        kernel = self._kernel()
        order = mock.create_autospec(Order, instance=True)
        order.kernel = self._config()
        order.temperature = Parameter.load(10.0)
        order.pressure = Parameter.load(30.0)
        rejected = SimpleNamespace(tp_curve=mock.sentinel.curve)

        with (
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.WorkingDirectory",
                return_value=contextlib.nullcontext(),
            ),
            mock.patch(
                "eleanor.kernel.eq36.kernel.tool_room.find_files",
                return_value=([], [Path("only.d1")]),
            ),
            mock.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=rejected),
            mock.patch("eleanor.kernel.eq36.kernel.curve_intersects", return_value=False),
        ):
            kernel.setup(order, data1_dir=".")
            with self.assertRaises(EleanorError):
                kernel.validate_order(order)

        self.assertTrue(kernel._setup)
        self.assertEqual(kernel._data1s, [])

    def test_constrain_adds_temperature_and_tp_constraints_in_order(self) -> None:
        """Constrain admits both constraints through the builder, in order, and hands it back.

        It goes through ``add_constraint`` rather than appending to ``constraints`` directly, so that
        a constraint's own parameters reach the registry and the valuation.
        """
        order = mock.create_autospec(Order, instance=True)
        order.kernel = self._config()
        order.temperature = Parameter.load({"min": 100, "max": 200})
        order.pressure = Parameter.load({"min": 1, "max": 800})

        kernel = self._kernel()
        kernel._setup = True
        curves = [mock.sentinel.first_curve, mock.sentinel.second_curve]
        kernel._data1s = cast(
            list[tuple[Path, Data1]],
            [(Path(f"{i}.d1"), SimpleNamespace(tp_curve=curve)) for i, curve in enumerate(curves)],
        )

        point_builder = mock.create_autospec(PointBuilder, instance=True)
        point_builder.order = order

        with (
            mock.patch(
                "eleanor.kernel.eq36.kernel.TemperatureRangeConstraint",
                return_value="TRANGE",
            ) as trange_mock,
            mock.patch("eleanor.kernel.eq36.kernel.TPCurveConstraint", return_value="TPCURVE") as tpcurve_mock,
        ):
            out = kernel.constrain(point_builder)

        self.assertIs(out, point_builder)
        admitted = [call.args[0] for call in point_builder.add_constraint.call_args_list]
        self.assertEqual(admitted, ["TRANGE", "TPCURVE"])
        trange_mock.assert_called_once_with(order.temperature, curves)
        tpcurve_mock.assert_called_once_with(order.temperature, order.pressure, curves)

    def test_write_eq3_input_requires_setup_before_writing(self) -> None:
        """
        Ensure write_eq3_input fails fast when kernel setup has not been completed.
        """
        kernel = self._kernel()
        point = _make_point(self._settings())

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq3_input(point, data1=self._data1())

    def test_write_eq3_input_rejects_unconstrained_non_fO2_redox_species(self) -> None:
        """
        Ensure write_eq3_input raises when configured redox species is not constrained on the variable-space point.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "pe"
        point = _make_point(settings, species=[Species(name="H+", value=np.float64(-7.0))])

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq3_input(point, data1=self._data1())

    def test_write_eq3_input_fO2_redox_requires_O2_species_lookup(self) -> None:
        """
        Ensure write_eq3_input raises when redox_species=fO2 but O2(g) lookup is missing at write time.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "fO2"
        point = _make_point(settings, species=[Species(name="fO2", value=np.float64(-60.0))])
        handle = _NamedStringIO("problem.3i")

        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = None

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq3_input(point, data1=data1, file=handle)

    def test_write_eq3_input_uses_fO2_fallback_via_O2_species_and_writes_expected_general_fields(
        self,
    ) -> None:
        """
        Ensure write_eq3_input accepts O2(g) as fallback for fO2 and emits expected general redox fields.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "fO2"
        point = _make_point(
            settings,
            species=[
                Species(name="O2(g)", value=np.float64(-60.0)),
                Species(name="H+", value=np.float64(-7.0)),
            ],
        )
        handle = _NamedStringIO("problem.3i")

        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = None

        path = kernel.write_eq3_input(point, data1=data1, file=handle)
        output = handle.getvalue()

        self.assertEqual(path, "problem.3i")
        self.assertIn("irdxc3=   0", output)
        self.assertIn("uredox= None", output)
        self.assertIn("species= H+", output)

    def test_write_eq3_input_emits_custom_water_mass_in_scamas_field(self) -> None:
        """
        Ensure write_eq3_input writes the correct scamas line when water_mass is not the default 1kg.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "fO2"
        point = _make_point(
            settings,
            water_mass=0.5,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
        )
        handle = _NamedStringIO("problem.3i")

        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = None

        kernel.write_eq3_input(point, data1=data1, file=handle)
        output = handle.getvalue()

        self.assertIn("scamas=  5.00000E-01", output)
        self.assertNotIn("scamas=  1.00000E+00", output)

    def test_write_eq3_input_raises_when_element_has_no_basis_species(self) -> None:
        """
        Ensure write_eq3_input raises when an element in the point has no matching basis species in data1.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "fO2"
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            elements=[Element(name="Na", log_molality=np.float64(-3.0))],
        )
        handle = _NamedStringIO("problem.3i")
        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = None

        with self.assertRaises(Exception):
            kernel.write_eq3_input(point, data1=data1, file=handle)

    def test_write_eq6_input_requires_eq6_config(self) -> None:
        """
        Ensure write_eq6_input fails fast when eq6 configuration is disabled.
        """
        kernel = self._kernel()
        point = _make_point(self._settings(with_eq6=False))

        with self.assertRaises(ValueError):
            kernel.write_eq6_input(point)

    def test_write_eq6_input_rejects_unconstrained_non_fO2_redox_species(self) -> None:
        """
        Ensure write_eq6_input raises when a non-fO2 redox species is unconstrained.
        """
        kernel = self._kernel()
        settings = self._settings()
        settings.redox_species = "pe"
        point = _make_point(settings, species=[Species(name="H+", value=np.float64(-7.0))])

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq6_input(point)

    def test_write_eq6_input_rejects_invalid_mineral_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid mineral reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            mineral_reactants=cast(list[MineralReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_unsupported_suppression_type(self) -> None:
        """
        Ensure write_eq6_input rejects suppression types outside supported categories.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[Suppression(type="unexpected", name=None, exceptions=[])],
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_fixed_gas_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid fixed gas reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            fixed_gas_reactants=cast(list[FixedGasReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_solid_solution_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid solid solution reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            solid_solution_reactants=cast(list[SolidSolutionReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_special_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid special reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            special_reactants=cast(list[SpecialReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_element_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid element reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            element_reactants=cast(list[ElementReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_aqueous_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid aqueous reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            aqueous_reactants=cast(list[AqueousReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_invalid_gas_reactant_type(self) -> None:
        """
        Ensure write_eq6_input surfaces attribute errors for invalid gas reactants.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            gas_reactants=cast(list[GasReactant], [object()]),
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(AttributeError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_writes_all_reactant_blocks_for_valid_typed_reactants(
        self,
    ) -> None:
        """
        Ensure write_eq6_input emits blocks for all supported reactant categories with valid typed reactants.
        """
        kernel = self._kernel()
        settings = self._settings()

        mineral = MineralReactant(name="Calcite", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))
        solid_solution = SolidSolutionReactant(
            name="Albite_ss",
            log_moles=np.float64(0.0),
            titration_rate=np.float64(1.0),
            end_members=[SolidSolutionReactantEndMembers(name="EM1", fraction=np.float64(1.0))],
        )
        special = SpecialReactant(
            name="SR",
            log_moles=np.float64(0.0),
            titration_rate=np.float64(1.0),
            composition=[SpecialReactantComposition(element="Na", count=1)],
        )
        element = ElementReactant(name="Na", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))
        aqueous = AqueousReactant(name="Na+", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))
        gas = GasReactant(name="CO2(g)", log_moles=np.float64(0.0), titration_rate=np.float64(1.0))
        fixed_gas = FixedGasReactant(name="O2(g)", log_moles=np.float64(0.0), log_fugacity=np.float64(-50.0))

        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[
                Suppression(
                    type="minerals",
                    name=None,
                    exceptions=[SuppressionException(name="Quartz")],
                )
            ],
            mineral_reactants=[mineral],
            solid_solution_reactants=[solid_solution],
            special_reactants=[special],
            element_reactants=[element],
            aqueous_reactants=[aqueous],
            gas_reactants=[gas],
            fixed_gas_reactants=[fixed_gas],
        )
        handle = _NamedStringIO("problem.6i")

        path = kernel.write_eq6_input(point, file=handle)
        output = handle.getvalue()

        self.assertEqual(path, "problem.6i")
        self.assertIn("reactant= Calcite", output)
        self.assertIn("reactant= Albite_ss", output)
        self.assertIn("EM1", output)
        self.assertIn("reactant=  SR", output)
        self.assertIn("reactant=  Na", output)
        self.assertIn("reactant= Na+", output)
        self.assertIn("reactant= CO2(g)", output)
        self.assertIn("species= O2(g)", output)
        self.assertIn("nxopt=  1", output)
        self.assertIn("nxopex=  1", output)
        self.assertIn("species= Quartz", output)

    def test_write_eq6_input_starts_end_member_fractions_in_column_32(self) -> None:
        """
        Ensure solid solution end member fractions are written in the columns eq6 pickup files use.
        """
        kernel = self._kernel()
        settings = self._settings()

        solid_solution = SolidSolutionReactant(
            name="olivine_ss",
            log_moles=np.float64(-1.0),
            titration_rate=np.float64(1.0),
            end_members=[
                SolidSolutionReactantEndMembers(name="forsterite", fraction=np.float64(0.6)),
                SolidSolutionReactantEndMembers(name="fayalite", fraction=np.float64(0.4)),
            ],
        )

        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            solid_solution_reactants=[solid_solution],
        )
        handle = _NamedStringIO("problem.6i")

        kernel.write_eq6_input(point, file=handle)
        lines = handle.getvalue().splitlines()

        self.assertIn("   forsterite                  6.00000E-01", lines)
        self.assertIn("   fayalite                    4.00000E-01", lines)

    def test_write_eq6_input_writes_header_and_appends_pickup_lines(self) -> None:
        """
        Ensure write_eq6_input emits basic header data and appends pickup lines verbatim.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(settings, species=[Species(name="O2(g)", value=np.float64(-60.0))])
        handle = _NamedStringIO("problem.6i")
        pickup_lines = ["pickup-a\n", "pickup-b\n"]

        path = kernel.write_eq6_input(point, file=handle, pickup_lines=pickup_lines)
        output = handle.getvalue()

        self.assertEqual(path, "problem.6i")
        self.assertIn("EQ3NR input file name= problem.6i", output)
        self.assertIn("nffg=", output)
        self.assertTrue(output.endswith("pickup-a\npickup-b\n"))

    def test_write_eq6_input_string_path_uses_open_wrapper_branch(self) -> None:
        """
        Ensure write_eq6_input follows the string-path wrapper branch and writes using opened handle.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(settings, species=[Species(name="O2(g)", value=np.float64(-60.0))])
        handle = _NamedStringIO("wrapped.6i")

        with mock.patch.object(Path, "open", return_value=handle) as open_mock:
            path = kernel.write_eq6_input(point, file="wrapped.6i")

        open_mock.assert_called_once_with("w")
        self.assertEqual(path, "wrapped.6i")

    def test_write_eq6_input_none_file_defaults_to_problem_6i(self) -> None:
        """
        Ensure write_eq6_input default file=None branch opens problem.6i.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(settings, species=[Species(name="O2(g)", value=np.float64(-60.0))])
        handle = _NamedStringIO("problem.6i")

        with mock.patch.object(Path, "open", return_value=handle) as open_mock:
            path = kernel.write_eq6_input(point, file=None)

        self.assertEqual(path, "problem.6i")
        open_mock.assert_called_once_with("w")

    def test_write_eq3_input_string_path_wrapper_and_positive_h_branch(self) -> None:
        """
        Ensure write_eq3_input string-path wrapper branch executes and positive H+ uses the alternate covali formatting path.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "pe"
        settings.basis_map = {"Na+": "NaOH(aq)"}
        point = _make_point(
            settings,
            species=[
                Species(name="pe", value=np.float64(4.0)),
                Species(name="H+", value=np.float64(7.0)),
            ],
            elements=[Element(name="Na", log_molality=np.float64(-3.0))],
            suppressions=[Suppression(name="Quartz", type=None, exceptions=[])],
        )
        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = AqueousSpecies(
            name="Na+",
            molar_mass=22.98977,
            composition={"Na": 1},
            charge=1,
        )

        handle = _NamedStringIO("wrapped.3i")

        with mock.patch.object(Path, "open", return_value=contextlib.nullcontext(handle)) as open_mock:
            path = kernel.write_eq3_input(point, data1=data1, file="wrapped.3i")

        output = handle.getvalue()
        self.assertEqual(path, "wrapped.3i")
        open_mock.assert_called_once_with("w")
        self.assertIn("irdxc3=   1", output)
        self.assertIn("uredox= pe", output)
        self.assertIn("switch with= NaOH(aq)", output)
        self.assertIn("species= Quartz", output)
        self.assertIn("species= Na+", output)

    def test_write_eq3_input_none_file_defaults_to_problem_3i(self) -> None:
        """
        Ensure write_eq3_input default file=None branch opens problem.3i.
        """
        kernel = self._kernel()
        kernel._setup = True
        settings = self._settings()
        settings.redox_species = "fO2"
        point = _make_point(settings, species=[Species(name="O2(g)", value=np.float64(-60.0))])
        data1 = mock.create_autospec(Data1, instance=True)
        data1.get_strict_basis_species.return_value = None
        handle = _NamedStringIO("problem.3i")

        with mock.patch.object(Path, "open", return_value=handle) as open_mock:
            path = kernel.write_eq3_input(point, data1=data1, file=None)

        self.assertEqual(path, "problem.3i")
        open_mock.assert_called_once_with("w")

    def test_write_eq6_input_suppression_branches_for_none_named_and_solid_solution_types(
        self,
    ) -> None:
        """
        Ensure write_eq6_input executes suppression.type None, named mineral suppression, and solid-solution pass branches.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[
                Suppression(type=None, name="Calcite", exceptions=[]),
                Suppression(type="minerals", name="Hematite", exceptions=[]),
                Suppression(type="solid solutions", name=None, exceptions=[]),
            ],
        )
        handle = _NamedStringIO("problem.6i")

        path = kernel.write_eq6_input(point, file=handle)
        output = handle.getvalue()

        self.assertEqual(path, "problem.6i")
        self.assertIn("nxopt=  0", output)

    def test_write_eq6_input_rejects_suppression_without_name_and_type(self) -> None:
        """
        Ensure write_eq6_input rejects suppressions that provide neither a type nor a name.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[Suppression(type=None, name=None, exceptions=[])],
        )
        handle = _NamedStringIO("problem.6i")

        with self.assertRaises(EleanorKernelError):
            kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_rejects_all_named_suppressions_with_exceptions(
        self,
    ) -> None:
        """
        Ensure write_eq6_input rejects named suppressions when exceptions are provided, regardless of suppression type.
        """
        kernel = self._kernel()
        settings = self._settings()
        cases = [
            Suppression(
                type=None,
                name="Calcite",
                exceptions=[SuppressionException(name="Quartz")],
            ),
            Suppression(
                type="minerals",
                name="Hematite",
                exceptions=[SuppressionException(name="Quartz")],
            ),
            Suppression(
                type="solid solutions",
                name="Feldspar_ss",
                exceptions=[SuppressionException(name="Albite")],
            ),
        ]

        for suppression in cases:
            with self.subTest(type=suppression.type, name=suppression.name):
                point = _make_point(
                    settings,
                    species=[Species(name="O2(g)", value=np.float64(-60.0))],
                    suppressions=[suppression],
                )
                handle = _NamedStringIO("problem.6i")
                with self.assertRaises(EleanorKernelError):
                    kernel.write_eq6_input(point, file=handle)

    def test_write_eq6_input_named_mineral_without_exceptions_does_not_enable_all_mineral_suppression(
        self,
    ) -> None:
        """
        Ensure named mineral suppressions without exceptions do not trigger suppress-all-minerals mode.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[Suppression(type="minerals", name="Hematite", exceptions=[])],
        )
        handle = _NamedStringIO("problem.6i")

        path = kernel.write_eq6_input(point, file=handle)
        output = handle.getvalue()

        self.assertEqual(path, "problem.6i")
        self.assertIn("nxopt=  0", output)
        self.assertNotIn("option= All", output)
        self.assertNotIn("nxopex=  0", output)

    def test_write_eq6_input_suppress_all_minerals_without_exceptions_prints_empty_nxopex(
        self,
    ) -> None:
        """
        Ensure write_eq6_input hits suppress_minerals + no-exceptions branch and prints nxopex with zero.
        """
        kernel = self._kernel()
        settings = self._settings()
        point = _make_point(
            settings,
            species=[Species(name="O2(g)", value=np.float64(-60.0))],
            suppressions=[Suppression(type="minerals", name=None, exceptions=[])],
        )
        handle = _NamedStringIO("problem.6i")

        path = kernel.write_eq6_input(point, file=handle)
        output = handle.getvalue()

        self.assertEqual(path, "problem.6i")
        self.assertIn("nxopt=  1", output)
        self.assertIn("nxopex=  0", output)

    def test_read_eq3_output_returns_parser_point_passthrough(self) -> None:
        """
        Ensure read_eq3_output returns parser.point directly.
        """
        expected_point = SimpleNamespace(stage="eq3")
        parser_instance = mock.Mock()
        parser_instance.parse.return_value = SimpleNamespace(point=expected_point)

        with mock.patch("eleanor.kernel.eq36.kernel.OutputParser3", return_value=parser_instance) as parser_cls:
            point = Eq36Kernel.read_eq3_output(file="custom.3o")

        parser_cls.assert_called_once_with(file="custom.3o")
        self.assertIs(point, expected_point)

    def test_read_eq3_output_asserts_when_parser_point_is_missing(self) -> None:
        """
        Ensure read_eq3_output asserts when parser.point is None.
        """
        parser_instance = mock.Mock()
        parser_instance.parse.return_value = SimpleNamespace(point=None)

        with mock.patch("eleanor.kernel.eq36.kernel.OutputParser3", return_value=parser_instance):
            with self.assertRaises(AssertionError):
                Eq36Kernel.read_eq3_output()

    def test_read_eq6_output_track_path_false_keeps_last_step_only(self) -> None:
        """
        Ensure read_eq6_output with track_path=False returns only the final parsed point.
        """
        first = SimpleNamespace(log_xi=-2.0)
        last = SimpleNamespace(log_xi=-1.0)
        parser_instance = mock.Mock()
        parser_instance.parse.return_value = SimpleNamespace(path=[first, last])

        with mock.patch("eleanor.kernel.eq36.kernel.OutputParser6", return_value=parser_instance) as parser_cls:
            points = Eq36Kernel.read_eq6_output(file="custom.6o", track_path=False)

        parser_cls.assert_called_once_with(file="custom.6o")
        self.assertEqual(points, [last])
        self.assertIs(points[0], last)

    def test_read_eq6_output_track_path_true_returns_full_path(self) -> None:
        """
        Ensure read_eq6_output with track_path=True returns the full parser path object.
        """
        first = SimpleNamespace(log_xi=-2.0)
        last = SimpleNamespace(log_xi=-1.0)
        path = [first, last]
        parser_instance = mock.Mock()
        parser_instance.parse.return_value = SimpleNamespace(path=path)

        with mock.patch("eleanor.kernel.eq36.kernel.OutputParser6", return_value=parser_instance):
            points = Eq36Kernel.read_eq6_output(track_path=True)

        self.assertIs(points, path)

    def test_read_eq6_output_track_path_false_handles_empty_paths(self) -> None:
        """
        Ensure read_eq6_output with track_path=False returns an empty list when no points were parsed.
        """
        parser_instance = mock.Mock()
        parser_instance.parse.return_value = SimpleNamespace(path=[])

        with mock.patch("eleanor.kernel.eq36.kernel.OutputParser6", return_value=parser_instance):
            points = Eq36Kernel.read_eq6_output(track_path=False)

        self.assertEqual(points, [])

    def test_filter_operations_and_conditions_match(self) -> None:
        """
        Ensure that the FILTER_OPERATIONS and FILTER_CONDITIONS are in sync.
        """
        intersect = FILTER_OPERATIONS.intersection(FILTER_CONDITIONS)
        self.assertCountEqual(intersect, FILTER_OPERATIONS)
        self.assertCountEqual(intersect, FILTER_CONDITIONS)

    @staticmethod
    def _es_species(name: str, log_molality: float) -> mock.MagicMock:
        # ``name`` cannot be passed to the MagicMock constructor (it is reserved
        # for the mock's own repr), so it is assigned as an attribute afterwards.
        species = mock.MagicMock(log_molality=np.float64(log_molality))
        species.name = name
        return species

    @classmethod
    def _es_point(cls, species: list[mock.MagicMock]) -> mock.MagicMock:
        return mock.MagicMock(aqueous_species=species)

    def test_require_float_accepts_infinite_sentinels_and_numbers(self) -> None:
        """
        Ensure _require_float parses the infinite-string sentinels (any sign/spelling),
        passes numbers through, and rejects everything else with the field name in the message.
        """
        self.assertEqual(float(_require_float("-inf", "x")), float("-inf"))
        self.assertEqual(float(_require_float("  INF ", "x")), float("inf"))
        self.assertEqual(float(_require_float("+infinity", "x")), float("inf"))
        self.assertEqual(float(_require_float(3, "x")), 3.0)
        self.assertEqual(float(_require_float(-2.5, "x")), -2.5)

        for bad in ("nan", "abc", None):
            with self.assertRaisesRegex(EleanorError, "field_label must be a floating-point number"):
                _ = _require_float(bad, "field_label")

    def test_comparators_cover_numeric_and_typed_equality(self) -> None:
        """
        Ensure the ordering comparators compare numerically and the equality comparators
        short-circuit on same-typed operands while coercing mixed numeric types.
        """
        lt, le, ge, gt = (FILTER_CONDITIONS[key] for key in ("lt", "le", "ge", "gt"))
        eq, ne = FILTER_CONDITIONS["eq"], FILTER_CONDITIONS["ne"]

        self.assertTrue(lt(np.float64(-8.0), -6, "v", "c"))
        self.assertFalse(lt(np.float64(-6.0), -6, "v", "c"))
        self.assertTrue(le(np.float64(-6.0), -6, "v", "c"))
        self.assertTrue(ge(np.float64(-6.0), -6, "v", "c"))
        self.assertTrue(gt(np.float64(-5.0), -6, "v", "c"))

        # Same-typed operands (e.g. the ``stage`` string) compare directly.
        self.assertTrue(eq("eq3", "eq3", "v", "c"))
        self.assertFalse(eq("eq3", "eq6", "v", "c"))
        self.assertTrue(ne("eq3", "eq6", "v", "c"))
        # Mixed numeric types fall through to float coercion.
        self.assertTrue(eq(np.float64(3.0), 3, "v", "c"))

    def test_comparators_report_offending_operand_by_name(self) -> None:
        """
        Ensure a non-numeric value vs. threshold surfaces the correct field name,
        so an operator can tell which operand was malformed.
        """
        with self.assertRaisesRegex(EleanorError, "value_label"):
            _ = FILTER_CONDITIONS["lt"]("not-a-number", -6, "value_label", "threshold_label")
        with self.assertRaisesRegex(EleanorError, "threshold_label"):
            _ = FILTER_CONDITIONS["lt"](np.float64(-6.0), "not-a-number", "value_label", "threshold_label")

    def test_matches_query_keeps_and_rejects_points_by_threshold(self) -> None:
        """
        Ensure the predicate keeps points satisfying the meta operator and rejects the rest.
        """
        query = compile_query(
            es.Point,
            {
                "row_scope": "order",
                "columns": [
                    {"path": "self.aqueous_species[name=H2].log_molality", "meta": {"lt": -6}},
                ],
            },
        )
        predicate = _matches_query(query)

        self.assertTrue(predicate(self._es_point([self._es_species("H2", -8.0)])))
        self.assertFalse(predicate(self._es_point([self._es_species("H2", -3.5)])))

    def test_matches_query_uses_on_missing_default_sentinel(self) -> None:
        """
        Ensure a missing filter target resolves to the column's default sentinel
        (``-inf``) and is compared rather than raising.
        """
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
        predicate = _matches_query(query)

        # No H2 present -> column yields the '-inf' default, which is < -6 -> kept.
        self.assertTrue(predicate(self._es_point([self._es_species("Cl-", -1.0)])))

    def test_matches_query_requires_exactly_one_row(self) -> None:
        """
        Ensure the predicate rejects queries that yield anything other than a single row.
        """
        query = compile_query(
            es.Point,
            {
                "row_scope": "aqueous_species[*]",
                "columns": [{"path": "aqueous_species.log_molality", "meta": {"lt": -6}}],
            },
        )
        predicate = _matches_query(query)

        two_rows = self._es_point([self._es_species("a", -1.0), self._es_species("b", -2.0)])
        zero_rows = self._es_point([])
        for point in (two_rows, zero_rows):
            with self.assertRaisesRegex(EleanorKernelError, "exactly one row"):
                _ = predicate(point)

    def test_matches_query_requires_exactly_one_operator_per_column(self) -> None:
        """
        Ensure a column whose meta carries no filter operator is rejected at match time.
        """
        query = compile_query(es.Point, {"row_scope": "order", "columns": ["self.ph"]})
        point = mock.MagicMock(ph=np.float64(7.0))

        with self.assertRaisesRegex(EleanorKernelError, "exactly one of"):
            _ = _matches_query(query)(point)

    def test_run_applies_filter_to_combined_results(self) -> None:
        """
        Ensure run applies the compiled filter to the combined eq3/eq6 points and
        returns only those satisfying it (including missing values via the sentinel).
        """
        kernel = self._kernel()
        settings = self._settings(with_eq6=True)
        settings.data1_file = Path("/tmp").joinpath("configured", "run.d1")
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

        kept_eq3 = self._es_point([self._es_species("H2", -8.0)])
        rejected_eq6 = self._es_point([self._es_species("H2", -3.0)])
        kept_absent_eq6 = self._es_point([self._es_species("Cl-", -1.0)])

        with (
            mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings),
            mock.patch("eleanor.kernel.eq36.kernel.read_data1"),
            mock.patch.object(kernel, "write_eq3_input", return_value="problem.3i"),
            mock.patch("eleanor.kernel.eq36.kernel.eq3"),
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq3_output",
                return_value=kept_eq3,
            ),
            mock.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=[]),
            mock.patch.object(kernel, "write_eq6_input", return_value="problem.6i"),
            mock.patch("eleanor.kernel.eq36.kernel.eq6"),
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq6_output",
                return_value=[rejected_eq6, kept_absent_eq6],
            ),
        ):
            output = kernel.run(point)

        self.assertEqual(len(output), 2)
        self.assertIs(output[0], kept_eq3)
        self.assertIs(output[1], kept_absent_eq6)


class TestEq36KernelData1Paths(TestCase):
    """
    Tests of data1 path handling: what the kernel stores, what it executes against,
    and where it archives the data1 file.
    """

    def _settings(self, with_eq6: bool = True) -> Eq36Settings:
        return Eq36Settings(
            model=IOPG_1.B_DOT,
            charge_balance="Cl-",
            eq3_config=Eq3Settings(),
            eq6_config=Eq6Settings() if with_eq6 else None,
        )

    def _kernel(self, data1_dir: Path | None) -> Eq36Kernel:
        kernel = Eq36Kernel()
        kernel._setup = True
        kernel._data1_dir = data1_dir
        return kernel

    # -- _relative_to_data1_dir ------------------------------------------------

    def test_relative_to_data1_dir_relativizes_a_path_under_the_data1_dir(self) -> None:
        """
        Ensure a data1 below the data1 dir is recorded relative to it, subdirectories included.
        """
        kernel = self._kernel(Path("/opt/d1s"))
        self.assertEqual(kernel._relative_to_data1_dir(Path("/opt/d1s/sub/foo.d1")), Path("sub/foo.d1"))
        self.assertEqual(kernel._relative_to_data1_dir(Path("/opt/d1s/foo.d1")), Path("foo.d1"))

    def test_relative_to_data1_dir_falls_back_to_absolute_outside_the_data1_dir(self) -> None:
        """
        Ensure a data1 outside the data1 dir yields an absolute path rather than raising.
        """
        kernel = self._kernel(Path("/opt/d1s"))
        self.assertEqual(kernel._relative_to_data1_dir(Path("/other/foo.d1")), Path("/other/foo.d1"))

    def test_relative_to_data1_dir_warns_only_when_verbose(self) -> None:
        """
        Ensure the out-of-tree fallback warns under verbose and stays silent otherwise.
        """
        kernel = self._kernel(Path("/opt/d1s"))

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _ = kernel._relative_to_data1_dir(Path("/other/foo.d1"), verbose=True)
        self.assertEqual(len(caught), 1)
        self.assertIs(caught[0].category, EleanorKernelWarning)
        self.assertIn("using absolute path", str(caught[0].message))

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _ = kernel._relative_to_data1_dir(Path("/other/foo.d1"))
        self.assertEqual(caught, [])

    def test_relative_to_data1_dir_without_a_data1_dir_returns_an_absolute_path(self) -> None:
        """
        Ensure the helper resolves against the cwd when no data1 dir has been configured.
        """
        kernel = self._kernel(None)
        self.assertEqual(kernel._relative_to_data1_dir(Path("foo.d1")), Path("foo.d1").resolve())

    # -- _absolute_under_data1_dir ---------------------------------------------

    def test_absolute_under_data1_dir_joins_relative_paths_to_the_data1_dir(self) -> None:
        """
        Ensure a stored relative data1 path is resolved against the data1 dir, not the cwd.
        """
        kernel = self._kernel(Path("/opt/d1s"))
        self.assertEqual(kernel._absolute_under_data1_dir(Path("sub/foo.d1")), Path("/opt/d1s/sub/foo.d1"))

    def test_absolute_under_data1_dir_passes_absolute_paths_through(self) -> None:
        """
        Ensure an absolute data1 path is left alone rather than joined to the data1 dir.
        """
        kernel = self._kernel(Path("/opt/d1s"))
        self.assertEqual(kernel._absolute_under_data1_dir(Path("/other/foo.d1")), Path("/other/foo.d1"))

    def test_absolute_under_data1_dir_without_a_data1_dir_resolves_against_the_cwd(self) -> None:
        """
        Ensure the helper falls back to cwd resolution when no data1 dir has been configured.
        """
        kernel = self._kernel(None)
        self.assertEqual(kernel._absolute_under_data1_dir(Path("foo.d1")), Path("foo.d1").resolve())

    # -- copy_data destinations ------------------------------------------------

    @contextlib.contextmanager
    def _sandbox(self) -> Iterator[SimpleNamespace]:
        """A data1 dir holding a nested and a top-level data1, a sibling tree, and a scratch dir."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            d1s = root / "d1s"
            (d1s / "sub").mkdir(parents=True)
            _ = (d1s / "sub" / "foo.d1").write_text("nested")
            _ = (d1s / "top.d1").write_text("top")
            outside = root / "outside"
            outside.mkdir()
            _ = (outside / "far.d1").write_text("far")
            scratch = root / "scratch"
            scratch.mkdir()
            yield SimpleNamespace(root=root, d1s=d1s, outside=outside, scratch=scratch)

    def _copy_data(self, kernel: Eq36Kernel, settings: Eq36Settings, dir: Path) -> None:
        point = _make_point(settings)
        with mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings):
            kernel.copy_data(point, dir=dir)

    def test_copy_data_preserves_the_hierarchy_for_a_relative_data1_file(self) -> None:
        """
        Ensure a data1 recorded relative to the data1 dir is archived at that same relative path.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = Path("sub/foo.d1")

            self._copy_data(kernel, settings, box.scratch)

            self.assertEqual((box.scratch / "sub" / "foo.d1").read_text(), "nested")

    def test_copy_data_preserves_the_hierarchy_for_an_absolute_data1_file_under_the_data1_dir(self) -> None:
        """
        Ensure an absolute data1 below the data1 dir is archived nested, not flattened.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = box.d1s / "sub" / "foo.d1"

            self._copy_data(kernel, settings, box.scratch)

            self.assertEqual((box.scratch / "sub" / "foo.d1").read_text(), "nested")

    def test_copy_data_flattens_an_absolute_data1_file_outside_the_data1_dir(self) -> None:
        """
        Ensure a data1 with no relative form under the data1 dir is archived flat inside the target.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = box.outside / "far.d1"

            self._copy_data(kernel, settings, box.scratch)

            self.assertEqual((box.scratch / "far.d1").read_text(), "far")

    def test_copy_data_flattens_a_relative_data1_file_that_escapes_the_data1_dir(self) -> None:
        """
        Ensure a ``..``-bearing data1 path is archived inside the target rather than beside it.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = Path("../outside/far.d1")

            self._copy_data(kernel, settings, box.scratch)

            self.assertEqual((box.scratch / "far.d1").read_text(), "far")
            self.assertEqual(sorted(p.name for p in box.root.iterdir()), ["d1s", "outside", "scratch"])

    def test_copy_data_skips_the_copy_when_source_and_destination_coincide(self) -> None:
        """
        Ensure archiving into the data1 dir itself is a no-op rather than a same-file copy error.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = Path("top.d1")

            self._copy_data(kernel, settings, box.d1s)

            self.assertEqual((box.d1s / "top.d1").read_text(), "top")

    # -- run ------------------------------------------------------------------

    @contextlib.contextmanager
    def _eq36_mocks(
        self,
        kernel: Eq36Kernel,
        settings: Eq36Settings,
        **extra: object,
    ) -> Iterator[SimpleNamespace]:
        """Patch out the eq3/eq6 pipeline, yielding the eq3 and eq6 execution mocks."""
        with (
            mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings),
            mock.patch.object(kernel, "write_eq3_input", return_value="problem.3i"),
            mock.patch("eleanor.kernel.eq36.kernel.eq3") as eq3_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq3_output",
                return_value=SimpleNamespace(stage="eq3"),
            ),
            mock.patch("eleanor.kernel.eq36.kernel.read_pickup_lines", return_value=[]),
            mock.patch.object(kernel, "write_eq6_input", return_value="problem.6i"),
            mock.patch("eleanor.kernel.eq36.kernel.eq6") as eq6_mock,
            mock.patch(
                "eleanor.kernel.eq36.kernel.Eq36Kernel.read_eq6_output",
                return_value=[SimpleNamespace(stage="eq6")],
            ),
        ):
            yield SimpleNamespace(eq3=eq3_mock, eq6=eq6_mock, **extra)

    def test_run_records_a_relative_data1_file_but_executes_against_the_absolute_path(self) -> None:
        """
        Ensure run stores the data1 relative to the data1 dir while handing eq3/eq6 an absolute
        path. eq3nr and eq6 run with the cwd set to a scratch directory, so a relative path would
        not resolve for them.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings(with_eq6=True)
            point = _make_point(settings)
            found = (box.d1s / "sub" / "foo.d1", SimpleNamespace())

            with (
                mock.patch.object(kernel, "find_data1", return_value=found),
                self._eq36_mocks(kernel, settings) as mocks,
            ):
                _ = kernel.run(point)

            self.assertEqual(settings.data1_file, Path("sub/foo.d1"))
            mocks.eq3.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.3i", timeout=settings.timeout)
            mocks.eq6.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.6i", timeout=settings.timeout)

    def test_run_resolves_a_preconfigured_relative_data1_file_under_the_data1_dir(self) -> None:
        """
        Ensure a data1 path carried in on the settings is loaded and executed from under the data1
        dir, and is left untouched in the settings.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings(with_eq6=False)
            settings.data1_file = Path("sub/foo.d1")
            point = _make_point(settings)
            loaded = SimpleNamespace()

            with (
                mock.patch.object(kernel, "find_data1") as find_data1,
                mock.patch("eleanor.kernel.eq36.kernel.read_data1", return_value=loaded) as read_data1,
                self._eq36_mocks(kernel, settings) as mocks,
            ):
                _ = kernel.run(point)

            find_data1.assert_not_called()
            read_data1.assert_called_once_with(box.d1s / "sub" / "foo.d1")
            mocks.eq3.assert_called_once_with(box.d1s / "sub" / "foo.d1", "problem.3i", timeout=settings.timeout)
            self.assertEqual(settings.data1_file, Path("sub/foo.d1"))

    def test_run_warns_when_the_discovered_data1_falls_outside_the_data1_dir(self) -> None:
        """
        Ensure run threads verbose through to the relativization fallback, so an absolute path
        reaching the stored settings is announced rather than silent.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings(with_eq6=False)
            point = _make_point(settings)
            found = (box.outside / "far.d1", SimpleNamespace())

            with (
                mock.patch.object(kernel, "find_data1", return_value=found),
                self._eq36_mocks(kernel, settings),
                warnings.catch_warnings(record=True) as caught,
            ):
                warnings.simplefilter("always")
                _ = kernel.run(point, verbose=True)

            self.assertEqual([w.category for w in caught], [EleanorKernelWarning])
            self.assertEqual(settings.data1_file, box.outside / "far.d1")

    def test_copy_data_warns_when_the_discovered_data1_falls_outside_the_data1_dir(self) -> None:
        """
        Ensure copy_data threads verbose through to the relativization fallback as run does.
        """
        with self._sandbox() as box:
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            point = _make_point(settings)
            found = (box.outside / "far.d1", SimpleNamespace())

            with (
                mock.patch.object(kernel, "resolve_kernel_settings", return_value=settings),
                mock.patch.object(kernel, "find_data1", return_value=found),
                warnings.catch_warnings(record=True) as caught,
            ):
                warnings.simplefilter("always")
                kernel.copy_data(point, dir=box.scratch, verbose=True)

            self.assertEqual([w.category for w in caught], [EleanorKernelWarning])
            self.assertEqual((box.scratch / "far.d1").read_text(), "far")

    def test_copy_data_archives_a_symlinked_data1_at_its_recorded_relative_path(self) -> None:
        """
        Ensure a data1 that is a symlink out of the tree is still archived at the relative path
        recorded in the settings, rather than being flattened to its basename.
        """
        with self._sandbox() as box:
            (box.d1s / "sub" / "link.d1").symlink_to(box.outside / "far.d1")
            kernel = self._kernel(box.d1s)
            settings = self._settings()
            settings.data1_file = Path("sub/link.d1")

            self._copy_data(kernel, settings, box.scratch)

            self.assertEqual((box.scratch / "sub" / "link.d1").read_text(), "far")
