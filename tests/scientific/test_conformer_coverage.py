from __future__ import annotations

import math
from collections.abc import Sequence
from types import MappingProxyType
from typing import Any, cast

import pytest
from rdkit import Chem
from rdkit.Chem.rdchem import Mol
from rdkit.Geometry import Point3D

from pharmvalidate.chemistry import coverage as coverage_module
from pharmvalidate.chemistry.coverage import analyze_conformer_coverage


def _attempt_mutation(target: object, key: object, value: object) -> None:
    cast(Any, target)[key] = value


def _molecule_from_smiles(smiles: str, *, explicit_hydrogens: bool = False) -> Chem.Mol:
    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    if explicit_hydrogens:
        molecule = Chem.AddHs(molecule)
    return molecule


def _ensemble_from_positions(
    molecule: Chem.Mol,
    conformer_positions: Sequence[Sequence[tuple[float, float, float]]],
) -> Chem.Mol:
    ensemble = Chem.Mol(molecule)
    ensemble.RemoveAllConformers()

    for conformer_index, atom_positions in enumerate(conformer_positions):
        assert len(atom_positions) == ensemble.GetNumAtoms()
        conformer = Chem.Conformer(ensemble.GetNumAtoms())
        conformer.SetId(conformer_index)
        conformer.Set3D(True)
        for atom_index, (x_coord, y_coord, z_coord) in enumerate(atom_positions):
            conformer.SetAtomPosition(atom_index, Point3D(x_coord, y_coord, z_coord))
        ensemble.AddConformer(conformer, assignId=False)

    return ensemble


def test_conformer_coverage_clusters_two_synthetic_geometry_groups() -> None:
    molecule = _molecule_from_smiles("CCCC")
    ensemble = _ensemble_from_positions(
        molecule,
        (
            (
                (0.00, 0.00, 0.00),
                (1.50, 0.00, 0.00),
                (3.00, 0.00, 0.00),
                (4.50, 0.00, 0.00),
            ),
            (
                (0.02, 0.00, 0.00),
                (1.52, 0.01, 0.00),
                (3.01, -0.01, 0.00),
                (4.49, 0.01, 0.00),
            ),
            (
                (0.00, 0.00, 0.00),
                (1.50, 0.00, 0.00),
                (2.60, 1.10, 0.00),
                (3.70, 2.20, 0.00),
            ),
            (
                (0.01, 0.00, 0.00),
                (1.49, -0.01, 0.00),
                (2.62, 1.08, 0.00),
                (3.68, 2.18, 0.00),
            ),
        ),
    )

    result = analyze_conformer_coverage(ensemble, [3, 1, 2, 0], [0.10, 0.20])

    assert result.total_conformers == 4
    assert result.conformer_ids == (0, 1, 2, 3)
    assert result.thresholds == (0.1, 0.2)
    assert result.heavy_atom_count == 4
    assert result.approximate is False
    assert result.method == "exact_pairwise"
    assert result.pairwise_rmsd_matrix is None
    assert isinstance(result.metadata, MappingProxyType)

    exact_small = result.summaries[0]
    relaxed = result.summaries[1]

    assert exact_small.threshold == pytest.approx(0.10)
    assert exact_small.unique_conformers == 2
    assert exact_small.cluster_count == 2
    assert exact_small.cluster_sizes == (2, 2)
    assert exact_small.largest_cluster_fraction == pytest.approx(0.5)
    assert exact_small.coverage_growth == (1, 1, 2, 2)

    assert relaxed.threshold == pytest.approx(0.20)
    assert relaxed.unique_conformers == 2
    assert relaxed.cluster_count == 2
    assert relaxed.cluster_sizes == (2, 2)
    assert relaxed.coverage_growth == (1, 1, 2, 2)


def test_conformer_coverage_excludes_hydrogens_from_rmsd() -> None:
    molecule = _molecule_from_smiles("CC", explicit_hydrogens=True)
    atom_count = molecule.GetNumAtoms()
    base_positions = tuple((float(index), 0.0, 0.0) for index in range(atom_count))
    displaced_positions = list(base_positions)

    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() == 1:
            displaced_positions[atom.GetIdx()] = (
                25.0 + float(atom.GetIdx()),
                -10.0,
                7.5,
            )

    ensemble = _ensemble_from_positions(molecule, (base_positions, tuple(displaced_positions)))

    result = analyze_conformer_coverage(ensemble, [0, 1], [0.01])

    assert result.heavy_atom_count == 2
    assert result.summaries[0].cluster_count == 1
    assert result.summaries[0].cluster_sizes == (2,)


