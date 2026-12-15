import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from typing import cast

from psycopg.types.json import Jsonb

import eleanor.equilibrium_space as core_es
import eleanor.order as core_order
import eleanor.variable_space as core_vs
from eleanor.config.kernel import KernelConfig
from eleanor.exceptions import EleanorError
from eleanor.output import ErrorInfo
from eleanor.util import NEG_INF


def _primary_key() -> uuid.UUID:
    return uuid.uuid7()


def _or_neg_inf(value: float | None) -> float:
    """Return ``value`` or ``float("-inf")`` when ``value`` is ``None``.

    Used by the saturation-state ES tables (``equilibrium_pure_solids``,
    ``equilibrium_solid_solutions``, ``equilibrium_end_members``). Their
    ``log_moles`` / ``log_mass`` / ``log_volume`` columns are ``NOT NULL``
    with a ``-Infinity`` schema-level default. Bulk INSERTs ship every
    key explicitly, so the column default never fires; we materialise
    ``-Infinity`` here.
    """
    return value if value is not None else NEG_INF


def _coerce_property_types(value: object) -> object:
    "Recursively coerce numpy scalars, ndarrays, enums and tuples to JSON-native equivalents."
    import numpy as np

    result: object = value
    if isinstance(value, (np.floating, np.integer)):
        result = value.item()
    elif isinstance(value, np.ndarray):
        result = [_coerce_property_types(v) for v in cast(list[object], value.tolist())]
    elif isinstance(value, Path):
        result = str(value)
    elif isinstance(value, dict):
        result = {str(k): _coerce_property_types(v) for k, v in cast(dict[object, object], value).items()}
    elif isinstance(value, (list, tuple)):
        # Tuples are not a JSON type, so we coerce to a list
        result = [_coerce_property_types(v) for v in cast(list[object], value)]
    elif isinstance(value, (StrEnum, IntEnum)):
        result = value.value
    elif isinstance(value, Enum):
        msg = f"cannot serialize {type(value).__name__}: only IntEnum/StrEnum are supported"
        raise EleanorError(msg)
    return result


def normalize_dict(value: object, field_name: str) -> dict[str, object]:
    """Coerce ``value`` to a plain ``dict[str, object]`` or raise.

    Callers pass payloads like ``order`` (a dataclass) or the output of
    :meth:`KernelConfig.resolved_settings` (a dataclass that needs to be
    flattened). Anything that is neither raises :class:`EleanorError` so the
    failure surfaces at the converter boundary rather than as a JSON encoding
    error inside psycopg.

    If ``value`` is an :class:`Order`, the ``vs_points`` field is reset to
    ``[]`` since vs points are persisted separately.
    """
    from dataclasses import asdict, is_dataclass

    is_order = isinstance(value, core_order.Order)

    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if not isinstance(value, dict):
        msg = f"{field_name} must serialize to a dict"
        raise EleanorError(msg)

    if is_order:
        vs_points: list[core_vs.Point] = []
        value["vs_points"] = vs_points

    coerced = _coerce_property_types(cast(object, value))
    return cast(dict[str, object], coerced)


def order_to_row(order: core_order.Order) -> dict[str, object]:
    """Build the ``orders`` row dict for ``order``."""

    return {
        "id": _primary_key(),
        "name": order.name,
        "tags": order.tags,
        "eleanor_version": order.eleanor_version,
        "raw": Jsonb(normalize_dict(order, "order")),
        "create_date": order.create_date,
    }


@dataclass(frozen=True, slots=True)
class OrderRecord:
    """Read-side projection of an ``orders`` row.

    The full ``Order`` dataclass tree is rich; reconstructing it from a single
    row is more work than the sink's read paths actually need. ``OrderRecord``
    carries only the fields :meth:`PostgresSink.begin_run` consults: identifying
    metadata plus the raw config dict for any future EQL-driven re-parsing.
    """

    id: uuid.UUID
    name: str
    tags: list[str]
    eleanor_version: str
    raw: dict[str, object]
    create_date: datetime


