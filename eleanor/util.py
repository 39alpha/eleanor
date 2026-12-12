import math
import os
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Never, cast

from eleanor.exceptions import EleanorError
from eleanor.typing import StrPath

NEG_INF = float("-inf")
POS_INF = float("inf")
NAN = float("nan")


def safe_pow(base: float, exp: float) -> float:
    try:
        return math.pow(base, exp)
    except OverflowError:
        return POS_INF


def safe_log10(value: float) -> float:
    if value > 0:
        return math.log10(value)
    if value == 0:
        return NEG_INF
    return NAN


def isclose(a: float, b: float, *, rtol: float = 1e-5, atol: float = 1e-8) -> bool:
    return math.isclose(a, b, rel_tol=rtol, abs_tol=atol)


class StrLoc(StrEnum):
    PREFIX = "prefix"
    SUFFIX = "suffix"


def find_files(match: str, location: StrPath = ".", str_loc: StrLoc = StrLoc.SUFFIX) -> tuple[list[Path], list[Path]]:
    """
    Find all files in folders downstream from 'location', with extension 'file_extension'

    :param match: characters to match in file names.
    :type match: str

    :param location: outermost parent directory beign searched.
    :type location: str

    :param str_loc: are the match characters at the beginning or end of the file?
    :type str_loc:  str ('prefix' or 'suffix')

    :return: list containing file names, list containing file paths
    :rtype: list, list
    """
    file_names: list[Path] = []
    file_paths: list[Path] = []
    for root, _dirs, files in Path(location).walk():
        for file in files:
            if (str_loc == StrLoc.SUFFIX and file.endswith(match)) or (
                str_loc == StrLoc.PREFIX and file.startswith(match)
            ):
                file_names.append(Path(file))
                file_paths.append(Path(root) / file)
    return file_names, file_paths


class NumberFormat(StrEnum):
    """
    A utility class to make formatting numeric values more expressive.
    """

    SCIENTIFIC = "E"
    FLOATING = "f"
    ADAPTIVE = "g"

    def fmt(self, value: float, precision: int) -> str:
        """
        Format a numeric value as a string to some precision.

        Ideally this method would be called `format`, but we cannot use that because `StrEnum` subclasses `str` and
        `format` is taken.

        :param value: the numeric value to be formatted
        :type value: eleanor.typing.Numeric

        :param precision: the precision to
        """
        if precision < 0:
            msg = f"invalid precision {precision} < 0"
            raise EleanorError(msg)

        return "{value:.{precision}{fmt}}".format(value=value, precision=precision, fmt=self)


class WorkingDirectory:
    """
    A context manager for changing the current working directory.

    :param path: The path of the new current working directory
    :type path: str
    """

    path: Path
    cwd: Path

    def __init__(self, path: StrPath) -> None:
        self.path = Path(path).resolve()
        self.cwd = Path.cwd()

    def __enter__(self) -> Path:
        """
        Change into the new current working directory that path.

        :return: the absolute path of the new current working directory
        :rtype: str
        """
        os.chdir(self.path)
        self.cwd, self.path = self.path, self.cwd
        return self.cwd

    def __exit__(self, *args: object) -> None:
        """
        Change back to the original current working directory.
        """
        os.chdir(self.path)
        self.cwd, self.path = self.path, self.cwd


def convert_to_number(value: float | str) -> int | float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
        try:
            return float(value)
        except ValueError:
            pass
    msg = "could not convert value to numeric type"
    raise EleanorError(msg)


def is_list_of(value: object, types: type | tuple[type, ...]) -> bool:
    if not isinstance(value, list):
        return False
    items = cast(list[object], value)
    return all(isinstance(item, types) for item in items)


def raise_field_error(
    value: object,
    field_name: str,
    msg: str,
    *,
    show_value: bool = False,
    show_type: bool = True,
    error_context: Exception | None = None,
) -> Never:
    """Raise an ``EleanorError`` for an invalid field, optionally including the value and its type."""
    errmsg = f"{field_name} {msg}"
    if show_value and show_type:
        errmsg += f", got {value!r} of type {type(value).__name__}"
    elif show_value:
        errmsg += f", got {value!r}"
    elif show_type:
        errmsg += f", got {type(value).__name__}"

    if error_context is not None:
        raise EleanorError(errmsg) from error_context

    raise EleanorError(errmsg)


def require_opt_int(value: object, field_name: str) -> int | None:
    """Validate that ``value`` is an int or ``None`` at runtime."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise_field_error(value, field_name, "must be an integer or None")
    return value


def require_int(value: object, field_name: str) -> int:
    """Validate that ``value`` is an int  at runtime."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise_field_error(value, field_name, "must be an integer")
    return value


def require_opt_str(value: object, field_name: str) -> str | None:
    """Validate that ``value`` is a string or ``None`` at runtime."""
    if value is not None and not isinstance(value, str):
        raise_field_error(value, field_name, "must be a string or None")
    return value


