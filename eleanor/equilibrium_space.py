from dataclasses import dataclass, field
from datetime import datetime
from typing import final


@final
@dataclass
class Element:
    name: str
    log_molality: float
    mass_fraction: float


@final
@dataclass
class AqueousSpecies:
    name: str
    log_molality: float
    log_activity: float
    log_gamma: float


@final
@dataclass
class PureSolid:
    name: str
    log_qk: float
    affinity: float
    log_moles: float | None = None
    log_mass: float | None = None
    log_volume: float | None = None


@final
@dataclass
class EndMember:
    name: str
    log_qk: float
    affinity: float
    log_moles: float | None = None
    log_mass: float | None = None
    log_volume: float | None = None


@final
@dataclass
class SolidSolution:
    name: str
    log_qk: float
    affinity: float
    end_members: list[EndMember]
    log_moles: float | None = None
    log_mass: float | None = None
    log_volume: float | None = None


@final
@dataclass
class Gas:
    name: str
    log_fugacity: float


@final
@dataclass
class Reactant:
    name: str
    affinity: float
    relative_rate: float
    log_moles_reacted: float
    log_moles_remaining: float
    log_mass_reacted: float
    log_mass_remaining: float
    rate_mol_per_s: float | None = None
    rate_mol_per_s_cm2: float | None = None
    surface_area: float | None = None


@final
@dataclass
class RedoxReaction:
    couple: str
    eh: float
    pe: float
    log_fo2: float
    ah: float


@final
@dataclass(kw_only=True)
class Point:
    stage: str
    temperature: float
    pressure: float
    ph: float
    log_fo2: float
    eh: float
    log_activity_water: float
    log_ionic_strength: float
    solute_mass: float
    solvent_mass: float
    solution_mass: float
    tds: float
    elements: list[Element]
    aqueous_species: list[AqueousSpecies]
    pure_solids: list[PureSolid]
    solid_solutions: list[SolidSolution]
    gases: list[Gas]
    redox_reactions: list[RedoxReaction]
    log_xi: float | None = None
    reactant_mass_reacted: float | None = None
    reactant_mass_remaining: float | None = None
    overall_affinity: float | None = None
    reactants: list[Reactant] = field(default_factory=list)
    start_date: datetime | None = None
    complete_date: datetime | None = None
    custom_properties: dict[str, object] = field(default_factory=dict)
