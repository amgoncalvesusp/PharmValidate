from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from pydantic import ValidationError
from rdkit import Chem
from rdkit.Chem import rdMolAlign

from pharmvalidate.chemistry.conformers import (
    ConformerGenerationConfig,
    ConformerGenerationError,
    ConformerGenerationErrorCode,
    ConformerWarningCode,
    generate_conformers,
)

FIXTURES_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "molecules"


def _attempt_mutation(target: object, key: object, value: object) -> None:
    cast(Any, target)[key] = value


def _molecule_from_smiles(smiles: str) -> Chem.Mol:
    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    return molecule


def _molecule_with_explicit_hydrogens(smiles: str) -> Chem.Mol:
    return Chem.AddHs(_molecule_from_smiles(smiles))


def _load_molecule_from_file(path: Path) -> Chem.Mol:
    if path.suffix.lower() == ".sdf":
        supplier = Chem.SDMolSupplier(str(path), removeHs=False)
        molecule = supplier[0]
    else:
        molecule = Chem.MolFromMolFile(str(path), removeHs=False)
    assert molecule is not None
    return molecule


def _stable_conformer_order(molecule: Chem.Mol, conformer_ids: tuple[int, ...]) -> list[int]:
    def _key(conformer_id: int) -> tuple[float, ...]:
        conformer = molecule.GetConformer(conformer_id)
        flattened: list[float] = []
        for atom_index in range(molecule.GetNumAtoms()):
            position = conformer.GetAtomPosition(atom_index)
            flattened.extend(
                (
                    round(float(position.x), 6),
                    round(float(position.y), 6),
                    round(float(position.z), 6),
                )
            )
        return tuple(flattened)

    return sorted(conformer_ids, key=_key)


def test_config_rejects_invalid_values_and_extra_fields() -> None:
    with pytest.raises(ValidationError, match="max_conformers"):
        ConformerGenerationConfig(master_seed=1, max_conformers=0)

    with pytest.raises(ValidationError, match="master_seed"):
        ConformerGenerationConfig(master_seed=0)

    with pytest.raises(ValidationError, match="master_seed"):
        ConformerGenerationConfig(master_seed=2**31)

    with pytest.raises(ValidationError, match="prune_rms_threshold"):
        ConformerGenerationConfig(master_seed=1, prune_rms_threshold=-0.1)

    with pytest.raises(ValidationError, match="energy_window_kcal"):
        ConformerGenerationConfig(master_seed=1, energy_window_kcal=0.0)

    with pytest.raises(ValidationError, match="num_threads"):
        ConformerGenerationConfig(master_seed=1, num_threads=2)

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ConformerGenerationConfig.model_validate({"master_seed": 1, "unknown": True})


def test_deterministic_generation_uses_fixed_seed_and_stable_coordinate_comparison() -> None:
    molecule = _molecule_from_smiles("CCOCC")
    config = ConformerGenerationConfig(
        master_seed=42,
        max_conformers=24,
        prune_rms_threshold=0.1,
    )

    first = generate_conformers(molecule, config)
    second = generate_conformers(molecule, config)

    assert first.final_count == second.final_count
    assert first.conformer_ids == second.conformer_ids
    assert first.energy_kcal_mol == second.energy_kcal_mol
    assert first.delta_energy_kcal_mol == second.delta_energy_kcal_mol
    assert first.minimization_method == second.minimization_method

    assert first.molecule is not None
    assert second.molecule is not None

    first_order = _stable_conformer_order(first.molecule, first.conformer_ids)
    second_order = _stable_conformer_order(second.molecule, second.conformer_ids)

    assert len(first_order) == len(second_order)

    for first_id, second_id in zip(first_order, second_order, strict=True):
        rmsd = rdMolAlign.GetBestRMS(
            first.molecule,
            second.molecule,
            prbId=first_id,
            refId=second_id,
        )
        assert rmsd <= 1e-4