def row_to_order_record(row: dict[str, object]) -> OrderRecord:
    """Inverse of :func:`order_to_row` for the ``get_order`` read path."""
    return OrderRecord(
        id=cast(uuid.UUID, row["id"]),
        name=cast(str, row["name"]),
        tags=cast(list[str], row["tags"]),
        eleanor_version=cast(str, row["eleanor_version"]),
        raw=cast(dict[str, object], row["raw"]),
        create_date=cast(datetime, row["create_date"]),
    )


def vs_point_to_row(point: core_vs.Point, error: ErrorInfo | None, order_id: uuid.UUID) -> dict[str, object]:
    if point.exception is not None:
        error = ErrorInfo.from_exception(point.exception)

    return {
        "id": _primary_key(),
        "order_id": order_id,
        "water_mass": point.water_mass,
        "temperature": point.temperature,
        "pressure": point.pressure,
        "exit_code": point.exit_code,
        "error": error.message if error is not None else None,
        "create_date": point.create_date,
        "start_date": point.start_date,
        "complete_date": point.complete_date,
    }


def kernel_to_row(kernel: KernelConfig, variable_space_id: uuid.UUID) -> dict[str, object]:
    """Build the ``kernel`` row.

    ``id`` is supplied explicitly (it is both the PK and the FK to
    ``variable_space.id``) -- this is one of the two tables whose primary
    key is *not* identity-generated.
    """
    return {
        "id": variable_space_id,
        "type": kernel.kind,
        "settings": Jsonb(normalize_dict(kernel.settings, "kernel.settings")),
    }


def scratch_to_row(scratch: core_vs.Scratch, variable_space_id: uuid.UUID) -> dict[str, object]:
    """Build the ``scratch`` row. ``id`` doubles as the FK, like ``kernel``."""
    return {
        "id": variable_space_id,
        "zip": scratch.zip,
    }


def element_to_row(element: core_vs.Element, variable_space_id: uuid.UUID) -> dict[str, object]:
    return {
        "variable_space_id": variable_space_id,
        "name": element.name,
        "log_molality": element.log_molality,
    }


def species_to_row(species: core_vs.Species, variable_space_id: uuid.UUID) -> dict[str, object]:
    return {
        "variable_space_id": variable_space_id,
        "name": species.name,
        "value": species.value,
    }


def suppression_to_row(
    suppression: core_vs.Suppression,
    variable_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "id": _primary_key(),
        "variable_space_id": variable_space_id,
        "name": suppression.name,
        "type": suppression.type,
    }


def suppression_exception_to_row(
    exception: core_vs.SuppressionException,
    suppression_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "suppression_id": suppression_id,
        "name": exception.name,
    }


def _reactant_row(
    name: str,
    log_moles: float,
    titration_rate: float,
    variable_space_id: uuid.UUID,
    with_id: bool = False,
) -> dict[str, object]:
    row: dict[str, object] = {"id": _primary_key()} if with_id else {}
    row.update(
        {
            "variable_space_id": variable_space_id,
            "name": name,
            "log_moles": log_moles,
            "titration_rate": titration_rate,
        }
    )
    return row


def mineral_reactant_to_row(r: core_vs.MineralReactant, variable_space_id: uuid.UUID) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id)


def aqueous_reactant_to_row(r: core_vs.AqueousReactant, variable_space_id: uuid.UUID) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id)


def gas_reactant_to_row(r: core_vs.GasReactant, variable_space_id: uuid.UUID) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id)


def element_reactant_to_row(r: core_vs.ElementReactant, variable_space_id: uuid.UUID) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id)


def special_reactant_to_row(r: core_vs.SpecialReactant, variable_space_id: uuid.UUID) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id, with_id=True)


def special_reactant_composition_to_row(
    composition: core_vs.SpecialReactantComposition,
    special_reactant_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "special_reactant_id": special_reactant_id,
        "element": composition.element,
        "count": composition.count,
    }


