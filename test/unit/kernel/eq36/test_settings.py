from pathlib import Path

import pytest

from eleanor.exceptions import EleanorError
from eleanor.kernel.eq36.settings import (
    EQ36_MODEL_EXTENSIONS,
    IODB_6,
    IOPG_1,
    IOPR_2,
    IOPT_2,
    IOPT_4,
    IOPT_19,
    JTEMP,
    Eq3Settings,
    Eq6Settings,
    Eq36Settings,
    get_setting,
)
from eleanor.kernel.exceptions import EleanorKernelError


def test_get_setting_from_int_and_name() -> None:
    assert get_setting({"iopt_2": 1}, IOPT_2) == IOPT_2.TRUE_KINETICS
    assert get_setting({"iopt_2": "TRUE_KINETICS"}, IOPT_2) == IOPT_2.TRUE_KINETICS


def test_get_setting_required_and_invalid_raise() -> None:
    with pytest.raises(EleanorKernelError):
        _ = get_setting({}, IOPT_2)

    with pytest.raises(EleanorKernelError):
        _ = get_setting({"iopt_2": "NOT_A_MEMBER"}, IOPT_2)


def test_eq3_config_properties_and_verbose_copy() -> None:
    cfg = Eq3Settings()
    assert len(cfg.iopt) == 20
    assert len(cfg.iopg) == 20
    assert len(cfg.iopr) == 20
    assert len(cfg.iodb) == 20

    verbose = cfg.make_verbose()
    assert verbose is not cfg
    assert verbose.iopt_4 == IOPT_4.PERMIT_SOLID_SOLUTIONS
    assert verbose.iopr_2 == IOPR_2.PRINT_RXNS_LOGK_DATA
    assert verbose.iodb_6 == IODB_6.DETAILED_AFFINITY_CALC
    assert cfg.iopt_4 == IOPT_4.IGNORE_SOLID_SOLUTIONS


def test_eq6_config_properties() -> None:
    cfg = Eq6Settings()
    assert len(cfg.iopt) == 20
    assert len(cfg.iopg) == 20
    assert len(cfg.iopr) == 20
    assert len(cfg.iodb) == 20


def test_from_dict_success_with_eq6_and_string_model_extension() -> None:
    cfg = Eq36Settings.from_dict(
        {
            "model": "pit",
            "charge_balance": "Cl-",
            "timeout": 0,
            "track_path": True,
            "basis_map": {"Na+": "NaOH(aq)"},
            "redox_species": "pe",
            "eq3_config": {
                "iopt_2": "TRUE_KINETICS",
                "iopt_19": "SIXI_FLUID_1_AS_FLUID_MIX",
                "iopr_2": 3,
            },
            "eq6_config": {
                "jtemp": "CONSTANT_T",
                "steps_print_interval": 77,
                "iopt_2": 1,
            },
        }
    )

    assert cfg.model == IOPG_1.PITZER
    assert cfg.charge_balance == "Cl-"
    assert cfg.timeout is None
    assert cfg.track_path
    assert cfg.basis_map == {"Na+": "NaOH(aq)"}
    assert cfg.redox_species == "pe"
    assert cfg.eq3_config.iopt_19 == IOPT_19.SIXI_FLUID_1_AS_FLUID_MIX
    assert cfg.eq6_config is not None
    assert cfg.eq6_config.steps_print_interval == 77


@pytest.mark.parametrize("jtemp", ["FLUID_MIXING", 3])
def test_from_dict_reads_the_eq6_temperature_option(jtemp: object) -> None:
    cfg = Eq36Settings.from_dict(
        {
            "model": "b-dot",
            "charge_balance": "Cl-",
            "eq6_config": {"jtemp": jtemp, "ttk1": 2.5, "ttk2": "25"},
        }
    )

    assert cfg.eq6_config is not None
    assert cfg.eq6_config.jtemp == JTEMP.FLUID_MIXING
    assert cfg.eq6_config.ttk1 == 2.5
    assert cfg.eq6_config.ttk2 == 25.0


