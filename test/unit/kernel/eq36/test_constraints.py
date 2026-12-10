from typing import override
from unittest import TestCase

import numpy as np
from eq36.polynomials import PiecewisePolynomial, Polynomial

from eleanor.exceptions import EleanorError
from eleanor.kernel.eq36.constraints import (
    TemperatureRangeConstraint,
    TPCurveConstraint,
)
from eleanor.parameters import (
    ListParameter,
    NormalParameter,
    Parameter,
    ParameterRegistry,
    RangeParameter,
    ValueParameter,
)


class _WeirdParameter(Parameter):
    @override
    def in_domain(self, parameter: Parameter) -> bool:
        _ = parameter
        return True

    @override
    def range(self) -> tuple[np.float64, np.float64]:
        return np.float64(0.0), np.float64(0.0)

    @override
    def volume(self) -> np.float64:
        return np.float64(1.0)

    @override
    def random(self, size: int = 1):
        return []

    @override
    def lattice(self, size: int = 2):
        return []


def _curve(low: float, high: float, *coeffs: float) -> PiecewisePolynomial:
    """A single-piece curve over `[low, high]`, flat at 10 bar unless coefficients are given."""
    return PiecewisePolynomial(pieces=(Polynomial(domain=(low, high), coeffs=coeffs or (10.0,)),))


