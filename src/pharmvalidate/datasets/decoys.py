from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator

from pharmvalidate.chemistry.descriptors import (
    DESCRIPTOR_DEFINITIONS,
    DescriptorCalculationError,
    MolecularDescriptorValues,
    calculate_descriptors,
)
from pharmvalidate.domain.datasets import DatasetAuditResult, DatasetMappingResult, DatasetRow

from .decoy_models import (
    AUDIT_PROPERTIES,
    FINGERPRINT_DEFINITION,
    MATCH_PROPERTIES,
    DecoyAuditConfig,
    DecoyAuditIssue,
    DecoyAuditIssueCode,
    DecoyAuditIssueSeverity,
    DecoyAuditResult,
    DecoyMethodProvenance,
    DecoySelectionConfig,
    DecoySelectionOutcome,
    DecoySelectionResult,
    DecoySelectionTrace,
    DecoyShortage,
    DistributionSummary,
    PropertyDistributionComparison,
    SelectedDecoy,
)
from .decoy_statistics import compare_distributions


@dataclass(frozen=True)
class _PreparedRecord:
    row: DatasetRow
    molecule_id: str
    canonical: str
    molecule: Chem.Mol
    descriptors: MolecularDescriptorValues


@dataclass(frozen=True)
class _Pair:
    active: _PreparedRecord
    candidate: _PreparedRecord
    deltas: Mapping[str, float]
    distance: float
    source_similarity: float
    maximum_similarity: float


@dataclass(frozen=True)
class _GuardRecord:
    molecule_id: str
    canonical: str
    molecule: Chem.Mol


def audit_decoys(
    actives: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    decoys: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    config: DecoyAuditConfig,
) -> DecoyAuditResult:
    """Audit property balance, exact leakage, and fingerprint similarity."""

    active_rows = _rows(actives)
    decoy_rows = _rows(decoys)
    active_records, active_issues = _prepare_records(active_rows)
    decoy_records, decoy_issues = _prepare_records(decoy_rows)
    active_guard_records = _prepare_guard_records(active_rows)
    issues = [*active_issues, *decoy_issues]

    properties: dict[str, PropertyDistributionComparison] = {}
    imbalanced: list[str] = []
    imbalance_details: dict[str, object] = {}
    for name in AUDIT_PROPERTIES:
        active_values = tuple(record.descriptors.value_for(name) for record in active_records)
        decoy_values = tuple(record.descriptors.value_for(name) for record in decoy_records)
        comparison = compare_distributions(name.value, active_values, decoy_values)
        properties[name.value] = comparison
        asmd_exceeds = (
            comparison.absolute_standardized_mean_difference is not None
            and comparison.absolute_standardized_mean_difference > config.asmd_warning_threshold
        )
        ks_exceeds = comparison.ks_statistic > config.ks_warning_threshold
        if asmd_exceeds or ks_exceeds:
            imbalanced.append(name.value)
            imbalance_details[name.value] = {
                "absolute_standardized_mean_difference": (
                    comparison.absolute_standardized_mean_difference
                ),
                "ks_statistic": comparison.ks_statistic,
            }
    if imbalanced:
        issues.append(
            DecoyAuditIssue(
                code=DecoyAuditIssueCode.DECOY_PROPERTY_IMBALANCE,
                severity=DecoyAuditIssueSeverity.WARNING,
                message=(
                    "Active and decoy property distributions exceed configured effect-size "
                    "thresholds; this is a diagnostic, not a p-value quality decision."
                ),
                properties=tuple(sorted(imbalanced)),
                details=imbalance_details,
            )
        )

    active_by_structure: dict[str, list[_GuardRecord]] = defaultdict(list)
    for record in active_guard_records:
        active_by_structure[record.canonical].append(record)
    generator = _fingerprint_generator(config)
    active_fingerprints = tuple(
        (record, generator.GetFingerprint(record.molecule)) for record in active_guard_records
    )
    for decoy in decoy_records:
        leaked = active_by_structure.get(decoy.canonical, [])
        if leaked:
            issues.append(
                DecoyAuditIssue(
                    code=DecoyAuditIssueCode.ACTIVE_STRUCTURE_LEAKAGE,
                    severity=DecoyAuditIssueSeverity.ERROR,
                    message="A decoy is an exact canonical isomeric structure match to an active.",
                    molecule_ids=(decoy.molecule_id,),
                    source_row_numbers=(decoy.row.source_row_number,),
                    details={"active_ids": sorted(item.molecule_id for item in leaked)},
                )
            )
            continue
        if active_fingerprints:
            fingerprint = generator.GetFingerprint(decoy.molecule)
            similarities = tuple(
                (
                    float(DataStructs.TanimotoSimilarity(fingerprint, active_fp)),
                    active.molecule_id,
                )
                for active, active_fp in active_fingerprints
            )
            maximum, active_id = min(similarities, key=lambda item: (-item[0], item[1]))
            if maximum > config.high_similarity_warning_threshold:
                issues.append(
                    DecoyAuditIssue(
                        code=DecoyAuditIssueCode.HIGH_ACTIVE_DECOY_SIMILARITY,
                        severity=DecoyAuditIssueSeverity.WARNING,
                        message=(
                            "A decoy exceeds the configured similarity threshold to an active."
                        ),
                        molecule_ids=(decoy.molecule_id,),
                        source_row_numbers=(decoy.row.source_row_number,),
                        details={"active_id": active_id, "maximum_similarity": maximum},
                    )
                )

    ordered_issues = tuple(sorted(issues, key=_issue_key))
    error_count = sum(issue.severity is DecoyAuditIssueSeverity.ERROR for issue in ordered_issues)
    warning_count = len(ordered_issues) - error_count
    return DecoyAuditResult(
        active_count=len(active_records),
        decoy_count=len(decoy_records),
        properties=properties,
        issues=ordered_issues,
        error_count=error_count,
        warning_count=warning_count,
        is_valid=error_count == 0,
        provenance=_provenance(config),
    )


