from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Literal, cast

from pydantic import Field, ValidationInfo, field_serializer, field_validator, model_validator
from rdkit import Chem
from rdkit.Chem import rdMolAlign
from rdkit.Chem.rdchem import Mol

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value

CoverageMethod = Literal["exact_pairwise", "approximate_streaming_leader"]
AtomMappingPolicy = Literal[
    "symmetry_aware_heavy_atom_automorphism",
    "index_aligned_heavy_atom_mapping",
]
SymmetryPolicy = Literal["symmetry_aware_automorphism_search", "symmetry_not_claimed"]

_PAIRWISE_MATRIX_ABS_TOLERANCE = 1e-9


class ConformerCoverageThresholdSummary(FrozenDomainModel):
    threshold: float
    unique_conformers: int
    cluster_count: int
    cluster_sizes: tuple[int, ...]
    cluster_representative_ids: tuple[int, ...]
    largest_cluster_fraction: float
    coverage_growth: tuple[int, ...]

    @field_validator("threshold", "largest_cluster_fraction")
    @classmethod
    def _validate_finite_float(cls, value: float, info: ValidationInfo) -> float:
        if not math.isfinite(value):
            field_name = info.field_name or "value"
            raise ValueError(f"{field_name} must be finite.")
        return float(value)

    @field_validator("unique_conformers", "cluster_count", mode="before")
    @classmethod
    def _validate_non_negative_int(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("count fields must be non-negative integers.")
        return value

    @field_validator(
        "cluster_sizes",
        "cluster_representative_ids",
        "coverage_growth",
        mode="before",
    )
    @classmethod
    def _freeze_integer_tuple(cls, value: object, info: ValidationInfo) -> tuple[int, ...]:
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            field_name = info.field_name or "value"
            raise ValueError(f"{field_name} must be a sequence of integers.")
        normalized: list[int] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int):
                field_name = info.field_name or "value"
                raise ValueError(f"{field_name} must contain only integers.")
            normalized.append(item)
        return tuple(normalized)

    @model_validator(mode="after")
    def _validate_invariants(self) -> ConformerCoverageThresholdSummary:
        if self.threshold <= 0:
            raise ValueError("threshold must be a finite positive number.")

        if not 0.0 <= self.largest_cluster_fraction <= 1.0:
            raise ValueError("largest_cluster_fraction must be between 0 and 1.")

        if self.unique_conformers != self.cluster_count:
            raise ValueError("unique_conformers must match cluster_count.")

        if len(self.cluster_sizes) != self.cluster_count:
            raise ValueError("cluster_sizes length must match cluster_count.")

        if len(self.cluster_representative_ids) != self.cluster_count:
            raise ValueError("cluster_representative_ids length must match cluster_count.")

        if len(set(self.cluster_representative_ids)) != len(self.cluster_representative_ids):
            raise ValueError("cluster_representative_ids must be unique.")

        if any(size <= 0 for size in self.cluster_sizes):
            raise ValueError("cluster_sizes must contain only positive integers.")

        if any(growth <= 0 for growth in self.coverage_growth):
            raise ValueError("coverage_growth must contain only positive integers.")

        total_conformers = sum(self.cluster_sizes)
        if len(self.coverage_growth) != total_conformers:
            raise ValueError("coverage_growth length must match the total conformer count.")

        if total_conformers == 0:
            if self.cluster_count != 0 or self.coverage_growth:
                raise ValueError("empty summaries cannot report clusters or growth.")
            return self

        if self.coverage_growth[-1] != self.cluster_count:
            raise ValueError("coverage_growth must end at cluster_count.")

        previous = 0
        for growth in self.coverage_growth:
            if growth < previous or growth > self.cluster_count:
                raise ValueError("coverage_growth must be monotonic and bounded by cluster_count.")
            previous = growth

        expected_fraction = max(self.cluster_sizes) / total_conformers
        if not math.isclose(
            self.largest_cluster_fraction,
            expected_fraction,
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            raise ValueError("largest_cluster_fraction must match cluster_sizes.")

        return self


class ConformerCoverageResult(FrozenDomainModel):
    total_conformers: int
    conformer_ids: tuple[int, ...]
    thresholds: tuple[float, ...]
    heavy_atom_count: int
    approximate: bool
    method: CoverageMethod
    symmetry_policy: SymmetryPolicy
    atom_selection_policy: Literal["heavy_atoms_only"] = "heavy_atoms_only"
    atom_mapping_policy: AtomMappingPolicy
    summaries: tuple[ConformerCoverageThresholdSummary, ...]
    pairwise_rmsd_matrix: tuple[tuple[float, ...], ...] | None = None
    metadata: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("total_conformers", "heavy_atom_count", mode="before")
    @classmethod
    def _validate_positive_int(cls, value: object, info: ValidationInfo) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            field_name = info.field_name or "value"
            raise ValueError(f"{field_name} must be a positive integer.")
        return value

    @field_validator("conformer_ids", "thresholds", mode="before")
    @classmethod
    def _freeze_scalar_tuple(
        cls,
        value: object,
        info: ValidationInfo,
    ) -> tuple[int, ...] | tuple[float, ...]:
        field_name = info.field_name or "value"
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError(f"{field_name} must be a sequence.")

        if field_name == "conformer_ids":
            normalized_ids: list[int] = []
            for item in value:
                if isinstance(item, bool) or not isinstance(item, int):
                    raise ValueError("conformer_ids must contain only integers.")
                normalized_ids.append(item)
            return tuple(normalized_ids)

        normalized_thresholds: list[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int | float):
                raise ValueError("thresholds must contain only floats.")
            item_float = float(item)
            if not math.isfinite(item_float) or item_float <= 0:
                raise ValueError("thresholds must contain only finite positive numbers.")
            normalized_thresholds.append(item_float)
        return tuple(normalized_thresholds)

    @field_validator("summaries", mode="before")
    @classmethod
    def _freeze_summaries(
        cls,
        value: object,
    ) -> tuple[ConformerCoverageThresholdSummary, ...]:
        if not isinstance(value, Iterable) or isinstance(value, str | bytes | bytearray):
            raise ValueError("summaries must be a sequence of ConformerCoverageThresholdSummary.")
        return tuple(cast(Iterable[ConformerCoverageThresholdSummary], value))

    @field_validator("pairwise_rmsd_matrix", mode="before")
    @classmethod
    def _freeze_pairwise_matrix(
        cls,
        value: object | None,
    ) -> tuple[tuple[float, ...], ...] | None:
        if value is None:
            return None
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("pairwise_rmsd_matrix must be a nested sequence of floats.")
        normalized_rows: list[tuple[float, ...]] = []
        for row in value:
            if not isinstance(row, Sequence) or isinstance(row, str | bytes | bytearray):
                raise ValueError("pairwise_rmsd_matrix must be a nested sequence of floats.")
            normalized_row: list[float] = []
            for item in row:
                if isinstance(item, bool) or not isinstance(item, int | float):
                    raise ValueError("pairwise_rmsd_matrix must contain only floats.")
                item_float = float(item)
                if not math.isfinite(item_float) or item_float < 0:
                    raise ValueError(
                        "pairwise_rmsd_matrix must contain only finite " "non-negative numbers."
                    )
                normalized_row.append(item_float)
            normalized_rows.append(tuple(normalized_row))
        return tuple(normalized_rows)

    @field_validator("metadata", mode="before")
    @classmethod
    def _freeze_metadata(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_validator("metadata", mode="after")
    @classmethod
    def _refreeze_metadata(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @model_validator(mode="after")
    def _validate_invariants(self) -> ConformerCoverageResult:
        if len(self.conformer_ids) != self.total_conformers:
            raise ValueError("conformer_ids length must match total_conformers.")

        if len(set(self.conformer_ids)) != len(self.conformer_ids):
            raise ValueError("conformer_ids must be unique.")

        if tuple(sorted(self.thresholds)) != self.thresholds:
            raise ValueError("thresholds must be sorted in ascending order.")

        if len(set(self.thresholds)) != len(self.thresholds):
            raise ValueError("thresholds must be unique after normalization.")

        if len(self.summaries) != len(self.thresholds):
            raise ValueError("summaries length must match thresholds.")

        for threshold, summary in zip(self.thresholds, self.summaries, strict=True):
            if not math.isclose(threshold, summary.threshold, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("each summary threshold must match the normalized thresholds.")
            if len(summary.coverage_growth) != self.total_conformers:
                raise ValueError("each summary coverage_growth must match total_conformers.")

        if self.approximate:
            _validate_approximate_result_contract(self)
        else:
            _validate_exact_result_contract(self)

        if self.pairwise_rmsd_matrix is not None:
            if len(self.pairwise_rmsd_matrix) != self.total_conformers:
                raise ValueError("pairwise_rmsd_matrix must be square with total_conformers rows.")

            for row_index, row in enumerate(self.pairwise_rmsd_matrix):
                if len(row) != self.total_conformers:
                    raise ValueError(
                        "pairwise_rmsd_matrix must be square with total_conformers columns."
                    )
                if not math.isclose(
                    row[row_index],
                    0.0,
                    rel_tol=0.0,
                    abs_tol=_PAIRWISE_MATRIX_ABS_TOLERANCE,
                ):
                    raise ValueError("pairwise_rmsd_matrix diagonal must be zero.")
                for column_index in range(row_index + 1, self.total_conformers):
                    if not math.isclose(
                        row[column_index],
                        self.pairwise_rmsd_matrix[column_index][row_index],
                        rel_tol=0.0,
                        abs_tol=_PAIRWISE_MATRIX_ABS_TOLERANCE,
                    ):
                        raise ValueError("pairwise_rmsd_matrix must be symmetric within tolerance.")

        _validate_metadata_contract(self)

        return self


def _validate_exact_result_contract(result: ConformerCoverageResult) -> None:
    if result.method != "exact_pairwise":
        raise ValueError("exact results must use method='exact_pairwise'.")
    if result.symmetry_policy != "symmetry_aware_automorphism_search":
        raise ValueError(
            "exact results must use symmetry_policy='symmetry_aware_automorphism_search'."
        )
    if result.atom_mapping_policy != "symmetry_aware_heavy_atom_automorphism":
        raise ValueError(
            "exact results must use atom_mapping_policy="
            "'symmetry_aware_heavy_atom_automorphism'."
        )


def _validate_approximate_result_contract(result: ConformerCoverageResult) -> None:
    if result.method != "approximate_streaming_leader":
        raise ValueError("approximate results must use method='approximate_streaming_leader'.")
    if result.symmetry_policy != "symmetry_not_claimed":
        raise ValueError("approximate results must use symmetry_policy='symmetry_not_claimed'.")
    if result.atom_mapping_policy != "index_aligned_heavy_atom_mapping":
        raise ValueError(
            "approximate results must use atom_mapping_policy="
            "'index_aligned_heavy_atom_mapping'."
        )
    if result.pairwise_rmsd_matrix is not None:
        raise ValueError("approximate results cannot persist an exact pairwise_rmsd_matrix.")


def _validate_metadata_contract(result: ConformerCoverageResult) -> None:
    include_pairwise_matrix = _require_metadata_bool(
        result.metadata,
        "include_pairwise_matrix",
    )
    max_exact_conformers = _require_metadata_positive_int(
        result.metadata,
        "max_exact_conformers",
    )

    if result.approximate:
        if result.total_conformers <= max_exact_conformers:
            raise ValueError(
                "approximate results require total_conformers > metadata.max_exact_conformers."
            )
    elif result.total_conformers > max_exact_conformers:
        raise ValueError("exact results require total_conformers <= metadata.max_exact_conformers.")

    if result.approximate:
        approximation_seed = _require_metadata_int(result.metadata, "approximation_seed")
        expected_metadata = _approximate_metadata(
            total_conformers=result.total_conformers,
            threshold_count=len(result.thresholds),
            max_exact_conformers=max_exact_conformers,
            approximation_seed=approximation_seed,
            include_pairwise_matrix=include_pairwise_matrix,
            method=result.method,
            symmetry_policy=result.symmetry_policy,
            atom_mapping_policy=result.atom_mapping_policy,
        )
        if set(result.metadata) != set(expected_metadata):
            raise ValueError("metadata must match the approximate-result provenance contract.")
        if dict(result.metadata) != dict(expected_metadata):
            raise ValueError("metadata must match the approximate-result provenance contract.")
        return

    expected_metadata = _exact_metadata(
        total_conformers=result.total_conformers,
        threshold_count=len(result.thresholds),
        max_exact_conformers=max_exact_conformers,
        include_pairwise_matrix=result.pairwise_rmsd_matrix is not None,
        method=result.method,
        symmetry_policy=result.symmetry_policy,
        atom_mapping_policy=result.atom_mapping_policy,
    )
    if set(result.metadata) != set(expected_metadata):
        raise ValueError("metadata must match the exact-result provenance contract.")
    if dict(result.metadata) != dict(expected_metadata):
        raise ValueError("metadata must match the exact-result provenance contract.")


def _require_metadata_bool(metadata: Mapping[str, object], key: str) -> bool:
    value = metadata.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"metadata field {key!r} must be a boolean.")
    return value


def _require_metadata_int(metadata: Mapping[str, object], key: str) -> int:
    value = metadata.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"metadata field {key!r} must be an integer.")
    return value


def _require_metadata_positive_int(metadata: Mapping[str, object], key: str) -> int:
    value = _require_metadata_int(metadata, key)
    if value <= 0:
        raise ValueError(f"metadata field {key!r} must be a positive integer.")
    return value


def analyze_conformer_coverage(
    molecule: Mol,
    conformer_ids: Sequence[int],
    thresholds: Sequence[float],
    *,
    include_pairwise_matrix: bool = False,
    max_exact_conformers: int = 256,
    approximation_seed: int = 0,
) -> ConformerCoverageResult:
    working_molecule = _validate_input_molecule(molecule)
    normalized_ids = _normalize_conformer_ids(working_molecule, conformer_ids)
    normalized_thresholds = _normalize_thresholds(thresholds)
    normalized_max_exact_conformers = _normalize_max_exact_conformers(max_exact_conformers)
    selected_heavy_ensemble = _selected_heavy_atom_ensemble(working_molecule, normalized_ids)
    heavy_atom_count = selected_heavy_ensemble.GetNumAtoms()

    if heavy_atom_count == 0:
        raise ValueError("analyze_conformer_coverage requires at least one non-hydrogen atom.")

    if selected_heavy_ensemble.GetNumConformers() != len(normalized_ids):
        raise ValueError("molecule topology is inconsistent across the selected conformers.")

    approximate = len(normalized_ids) > normalized_max_exact_conformers
    if approximate:
        atom_mapping_policy: AtomMappingPolicy = "index_aligned_heavy_atom_mapping"
        summaries = tuple(
            _streaming_leader_summary(
                selected_heavy_ensemble,
                normalized_ids,
                threshold,
            )
            for threshold in normalized_thresholds
        )
        pairwise_rmsd_matrix = None
        method: CoverageMethod = "approximate_streaming_leader"
        symmetry_policy: SymmetryPolicy = "symmetry_not_claimed"
        metadata = _approximate_metadata(
            total_conformers=len(normalized_ids),
            threshold_count=len(normalized_thresholds),
            max_exact_conformers=normalized_max_exact_conformers,
            approximation_seed=approximation_seed,
            include_pairwise_matrix=include_pairwise_matrix,
            method=method,
            symmetry_policy=symmetry_policy,
            atom_mapping_policy=atom_mapping_policy,
        )
    else:
        atom_mapping_policy = "symmetry_aware_heavy_atom_automorphism"
        pairwise_matrix_data = _pairwise_distance_matrix(selected_heavy_ensemble, normalized_ids)
        summaries = tuple(
            _matrix_cluster_summary(
                normalized_ids,
                pairwise_matrix_data,
                threshold,
            )
            for threshold in normalized_thresholds
        )
        pairwise_rmsd_matrix = (
            _freeze_matrix(pairwise_matrix_data) if include_pairwise_matrix else None
        )
        method = "exact_pairwise"
        symmetry_policy = "symmetry_aware_automorphism_search"
        metadata = _exact_metadata(
            total_conformers=len(normalized_ids),
            threshold_count=len(normalized_thresholds),
            max_exact_conformers=normalized_max_exact_conformers,
            include_pairwise_matrix=include_pairwise_matrix,
            method=method,
            symmetry_policy=symmetry_policy,
            atom_mapping_policy=atom_mapping_policy,
        )

    return ConformerCoverageResult(
        total_conformers=len(normalized_ids),
        conformer_ids=normalized_ids,
        thresholds=normalized_thresholds,
        heavy_atom_count=heavy_atom_count,
        approximate=approximate,
        method=method,
        symmetry_policy=symmetry_policy,
        atom_selection_policy="heavy_atoms_only",
        atom_mapping_policy=atom_mapping_policy,
        summaries=summaries,
        pairwise_rmsd_matrix=pairwise_rmsd_matrix,
        metadata=metadata,
    )


def _validate_input_molecule(molecule: Mol) -> Mol:
    if molecule is None or molecule.GetNumAtoms() == 0:
        raise ValueError("analyze_conformer_coverage requires a non-empty RDKit molecule.")
    return Chem.Mol(molecule)


def _normalize_conformer_ids(molecule: Mol, conformer_ids: Sequence[int]) -> tuple[int, ...]:
    if not isinstance(conformer_ids, Sequence) or isinstance(
        conformer_ids,
        str | bytes | bytearray,
    ):
        raise ValueError("conformer_ids must be a sequence of integers.")

    normalized_ids: list[int] = []
    for conformer_id in conformer_ids:
        if isinstance(conformer_id, bool) or not isinstance(conformer_id, int):
            raise ValueError("conformer_ids must contain only integers.")
        normalized_ids.append(conformer_id)

    if not normalized_ids:
        raise ValueError("conformer_ids must contain at least one conformer identifier.")

    if len(set(normalized_ids)) != len(normalized_ids):
        raise ValueError("conformer_ids must be unique.")

    for conformer_id in normalized_ids:
        try:
            molecule.GetConformer(conformer_id)
        except ValueError as exc:
            raise ValueError(f"conformer_id {conformer_id} was not found in the molecule.") from exc

    return tuple(normalized_ids)


def _normalize_thresholds(thresholds: Sequence[float]) -> tuple[float, ...]:
    if not isinstance(thresholds, Sequence) or isinstance(thresholds, str | bytes | bytearray):
        raise ValueError("thresholds must be a sequence of finite positive numbers.")

    normalized: list[float] = []
    for threshold in thresholds:
        if isinstance(threshold, bool) or not isinstance(threshold, int | float):
            raise ValueError("thresholds must contain only finite positive numbers.")
        threshold_float = float(threshold)
        if not math.isfinite(threshold_float) or threshold_float <= 0:
            raise ValueError("thresholds must contain only finite positive numbers.")
        normalized.append(threshold_float)

    if not normalized:
        raise ValueError("thresholds must contain at least one RMSD threshold.")

    return tuple(sorted(set(normalized)))


def _normalize_max_exact_conformers(max_exact_conformers: int) -> int:
    if (
        isinstance(max_exact_conformers, bool)
        or not isinstance(max_exact_conformers, int)
        or max_exact_conformers <= 0
    ):
        raise ValueError("max_exact_conformers must be a positive integer.")
    return max_exact_conformers


def _selected_heavy_atom_ensemble(molecule: Mol, conformer_ids: Sequence[int]) -> Mol:
    selected_ensemble = _copy_with_selected_conformers(molecule, conformer_ids)
    heavy_atom_ensemble = Chem.RemoveHs(selected_ensemble)
    for conformer, conformer_id in zip(
        heavy_atom_ensemble.GetConformers(),
        conformer_ids,
        strict=True,
    ):
        conformer.SetId(conformer_id)
    return heavy_atom_ensemble


def _copy_with_selected_conformers(molecule: Mol, selected_ids: Sequence[int]) -> Mol:
    output_molecule = Chem.Mol(molecule)
    output_molecule.RemoveAllConformers()
    for conformer_id in selected_ids:
        conformer = molecule.GetConformer(conformer_id)
        output_molecule.AddConformer(Chem.Conformer(conformer), assignId=False)
    return output_molecule


def _pairwise_distance_matrix(
    heavy_atom_ensemble: Mol,
    conformer_ids: Sequence[int],
) -> list[list[float]]:
    matrix = [[0.0 for _ in range(len(conformer_ids))] for _ in range(len(conformer_ids))]
    for row_index in range(len(conformer_ids)):
        for column_index in range(row_index + 1, len(conformer_ids)):
            distance = _symmetry_aware_heavy_atom_rmsd(
                heavy_atom_ensemble,
                conformer_ids[row_index],
                conformer_ids[column_index],
            )
            matrix[row_index][column_index] = distance
            matrix[column_index][row_index] = distance
    return matrix


def _symmetry_aware_heavy_atom_rmsd(
    heavy_atom_ensemble: Mol,
    probe_conformer_id: int,
    reference_conformer_id: int,
) -> float:
    probe_copy = Chem.Mol(heavy_atom_ensemble)
    return float(
        rdMolAlign.GetBestRMS(
            probe_copy,
            heavy_atom_ensemble,
            prbId=probe_conformer_id,
            refId=reference_conformer_id,
            numThreads=1,
        )
    )


def _streaming_leader_summary(
    heavy_atom_ensemble: Mol,
    conformer_ids: Sequence[int],
    threshold: float,
) -> ConformerCoverageThresholdSummary:
    atom_map = tuple(
        (atom_index, atom_index) for atom_index in range(heavy_atom_ensemble.GetNumAtoms())
    )
    leader_ids: list[int] = []
    cluster_sizes: list[int] = []
    coverage_growth: list[int] = []

    for conformer_id in conformer_ids:
        assigned_cluster_index: int | None = None
        for cluster_index, leader_id in enumerate(leader_ids):
            distance = _index_aligned_heavy_atom_rmsd(
                heavy_atom_ensemble,
                conformer_id,
                leader_id,
                atom_map,
            )
            if distance <= threshold:
                assigned_cluster_index = cluster_index
                break

        if assigned_cluster_index is None:
            leader_ids.append(conformer_id)
            cluster_sizes.append(1)
        else:
            cluster_sizes[assigned_cluster_index] += 1

        coverage_growth.append(len(leader_ids))

    return _build_summary(
        threshold=threshold,
        leader_ids=leader_ids,
        cluster_sizes=cluster_sizes,
        coverage_growth=coverage_growth,
    )


def _index_aligned_heavy_atom_rmsd(
    heavy_atom_ensemble: Mol,
    probe_conformer_id: int,
    reference_conformer_id: int,
    atom_map: Sequence[tuple[int, int]] | None = None,
) -> float:
    resolved_atom_map = atom_map
    if resolved_atom_map is None:
        resolved_atom_map = tuple(
            (atom_index, atom_index) for atom_index in range(heavy_atom_ensemble.GetNumAtoms())
        )

    probe_copy = Chem.Mol(heavy_atom_ensemble)
    rmsd, _ = rdMolAlign.GetAlignmentTransform(
        probe_copy,
        heavy_atom_ensemble,
        prbCid=probe_conformer_id,
        refCid=reference_conformer_id,
        atomMap=list(resolved_atom_map),
    )
    return float(rmsd)


def _matrix_cluster_summary(
    conformer_ids: Sequence[int],
    pairwise_matrix: Sequence[Sequence[float]],
    threshold: float,
) -> ConformerCoverageThresholdSummary:
    leader_indices: list[int] = []
    cluster_sizes: list[int] = []
    coverage_growth: list[int] = []

    for candidate_index, _candidate_id in enumerate(conformer_ids):
        assigned_cluster_index: int | None = None
        for cluster_index, leader_index in enumerate(leader_indices):
            if pairwise_matrix[candidate_index][leader_index] <= threshold:
                assigned_cluster_index = cluster_index
                break

        if assigned_cluster_index is None:
            leader_indices.append(candidate_index)
            cluster_sizes.append(1)
        else:
            cluster_sizes[assigned_cluster_index] += 1

        coverage_growth.append(len(leader_indices))

    leader_ids = [conformer_ids[leader_index] for leader_index in leader_indices]
    return _build_summary(
        threshold=threshold,
        leader_ids=leader_ids,
        cluster_sizes=cluster_sizes,
        coverage_growth=coverage_growth,
    )


def _build_summary(
    *,
    threshold: float,
    leader_ids: Sequence[int],
    cluster_sizes: Sequence[int],
    coverage_growth: Sequence[int],
) -> ConformerCoverageThresholdSummary:
    total_conformers = sum(cluster_sizes)
    largest_cluster_fraction = max(cluster_sizes) / total_conformers
    return ConformerCoverageThresholdSummary(
        threshold=threshold,
        unique_conformers=len(leader_ids),
        cluster_count=len(leader_ids),
        cluster_sizes=tuple(cluster_sizes),
        cluster_representative_ids=tuple(leader_ids),
        largest_cluster_fraction=largest_cluster_fraction,
        coverage_growth=tuple(coverage_growth),
    )


def _freeze_matrix(pairwise_matrix: Sequence[Sequence[float]]) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(float(item) for item in row) for row in pairwise_matrix)


def _exact_metadata(
    *,
    total_conformers: int,
    threshold_count: int,
    max_exact_conformers: int,
    include_pairwise_matrix: bool,
    method: CoverageMethod,
    symmetry_policy: SymmetryPolicy,
    atom_mapping_policy: AtomMappingPolicy,
) -> Mapping[str, object]:
    return MappingProxyType(
        {
            "atom_mapping_policy": atom_mapping_policy,
            "conformer_id_order": "caller_supplied_unique_input",
            "distance_kernel": "rdkit.Chem.rdMolAlign.GetBestRMS",
            "distance_scope": "heavy_atoms_only",
            "include_pairwise_matrix": include_pairwise_matrix,
            "matrix_available": include_pairwise_matrix,
            "max_exact_conformers": max_exact_conformers,
            "method": method,
            "symmetry_policy": symmetry_policy,
            "threshold_count": threshold_count,
            "total_conformers": total_conformers,
        }
    )


def _approximate_metadata(
    *,
    total_conformers: int,
    threshold_count: int,
    max_exact_conformers: int,
    approximation_seed: int,
    include_pairwise_matrix: bool,
    method: CoverageMethod,
    symmetry_policy: SymmetryPolicy,
    atom_mapping_policy: AtomMappingPolicy,
) -> Mapping[str, object]:
    return MappingProxyType(
        {
            "approximation_method": "streaming_leader_clustering",
            "approximation_provenance": "triggered_by_max_exact_conformers_guard",
            "approximation_sample_strategy": "streaming_without_downsampling",
            "approximation_seed": approximation_seed,
            "atom_mapping_policy": atom_mapping_policy,
            "conformer_id_order": "caller_supplied_unique_input",
            "distance_kernel": "rdkit.Chem.rdMolAlign.GetAlignmentTransform",
            "distance_scope": "heavy_atoms_only",
            "include_pairwise_matrix": include_pairwise_matrix,
            "matrix_available": False,
            "max_exact_conformers": max_exact_conformers,
            "method": method,
            "symmetry_policy": symmetry_policy,
            "threshold_count": threshold_count,
            "total_conformers": total_conformers,
        }
    )


__all__ = [
    "ConformerCoverageResult",
    "ConformerCoverageThresholdSummary",
    "analyze_conformer_coverage",
]
