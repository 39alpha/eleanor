import math
from abc import ABC, abstractmethod
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from itertools import cycle, islice
from typing import TYPE_CHECKING, Self, cast, override

import numpy.typing as npt
from numpy.random import Generator

from eleanor.exceptions import EleanorError
from eleanor.util import NEG_INF, POS_INF, convert_to_number

if TYPE_CHECKING:
    import numpy as np

type ParameterScalar = int | float | str | bool
type ParameterSource = dict[str, object] | list[ParameterScalar] | ParameterScalar
type ParameterOrSource = Parameter | ParameterSource

SIGMA_SPAN = 6.0


def load_parameter(param: ParameterOrSource) -> Parameter:
    if isinstance(param, Parameter):
        return param

    return Parameter.load(param)


def _as_float(value: object) -> float:
    return float(convert_to_number(cast(int | float | str, value)))


def _as_float_array(values: object) -> npt.NDArray[np.float64]:
    import numpy as np

    return np.atleast_1d(np.asarray(values, dtype=np.float64))


def _as_int_array(values: object) -> npt.NDArray[np.int_]:
    import numpy as np

    return np.atleast_1d(np.asarray(values, dtype=np.int_))


def parameter_space_volume(parameters: Iterable[Parameter]) -> float:
    volumes = [p.volume() for p in parameters if not isinstance(p, ValueParameter)]
    if not volumes:
        return 0.0

    return math.prod(volumes)


@dataclass
class Parameter(ABC):
    @abstractmethod
    def in_domain(self, parameter: Parameter) -> bool:
        return False

    @abstractmethod
    def range(self) -> tuple[float, float]:
        return (0.0, 0.0)

    @abstractmethod
    def volume(self) -> float:
        return 0.0

    @abstractmethod
    def random(self, size: int = 1, rng: Generator | None = None) -> list[ValueParameter]:
        pass

    @abstractmethod
    def lattice(self, size: int = 2) -> list[ValueParameter]:
        pass

    def restrict(self, cls: type[Parameter], *args: object, **kwargs: object) -> Parameter:
        new = cls(*args, **kwargs)
        return Parameter.refine(new)

    def fix(self, value: float) -> Parameter:
        return self.restrict(ValueParameter, value)

    @staticmethod
    def refine(parameter: Parameter) -> Parameter:
        if isinstance(parameter, RangeParameter) and parameter.min == parameter.max:
            return parameter.fix(parameter.min)
        if isinstance(parameter, ListParameter):
            unique = set(parameter.values)
            if len(unique) == 1:
                return parameter.fix(unique.pop())
        if isinstance(parameter, NormalParameter):
            if parameter.min == parameter.max:
                return parameter.fix(parameter.min)
            if parameter.stddev <= 0:
                return parameter.fix(min(max(parameter.mean, parameter.min), parameter.max))

        return parameter

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> Parameter:
        if "value" in raw:
            parameter: Parameter = ValueParameter(_as_float(raw["value"]))
        elif "values" in raw:
            parameter = ListParameter([_as_float(v) for v in cast(list[object], raw["values"])])
        elif "mean" in raw:
            mean = _as_float(raw["mean"])
            stddev = _as_float(raw["stddev"]) if "stddev" in raw else None
            a = _as_float(raw["min"]) if "min" in raw else NEG_INF
            b = _as_float(raw["max"]) if "max" in raw else POS_INF
            parameter = NormalParameter(mean, stddev=stddev, a=a, b=b)
        elif "min" in raw and "max" in raw:
            parameter = RangeParameter(_as_float(raw["min"]), _as_float(raw["max"]))
        else:
            msg = "parameter must have value, values or min and max"
            raise EleanorError(msg)

        return cls.refine(parameter)

    @classmethod
    def load(cls, raw: object) -> Parameter:
        if isinstance(raw, dict):
            return cls.from_dict(cast(dict[str, object], raw))
        if isinstance(raw, list):
            return cls.from_dict({"values": cast(list[ParameterScalar], raw)})
        return cls.from_dict({"value": cast(ParameterScalar, raw)})


