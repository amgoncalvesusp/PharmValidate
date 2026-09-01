from __future__ import annotations

import math
from copy import deepcopy

import pytest
from pydantic import ValidationError
from rdkit import rdBase

from pharmvalidate.datasets.decoy_statistics import compare_distributions
from pharmvalidate.datasets.decoys import (
    DecoyAuditConfig,
    DecoyAuditIssueCode,
    DecoyAuditResult,
    DecoySelectionConfig,
    DecoySelectionOutcome,
    DecoySelectionResult,
    audit_decoys,
    select_decoys,
)
from pharmvalidate.domain.datasets import DatasetClass, DatasetRow


def _row(
    molecule_id: str | None,
    structure: str | None,
    *,
    row_number: int,
    dataset_class: DatasetClass,
) -> DatasetRow:
    return DatasetRow(
        source_row_number=row_number,
        molecule_id=molecule_id,
        experimental_class=dataset_class,
        structure=structure,
    )


def _active(molecule_id: str | None, structure: str | None, row: int) -> DatasetRow:
    return _row(molecule_id, structure, row_number=row, dataset_class=DatasetClass.ACTIVE)


def _decoy(molecule_id: str | None, structure: str | None, row: int) -> DatasetRow:
    return _row(molecule_id, structure, row_number=row, dataset_class=DatasetClass.DECOY)


def test_biased_decoys_report_descriptive_statistics_and_finite_distribution_effects() -> None:
    actives = (
        _active("a1", "CCO", 2),
        _active("a2", "CCN", 3),
        _active("a3", "CCC", 4),
    )
    decoys = (
        _decoy("d1", "CCCCCCCCCCCC", 10),
        _decoy("d2", "CCCCCCCCCCCN", 11),
        _decoy("d3", "CCCCCCCCCCCO", 12),
    )

    result = audit_decoys(actives, decoys, DecoyAuditConfig())

    imbalance = [
        issue
        for issue in result.issues
        if issue.code is DecoyAuditIssueCode.DECOY_PROPERTY_IMBALANCE
    ]
    assert imbalance
    assert "molecular_weight" in {
        property_name for issue in imbalance for property_name in issue.properties
    }
    comparison = result.properties["molecular_weight"]
    assert comparison.active.n == 3
    assert comparison.active.sample_sd is not None
    assert comparison.active.minimum is not None
    assert comparison.active.q1 is not None
    assert comparison.active.median is not None
    assert comparison.active.q3 is not None
    assert comparison.active.maximum is not None
    assert comparison.active.minimum <= comparison.active.q1 <= comparison.active.median
    assert comparison.active.median <= comparison.active.q3 <= comparison.active.maximum
    assert comparison.absolute_standardized_mean_difference is not None
    assert math.isfinite(comparison.absolute_standardized_mean_difference)
    assert 0.0 <= comparison.ks_statistic <= 1.0
    assert comparison.interpretation
    assert result.provenance.rdkit_version == rdBase.rdkitVersion
    assert result.provenance.asmd_definition == (
        "absolute difference in means divided by sqrt(((n_active-1)*s_active^2+"
        "(n_decoy-1)*s_decoy^2)/(n_active+n_decoy-2)); undefined when either n<2; "
        "zero for equal zero-variance means; undefined for unequal zero-variance means"
    )
    assert "Strict" in result.provenance.descriptor_definitions["rotatable_bonds"]


def test_balanced_control_and_configurable_thresholds_do_not_warn() -> None:
    result = audit_decoys(
        (_active("a1", "CCO", 2), _active("a2", "CCN", 3)),
        (_decoy("d1", "COC", 4), _decoy("d2", "CNC", 5)),
        DecoyAuditConfig(asmd_warning_threshold=10.0, ks_warning_threshold=1.0),
    )
    assert not any(
        issue.code is DecoyAuditIssueCode.DECOY_PROPERTY_IMBALANCE for issue in result.issues
    )


