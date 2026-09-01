from __future__ import annotations

import json
import math
from collections.abc import Sequence
from types import MappingProxyType
from typing import Any, cast

import pytest
from rdkit import Chem
from rdkit.Chem.rdchem import Mol
from rdkit.Geometry import Point3D

from pharmvalidate.chemistry import coverage as coverage_module
from pharmvalidate.chemistry.coverage import (
    ConformerCoverageResult,
    analyze_conformer_coverage,
)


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


def _two_group_ensemble() -> Chem.Mol:
    return _ensemble_from_positions(
        _molecule_from_smiles("CCCC"),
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


def _exact_result_payload() -> dict[str, object]:
    result = analyze_conformer_coverage(
        _two_group_ensemble(),
        [0, 1, 2, 3],
        [0.10],
        include_pairwise_matrix=True,
    )
    return cast(dict[str, object], json.loads(result.model_dump_json()))


def _approximate_result_payload() -> dict[str, object]:
    result = analyze_conformer_coverage(
        _two_group_ensemble(),
        [0, 1, 2, 3],
        [0.10],
        include_pairwise_matrix=True,
        max_exact_conformers=1,
        approximation_seed=19,
    )
    return cast(dict[str, object], json.loads(result.model_dump_json()))


def test_conformer_coverage_clusters_two_synthetic_geometry_groups() -> None:
    ensemble = _two_group_ensemble()

    result = analyze_conformer_coverage(ensemble, [3, 1, 2, 0], [0.10, 0.20])

    assert result.total_conformers == 4
    assert result.conformer_ids == (3, 1, 2, 0)
    assert result.thresholds == (0.1, 0.2)
    assert result.heavy_atom_count == 4
    assert result.approximate is False
    assert result.method == "exact_pairwise"
    assert result.symmetry_policy == "symmetry_aware_automorphism_search"
    assert result.atom_mapping_policy == "symmetry_aware_heavy_atom_automorphism"
    assert result.pairwise_rmsd_matrix is None
    assert isinstance(result.metadata, MappingProxyType)
    assert result.model_dump()["metadata"]["atom_mapping_policy"] == result.atom_mapping_policy
    assert result.model_dump()["metadata"]["conformer_id_order"] == "caller_supplied_unique_input"

    exact_small = result.summaries[0]
    relaxed = result.summaries[1]

    assert exact_small.threshold == pytest.approx(0.10)
    assert exact_small.unique_conformers == 2
    assert exact_small.cluster_count == 2
    assert exact_small.cluster_sizes == (2, 2)
    assert exact_small.cluster_representative_ids == (3, 1)
    assert exact_small.largest_cluster_fraction == pytest.approx(0.5)
    assert exact_small.coverage_growth == (1, 2, 2, 2)

    assert relaxed.threshold == pytest.approx(0.20)
    assert relaxed.unique_conformers == 2
    assert relaxed.cluster_count == 2
    assert relaxed.cluster_sizes == (2, 2)
    assert relaxed.cluster_representative_ids == (3, 1)
    assert relaxed.coverage_growth == (1, 2, 2, 2)


def test_exact_mode_preserves_caller_order_for_growth_and_representatives() -> None:
    ensemble = _two_group_ensemble()

    grouped = analyze_conformer_coverage(
        ensemble,
        [0, 1, 2, 3],
        [0.10],
        include_pairwise_matrix=True,
    )
    interleaved = analyze_conformer_coverage(
        ensemble,
        [1, 2, 0, 3],
        [0.10],
        include_pairwise_matrix=True,
    )

    grouped_summary = grouped.summaries[0]
    interleaved_summary = interleaved.summaries[0]

    assert grouped.conformer_ids == (0, 1, 2, 3)
    assert interleaved.conformer_ids == (1, 2, 0, 3)
    assert grouped_summary.cluster_count == interleaved_summary.cluster_count == 2
    assert grouped_summary.cluster_sizes == interleaved_summary.cluster_sizes == (2, 2)
    assert grouped_summary.cluster_representative_ids == (0, 2)
    assert interleaved_summary.cluster_representative_ids == (1, 2)
    assert grouped_summary.coverage_growth == (1, 1, 2, 2)
    assert interleaved_summary.coverage_growth == (1, 2, 2, 2)
    assert grouped.pairwise_rmsd_matrix is not None
    assert interleaved.pairwise_rmsd_matrix is not None
    assert sorted(
        {
            round(grouped.pairwise_rmsd_matrix[row][column], 6)
            for row in range(len(grouped.pairwise_rmsd_matrix))
            for column in range(row + 1, len(grouped.pairwise_rmsd_matrix))
        }
    ) == sorted(
        {
            round(interleaved.pairwise_rmsd_matrix[row][column], 6)
            for row in range(len(interleaved.pairwise_rmsd_matrix))
            for column in range(row + 1, len(interleaved.pairwise_rmsd_matrix))
        }
    )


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

    assert first.conformer_ids == (1, 0)
    assert second.conformer_ids == (0, 1)
    assert first.summaries[0].cluster_count == second.summaries[0].cluster_count == 1
    assert first.summaries[0].cluster_sizes == second.summaries[0].cluster_sizes == (2,)
    assert first.summaries[0].cluster_representative_ids == (1,)
    assert second.summaries[0].cluster_representative_ids == (0,)
    assert first.summaries[0].coverage_growth == second.summaries[0].coverage_growth == (1, 1)
    assert first.symmetry_policy == "symmetry_aware_automorphism_search"
    assert first.atom_mapping_policy == "symmetry_aware_heavy_atom_automorphism"
    assert first.model_dump()["metadata"]["symmetry_policy"] == "symmetry_aware_automorphism_search"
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
    assert result.symmetry_policy == "symmetry_not_claimed"
    assert result.atom_mapping_policy == "index_aligned_heavy_atom_mapping"
    assert result.conformer_ids == tuple(range(17, -1, -1))
    assert result.pairwise_rmsd_matrix is None
    assert result.metadata["approximation_seed"] == 19
    assert result.metadata["approximation_sample_strategy"] == "streaming_without_downsampling"
    assert result.model_dump()["metadata"]["atom_mapping_policy"] == (
        "index_aligned_heavy_atom_mapping"
    )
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


def test_conformer_coverage_result_rejects_asymmetric_pairwise_matrix_json() -> None:
    payload = _exact_result_payload()
    pairwise_matrix = cast(list[list[float]], payload["pairwise_rmsd_matrix"])
    pairwise_matrix[0][1] = 0.1
    pairwise_matrix[1][0] = 0.1001

    with pytest.raises(ValueError, match="pairwise_rmsd_matrix must be symmetric"):
        ConformerCoverageResult.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("payload_factory", "max_exact_conformers", "match"),
    [
        (
            _exact_result_payload,
            3,
            "exact results require total_conformers <= metadata.max_exact_conformers",
        ),
        (
            _approximate_result_payload,
            4,
            "approximate results require total_conformers > metadata.max_exact_conformers",
        ),
    ],
)
def test_conformer_coverage_result_rejects_inconsistent_guard_boundary(
    payload_factory: Any,
    max_exact_conformers: int,
    match: str,
) -> None:
    payload = payload_factory()
    cast(dict[str, object], payload["metadata"])["max_exact_conformers"] = max_exact_conformers

    with pytest.raises(ValueError, match=match):
        ConformerCoverageResult.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("payload_factory", "mutator", "match"),
    [
        (
            _exact_result_payload,
            lambda payload: payload.__setitem__("approximate", True),
            "approximate results must use method='approximate_streaming_leader'",
        ),
        (
            _exact_result_payload,
            lambda payload: payload.__setitem__(
                "atom_mapping_policy",
                "index_aligned_heavy_atom_mapping",
            ),
            "exact results must use atom_mapping_policy='symmetry_aware_heavy_atom_automorphism'",
        ),
        (
            _exact_result_payload,
            lambda payload: cast(dict[str, object], payload["metadata"]).__setitem__(
                "distance_kernel",
                "rdkit.Chem.rdMolAlign.GetAlignmentTransform",
            ),
            "metadata must match the exact-result provenance contract",
        ),
        (
            _approximate_result_payload,
            lambda payload: payload.__setitem__("method", "exact_pairwise"),
            "approximate results must use method='approximate_streaming_leader'",
        ),
        (
            _approximate_result_payload,
            lambda payload: payload.__setitem__(
                "symmetry_policy",
                "symmetry_aware_automorphism_search",
            ),
            "approximate results must use symmetry_policy='symmetry_not_claimed'",
        ),
        (
            _approximate_result_payload,
            lambda payload: payload.__setitem__(
                "pairwise_rmsd_matrix",
                cast(list[list[float]], _exact_result_payload()["pairwise_rmsd_matrix"]),
            ),
            "approximate results cannot persist an exact pairwise_rmsd_matrix",
        ),
        (
            _approximate_result_payload,
            lambda payload: cast(dict[str, object], payload["metadata"]).__setitem__(
                "matrix_available",
                True,
            ),
            "metadata must match the approximate-result provenance contract",
        ),
    ],
)
def test_conformer_coverage_result_rejects_contradictory_persisted_provenance(
    payload_factory: Any,
    mutator: Any,
    match: str,
) -> None:
    payload = payload_factory()
    mutator(payload)

    with pytest.raises(ValueError, match=match):
        ConformerCoverageResult.model_validate_json(json.dumps(payload))