@dataclass
class ValueParameter(Parameter):
    value: float

    @override
    def in_domain(self, parameter: Parameter) -> bool:
        if not isinstance(parameter, ValueParameter):
            return False
        return parameter.value == self.value

    @override
    def range(self) -> tuple[float, float]:
        return self.value, self.value

    @override
    def volume(self) -> float:
        return 0.0

    @override
    def random(self, size: int = 1, rng: Generator | None = None) -> list[Self]:
        return [deepcopy(self) for _ in range(size)]

    @override
    def lattice(self, size: int = 2) -> list[Self]:
        return [deepcopy(self) for _ in range(size)]


_ = Parameter.register(ValueParameter)


@dataclass(init=False)
class RangeParameter(Parameter):
    min: float
    max: float

    def __init__(self, a: float, b: float) -> None:
        super().__init__()
        self.min = min(a, b)
        self.max = max(a, b)

    @property
    def bounds(self) -> tuple[ValueParameter, ValueParameter]:
        return ValueParameter(self.min), ValueParameter(self.max)

    @override
    def in_domain(self, parameter: Parameter) -> bool:
        if isinstance(parameter, ValueParameter):
            return self.min <= parameter.value <= self.max
        if isinstance(parameter, (RangeParameter, NormalParameter)):
            return all(self.in_domain(b) for b in parameter.bounds)
        if isinstance(parameter, ListParameter):
            return all(self.in_domain(x) for x in parameter.elements)

        return False

    @override
    def range(self) -> tuple[float, float]:
        return self.min, self.max

    @override
    def volume(self) -> float:
        return self.max - self.min

    @override
    def random(self, size: int = 1, rng: Generator | None = None) -> list[ValueParameter]:
        from scipy.stats import uniform

        values = _as_float_array(uniform.rvs(loc=self.min, scale=self.volume(), size=size, random_state=rng))
        return [ValueParameter(float(values[i])) for i in range(values.size)]

    @override
    def lattice(self, size: int = 2) -> list[ValueParameter]:
        import numpy as np

        values = _as_float_array(np.linspace(self.min, self.max, num=size))
        return [ValueParameter(float(values[i])) for i in range(values.size)]


_ = Parameter.register(RangeParameter)


@dataclass
class ListParameter(Parameter):
    values: list[float]

    def __init__(self, values: list[float]) -> None:
        if not values:
            msg = "cannot create the empty ListParameter"
            raise EleanorError(msg)
        super().__init__()
        self.values = sorted(values)

    @property
    def elements(self) -> list[ValueParameter]:
        return [ValueParameter(v) for v in self.values]

    @override
    def in_domain(self, parameter: Parameter) -> bool:
        if isinstance(parameter, ValueParameter):
            return parameter.value in self.values
        if isinstance(parameter, (RangeParameter, NormalParameter)):
            a, b = parameter.bounds
            return a == b and self.in_domain(a)
        if isinstance(parameter, ListParameter):
            return all(self.in_domain(x) for x in parameter.elements)

        return False

    @override
    def range(self) -> tuple[float, float]:
        return min(self.values), max(self.values)

    @override
    def volume(self) -> float:
        return float(len(self.values))

    @override
    def random(self, size: int = 1, rng: Generator | None = None) -> list[ValueParameter]:
        from scipy.stats import randint

        indices = _as_int_array(randint.rvs(0, len(self.values), size=size, random_state=rng))
        return [ValueParameter(self.values[indices.item(i)]) for i in range(indices.size)]

    @override
    def lattice(self, size: int = 2) -> list[ValueParameter]:
        return [ValueParameter(value) for value in islice(cycle(self.values), size)]


_ = Parameter.register(ListParameter)