class TestEq36Constraints(TestCase):
    """
    Tests of the eleanor.kernel.eq36.constraints module.
    """

    def _registry_with(self, *params):
        registry = ParameterRegistry()
        registry.add_parameters(list(params))
        return registry, registry.valuation()

    def test_temperature_range_init_requires_a_curve(self) -> None:
        """
        Ensure at least one curve is required.
        """
        with self.assertRaises(EleanorError):
            _ = TemperatureRangeConstraint(ValueParameter(np.float64(25.0)), [])

    def test_temperature_range_init_spans_the_curve_domains(self) -> None:
        """
        Ensure the constructor takes the min/max temperatures across every curve's domain.
        """
        temp = ValueParameter(np.float64(25.0))
        c = TemperatureRangeConstraint(temp, [_curve(10.0, 40.0), _curve(5.0, 30.0), _curve(20.0, 50.0)])
        self.assertEqual(c.min_temp, np.float64(5.0))
        self.assertEqual(c.max_temp, np.float64(50.0))
        self.assertEqual(c.independent_parameters, [])
        self.assertEqual(c.dependent_parameters, [temp])

    def test_temperature_range_apply_value_range_list_normal(self) -> None:
        """
        Ensure apply refines each supported parameter type to the curve temperature bounds.
        """
        curves = [_curve(10.0, 40.0)]

        t_value = ValueParameter(np.float64(25.0))
        c_value = TemperatureRangeConstraint(t_value, curves)
        registry, valuation = self._registry_with(t_value)
        refined_value = c_value.apply(registry, valuation)[0]
        self.assertIsInstance(refined_value, ValueParameter)
        if not isinstance(refined_value, ValueParameter):
            raise AssertionError("expected ValueParameter")
        self.assertEqual(refined_value.value, np.float64(25.0))

        t_range = RangeParameter(np.float64(0.0), np.float64(100.0))
        c_range = TemperatureRangeConstraint(t_range, curves)
        registry, valuation = self._registry_with(t_range)
        refined_range = c_range.apply(registry, valuation)[0]
        self.assertIsInstance(refined_range, RangeParameter)
        if not isinstance(refined_range, RangeParameter):
            raise AssertionError("expected RangeParameter")
        self.assertEqual((refined_range.min, refined_range.max), (np.float64(10.0), np.float64(40.0)))

        t_list = ListParameter(
            [np.float64(1.0), np.float64(12.0), np.float64(30.0), np.float64(99.0)],
        )
        c_list = TemperatureRangeConstraint(t_list, curves)
        registry, valuation = self._registry_with(t_list)
        refined_list = c_list.apply(registry, valuation)[0]
        self.assertIsInstance(refined_list, ListParameter)
        if not isinstance(refined_list, ListParameter):
            raise AssertionError("expected ListParameter")
        self.assertEqual(refined_list.values, [np.float64(12.0), np.float64(30.0)])

        t_normal = NormalParameter(
            mean=np.float64(20.0),
            stddev=np.float64(5.0),
            a=np.float64(-50.0),
            b=np.float64(80.0),
        )
        c_normal = TemperatureRangeConstraint(t_normal, curves)
        registry, valuation = self._registry_with(t_normal)
        refined_normal = c_normal.apply(registry, valuation)[0]
        self.assertIsInstance(refined_normal, NormalParameter)
        if not isinstance(refined_normal, NormalParameter):
            raise AssertionError("expected NormalParameter")
        self.assertEqual(
            (refined_normal.min, refined_normal.max),
            (np.float64(10.0), np.float64(40.0)),
        )

    def test_temperature_range_apply_incompatible_and_unexpected_parameter(
        self,
    ) -> None:
        """
        Ensure apply raises wrapped compatibility errors and rejects unexpected parameter types.
        """
        curves = [_curve(10.0, 40.0)]

        out_of_range = ValueParameter(np.float64(90.0))
        c = TemperatureRangeConstraint(out_of_range, curves)
        registry, valuation = self._registry_with(out_of_range)
        with self.assertRaises(EleanorError):
            _ = c.apply(registry, valuation)
        empty_after_filter = ListParameter([np.float64(1.0), np.float64(2.0)])
        c2 = TemperatureRangeConstraint(empty_after_filter, curves)
        registry, valuation = self._registry_with(empty_after_filter)
        with self.assertRaises(EleanorError):
            _ = c2.apply(registry, valuation)

        weird = _WeirdParameter()
        c3 = TemperatureRangeConstraint(weird, curves)
        registry, valuation = self._registry_with(weird)
        with self.assertRaises(EleanorError):
            _ = c3.apply(registry, valuation)

    def test_tp_curve_constraint_properties_and_non_value_temperature(self) -> None:
        """
        Ensure TP-curve constraint dependency properties and temperature precondition checks.
        """
        temp = RangeParameter(np.float64(1.0), np.float64(2.0))
        pressure = RangeParameter(np.float64(1.0), np.float64(100.0))
        c = TPCurveConstraint(temp, pressure, [])
        self.assertEqual(c.independent_parameters, [temp])
        self.assertEqual(c.dependent_parameters, [pressure])

        registry, valuation = self._registry_with(temp, pressure)
        with self.assertRaises(EleanorError):
            _ = c.apply(registry, valuation)

    def test_tp_curve_constraint_apply_success_and_empty_candidates_error(self) -> None:
        """
        Ensure apply filters candidate pressures and wraps errors when no valid pressure remains.
        """
        temp = ValueParameter(np.float64(25.0))
        pressure = RangeParameter(np.float64(5.0), np.float64(20.0))
        curves = [
            # 30 bar at 25 C, above the pressure window
            _curve(0.0, 100.0, 30.0),
            # 10 bar, but not defined at 25 C
            _curve(50.0, 100.0, 10.0),
            # 2 + 0.4 T, so 12 bar at 25 C
            _curve(0.0, 100.0, 2.0, 0.4),
        ]
        c = TPCurveConstraint(temp, pressure, curves)
        registry, valuation = self._registry_with(temp, pressure)
        result = c.apply(registry, valuation)
        refined = result[registry.id(pressure)]
        self.assertIsInstance(refined, ValueParameter)
        if not isinstance(refined, ValueParameter):
            raise AssertionError("expected ValueParameter")
        self.assertEqual(refined.value, np.float64(12.0))

        pressure_strict = RangeParameter(np.float64(50.0), np.float64(60.0))
        c_strict = TPCurveConstraint(temp, pressure_strict, curves)
        registry, valuation = self._registry_with(temp, pressure_strict)
        with self.assertRaises(EleanorError):
            _ = c_strict.apply(registry, valuation)

    def test_constraint_volumes_are_zero(self) -> None:
        """Neither constraint owns a parameter, so neither has volume however the ones it refers to vary."""
        temp = RangeParameter(np.float64(0.0), np.float64(100.0))
        pressure = RangeParameter(np.float64(1.0), np.float64(500.0))
        curves = [_curve(10.0, 40.0)]

        temperature_range = TemperatureRangeConstraint(temp, curves)
        self.assertEqual(temperature_range.parameters(), [])
        self.assertEqual(temperature_range.volume(), np.float64(0.0))

        tp_curve = TPCurveConstraint(temp, pressure, curves)
        self.assertEqual(tp_curve.parameters(), [])
        self.assertEqual(tp_curve.volume(), np.float64(0.0))

    def test_temperature_range_apply_collapses_a_normal_to_a_point(self) -> None:
        """A narrowing that leaves one temperature resolves the parameter outright."""
        temp = NormalParameter(mean=np.float64(50.0), stddev=np.float64(10.0), a=np.float64(0.0), b=np.float64(100.0))
        curves = [_curve(100.0, 500.0)]

        c = TemperatureRangeConstraint(temp, curves)
        registry, valuation = self._registry_with(temp)
        refined = c.apply(registry, valuation)[registry.id(temp)]

        self.assertIsInstance(refined, ValueParameter)
        if not isinstance(refined, ValueParameter):
            raise AssertionError("expected ValueParameter")
        self.assertEqual(refined.value, np.float64(100.0))