def test_from_dict_defaults_the_eq6_temperature_option() -> None:
    cfg = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-"})

    assert cfg.eq6_config is not None
    assert cfg.eq6_config.jtemp == JTEMP.CONSTANT_T
    assert cfg.eq6_config.ttk1 == 0.0
    assert cfg.eq6_config.ttk2 == 0.0


def test_from_dict_eq6_disabled() -> None:
    cfg = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-", "eq6_config": False})
    assert cfg.eq6_config is None


def test_from_dict_ignores_legacy_config_ids() -> None:
    """Kernel rows written before the vestigial id was dropped must keep deserialising."""
    cfg = Eq36Settings.from_dict(
        {
            "model": "b-dot",
            "charge_balance": "Cl-",
            "eq3_config": {"id": None},
            "eq6_config": {"id": 17, "steps_print_interval": 5},
        }
    )

    assert not hasattr(cfg.eq3_config, "id")
    assert cfg.eq6_config is not None
    assert not hasattr(cfg.eq6_config, "id")
    assert cfg.eq6_config.steps_print_interval == 5


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (int(IOPG_1.DAVIES), IOPG_1.DAVIES),
        ("davies", IOPG_1.DAVIES),
        ("hc_dh", IOPG_1.HC_DH),
        ("b-dot", IOPG_1.B_DOT),
        ("pitzer", IOPG_1.PITZER),
    ],
)
def test_from_dict_model(model: object, expected: IOPG_1) -> None:
    cfg = Eq36Settings.from_dict({"model": model, "charge_balance": "Cl-"})
    assert cfg.model == expected


@pytest.mark.parametrize("model", ["unsupported", object()])
def test_from_dict_model_validation(model: object) -> None:
    with pytest.raises(EleanorError):
        _ = Eq36Settings.from_dict({"model": model, "charge_balance": "Cl-"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"charge_balance": 1},
        {"basis_map": []},
        {"redox_species": 7},
        {"timeout": "10"},
        {"track_path": "yes"},
    ],
)
def test_from_dict_field_type_validations(overrides: dict[str, object]) -> None:
    with pytest.raises(EleanorError):
        _ = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-", **overrides})


def test_from_dict_defaults_data1_file_to_none() -> None:
    cfg = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-"})
    assert cfg.data1_file is None


@pytest.mark.parametrize(
    ("data1_file", "expected"),
    [
        ("sub/custom.d1", Path("sub/custom.d1")),
        (Path("/opt/d1s/custom.d1"), Path("/opt/d1s/custom.d1")),
    ],
)
def test_from_dict_reads_data1_file_as_a_path(data1_file: object, expected: Path) -> None:
    cfg = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-", "data1_file": data1_file})
    assert cfg.data1_file == expected


def test_from_dict_rejects_a_non_path_data1_file() -> None:
    with pytest.raises(EleanorError, match=r"kernel\.data1_file"):
        _ = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-", "data1_file": 7})


def test_from_dict_defaults_eq3_iopt_19_to_normal_pickup() -> None:
    cfg = Eq36Settings.from_dict({"model": "b-dot", "charge_balance": "Cl-"})
    assert cfg.eq3_config.iopt_19 == IOPT_19.NORMAL_PICKUP


@pytest.mark.parametrize("iopt_19", list(IOPT_19))
def test_from_dict_accepts_every_eq3_iopt_19(iopt_19: IOPT_19) -> None:
    cfg = Eq36Settings.from_dict(
        {"model": "b-dot", "charge_balance": "Cl-", "eq3_config": {"iopt_19": int(iopt_19)}},
    )
    assert cfg.eq3_config.iopt_19 == iopt_19


def test_model_extensions_registry_contains_expected_aliases() -> None:
    assert EQ36_MODEL_EXTENSIONS["pit"] == "pitzer"
    assert EQ36_MODEL_EXTENSIONS["dav"] == "davies"