def test_constant_and_small_samples_have_documented_zero_variance_policy() -> None:
    same = audit_decoys(
        (_active("a", "C", 2),),
        (_decoy("d", "[He]", 3),),
        DecoyAuditConfig(),
    ).properties["formal_charge"]
    assert same.active.sample_sd is None
    assert same.decoy.sample_sd is None
    assert same.absolute_standardized_mean_difference is None
    assert "single-observation" in same.interpretation

    separated = audit_decoys(
        (_active("a", "C", 2),),
        (_decoy("d", "[Na+]", 3),),
        DecoyAuditConfig(),
    ).properties["formal_charge"]
    assert separated.absolute_standardized_mean_difference is None
    assert separated.ks_statistic == 1.0
    assert "undefined" in separated.interpretation


def test_asmd_uses_weighted_pooled_sample_variance_and_requires_two_per_group() -> None:
    unequal_n = compare_distributions(
        "oracle",
        (0.0, 2.0),
        (2.0, 4.0, 6.0, 8.0),
    )
    assert unequal_n.absolute_standardized_mean_difference == pytest.approx(
        4.0 / math.sqrt(5.5), abs=1e-12
    )
    assert (
        compare_distributions("singleton", (0.0,), (2.0, 4.0)).absolute_standardized_mean_difference
        is None
    )
    assert (
        compare_distributions(
            "constant", (1.0, 1.0), (1.0, 1.0)
        ).absolute_standardized_mean_difference
        == 0.0
    )
    assert (
        compare_distributions(
            "constant", (1.0, 1.0), (2.0, 2.0)
        ).absolute_standardized_mean_difference
        is None
    )


def test_audit_threshold_uses_corrected_weighted_asmd() -> None:
    result = audit_decoys(
        (_active("a1", "C", 2), _active("a2", "CC", 3)),
        (
            _decoy("d1", "CCC", 10),
            _decoy("d2", "CCCC", 11),
            _decoy("d3", "CCCCC", 12),
            _decoy("d4", "CCCCCC", 13),
        ),
        DecoyAuditConfig(asmd_warning_threshold=2.7, ks_warning_threshold=1.0),
    )
    assert result.properties[
        "molecular_weight"
    ].absolute_standardized_mean_difference == pytest.approx(2.558408596267324, abs=1e-12)
    assert not any(
        issue.code is DecoyAuditIssueCode.DECOY_PROPERTY_IMBALANCE for issue in result.issues
    )


def test_audit_reports_exact_active_leakage_separately_from_high_similarity() -> None:
    result = audit_decoys(
        (_active("a1", "CCO", 2), _active("a2", "CCCO", 3)),
        (_decoy("leak", "OCC", 10), _decoy("similar", "CCCCO", 11)),
        DecoyAuditConfig(high_similarity_warning_threshold=0.5),
    )
    assert any(
        issue.code is DecoyAuditIssueCode.ACTIVE_STRUCTURE_LEAKAGE
        and issue.severity.value == "error"
        and issue.molecule_ids == ("leak",)
        for issue in result.issues
    )
    assert any(
        issue.code is DecoyAuditIssueCode.HIGH_ACTIVE_DECOY_SIMILARITY
        and issue.severity.value == "warning"
        and "similar" in issue.molecule_ids
        for issue in result.issues
    )
    assert not result.is_valid


@pytest.mark.parametrize(
    ("candidate", "config_field"),
    [
        ("CC", "hba_tolerance"),
        ("COC", "hbd_tolerance"),
        ("CCCCCCCC", "molecular_weight_tolerance"),
        ("CCCCCC", "rotatable_bonds_tolerance"),
        ("CCCCCC", "clogp_tolerance"),
    ],
)
def test_each_selection_tolerance_is_enforced(candidate: str, config_field: str) -> None:
    permissive = {
        "hba_tolerance": 100,
        "hbd_tolerance": 100,
        "molecular_weight_tolerance": 1000.0,
        "rotatable_bonds_tolerance": 100,
        "clogp_tolerance": 100.0,
        "max_similarity": 1.0,
    }
    permissive[config_field] = 0
    result = select_decoys(
        (_active("active", "CCO", 2),),
        (_decoy("candidate", candidate, 10),),
        DecoySelectionConfig(**permissive),
    )
    trace = result.trace[0]
    assert trace.outcome is DecoySelectionOutcome.EXCLUDED_PROPERTY_TOLERANCE
    assert config_field.removesuffix("_tolerance") in trace.failed_tolerances


