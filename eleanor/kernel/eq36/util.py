import io
import re
from pathlib import Path

import numpy as np
from eq36.polynomials import FloatRange, PiecewisePolynomial
from numpy.polynomial.polynomial import Polynomial

from eleanor.kernel.eq36.codes import RunCode
from eleanor.kernel.exceptions import EleanorKernelError
from eleanor.typing import StrPath

_FORTRAN_FLOAT_RE: re.Pattern[str] = re.compile(r"([-\+]?\d+(\.\d+)?)([-\+]\d+)")
_NUMERIC_FALLBACK_RE: re.Pattern[str] = re.compile(r"[0-9Ee\+\.-]+")


def get_field(line: str, pos: int) -> str:
    """
    Split the string `line` on spaces and return the `pos`-th
    """
    return line.split()[pos]


def field_as_float(field: str) -> np.float64:
    """
    Parse a string from an EQ3/6 output file as a `float`
    """
    try:
        return np.float64(field)
    except ValueError:
        pass

    match = _FORTRAN_FLOAT_RE.match(field)
    if match:
        return np.float64(match[1] + "e" + match[3])
    fallback = _NUMERIC_FALLBACK_RE.search(field)
    if fallback is not None:
        try:
            return np.float64(fallback[0])
        except ValueError:
            pass

    msg = f"failed to read {field!r} as float"
    raise EleanorKernelError(msg, code=RunCode.PARSER_ERROR)


def read_pickup_lines(file: StrPath | io.TextIOWrapper | None = None) -> list[str]:
    if file is None:
        return read_pickup_lines("problem.3p")

    if isinstance(file, (str, Path)):
        try:
            with Path(file).open("r") as handle:
                return read_pickup_lines(handle)
        except FileNotFoundError as e:
            msg = "failed to open pickup file"
            raise EleanorKernelError(msg, code=RunCode.FILE_ERROR_3P) from e

    try:
        lines = file.readlines()
        for i, line in reversed(list(enumerate(lines))):
            if line.startswith("*---"):
                return lines[i + 1 :]
        msg = "failed to find separator in pickup file"
        raise EleanorKernelError(msg, code=RunCode.FILE_ERROR_3P)
    except FileNotFoundError as e:
        msg = "failed to open pickup file"
        raise EleanorKernelError(msg, code=RunCode.FILE_ERROR_3P) from e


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
