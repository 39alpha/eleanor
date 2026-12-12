import math

from eq36.polynomials import PiecewisePolynomial, Polynomial

from eleanor.kernel.eq36.kernel import curve_intersects


def _range(low: float, high: float) -> tuple[float, float]:
    return low, high


# Flat at 1 bar up to 50 C, then rising as (T - 50)^2 / 100 to 26 bar at 100 C.
STEAM = PiecewisePolynomial(
    pieces=(
        Polynomial(domain=(0.0, 50.0), coeffs=(1.0,)),
        Polynomial(domain=(50.0, 100.0), coeffs=(26.0, -1.0, 0.01)),
    )
)

# A single hump: 5 bar at both ends, peaking at 30 bar at 50 C.
HUMP = PiecewisePolynomial(pieces=(Polynomial(domain=(0.0, 100.0), coeffs=(5.0, 1.0, -0.01)),))


def test_curve_inside_the_box_intersects() -> None:
    assert curve_intersects(STEAM, _range(-10.0, 110.0), _range(0.0, 30.0))


def test_temperature_window_outside_the_curve_does_not_intersect() -> None:
    assert not curve_intersects(STEAM, _range(150.0, 200.0), _range(0.0, 30.0))


def test_pressure_window_above_or_below_the_curve_does_not_intersect() -> None:
    assert not curve_intersects(STEAM, _range(0.0, 40.0), _range(2.0, 30.0))
    assert not curve_intersects(STEAM, _range(60.0, 100.0), _range(0.0, 1.0))


def test_curve_crossing_the_box_intersects() -> None:
    assert curve_intersects(STEAM, _range(0.0, 100.0), _range(10.0, 12.0))


def test_pressure_bounds_are_closed() -> None:
    temps = _range(10.0, 40.0)
    assert curve_intersects(STEAM, temps, _range(1.0, 1.0))
    assert curve_intersects(STEAM, temps, _range(0.5, 1.0))
    assert curve_intersects(STEAM, temps, _range(1.0, 1.5))


def test_temperature_bounds_are_closed() -> None:
    """A single temperature at the curve's endpoint or at a piece boundary intersects."""
    assert curve_intersects(STEAM, _range(100.0, 100.0), _range(26.0, 26.0))
    assert curve_intersects(STEAM, _range(50.0, 50.0), _range(1.0, 1.0))
    assert curve_intersects(STEAM, _range(100.0, 200.0), _range(20.0, 30.0))


def test_interior_extremum_is_found() -> None:
    temps = _range(0.0, 100.0)
    assert curve_intersects(HUMP, temps, _range(20.0, 25.0))
    assert curve_intersects(HUMP, temps, _range(30.0, 40.0))
    assert not curve_intersects(HUMP, temps, _range(31.0, 40.0))


def test_extremum_outside_the_temperature_window_is_ignored() -> None:
    assert not curve_intersects(HUMP, _range(0.0, 10.0), _range(20.0, 25.0))


def test_unbounded_ranges_intersect() -> None:
    """Unbounded ranges, as from an untruncated normal parameter, are clipped to the curve's domain."""
    unbounded = _range(-math.inf, math.inf)
    assert curve_intersects(STEAM, unbounded, unbounded)
    assert curve_intersects(STEAM, unbounded, _range(20.0, math.inf))
