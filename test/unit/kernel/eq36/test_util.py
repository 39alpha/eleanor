import io
from pathlib import Path
from typing import cast, override
from unittest import TestCase, mock

import numpy as np
from eq36.polynomials import PiecewisePolynomial, Polynomial

from eleanor.kernel.eq36.codes import RunCode
from eleanor.kernel.eq36.util import curve_intersects, field_as_float, get_field, read_pickup_lines
from eleanor.kernel.exceptions import EleanorKernelError


class TestEq36Util(TestCase):
    """
    Tests of the eleanor.kernel.eq36.util module.
    """

    def test_get_field_and_field_as_float(self) -> None:
        """
        Ensure field extraction and float parsing support expected EQ36 formats.
        """
        self.assertEqual(get_field("a b c", 1), "b")
        self.assertEqual(field_as_float("1.23+04"), 1.23e04)
        self.assertEqual(field_as_float("-2.5E-02"), -2.5e-02)
        with self.assertRaises(EleanorKernelError):
            _ = field_as_float("not-a-number")

    def test_read_pickup_lines_variants(self) -> None:
        """
        Ensure pickup line reading supports handles/paths/default and errors on missing separators.
        """
        with mock.patch("eleanor.kernel.eq36.util.read_pickup_lines", return_value=["x"]) as rl:
            self.assertEqual(read_pickup_lines(None), ["x"])
            rl.assert_called_once_with("problem.3p")

        handle = io.StringIO("head\n*---\nline1\nline2\n")
        self.assertEqual(
            read_pickup_lines(cast(io.TextIOWrapper, cast(object, handle))),
            ["line1\n", "line2\n"],
        )

        with mock.patch.object(Path, "open", return_value=io.StringIO("head\n*---\nline1\n")):
            self.assertEqual(read_pickup_lines("file.3p"), ["line1\n"])

        with self.assertRaises(EleanorKernelError) as cm:
            _ = read_pickup_lines(cast(io.TextIOWrapper, cast(object, io.StringIO("no separator\n"))))
        self.assertEqual(cm.exception.code, RunCode.FILE_ERROR_3P)

        with mock.patch.object(Path, "open", side_effect=FileNotFoundError("missing")):
            with self.assertRaises(EleanorKernelError) as cm2:
                _ = read_pickup_lines("missing.3p")
        self.assertEqual(cm2.exception.code, RunCode.FILE_ERROR_3P)

    def test_read_pickup_lines_handle_read_raises_filenotfound(self) -> None:
        """
        Ensure handle-based read failures are wrapped as EleanorKernelError.
        """
        handle = mock.Mock()
        handle.readlines.side_effect = FileNotFoundError("missing")
        with self.assertRaises(EleanorKernelError) as cm:
            _ = read_pickup_lines(handle)
        self.assertEqual(cm.exception.code, RunCode.FILE_ERROR_3P)

    def test_read_pickup_lines_separator_at_end_returns_empty_payload(self) -> None:
        """
        Ensure pickup parsing returns empty content when separator is the final line.
        """
        handle = io.StringIO("header\n*---\n")
        self.assertEqual(read_pickup_lines(cast(io.TextIOWrapper, cast(object, handle))), [])


def _range(low: float, high: float) -> tuple[np.float64, np.float64]:
    return np.float64(low), np.float64(high)


class TestCurveIntersects(TestCase):
    """
    Tests of eleanor.kernel.eq36.util.curve_intersects.
    """

    @override
    def setUp(self) -> None:
        # Flat at 1 bar up to 50 C, then rising as (T - 50)^2 / 100 to 26 bar at 100 C.
        self.steam = PiecewisePolynomial(
            pieces=(
                Polynomial(domain=(0.0, 50.0), coeffs=(1.0,)),
                Polynomial(domain=(50.0, 100.0), coeffs=(26.0, -1.0, 0.01)),
            )
        )
        # A single hump: 5 bar at both ends, peaking at 30 bar at 50 C.
        self.hump = PiecewisePolynomial(pieces=(Polynomial(domain=(0.0, 100.0), coeffs=(5.0, 1.0, -0.01)),))

    def test_curve_inside_the_box_intersects(self) -> None:
        """
        Ensure a box containing the whole curve intersects it.
        """
        self.assertTrue(curve_intersects(self.steam, _range(-10.0, 110.0), _range(0.0, 30.0)))

    def test_temperature_window_outside_the_curve_does_not_intersect(self) -> None:
        """
        Ensure a temperature window that misses every piece's domain does not intersect.
        """
        self.assertFalse(curve_intersects(self.steam, _range(150.0, 200.0), _range(0.0, 30.0)))

    def test_pressure_window_above_or_below_the_curve_does_not_intersect(self) -> None:
        """
        Ensure a pressure window clear of the curve over the temperature window does not intersect.
        """
        self.assertFalse(curve_intersects(self.steam, _range(0.0, 40.0), _range(2.0, 30.0)))
        self.assertFalse(curve_intersects(self.steam, _range(60.0, 100.0), _range(0.0, 1.0)))

    def test_curve_crossing_the_box_intersects(self) -> None:
        """
        Ensure a curve that enters the box partway across the temperature window intersects.
        """
        self.assertTrue(curve_intersects(self.steam, _range(0.0, 100.0), _range(10.0, 12.0)))

    def test_pressure_bounds_are_closed(self) -> None:
        """
        Ensure a flat curve sitting exactly on either pressure bound, or on a fixed pressure, intersects.
        """
        temps = _range(10.0, 40.0)
        self.assertTrue(curve_intersects(self.steam, temps, _range(1.0, 1.0)))
        self.assertTrue(curve_intersects(self.steam, temps, _range(0.5, 1.0)))
        self.assertTrue(curve_intersects(self.steam, temps, _range(1.0, 1.5)))

    def test_temperature_bounds_are_closed(self) -> None:
        """
        Ensure a single temperature, including the curve's endpoint and the boundary between pieces, intersects.
        """
        self.assertTrue(curve_intersects(self.steam, _range(100.0, 100.0), _range(26.0, 26.0)))
        self.assertTrue(curve_intersects(self.steam, _range(50.0, 50.0), _range(1.0, 1.0)))
        self.assertTrue(curve_intersects(self.steam, _range(100.0, 200.0), _range(20.0, 30.0)))

    def test_interior_extremum_is_found(self) -> None:
        """
        Ensure a curve that reaches the box only between the window's endpoints intersects.
        """
        temps = _range(0.0, 100.0)
        self.assertTrue(curve_intersects(self.hump, temps, _range(20.0, 25.0)))
        self.assertTrue(curve_intersects(self.hump, temps, _range(30.0, 40.0)))
        self.assertFalse(curve_intersects(self.hump, temps, _range(31.0, 40.0)))

    def test_extremum_outside_the_temperature_window_is_ignored(self) -> None:
        """
        Ensure a critical point outside the temperature window does not count toward the intersection.
        """
        self.assertFalse(curve_intersects(self.hump, _range(0.0, 10.0), _range(20.0, 25.0)))

    def test_unbounded_ranges_intersect(self) -> None:
        """
        Ensure unbounded ranges, as from an untruncated normal parameter, are clipped to the curve's domain.
        """
        unbounded = _range(-np.inf, np.inf)
        self.assertTrue(curve_intersects(self.steam, unbounded, unbounded))
        self.assertTrue(curve_intersects(self.steam, unbounded, _range(20.0, np.inf)))
