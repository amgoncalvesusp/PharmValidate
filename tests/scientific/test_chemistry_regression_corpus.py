from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.chemistry.conformers import (
    ConformerGenerationConfig,
    ConformerGenerationError,
    generate_conformers,
)

CORPUS_PATH = Path(__file__).parents[1] / "fixtures/chemistry_regression/corpus.json"
CASES = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_frozen_corpus_preserves_chemical_invariants_and_reports_unsupported_states(case):
    source = Chem.MolFromSmiles(case["smiles"])
    molecule = Chem.AddHs(source) if source is not None else None
    config = ConformerGenerationConfig(master_seed=73, max_conformers=4)
    if case["status"] != "supported":
        with pytest.raises(ConformerGenerationError) as caught:
            generate_conformers(molecule, config)
        assert caught.value.code.value == case["error_code"]
        return

    result = generate_conformers(molecule, config)
    output = result.molecule
    assert source is not None and output is not None
    heavy = Chem.RemoveHs(output)
    assert heavy.GetNumAtoms() == case["heavy_atoms"]
    assert heavy.GetNumBonds() == case["heavy_bonds"]
    assert sum(atom.GetFormalCharge() for atom in heavy.GetAtoms()) == case["formal_charge"]
    assert sum(atom.GetIsAromatic() for atom in heavy.GetAtoms()) == case["aromatic_atoms"]
    assert heavy.GetRingInfo().NumRings() == case["rings"]
    assert sorted(label for _, label in Chem.FindMolChiralCenters(heavy)) == case["cip_labels"]
    assert Chem.MolToSmiles(heavy, isomericSmiles=True) == Chem.MolToSmiles(
        source, isomericSmiles=True
    )
    assert result.minimization_method == case["minimizer"]
    assert result.minimized_count == result.final_count >= 1
    assert result.energy_kcal_mol is not None
    assert all(math.isfinite(energy) for energy in result.energy_kcal_mol)
    assert all(
        math.isfinite(float(value))
        for conformer in output.GetConformers()
        for xyz in conformer.GetPositions()
        for value in xyz
    )
    assert result.warnings == ()