def test_selection_similarity_guard_uses_full_active_set() -> None:
    result = select_decoys(
        (_active("source", "CCO", 2), _active("guard", "CCCO", 3)),
        (_decoy("candidate", "CCCCO", 10),),
        DecoySelectionConfig(
            hba_tolerance=10,
            hbd_tolerance=10,
            molecular_weight_tolerance=1000,
            rotatable_bonds_tolerance=10,
            clogp_tolerance=100,
            max_similarity=0.5,
        ),
    )
    trace = result.trace[0]
    assert trace.outcome is DecoySelectionOutcome.EXCLUDED_MAX_SIMILARITY
    assert trace.maximum_similarity is not None
    assert trace.maximum_similarity > 0.5
    assert trace.most_similar_active_id == "guard"


def test_selection_is_deterministic_unique_traceable_and_reports_shortages() -> None:
    actives = (_active("a-oxygen", "CCO", 2), _active("a-nitrogen", "CCN", 3))
    candidates = (_decoy("d-nitrogen", "CCCN", 11), _decoy("d-oxygen", "CCCO", 10))
    config = DecoySelectionConfig(
        decoys_per_active=2,
        hba_tolerance=1,
        hbd_tolerance=1,
        molecular_weight_tolerance=30,
        rotatable_bonds_tolerance=1,
        clogp_tolerance=1.0,
        max_similarity=0.9,
    )

    forward = select_decoys(actives, candidates, config)
    reverse = select_decoys(tuple(reversed(actives)), tuple(reversed(candidates)), config)

    assert reverse == forward
    assert len(forward.selected) == 2
    assert len({item.candidate_id for item in forward.selected}) == 2
    assert {item.source_active_id for item in forward.selected} == {"a-oxygen", "a-nitrogen"}
    assert all(item.canonical_structure for item in forward.selected)
    assert all(item.descriptor_deltas for item in forward.selected)
    assert all(item.maximum_similarity >= item.source_similarity for item in forward.selected)
    assert len(forward.trace) == len(candidates)
    assert all(item.outcome is DecoySelectionOutcome.SELECTED for item in forward.trace)
    assert {item.active_id: item.missing_count for item in forward.shortages} == {
        "a-nitrogen": 1,
        "a-oxygen": 1,
    }


def test_selection_excludes_leakage_duplicates_invalid_rows_and_never_silently_partials() -> None:
    candidates = (
        _decoy("leak", "OCC", 10),
        _decoy("duplicate", "CCC", 11),
        _decoy("duplicate", "CCN", 12),
        _decoy(None, "CCCC", 13),
        _decoy("invalid", "not smiles", 14),
        _decoy("multi", "CC.O", 15),
    )
    result = select_decoys(
        (_active("active", "CCO", 2),),
        candidates,
        DecoySelectionConfig(decoys_per_active=2, max_similarity=1.0),
    )
    outcomes = {item.source_row_number: item.outcome for item in result.trace}
    assert outcomes == {
        10: DecoySelectionOutcome.EXCLUDED_EXACT_ACTIVE,
        11: DecoySelectionOutcome.EXCLUDED_DUPLICATE_ID,
        12: DecoySelectionOutcome.EXCLUDED_DUPLICATE_ID,
        13: DecoySelectionOutcome.EXCLUDED_MISSING_ID,
        14: DecoySelectionOutcome.EXCLUDED_INVALID_STRUCTURE,
        15: DecoySelectionOutcome.EXCLUDED_NON_SINGLE_STRUCTURE,
    }
    assert result.selected == ()
    assert result.shortages[0].missing_count == 2


def test_selection_default_prevents_reuse_and_duplicate_candidate_structures() -> None:
    result = select_decoys(
        (_active("a1", "CCO", 2), _active("a2", "CCN", 3)),
        (_decoy("d1", "CCC", 10), _decoy("d2", "CCC", 11)),
        DecoySelectionConfig(
            hba_tolerance=10,
            hbd_tolerance=10,
            molecular_weight_tolerance=100,
            rotatable_bonds_tolerance=10,
            clogp_tolerance=10,
            max_similarity=1.0,
        ),
    )
    assert len(result.selected) == 1
    assert result.selected[0].candidate_id == "d1"
    assert {item.outcome for item in result.trace} == {
        DecoySelectionOutcome.SELECTED,
        DecoySelectionOutcome.EXCLUDED_DUPLICATE_STRUCTURE,
    }


