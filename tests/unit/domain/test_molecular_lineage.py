from __future__ import annotations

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