def select_decoys(
    actives: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    candidate_pool: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    config: DecoySelectionConfig,
) -> DecoySelectionResult:
    """Select deterministic property-matched decoys from a user-supplied pool."""

    active_rows = _rows(actives)
    pool_rows = _rows(candidate_pool)
    active_records, issues = _prepare_records(active_rows)
    active_guard_records = _prepare_guard_records(active_rows)
    candidates, trace_by_key, candidate_issues = _prepare_candidates(pool_rows)
    issues.extend(candidate_issues)
    active_structures = {item.canonical for item in active_guard_records}
    generator = _fingerprint_generator(config)
    active_fp = {
        item.molecule_id: generator.GetFingerprint(item.molecule) for item in active_records
    }
    active_guard_fp = tuple(
        (item, generator.GetFingerprint(item.molecule)) for item in active_guard_records
    )
    eligible_pairs: list[_Pair] = []

    for candidate in candidates:
        key = _row_key(candidate.row)
        if candidate.canonical in active_structures:
            trace_by_key[key] = _trace(
                candidate,
                DecoySelectionOutcome.EXCLUDED_EXACT_ACTIVE,
            )
            continue
        fingerprint = generator.GetFingerprint(candidate.molecule)
        source_similarities = {
            active.molecule_id: float(
                DataStructs.TanimotoSimilarity(fingerprint, active_fp[active.molecule_id])
            )
            for active in active_records
        }
        guard_similarities = tuple(
            (
                float(DataStructs.TanimotoSimilarity(fingerprint, active_fingerprint)),
                active.molecule_id,
            )
            for active, active_fingerprint in active_guard_fp
        )
        if guard_similarities:
            maximum_similarity, most_similar_id = min(
                guard_similarities,
                key=lambda item: (-item[0], item[1]),
            )
        else:
            most_similar_id = None
            maximum_similarity = 0.0
        if maximum_similarity > config.max_similarity:
            trace_by_key[key] = _trace(
                candidate,
                DecoySelectionOutcome.EXCLUDED_MAX_SIMILARITY,
                maximum_similarity=maximum_similarity,
                most_similar_active_id=most_similar_id,
            )
            continue
        failed_by_active: dict[str, tuple[str, ...]] = {}
        distances: dict[str, float] = {}
        for active in active_records:
            deltas = _descriptor_deltas(active.descriptors, candidate.descriptors)
            failed = _failed_tolerances(deltas, config)
            distance = _property_distance(deltas, config)
            distances[active.molecule_id] = distance
            if failed:
                failed_by_active[active.molecule_id] = failed
                continue
            eligible_pairs.append(
                _Pair(
                    active=active,
                    candidate=candidate,
                    deltas=deltas,
                    distance=distance,
                    source_similarity=source_similarities[active.molecule_id],
                    maximum_similarity=maximum_similarity,
                )
            )
        if not any(pair.candidate is candidate for pair in eligible_pairs):
            best_active = (
                min(distances, key=lambda active_id: (distances[active_id], active_id))
                if distances
                else None
            )
            trace_by_key[key] = _trace(
                candidate,
                DecoySelectionOutcome.EXCLUDED_PROPERTY_TOLERANCE,
                failed_tolerances=failed_by_active.get(best_active, ()) if best_active else (),
                maximum_similarity=maximum_similarity,
                most_similar_active_id=most_similar_id,
                details={"closest_active_id": best_active},
            )

    assignments = _assign_pairs(eligible_pairs, config)
    assigned_by_candidate: dict[str, list[_Pair]] = defaultdict(list)
    for pair in assignments:
        assigned_by_candidate[pair.candidate.molecule_id].append(pair)
    for candidate in candidates:
        key = _row_key(candidate.row)
        if key in trace_by_key:
            continue
        assigned = assigned_by_candidate.get(candidate.molecule_id, [])
        if assigned:
            trace_by_key[key] = _trace(
                candidate,
                DecoySelectionOutcome.SELECTED,
                selected_for_active_ids=tuple(sorted(pair.active.molecule_id for pair in assigned)),
                maximum_similarity=assigned[0].maximum_similarity,
                most_similar_active_id=_most_similar_active(
                    candidate,
                    active_records,
                    generator,
                ),
            )
        else:
            maximum = max(
                (
                    pair.maximum_similarity
                    for pair in eligible_pairs
                    if pair.candidate.molecule_id == candidate.molecule_id
                ),
                default=0.0,
            )
            trace_by_key[key] = _trace(
                candidate,
                DecoySelectionOutcome.EXCLUDED_NOT_SELECTED,
                maximum_similarity=maximum,
            )

    counts = Counter(pair.active.molecule_id for pair in assignments)
    selected = tuple(
        SelectedDecoy(
            source_active_id=pair.active.molecule_id,
            candidate_id=pair.candidate.molecule_id,
            canonical_structure=pair.candidate.canonical,
            descriptor_deltas=pair.deltas,
            source_similarity=pair.source_similarity,
            maximum_similarity=pair.maximum_similarity,
        )
        for pair in sorted(
            assignments,
            key=lambda item: (item.active.molecule_id, item.candidate.molecule_id),
        )
    )
    shortages = tuple(
        DecoyShortage(
            active_id=active.molecule_id,
            requested_count=config.decoys_per_active,
            selected_count=counts[active.molecule_id],
            missing_count=config.decoys_per_active - counts[active.molecule_id],
        )
        for active in active_records
        if counts[active.molecule_id] < config.decoys_per_active
    )
    return DecoySelectionResult(
        active_input_count=len(active_rows),
        candidate_input_count=len(pool_rows),
        selected=selected,
        trace=tuple(trace_by_key[_row_key(row)] for row in pool_rows),
        shortages=shortages,
        issues=tuple(sorted(issues, key=_issue_key)),
        provenance=_provenance(config),
    )