def fixed_gas_reactant_to_row(
    r: core_vs.FixedGasReactant,
    variable_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "variable_space_id": variable_space_id,
        "name": r.name,
        "log_moles": r.log_moles,
        "log_fugacity": r.log_fugacity,
    }


def solid_solution_reactant_to_row(
    r: core_vs.SolidSolutionReactant,
    variable_space_id: uuid.UUID,
) -> dict[str, object]:
    return _reactant_row(r.name, r.log_moles, r.titration_rate, variable_space_id, with_id=True)


def solid_solution_reactant_end_member_to_row(
    em: core_vs.SolidSolutionReactantEndMembers,
    solid_solution_reactant_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "solid_solution_reactant_id": solid_solution_reactant_id,
        "name": em.name,
        "fraction": em.fraction,
    }


def es_point_to_row(point: core_es.Point, variable_space_id: uuid.UUID) -> dict[str, object]:
    """Build the ``equilibrium_space`` row.

    All ~50 columns are spelled out explicitly: every batch INSERT must
    have the same key set (psycopg's ``executemany`` requires uniform
    parameter mappings), so we emit the same row shape for every ES point
    regardless of which optional fields the kernel populated.
    """
    return {
        "id": _primary_key(),
        "variable_space_id": variable_space_id,
        "stage": point.stage,
        "log_xi": point.log_xi,
        "temperature": point.temperature,
        "pressure": point.pressure,
        "pH": point.ph,
        "log_fO2": point.log_fo2,
        "Eh": point.eh,
        "log_activity_water": point.log_activity_water,
        "log_ionic_strength": point.log_ionic_strength,
        "solute_mass": point.solute_mass,
        "solvent_mass": point.solvent_mass,
        "solution_mass": point.solution_mass,
        "tds": point.tds,
        "reactant_mass_reacted": point.reactant_mass_reacted,
        "reactant_mass_remaining": point.reactant_mass_remaining,
        "overall_affinity": point.overall_affinity,
        "start_date": point.start_date,
        "complete_date": point.complete_date,
        "custom_properties": Jsonb(normalize_dict(point.custom_properties, "custom_properties")),
    }


def es_element_to_row(element: core_es.Element, equilibrium_space_id: uuid.UUID) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "name": element.name,
        "log_molality": element.log_molality,
        "mass_fraction": element.mass_fraction,
    }


def es_aqueous_species_to_row(
    species: core_es.AqueousSpecies,
    equilibrium_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "name": species.name,
        "log_molality": species.log_molality,
        "log_activity": species.log_activity,
        "log_gamma": species.log_gamma,
    }


def es_pure_solid_to_row(
    solid: core_es.PureSolid,
    equilibrium_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "name": solid.name,
        "log_qk": solid.log_qk,
        "affinity": solid.affinity,
        "log_moles": _or_neg_inf(solid.log_moles),
        "log_mass": _or_neg_inf(solid.log_mass),
        "log_volume": _or_neg_inf(solid.log_volume),
    }


def es_solid_solution_to_row(
    ss: core_es.SolidSolution,
    equilibrium_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "id": _primary_key(),
        "equilibrium_space_id": equilibrium_space_id,
        "name": ss.name,
        "log_qk": ss.log_qk,
        "affinity": ss.affinity,
        "log_moles": _or_neg_inf(ss.log_moles),
        "log_mass": _or_neg_inf(ss.log_mass),
        "log_volume": _or_neg_inf(ss.log_volume),
    }


def es_end_member_to_row(
    em: core_es.EndMember,
    equilibrium_solid_solution_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "equilibrium_solid_solution_id": equilibrium_solid_solution_id,
        "name": em.name,
        "log_qk": em.log_qk,
        "affinity": em.affinity,
        "log_moles": _or_neg_inf(em.log_moles),
        "log_mass": _or_neg_inf(em.log_mass),
        "log_volume": _or_neg_inf(em.log_volume),
    }