def require_str(value: object, field_name: str) -> str:
    """Validate that ``value`` is a string at runtime"""
    if not isinstance(value, str):
        raise_field_error(value, field_name, "must be a string")
    return value


def require_opt_path(value: object, field_name: str) -> Path | None:
    """Validate that ``value`` is a str, Path or ``None`` at runtime."""
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        return Path(value)
    if value is not None:
        raise_field_error(value, field_name, "must be a string, Path or None")
    return value


def require_path(value: object, field_name: str) -> Path:
    """Validate that ``value`` is a Path at runtime"""
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        return Path(value)
    raise_field_error(value, field_name, "must be a string or Path")


def require_opt_dict[T](value: object, field_name: str) -> dict[str, T] | None:
    """Validate that ``value`` is a ``dict`` or ``None``` at runtime and return it typed."""
    if value is None:
        return value

    if not isinstance(value, dict):
        raise_field_error(value, field_name, "must be a dictionary or None")

    return cast(dict[str, T], cast(object, value))


def require_dict[T](value: object, field_name: str) -> dict[str, T]:
    """Validate that ``value`` is a ``dict`` at runtime and return it typed."""
    if not isinstance(value, dict):
        raise_field_error(value, field_name, "must be a dictionary")
    return cast(dict[str, T], cast(object, value))


def require_float(value: object, field_name: str) -> float:
    """Validate that ``value`` is a float at runtime"""
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        return float(value)
    raise_field_error(value, field_name, "must be a floating-point number")


def require_opt_bool(value: object, field_name: str) -> bool | None:
    """Validate that ``value`` is an boolean or None at runtime."""
    if value is not None and not isinstance(value, bool):
        raise_field_error(value, field_name, "must be a boolean or None")
    return value


def require_bool(value: object, field_name: str) -> bool:
    """Validate that ``value`` is an boolean at runtime."""
    if not isinstance(value, bool):
        raise_field_error(value, field_name, "must be a boolean")
    return value


def require[T](value: T | None, field_name: str) -> T:
    """Validate that ``value`` is a not ``None`` at runtime"""
    if value is None:
        raise_field_error(value, field_name, "is required", show_type=False)
    return value


def require_int_id(value: str, name: str) -> int:
    """Parse ``value`` as an integer."""
    try:
        return int(value)
    except ValueError as error:
        raise_field_error(
            value,
            name,
            "id must be an integer",
            show_value=True,
            show_type=False,
            error_context=error,
        )


def require_uuid_id(value: str, name: str) -> uuid.UUID:
    """Parse ``value`` as a UUID."""
    try:
        return uuid.UUID(value)
    except ValueError as error:
        raise_field_error(
            value,
            name,
            "id must be a UUID",
            show_value=True,
            show_type=False,
            error_context=error,
        )


def guard_is_bool(value: object, field_name: str) -> None:
    if not isinstance(value, bool):
        raise_field_error(value, field_name, "must be a boolean")


def guard_is_float(value: object, field_name: str) -> None:
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        raise_field_error(value, field_name, "must be a floating-point number")


def guard_is_int(value: object, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise_field_error(value, field_name, "must be an integer")


def guard_is_int_or_none(value: object, field_name: str) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise_field_error(value, field_name, "must be an integer or None")


def guard_is_str(value: object, field_name: str) -> None:
    if not isinstance(value, str):
        raise_field_error(value, field_name, "must be a string")


def guard_is_str_or_none(value: object, field_name: str) -> None:
    if value is not None and not isinstance(value, str):
        raise_field_error(value, field_name, "must be a string or None")


def guard_is_path(value: object, field_name: str) -> None:
    if not isinstance(value, Path):
        raise_field_error(value, field_name, "must be a Path")


def guard_is_path_or_none(value: object, field_name: str) -> None:
    if value is not None and not isinstance(value, Path):
        raise_field_error(value, field_name, "must be a Path or None")


def guard_is_dict(value: object, field_name: str) -> None:
    if not isinstance(value, dict):
        raise_field_error(value, field_name, "must be a dictionary")


def guard_is_instance[T](value: object, class_: type[T], field_name: str) -> None:
    if not isinstance(value, class_):
        raise_field_error(value, field_name, f"must have type {class_.__name__}")


def guard_is_instance_or_none[T](value: object, class_: type[T], field_name: str) -> None:
    if value is not None and not isinstance(value, class_):
        raise_field_error(value, field_name, f"must have type {class_.__name__} or None")


def guard_is_uuid(value: object, field_name: str) -> None:
    if not isinstance(value, uuid.UUID):
        raise_field_error(value, field_name, "must be a UUID")


def guard_is_uuid_or_none(value: object, field_name: str) -> None:
    if value is not None and not isinstance(value, uuid.UUID):
        raise_field_error(value, field_name, "must be a UUID or None")


def first_line(content: str) -> str:
    lines = content.splitlines()
    return lines[0] if lines else ""