def _assign_pairs(pairs: list[_Pair], config: DecoySelectionConfig) -> list[_Pair]:
    assignments: list[_Pair] = []
    assigned_candidates: set[str] = set()
    assigned_matches: set[tuple[str, str]] = set()
    counts: Counter[str] = Counter()
    ordered_pairs = sorted(
        pairs,
        key=lambda item: (
            item.distance,
            item.maximum_similarity,
            item.active.molecule_id,
            item.candidate.molecule_id,
            item.candidate.canonical,
            item.candidate.row.source_row_number,
        ),
    )
    # Fill one slot for every active before considering its next slot.
    for selection_round in range(config.decoys_per_active):
        for pair in ordered_pairs:
            match_key = (pair.active.molecule_id, pair.candidate.molecule_id)
            if counts[pair.active.molecule_id] != selection_round:
                continue
            if match_key in assigned_matches:
                continue
            if (
                not config.allow_candidate_reuse
                and pair.candidate.molecule_id in assigned_candidates
            ):
                continue
            assignments.append(pair)
            counts[pair.active.molecule_id] += 1
            assigned_candidates.add(pair.candidate.molecule_id)
            assigned_matches.add(match_key)
    return assignments


def _rows(
    dataset: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
) -> tuple[DatasetRow, ...]:
    rows = (
        dataset.rows
        if isinstance(dataset, DatasetAuditResult | DatasetMappingResult)
        else tuple(dataset)
    )
    return tuple(sorted(rows, key=_row_key))