def es_gas_to_row(gas: core_es.Gas, equilibrium_space_id: uuid.UUID) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "name": gas.name,
        "log_fugacity": gas.log_fugacity,
    }


def es_reactant_to_row(
    reactant: core_es.Reactant,
    equilibrium_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "name": reactant.name,
        "affinity": reactant.affinity,
        "relative_rate": reactant.relative_rate,
        "log_moles_reacted": reactant.log_moles_reacted,
        "log_moles_remaining": reactant.log_moles_remaining,
        "log_mass_reacted": reactant.log_mass_reacted,
        "log_mass_remaining": reactant.log_mass_remaining,
        "rate_mol_per_s": reactant.rate_mol_per_s,
        "rate_mol_per_s_cm2": reactant.rate_mol_per_s_cm2,
        "surface_area": reactant.surface_area,
    }


def es_redox_reaction_to_row(
    reaction: core_es.RedoxReaction,
    equilibrium_space_id: uuid.UUID,
) -> dict[str, object]:
    return {
        "equilibrium_space_id": equilibrium_space_id,
        "couple": reaction.couple,
        "Eh": reaction.eh,
        "pe": reaction.pe,
        "log_fO2": reaction.log_fo2,
        "Ah": reaction.ah,
    }


@dataclass(frozen=True, slots=True)
class ScratchEntry:
    """Read-side projection of a ``scratch`` row joined with its parent.

    Read by :func:`PostgresSink.tools.load_scratch_entry`.
    """

    variable_space_id: uuid.UUID
    exit_code: int
    zip: bytes


def row_to_scratch_entry(row: dict[str, object]) -> ScratchEntry:
    """Reconstruct a :class:`ScratchEntry` from a joined ``scratch`` row.

    The query in ``repositories.get_scratch_entry`` is responsible for
    joining ``scratch`` and ``variable_space`` and returning
    ``(variable_space.id AS variable_space_id, variable_space.exit_code,
    scratch.zip)``. psycopg3 returns ``BYTEA`` columns as ``bytes``
    natively, so no ``memoryview`` handling is needed.
    """
    return ScratchEntry(
        variable_space_id=cast(uuid.UUID, row["variable_space_id"]),
        exit_code=cast(int, row["exit_code"]),
        zip=cast(bytes, row["zip"]),
    )


def row_to_kernel_config(row: dict[str, object]) -> KernelConfig:
    """Reconstruct a :class:`KernelConfig` from a ``kernel`` row.

    The kernel registry's :func:`resolve_settings` handles the
    plugin-specific dict-to-Settings dispatch; we just pass the JSONB
    payload through.
    """
    kind = cast(str, row["type"])
    settings = cast(dict[str, object], row["settings"])
    return KernelConfig.from_dict({"kind": kind, **settings})


__all__ = [
    "OrderRecord",
    "ScratchEntry",
    "aqueous_reactant_to_row",
    "element_reactant_to_row",
    "element_to_row",
    "es_aqueous_species_to_row",
    "es_element_to_row",
    "es_end_member_to_row",
    "es_gas_to_row",
    "es_point_to_row",
    "es_pure_solid_to_row",
    "es_reactant_to_row",
    "es_redox_reaction_to_row",
    "es_solid_solution_to_row",
    "fixed_gas_reactant_to_row",
    "gas_reactant_to_row",
    "kernel_to_row",
    "mineral_reactant_to_row",
    "normalize_dict",
    "order_to_row",
    "row_to_kernel_config",
    "row_to_order_record",
    "row_to_scratch_entry",
    "scratch_to_row",
    "solid_solution_reactant_end_member_to_row",
    "solid_solution_reactant_to_row",
    "special_reactant_composition_to_row",
    "special_reactant_to_row",
    "species_to_row",
    "suppression_exception_to_row",
    "suppression_to_row",
    "vs_point_to_row",
]
