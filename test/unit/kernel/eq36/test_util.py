from pathlib import Path

import numpy as np
import pytest
from eq36.inputs import InputFormat
from eq36.outputs import ParserError
from eq36.polynomials import PiecewisePolynomial, Polynomial

from eleanor.kernel.eq36.util import curve_intersects, read_pickup_lines, safe_log10

COMPACT_PICKUP = "* Title of previous run\nEQ3NR input file name= problem.3i\nendit.\n"


def test_read_pickup_lines_reads_the_bottom_half(tmp_path: Path) -> None:
    path = tmp_path / "custom.3p"
    _ = path.write_text(COMPACT_PICKUP)

    bottom_half = read_pickup_lines(path)

    assert bottom_half.format == InputFormat.COMPACT
    assert bottom_half.text == COMPACT_PICKUP


def test_read_pickup_lines_defaults_to_problem_3p(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (tmp_path / "problem.3p").write_text(COMPACT_PICKUP)
    monkeypatch.chdir(tmp_path)

    assert read_pickup_lines().text == COMPACT_PICKUP


def test_read_pickup_lines_rejects_a_file_without_a_bottom_half(tmp_path: Path) -> None:
    path = tmp_path / "problem.3p"
    _ = path.write_text("not a pickup file\n")

    with pytest.raises(ParserError):
        _ = read_pickup_lines(path)


def test_read_pickup_lines_raises_for_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _ = read_pickup_lines(tmp_path / "missing.3p")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (100.0, 2.0),
        (np.float64(1e-3), -3.0),
        (0.0, -np.inf),
    ],
)
def test_safe_log10(value: float, expected: float) -> None:
    result = safe_log10(value)
    assert isinstance(result, np.float64)
    assert result == expected


def test_safe_log10_of_a_negative_value_is_nan() -> None:
    assert np.isnan(safe_log10(-1.0))


def _range(low: float, high: float) -> tuple[np.float64, np.float64]:
    return np.float64(low), np.float64(high)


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
    unbounded = _range(-np.inf, np.inf)
    assert curve_intersects(STEAM, unbounded, unbounded)
    assert curve_intersects(STEAM, unbounded, _range(20.0, np.inf))