@dataclass
class NormalParameter(Parameter):
    mean: float
    stddev: float
    min: float
    max: float

    def __init__(
        self,
        mean: float,
        stddev: float | None = None,
        a: float = NEG_INF,
        b: float = POS_INF,
    ) -> None:
        super().__init__()
        self.mean = mean
        self.min = min(a, b)
        self.max = max(a, b)

        if stddev is None:
            if math.isinf(self.min) or math.isinf(self.max):
                self.stddev = 1.0
            else:
                self.stddev = (self.max - self.min) / SIGMA_SPAN
        else:
            self.stddev = stddev

        if not math.isfinite(self.stddev):
            msg = "cannot create a NormalParameter with a non-finite stddev"
            raise EleanorError(msg)

        if self.stddev < 0:
            msg = "cannot create a NormalParameter with stddev < 0"
            raise EleanorError(msg)

    @property
    def bounds(self) -> tuple[ValueParameter, ValueParameter]:
        return ValueParameter(self.min), ValueParameter(self.max)

    @override
    def in_domain(self, parameter: Parameter) -> bool:
        if isinstance(parameter, ValueParameter):
            return self.min <= parameter.value <= self.max
        if isinstance(parameter, (RangeParameter, NormalParameter)):
            return all(self.in_domain(b) for b in parameter.bounds)
        if isinstance(parameter, ListParameter):
            return all(self.in_domain(x) for x in parameter.elements)

        return False

    @override
    def range(self) -> tuple[float, float]:
        return (self.min, self.max)

    @override
    def volume(self) -> float:
        if self.stddev == 0 or self.min == self.max:
            return 0.0

        if math.isinf(self.min) and math.isinf(self.max):
            return SIGMA_SPAN * self.stddev

        a = (self.min - self.mean) / self.stddev
        b = (self.max - self.mean) / self.stddev

        from scipy.stats import norm, truncnorm

        alpha = _as_float(norm.cdf(-SIGMA_SPAN / 2))
        interval = _as_float_array(truncnorm.ppf([alpha, 1 - alpha], a, b, loc=self.mean, scale=self.stddev))
        return float(interval[1]) - float(interval[0])

    @override
    def random(self, size: int = 1, rng: Generator | None = None) -> list[ValueParameter]:
        from scipy.stats import norm, truncnorm

        if self.stddev == 0 or self.min == self.max:
            value = min(max(self.mean, self.min), self.max)
            draws = [value for _ in range(size)]
        elif math.isinf(self.min) and math.isinf(self.max):
            draws = norm.rvs(loc=self.mean, scale=self.stddev, size=size, random_state=rng)
        else:
            a = (self.min - self.mean) / self.stddev
            b = (self.max - self.mean) / self.stddev
            draws = truncnorm.rvs(a, b, loc=self.mean, scale=self.stddev, size=size, random_state=rng)

        samples = _as_float_array(draws)
        return [ValueParameter(float(samples[i])) for i in range(samples.size)]

    @override
    def lattice(self, size: int = 2) -> list[ValueParameter]:
        if self.stddev == 0 or self.min == self.max:
            value = min(max(self.mean, self.min), self.max)
            return [ValueParameter(value) for _ in range(size)]

        import numpy as np
        from scipy.stats import norm, truncnorm

        u = _as_float_array(np.linspace(0, 1, num=size + 2)[1:-1])

        if math.isinf(self.min) and math.isinf(self.max):
            vals: npt.NDArray[np.floating] = norm.ppf(u, loc=self.mean, scale=self.stddev)
            values = _as_float_array(vals)
        else:
            a = (self.min - self.mean) / self.stddev
            b = (self.max - self.mean) / self.stddev
            vals: npt.NDArray[np.floating] = truncnorm.ppf(u, a, b, loc=self.mean, scale=self.stddev)
            values = _as_float_array(vals)

        return [ValueParameter(float(values[i])) for i in range(values.size)]


_ = Parameter.register(NormalParameter)

Valuation = dict[int, Parameter]


class ParameterRegistry:
    parameters: list[Parameter]

    def __init__(self) -> None:
        self.parameters = []

    def add_parameter(self, parameter: Parameter) -> None:
        if any(parameter is p for p in self.parameters):
            msg = "parameter already in registry"
            raise EleanorError(msg)
        self.parameters.append(parameter)

    def add_parameters(self, parameters: list[Parameter]) -> None:
        for parameter in parameters:
            self.add_parameter(parameter)

    def valuation(self) -> Valuation:
        return dict(enumerate(self.parameters))

    def id(self, parameter: Parameter) -> int:
        for i, p in enumerate(self.parameters):
            if p is parameter:
                return i
        msg = "parameter not in registry"
        raise IndexError(msg)

    def parameter(self, id: int) -> Parameter:
        if id < 0 or id >= len(self.parameters):
            msg = "parameter id not in registry"
            raise IndexError(msg)
        return self.parameters[id]


__all__ = [
    "ListParameter",
    "NormalParameter",
    "Parameter",
    "ParameterOrSource",
    "ParameterRegistry",
    "ParameterScalar",
    "ParameterSource",
    "RangeParameter",
    "Valuation",
    "ValueParameter",
    "load_parameter",
    "parameter_space_volume",
]