def test_exact_mode_is_symmetry_aware_and_input_order_independent() -> None:
    molecule = _molecule_from_smiles("CCC")
    ensemble = _ensemble_from_positions(
        molecule,
        (
            (
                (-1.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
            ),
            (
                (1.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (-1.0, 0.0, 0.0),
            ),
        ),
    )

    first = analyze_conformer_coverage(
        ensemble,
        [1, 0],
        [0.01],
        include_pairwise_matrix=True,
    )
    second = analyze_conformer_coverage(
        ensemble,
        [0, 1],
        [0.01],
        include_pairwise_matrix=True,
    )

    assert first.conformer_ids == (0, 1)
    assert second.conformer_ids == (0, 1)
    assert first.summaries == second.summaries
    assert first.summaries[0].cluster_count == 1
    assert first.summaries[0].coverage_growth == (1, 1)
    assert first.symmetry_policy == "exact_best_rms_automorphism_search"
    assert first.pairwise_rmsd_matrix == (
        (0.0, pytest.approx(0.0)),
        (pytest.approx(0.0), 0.0),
    )


@pytest.mark.parametrize(
    ("conformer_ids", "thresholds", "match"),
    [
        ([0, 0], [0.1], "conformer_ids must be unique"),
        ([0, 2], [0.1], "conformer_id 2 was not found"),
        ([0, 1], [], "thresholds must contain at least one"),
        ([0, 1], [0.0], "thresholds must contain only finite positive"),
        ([0, 1], [math.inf], "thresholds must contain only finite positive"),
        ([0, 1], [math.nan], "thresholds must contain only finite positive"),
    ],
)
def test_conformer_coverage_rejects_invalid_ids_and_thresholds(
    conformer_ids: list[int],
    thresholds: list[float],
    match: str,
) -> None:
    molecule = _ensemble_from_positions(
        _molecule_from_smiles("CC"),
        (
            ((0.0, 0.0, 0.0), (1.5, 0.0, 0.0)),
            ((0.0, 0.1, 0.0), (1.5, 0.1, 0.0)),
        ),
    )

    with pytest.raises(ValueError, match=match):
        analyze_conformer_coverage(molecule, conformer_ids, thresholds)


def test_large_ensemble_uses_bounded_approximation_without_exact_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    molecule = _molecule_from_smiles("CC")
    conformer_positions = tuple(
        (
            ((0.0, 0.0, 0.0), (1.5, 0.0, 0.0))
            if index % 2 == 0
            else ((0.01, 0.0, 0.0), (1.51, 0.0, 0.0))
        )
        for index in range(18)
    )
    ensemble = _ensemble_from_positions(molecule, conformer_positions)
    distance_calls = 0

    original = coverage_module._index_aligned_heavy_atom_rmsd

    def _counting_distance(
        heavy_atom_ensemble: Mol,
        probe_conformer_id: int,
        reference_conformer_id: int,
        atom_map: Sequence[tuple[int, int]] | None = None,
    ) -> float:
        nonlocal distance_calls
        distance_calls += 1
        return original(
            heavy_atom_ensemble,
            probe_conformer_id,
            reference_conformer_id,
            atom_map,
        )

    monkeypatch.setattr(coverage_module, "_index_aligned_heavy_atom_rmsd", _counting_distance)

    result = analyze_conformer_coverage(
        ensemble,
        list(range(17, -1, -1)),
        [0.05, 0.20],
        max_exact_conformers=4,
        include_pairwise_matrix=True,
        approximation_seed=19,
    )

    assert result.approximate is True
    assert result.method == "approximate_streaming_leader"
    assert result.symmetry_policy == "index_aligned_heavy_atom_mapping"
    assert result.pairwise_rmsd_matrix is None
    assert result.metadata["approximation_seed"] == 19
    assert result.metadata["approximation_sample_strategy"] == "streaming_without_downsampling"
    assert distance_calls <= (result.total_conformers - 1) * len(result.summaries)


def test_conformer_coverage_result_is_json_safe_and_immutable() -> None:
    molecule = _ensemble_from_positions(
        _molecule_from_smiles("CCO"),
        (
            ((0.0, 0.0, 0.0), (1.5, 0.0, 0.0), (2.8, 0.3, 0.0)),
            ((0.0, 0.0, 0.0), (1.5, 0.0, 0.0), (2.8, -0.3, 0.0)),
        ),
    )

    result = analyze_conformer_coverage(molecule, [0, 1], [0.4], include_pairwise_matrix=True)

    with pytest.raises(TypeError):
        _attempt_mutation(result.metadata, "threshold_count", 99)

    dumped = result.model_dump()
    dumped_json = result.model_dump_json()
    round_trip = type(result).model_validate_json(dumped_json)

    assert dumped["pairwise_rmsd_matrix"] is not None
    assert len(dumped["pairwise_rmsd_matrix"]) == 2
    assert dumped["pairwise_rmsd_matrix"][0][0] == pytest.approx(0.0)
    assert dumped["pairwise_rmsd_matrix"][1][1] == pytest.approx(0.0)
    assert dumped["pairwise_rmsd_matrix"][0][1] == pytest.approx(
        dumped["pairwise_rmsd_matrix"][1][0]
    )
    assert round_trip.model_dump() == dumped