def test_generation_never_duplicates_conformers_and_preserves_count_invariants() -> None:
    result = generate_conformers(
        _molecule_from_smiles("CCCCCC"),
        ConformerGenerationConfig(
            master_seed=7,
            max_conformers=32,
            prune_rms_threshold=0.05,
        ),
    )

    assert result.requested_count == 32
    assert result.embedded_count >= result.unique_count >= result.final_count >= 1
    assert result.embedded_count <= result.requested_count
    assert result.minimized_count + result.minimization_failure_count == result.unique_count
    assert len(result.conformer_ids) == result.final_count
    assert len(set(result.conformer_ids)) == result.final_count


def test_default_energy_window_is_disabled_and_explicit_filter_reduces_ensemble() -> None:
    molecule = _molecule_with_explicit_hydrogens("CCCCCC")
    config = ConformerGenerationConfig(
        master_seed=11,
        max_conformers=48,
        prune_rms_threshold=0.05,
    )
    filtered_config = config.model_copy(update={"energy_window_kcal": 0.1})

    unfiltered = generate_conformers(molecule, config)
    filtered = generate_conformers(molecule, filtered_config)

    assert unfiltered.energy_window_kcal is None
    assert unfiltered.final_count == unfiltered.unique_count
    assert unfiltered.delta_energy_kcal_mol is not None
    assert max(unfiltered.delta_energy_kcal_mol) > 0.1
    assert filtered.energy_window_kcal == pytest.approx(0.1)
    assert filtered.final_count < unfiltered.final_count


def test_minimization_none_skips_energies_and_keeps_unique_embedded_conformers() -> None:
    result = generate_conformers(
        _molecule_from_smiles("CCOCC"),
        ConformerGenerationConfig(
            master_seed=99,
            max_conformers=18,
            prune_rms_threshold=0.1,
            minimization="none",
        ),
    )

    assert result.minimization_method == "none"
    assert result.minimized_count == 0
    assert result.minimization_failure_count == 0
    assert result.final_count == result.unique_count
    assert result.energy_kcal_mol is None
    assert result.delta_energy_kcal_mol is None


def test_auto_falls_back_to_uff_when_mmff_is_unavailable_for_real_fixture() -> None:
    result = generate_conformers(
        _load_molecule_from_file(FIXTURES_ROOT / "boron_trifluoride.mol"),
        ConformerGenerationConfig(master_seed=5, max_conformers=3),
    )

    assert result.minimization_method == "uff"
    assert result.final_count == result.unique_count >= 1
    assert result.minimized_count == result.unique_count
    assert result.warnings == ()


def test_multifragment_molecules_are_rejected_by_default() -> None:
    with pytest.raises(ConformerGenerationError) as exc_info:
        generate_conformers(
            _molecule_from_smiles("CC.[Na+]"),
            ConformerGenerationConfig(master_seed=3),
        )

    assert exc_info.value.code is ConformerGenerationErrorCode.MULTIFRAGMENT_NOT_ALLOWED


def test_result_is_json_safe_and_immutable() -> None:
    result = generate_conformers(
        _molecule_from_smiles("CCO"),
        ConformerGenerationConfig(master_seed=123, max_conformers=5),
    )

    assert isinstance(result.metadata, MappingProxyType)

    with pytest.raises(TypeError):
        _attempt_mutation(result.metadata, "requested_count", -1)

    round_trip = type(result).model_validate_json(result.model_dump_json())

    assert round_trip == result.model_copy(update={"molecule": None})


def test_retention_policy_keeps_embedded_conformer_with_typed_warning_when_no_force_field_works() -> (
    None
):
    molecule = _molecule_from_smiles("*")
    result = generate_conformers(
        molecule,
        ConformerGenerationConfig(
            master_seed=1,
            max_conformers=1,
            retain_unminimized_if_force_field_fails=True,
            minimization="auto",
        ),
    )

    assert result.minimization_method is None
    assert result.minimized_count == 0
    assert result.minimization_failure_count == result.unique_count == result.final_count == 1
    assert len(result.warnings) == 1
    assert result.warnings[0].code is ConformerWarningCode.RETAINED_UNMINIMIZED_CONFORMERS