def _row_key(row: DatasetRow) -> tuple[str, str, int]:
    return (row.molecule_id or "", row.structure or "", row.source_row_number)


def _prepare_records(
    rows: tuple[DatasetRow, ...],
) -> tuple[list[_PreparedRecord], list[DecoyAuditIssue]]:
    issues: list[DecoyAuditIssue] = []
    records: list[_PreparedRecord] = []
    id_counts = Counter(row.molecule_id for row in rows if row.molecule_id is not None)
    for row in rows:
        if row.molecule_id is None:
            issues.append(
                _record_issue(
                    row,
                    DecoyAuditIssueCode.MISSING_ID,
                    "A molecule ID is required.",
                )
            )
            continue
        if id_counts[row.molecule_id] > 1:
            issues.append(
                _record_issue(
                    row,
                    DecoyAuditIssueCode.DUPLICATE_ID,
                    "Duplicate molecule IDs are excluded from decoy calculations.",
                    details={"occurrence_count": id_counts[row.molecule_id]},
                )
            )
            continue
        prepared, issue = _prepare_record(row)
        if issue is not None:
            issues.append(issue)
        elif prepared is not None:
            records.append(prepared)
    return records, issues


def _prepare_candidates(
    rows: tuple[DatasetRow, ...],
) -> tuple[
    list[_PreparedRecord],
    dict[tuple[str, str, int], DecoySelectionTrace],
    list[DecoyAuditIssue],
]:
    records, issues = _prepare_records(rows)
    trace: dict[tuple[str, str, int], DecoySelectionTrace] = {}
    issue_by_row = {
        (issue.source_row_numbers[0], issue.molecule_ids[0] if issue.molecule_ids else None): issue
        for issue in issues
        if issue.source_row_numbers
    }
    for row in rows:
        issue = issue_by_row.get((row.source_row_number, row.molecule_id))
        if issue is not None:
            outcome = {
                DecoyAuditIssueCode.MISSING_ID: DecoySelectionOutcome.EXCLUDED_MISSING_ID,
                DecoyAuditIssueCode.DUPLICATE_ID: DecoySelectionOutcome.EXCLUDED_DUPLICATE_ID,
                DecoyAuditIssueCode.INVALID_STRUCTURE: (
                    DecoySelectionOutcome.EXCLUDED_INVALID_STRUCTURE
                ),
                DecoyAuditIssueCode.NON_SINGLE_STRUCTURE: (
                    DecoySelectionOutcome.EXCLUDED_NON_SINGLE_STRUCTURE
                ),
                DecoyAuditIssueCode.DESCRIPTOR_FAILURE: (
                    DecoySelectionOutcome.EXCLUDED_DESCRIPTOR_FAILURE
                ),
            }[issue.code]
            trace[_row_key(row)] = DecoySelectionTrace(
                source_row_number=row.source_row_number,
                candidate_id=row.molecule_id,
                outcome=outcome,
            )
    by_structure: dict[str, list[_PreparedRecord]] = defaultdict(list)
    for record in records:
        by_structure[record.canonical].append(record)
    retained: list[_PreparedRecord] = []
    for _, members in sorted(by_structure.items()):
        ordered = sorted(
            members,
            key=lambda item: (item.molecule_id, item.row.source_row_number),
        )
        retained.append(ordered[0])
        for duplicate in ordered[1:]:
            trace[_row_key(duplicate.row)] = _trace(
                duplicate,
                DecoySelectionOutcome.EXCLUDED_DUPLICATE_STRUCTURE,
                details={"retained_candidate_id": ordered[0].molecule_id},
            )
    return sorted(retained, key=lambda item: item.molecule_id), trace, issues


