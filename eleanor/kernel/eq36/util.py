import numpy as np
from eq36.outputs.pickup import RawBottomHalf
from eq36.polynomials import FloatRange, PiecewisePolynomial
from numpy.polynomial.polynomial import Polynomial

from eleanor.typing import StrPath


def read_pickup_lines(file: StrPath | None = None) -> RawBottomHalf:
    if file is None:
        return read_pickup_lines("problem.3p")

    return RawBottomHalf.from_pickup(file)[0]


def curve_intersects(curve: PiecewisePolynomial, temp_range: FloatRange, press_range: FloatRange) -> bool:
    for piece in curve.pieces:
        low, high = max(piece.domain[0], temp_range[0]), min(piece.domain[1], temp_range[1])
        if low > high:
            continue

        critical = [
            u for t in Polynomial(piece.coeffs).deriv().roots() if np.isreal(t) and low <= (u := float(t.real)) <= high
        ]
        values = [piece(x) for x in (low, high, *critical)]
        if min(values) <= press_range[1] and max(values) >= press_range[0]:
            return True
    return False


def safe_log10(value: float | np.floating) -> np.float64:
    if value > 0:
        return np.float64(np.log10(value))
    if value == 0:
        return np.float64("-inf")
    return np.float64("nan")