def test_explicit_candidate_reuse_is_only_across_distinct_active_matches() -> None:
    result = select_decoys(
        (_active("a1", "CCO", 2), _active("a2", "CCN", 3)),
        (_decoy("candidate", "CCC", 10),),
        DecoySelectionConfig(
            decoys_per_active=2,
            hba_tolerance=10,
            hbd_tolerance=10,
            molecular_weight_tolerance=100,
            rotatable_bonds_tolerance=10,
            clogp_tolerance=10,
            max_similarity=1.0,
            allow_candidate_reuse=True,
        ),
    )
    assert len(result.selected) == 2
    assert {item.source_active_id for item in result.selected} == {"a1", "a2"}
    assert {item.candidate_id for item in result.selected} == {"candidate"}
    assert all(shortage.selected_count == 1 for shortage in result.shortages)


def test_duplicate_active_ids_do_not_disable_full_active_structure_guards() -> None:
    actives = (_active("duplicate", "CCO", 2), _active("duplicate", "CCCO", 3))
    audit = audit_decoys(
        actives,
        (_decoy("leak", "OCC", 10),),
        DecoyAuditConfig(),
    )
    assert any(issue.code is DecoyAuditIssueCode.ACTIVE_STRUCTURE_LEAKAGE for issue in audit.issues)

    selection = select_decoys(
        actives,
        (_decoy("candidate", "CCCCO", 10),),
        DecoySelectionConfig(max_similarity=0.5),
    )
    assert selection.trace[0].outcome is DecoySelectionOutcome.EXCLUDED_MAX_SIMILARITY
    assert selection.trace[0].most_similar_active_id == "duplicate"


def test_decoy_results_are_immutable_json_safe_and_reject_mutated_nonfinite_payloads() -> None:
    audit = audit_decoys(
        (_active("a", "CCO", 2),),
        (_decoy("d", "CCC", 3),),
        DecoyAuditConfig(),
    )
    assert DecoyAuditResult.model_validate_json(audit.model_dump_json()) == audit
    payload = audit.model_dump(mode="json")
    payload["properties"]["clogp"]["ks_statistic"] = math.nan
    with pytest.raises(ValidationError):
        DecoyAuditResult.model_validate(payload)

    selection = select_decoys(
        (_active("a", "CCO", 2),),
        (_decoy("d", "CCC", 3),),
        DecoySelectionConfig(
            hba_tolerance=10,
            hbd_tolerance=10,
            molecular_weight_tolerance=100,
            rotatable_bonds_tolerance=10,
            clogp_tolerance=10,
            max_similarity=1.0,
        ),
    )
    assert DecoySelectionResult.model_validate_json(selection.model_dump_json()) == selection
    original = selection.model_dump(mode="json")
    mutated = deepcopy(original)
    mutated["selected"][0]["source_similarity"] = "0.5"
    with pytest.raises(ValidationError):
        DecoySelectionResult.model_validate(mutated)
    wrong_assignment = deepcopy(original)
    wrong_assignment["selected"][0]["candidate_id"] = "different-candidate"
    with pytest.raises(ValidationError):
        DecoySelectionResult.model_validate(wrong_assignment)
    mutated_config = deepcopy(original)
    mutated_config["provenance"]["normalized_config"]["max_similarity"] = math.inf
    with pytest.raises(ValidationError):
        DecoySelectionResult.model_validate(mutated_config)
    incomplete_config = deepcopy(original)
    del incomplete_config["provenance"]["normalized_config"]["fingerprint_size"]
    with pytest.raises(ValidationError):
        DecoySelectionResult.model_validate(incomplete_config)
    config_payload = selection.provenance.normalized_config
    with pytest.raises(TypeError):
        config_payload["max_similarity"] = 0.0  # type: ignore[index]