def _prepare_record(
    row: DatasetRow,
) -> tuple[_PreparedRecord | None, DecoyAuditIssue | None]:
    if row.structure is None:
        return None, _record_issue(
            row,
            DecoyAuditIssueCode.INVALID_STRUCTURE,
            "A structure is required.",
        )
    with rdBase.BlockLogs():
        molecule = Chem.MolFromSmiles(row.structure)
    if molecule is None or molecule.GetNumAtoms() == 0:
        return None, _record_issue(
            row,
            DecoyAuditIssueCode.INVALID_STRUCTURE,
            "The structure is invalid or empty.",
        )
    if len(Chem.GetMolFrags(molecule)) != 1:
        return None, _record_issue(
            row,
            DecoyAuditIssueCode.NON_SINGLE_STRUCTURE,
            "Decoy operations require one molecular fragment.",
        )
    working = Chem.Mol(molecule)
    try:
        descriptors = calculate_descriptors(working).values
    except DescriptorCalculationError as exc:
        return None, _record_issue(
            row,
            DecoyAuditIssueCode.DESCRIPTOR_FAILURE,
            str(exc),
        )
    canonical = Chem.MolToSmiles(working, canonical=True, isomericSmiles=True)
    assert row.molecule_id is not None
    return _PreparedRecord(row, row.molecule_id, canonical, working, descriptors), None


def _prepare_guard_records(rows: tuple[DatasetRow, ...]) -> list[_GuardRecord]:
    records: list[_GuardRecord] = []
    for row in rows:
        if row.structure is None:
            continue
        with rdBase.BlockLogs():
            molecule = Chem.MolFromSmiles(row.structure)
        if molecule is None or molecule.GetNumAtoms() == 0 or len(Chem.GetMolFrags(molecule)) != 1:
            continue
        working = Chem.Mol(molecule)
        records.append(
            _GuardRecord(
                molecule_id=row.molecule_id or f"<row:{row.source_row_number}>",
                canonical=Chem.MolToSmiles(
                    working,
                    canonical=True,
                    isomericSmiles=True,
                ),
                molecule=working,
            )
        )
    return records


def _record_issue(
    row: DatasetRow,
    code: DecoyAuditIssueCode,
    message: str,
    *,
    details: Mapping[str, object] | None = None,
) -> DecoyAuditIssue:
    return DecoyAuditIssue(
        code=code,
        severity=DecoyAuditIssueSeverity.ERROR,
        message=message,
        molecule_ids=(row.molecule_id,) if row.molecule_id is not None else (),
        source_row_numbers=(row.source_row_number,),
        details=details or {},
    )


def _fingerprint_generator(config: DecoyAuditConfig | DecoySelectionConfig):
    return rdFingerprintGenerator.GetMorganGenerator(
        radius=config.fingerprint_radius,
        fpSize=config.fingerprint_size,
        includeChirality=config.include_chirality,
        useBondTypes=True,
        includeRingMembership=True,
    )


