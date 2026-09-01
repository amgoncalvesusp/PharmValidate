from __future__ import annotations

import math
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from pharmvalidate.domain.molecules import (
    ConformerRecord,
    LineageIndex,
    MicrospeciesRecord,
    MoleculeRecord,
    StereoisomerRecord,
)


def _attempt_mutation(target: object, key: object, value: object) -> None:
    cast(Any, target)[key] = value


def _as_float(value: object) -> float:
    assert isinstance(value, float | int)
    return float(value)


def test_conformer_retains_full_parent_lineage() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")
    ms = MicrospeciesRecord(parent_uuid=mol.uuid, user_id="CHEMBL1__ms01", formal_charge=1)
    st = StereoisomerRecord(parent_uuid=ms.uuid, user_id="CHEMBL1__ms01__st01")
    conf = ConformerRecord(
        parent_uuid=st.uuid,
        user_id="CHEMBL1__ms01__st01__conf0001",
        coordinates_locator="conformers/CHEMBL1__ms01__st01__conf0001.sdf",
        energy_kcal_mol=-7.2,
        delta_energy_kcal_mol=0.0,
        generator={"engine": "rdkit", "method": "etkdg"},
    )

    assert conf.parent_uuid == st.uuid
    assert ms.parent_uuid == mol.uuid
    assert conf.coordinates_locator.endswith(".sdf")


def test_entity_uuid_is_generated_and_separate_from_user_id() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")

    assert isinstance(mol.uuid, UUID)
    assert mol.uuid.version == 4
    assert str(mol.uuid) != mol.user_id


def test_models_are_frozen_and_forbid_extra_fields() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")

    with pytest.raises(ValidationError):
        MoleculeRecord.model_validate(
            {"user_id": "CHEMBL2", "canonical_smiles": "CCO", "unexpected": True}
        )

    with pytest.raises(ValidationError):
        mol.user_id = "OTHER"


def test_lineage_index_rejects_missing_parent_wrong_parent_type_and_cycles() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")
    ms = MicrospeciesRecord(parent_uuid=mol.uuid, user_id="CHEMBL1__ms01", formal_charge=1)
    st = StereoisomerRecord(parent_uuid=ms.uuid, user_id="CHEMBL1__ms01__st01")
    conf = ConformerRecord(
        parent_uuid=st.uuid,
        user_id="CHEMBL1__ms01__st01__conf0001",
        coordinates_locator="conformers/conf0001.sdf",
    )

    valid_index = LineageIndex.from_records([mol, ms, st, conf])
    assert valid_index.require_parent(conf) is st

    with pytest.raises(ValueError, match="Missing parent"):
        LineageIndex.from_records(
            [
                MoleculeRecord(user_id="CHEMBL2", canonical_smiles="CCO"),
                MicrospeciesRecord(
                    parent_uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
                    user_id="CHEMBL2__ms01",
                    formal_charge=0,
                ),
            ]
        )

    st_with_wrong_parent = StereoisomerRecord(
        parent_uuid=mol.uuid,
        user_id="CHEMBL1__mol_parent__st01",
    )

    with pytest.raises(ValueError, match="Expected parent type"):
        LineageIndex.from_records([mol, st_with_wrong_parent])

    cyclic_ms = MicrospeciesRecord.model_validate(
        {
            "uuid": str(ms.uuid),
            "parent_uuid": str(st.uuid),
            "user_id": ms.user_id,
            "formal_charge": ms.formal_charge,
        }
    )
    cyclic_st = StereoisomerRecord.model_validate(
        {
            "uuid": str(st.uuid),
            "parent_uuid": str(cyclic_ms.uuid),
            "user_id": st.user_id,
        }
    )

    with pytest.raises(ValueError, match="Cycle detected"):
        LineageIndex.from_records([mol, cyclic_ms, cyclic_st])


def test_lineage_payloads_are_deeply_immutable_and_json_round_trip_safe() -> None:
    mol = MoleculeRecord(user_id="CHEMBL1", canonical_smiles="CCN")
    ms = MicrospeciesRecord(parent_uuid=mol.uuid, user_id="CHEMBL1__ms01", formal_charge=1)
    st = StereoisomerRecord(parent_uuid=ms.uuid, user_id="CHEMBL1__ms01__st01")
    conf = ConformerRecord(
        parent_uuid=st.uuid,
        user_id="CHEMBL1__ms01__st01__conf0001",
        coordinates_locator="conformers/conf0001.sdf",
        generator={"engine": "rdkit", "steps": ["embed", {"name": "minimize"}]},
        metadata={"scores": {"mmff": -7.2}, "tags": ["low-energy"]},
    )
    lineage = LineageIndex.from_records([mol, ms, st, conf])

    assert isinstance(conf.generator, MappingProxyType)
    assert isinstance(conf.metadata, MappingProxyType)
    assert isinstance(lineage.records, MappingProxyType)
    assert isinstance(conf.generator["steps"], tuple)
    assert isinstance(conf.metadata["scores"], MappingProxyType)

    with pytest.raises(TypeError):
        _attempt_mutation(conf.generator, "engine", "openbabel")

    with pytest.raises(TypeError):
        _attempt_mutation(conf.generator["steps"], 0, "optimize")

    with pytest.raises(TypeError):
        _attempt_mutation(conf.metadata["scores"], "mmff", -8.0)

    with pytest.raises(TypeError):
        _attempt_mutation(lineage.records, mol.uuid, mol)

    dumped = conf.model_dump_json()
    restored = ConformerRecord.model_validate_json(dumped)
    assert restored == conf


def test_conformer_rejects_non_json_payload_objects() -> None:
    with pytest.raises(ValidationError):
        ConformerRecord(
            parent_uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            user_id="CHEMBL1__ms01__st01__conf0001",
            coordinates_locator="conformers/conf0001.sdf",
            generator={"engine": object()},
        )


@pytest.mark.parametrize("invalid_float", [float("nan"), float("inf"), float("-inf")])
def test_conformer_rejects_non_finite_floats_at_any_depth(invalid_float: float) -> None:
    with pytest.raises(ValidationError, match="finite JSON numbers"):
        ConformerRecord(
            parent_uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            user_id="CHEMBL1__ms01__st01__conf0001",
            coordinates_locator="conformers/conf0001.sdf",
            generator={"score": invalid_float},
        )

    with pytest.raises(ValidationError, match="finite JSON numbers"):
        ConformerRecord(
            parent_uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            user_id="CHEMBL1__ms01__st01__conf0002",
            coordinates_locator="conformers/conf0002.sdf",
            metadata={"nested": ["ok", {"score": invalid_float}]},
        )


def test_conformer_preserves_finite_floats_in_json_round_trip() -> None:
    conf = ConformerRecord(
        parent_uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        user_id="CHEMBL1__ms01__st01__conf0003",
        coordinates_locator="conformers/conf0003.sdf",
        generator={"score": 1.25, "nested": [0.5, {"score": -7.2}]},
    )

    payload = conf.model_dump_json()
    restored = ConformerRecord.model_validate_json(payload)

    assert restored == conf
    assert restored.generator is not None
    assert math.isclose(_as_float(restored.generator["score"]), 1.25)