def _descriptor_deltas(
    active: MolecularDescriptorValues,
    candidate: MolecularDescriptorValues,
) -> Mapping[str, float]:
    return MappingProxyType(
        {
            name: abs(float(getattr(active, name)) - float(getattr(candidate, name)))
            for name in MATCH_PROPERTIES
        }
    )


def _failed_tolerances(
    deltas: Mapping[str, float],
    config: DecoySelectionConfig,
) -> tuple[str, ...]:
    return tuple(
        name
        for name in MATCH_PROPERTIES
        if deltas[name] > float(getattr(config, f"{name}_tolerance"))
    )


def _property_distance(
    deltas: Mapping[str, float],
    config: DecoySelectionConfig,
) -> float:
    total = 0.0
    for name in MATCH_PROPERTIES:
        tolerance = float(getattr(config, f"{name}_tolerance"))
        total += deltas[name] / tolerance if tolerance > 0 else (0.0 if deltas[name] == 0 else 1e12)
    return total


def _trace(
    candidate: _PreparedRecord,
    outcome: DecoySelectionOutcome,
    *,
    selected_for_active_ids: tuple[str, ...] = (),
    failed_tolerances: tuple[str, ...] = (),
    maximum_similarity: float | None = None,
    most_similar_active_id: str | None = None,
    details: Mapping[str, object] | None = None,
) -> DecoySelectionTrace:
    return DecoySelectionTrace(
        source_row_number=candidate.row.source_row_number,
        candidate_id=candidate.molecule_id,
        canonical_structure=candidate.canonical,
        outcome=outcome,
        selected_for_active_ids=selected_for_active_ids,
        failed_tolerances=failed_tolerances,
        maximum_similarity=maximum_similarity,
        most_similar_active_id=most_similar_active_id,
        details=details or {},
    )


def _most_similar_active(
    candidate: _PreparedRecord,
    actives: list[_PreparedRecord],
    generator: object,
) -> str | None:
    if not actives:
        return None
    candidate_fp = generator.GetFingerprint(candidate.molecule)  # type: ignore[attr-defined]
    similarities = [
        (
            float(
                DataStructs.TanimotoSimilarity(
                    candidate_fp,
                    generator.GetFingerprint(active.molecule),  # type: ignore[attr-defined]
                )
            ),
            active.molecule_id,
        )
        for active in actives
    ]
    return min(similarities, key=lambda item: (-item[0], item[1]))[1]


def _issue_key(issue: DecoyAuditIssue) -> tuple[str, tuple[int, ...], tuple[str, ...]]:
    return (issue.code.value, issue.source_row_numbers, issue.molecule_ids)


def _provenance(
    config: DecoyAuditConfig | DecoySelectionConfig,
) -> DecoyMethodProvenance:
    definitions = {name.value: DESCRIPTOR_DEFINITIONS[name.value] for name in AUDIT_PROPERTIES}
    fingerprint = FINGERPRINT_DEFINITION.format(
        radius=config.fingerprint_radius,
        size=config.fingerprint_size,
        chirality=str(config.include_chirality).lower(),
    )
    return DecoyMethodProvenance(
        config_kind="audit" if isinstance(config, DecoyAuditConfig) else "selection",
        rdkit_version=rdBase.rdkitVersion,
        descriptor_definitions=definitions,
        fingerprint_definition=fingerprint,
        normalized_config=config.model_dump(mode="json"),
    )


__all__ = [
    "DecoyAuditConfig",
    "DecoyAuditIssue",
    "DecoyAuditIssueCode",
    "DecoyAuditIssueSeverity",
    "DecoyAuditResult",
    "DecoyMethodProvenance",
    "DecoySelectionConfig",
    "DecoySelectionOutcome",
    "DecoySelectionResult",
    "DecoySelectionTrace",
    "DecoyShortage",
    "DistributionSummary",
    "PropertyDistributionComparison",
    "SelectedDecoy",
    "audit_decoys",
    "select_decoys",
]
