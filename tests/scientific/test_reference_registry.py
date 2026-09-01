from __future__ import annotations

import json
import math
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast
from urllib.parse import urlparse

import pytest
from pydantic import ValidationError

from pharmvalidate.validation.reference_contracts import (
    FROZEN_ORACLE_CATALOG_SHA256,
    canonical_catalog_sha256,
)
from pharmvalidate.validation.reference_registry import (
    METRIC_REGISTRY,
    REQUIRED_METRIC_COVERAGE,
    MetricAvailability,
    MetricDefinition,
    MetricId,
    MetricOracleCatalog,
    list_metrics,
    load_oracle_catalog,
    lookup_metric,
)

REFERENCE_PATH = Path(__file__).parent / "reference_values" / "metrics_reference.json"
DOCS_PATH = Path(__file__).parents[2] / "docs" / "scientific-reference" / "metrics.md"
SECRET_MARKER = "__PHARMVALIDATE_CONFIDENTIAL_7D39A1__"

REQUIRED_TERMS = {
    "ROC curve",
    "ROC-AUC",
    "ROC-AUC 95% CI",
    "PR curve",
    "Average Precision",
    "PR-AUC",
    "TP",
    "TN",
    "FP",
    "FN",
    "Sensitivity",
    "Recall",
    "Specificity",
    "Precision",
    "PPV",
    "NPV",
    "Accuracy",
    "Balanced accuracy",
    "F1",
    "MCC",
    "Youden J",
    "EF1%",
    "EF2%",
    "EF5%",
    "EF10%",
    "BEDROC",
    "Yield of Actives",
    "YA",
    "GH",
    "AAC",
}


def _catalog_payload() -> dict[str, object]:
    return json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))


def _dataset_inputs(payload: dict[str, object], dataset_id: str) -> dict[str, object]:
    return cast(dict[str, object], _dataset_payload(payload, dataset_id)["inputs"])


def _dataset_payload(payload: dict[str, object], dataset_id: str) -> dict[str, object]:
    datasets = payload.get("datasets")
    assert isinstance(datasets, list)
    for item in datasets:
        assert isinstance(item, dict)
        if item.get("id") == dataset_id:
            return cast(dict[str, object], item)
    raise AssertionError(f"Unknown test oracle dataset {dataset_id!r}.")


def _source_payload(payload: dict[str, object], source_id: str) -> dict[str, object]:
    sources = payload.get("sources")
    assert isinstance(sources, list)
    for item in sources:
        assert isinstance(item, dict)
        if item.get("id") == source_id:
            return cast(dict[str, object], item)
    raise AssertionError(f"Unknown test oracle source {source_id!r}.")


def _apply_snapshot_mutation(payload: dict[str, object], mutation: str) -> None:
    if mutation in {"expected", "tolerance"}:
        dataset = _dataset_payload(payload, "classification-threshold-v1")
        field = "expected" if mutation == "expected" else "tolerances"
        values = cast(dict[str, object], dataset[field])
        values[MetricId.MCC.value] = 0.5 if mutation == "expected" else 1e-9
        return
    if mutation == "blocked_reason":
        dataset = _dataset_payload(payload, "aac-blocked-v1")
        blocked = cast(dict[str, object], dataset["blocked_metrics"])
        blocked[MetricId.AAC.value] = "Changed but still nonblank AAC blocked reason."
        return
    if mutation == "auxiliary_expected":
        dataset = _dataset_payload(payload, "ya-gh-cutoff-v1")
        auxiliary = cast(dict[str, object], dataset["auxiliary_expected"])
        auxiliary["recall_at_cutoff"] = 0.5
        return
    if mutation == "notes":
        _dataset_payload(payload, "ranking-core-v1")["notes"] = ["Changed scientific note."]
        return
    raise AssertionError(f"Unknown snapshot mutation {mutation!r}.")


def _insert_secret_marker(payload: dict[str, object], field: str) -> None:
    if field == "notes":
        _dataset_payload(payload, "ranking-core-v1")["notes"] = [SECRET_MARKER]
        return
    if field == "expected":
        dataset = _dataset_payload(payload, "classification-threshold-v1")
        expected = cast(dict[str, object], dataset["expected"])
        expected[MetricId.MCC.value] = SECRET_MARKER
        return
    if field == "source":
        _source_payload(payload, "scikit-learn-1.8.0")["name"] = SECRET_MARKER
        return
    raise AssertionError(f"Unknown secret-marker field {field!r}.")


def _validate_catalog_surface(surface: str, payload: dict[str, object]) -> None:
    if surface == "model_validate":
        MetricOracleCatalog.model_validate(payload)
        return
    if surface == "model_validate_json":
        MetricOracleCatalog.model_validate_json(json.dumps(payload))
        return
    if surface == "constructor":
        cast(Any, MetricOracleCatalog)(**payload)
        return
    if surface == "model_copy":
        catalog = MetricOracleCatalog.model_validate(_catalog_payload())
        catalog.model_copy(update=payload)
        return
    raise AssertionError(f"Unknown validation surface {surface!r}.")


def test_registry_has_stable_versioned_ids_and_complete_required_mapping() -> None:
    assert isinstance(METRIC_REGISTRY, MappingProxyType)
    assert set(METRIC_REGISTRY) == set(MetricId)
    assert set(REQUIRED_METRIC_COVERAGE) == REQUIRED_TERMS
    assert set(REQUIRED_METRIC_COVERAGE.values()) == set(MetricId)
    count_ids = tuple(REQUIRED_METRIC_COVERAGE[name] for name in ("TP", "TN", "FP", "FN"))
    assert count_ids == (
        MetricId.TRUE_POSITIVES,
        MetricId.TRUE_NEGATIVES,
        MetricId.FALSE_POSITIVES,
        MetricId.FALSE_NEGATIVES,
    )
    assert len(set(count_ids)) == 4
    assert tuple(item.id for item in list_metrics()) == tuple(MetricId)

    for metric_id, entry in METRIC_REGISTRY.items():
        assert metric_id.value.startswith("pharmvalidate.metric.")
        assert metric_id.value.endswith(".v1")
        assert entry.id is metric_id
        assert lookup_metric(metric_id) is entry
        assert lookup_metric(metric_id.value) is entry


def test_registry_entries_are_complete_and_unambiguous() -> None:
    seen_names: set[str] = set()
    for entry in list_metrics():
        names = (entry.canonical_name, *entry.aliases)
        normalized = {name.casefold() for name in names}
        assert len(normalized) == len(names)
        assert not seen_names.intersection(normalized)
        seen_names.update(normalized)
        assert entry.input_type.value
        assert entry.direction.value
        assert entry.edge_cases
        assert entry.references
        assert entry.oracle_id
        for reference in entry.references:
            assert reference.doi or reference.url
            if reference.doi:
                assert reference.doi.startswith("10.") and "/" in reference.doi
            if reference.url:
                parsed = urlparse(reference.url)
                assert parsed.scheme == "https" and parsed.netloc

        if entry.availability is MetricAvailability.AVAILABLE:
            assert entry.formula and entry.formula.strip()
            assert entry.symbols
            assert entry.tolerance is not None and math.isfinite(entry.tolerance)
        else:
            assert entry.formula is None
            assert entry.tolerance is None
            assert entry.status_reason


def test_frozen_nomenclature_and_early_recognition_formulas() -> None:
    ap = METRIC_REGISTRY[MetricId.AVERAGE_PRECISION]
    pr_auc = METRIC_REGISTRY[MetricId.PR_AUC_TRAPEZOIDAL]
    assert ap.formula == "AP = sum_n ((R_n - R_{n-1}) * P_n)"
    assert "non-interpolated" in ap.edge_cases
    assert pr_auc.canonical_name == "PR-AUC"
    assert "trapezoidal" in (pr_auc.formula or "").casefold()
    assert set(ap.aliases).isdisjoint(pr_auc.aliases)

    expected_fractions = {
        MetricId.EF_1_PERCENT: 0.01,
        MetricId.EF_2_PERCENT: 0.02,
        MetricId.EF_5_PERCENT: 0.05,
        MetricId.EF_10_PERCENT: 0.10,
    }
    for metric_id, fraction in expected_fractions.items():
        entry = METRIC_REGISTRY[metric_id]
        assert entry.parameters["fraction"] == fraction
        assert entry.parameters["top_k"] == "ceil(f * D)"
        assert entry.formula == "Ht = ceil(f * D); EF_f = (Ha / Ht) / (A / D)"

    ya = METRIC_REGISTRY[MetricId.YIELD_OF_ACTIVES]
    assert ya.formula == "Yield of Actives = Ha / Ht"
    assert "YA" in ya.aliases
    assert "Ha / A" not in (ya.formula or "")

    gh = METRIC_REGISTRY[MetricId.GH_SCORE]
    assert gh.formula == "GH = (Ha / (4 * Ht * A)) * (3 * A + Ht) * (1 - (Ht - Ha) / (D - A))"

    bedroc = METRIC_REGISTRY[MetricId.BEDROC]
    assert bedroc.parameters["alpha_required"] is True
    assert all(component in (bedroc.formula or "") for component in ("RIE", "RIEmax", "RIEmin"))

    aac = METRIC_REGISTRY[MetricId.AAC]
    assert aac.availability is MetricAvailability.BLOCKED
    assert aac.formula is None and aac.tolerance is None
    assert "AAC" in (aac.status_reason or "")
    assert "AUAC" in (aac.status_reason or "")


def test_oracle_catalog_is_schema_versioned_complete_and_source_attributed() -> None:
    catalog = load_oracle_catalog(REFERENCE_PATH)
    assert catalog.schema_version == "1.0.0"
    assert {source.id for source in catalog.sources} == {
        "manual-rational-2026-09-01",
        "manual-delong-2026-09-01",
        "rdkit-2026.03.5",
        "scikit-learn-1.8.0",
    }
    assert all(source.citation and source.url for source in catalog.sources)

    covered: set[MetricId] = set()
    blocked: set[MetricId] = set()
    for dataset in catalog.datasets:
        covered.update(dataset.expected)
        blocked.update(dataset.blocked_metrics)
        assert dataset.source_ids
    assert covered | blocked == set(MetricId)
    assert not covered.intersection(blocked)
    assert blocked == {MetricId.AAC}


def test_oracle_values_freeze_independent_expected_results() -> None:
    catalog = load_oracle_catalog(REFERENCE_PATH)
    datasets = {dataset.id: dataset for dataset in catalog.datasets}

    ranking = datasets["ranking-core-v1"]
    assert ranking.expected[MetricId.AVERAGE_PRECISION] == pytest.approx(5 / 6)
    assert ranking.expected[MetricId.PR_AUC_TRAPEZOIDAL] == pytest.approx(19 / 24)
    assert ranking.expected[MetricId.ROC_AUC] == pytest.approx(0.75)

    classification = datasets["classification-threshold-v1"]
    assert classification.inputs["score_direction"] == "higher_is_better"
    assert classification.expected[MetricId.TRUE_POSITIVES] == 1
    assert classification.expected[MetricId.TRUE_NEGATIVES] == 2
    assert classification.expected[MetricId.FALSE_POSITIVES] == 0
    assert classification.expected[MetricId.FALSE_NEGATIVES] == 1
    expected_mcc = 2 / math.sqrt((1 + 0) * (1 + 1) * (2 + 0) * (2 + 1))
    assert expected_mcc == pytest.approx(1 / math.sqrt(3))
    assert classification.expected[MetricId.MCC] == pytest.approx(expected_mcc, abs=1e-15)

    early = datasets["ya-gh-cutoff-v1"]
    assert early.auxiliary_expected["recall_at_cutoff"] == pytest.approx(2 / 3)
    assert early.auxiliary_expected["ef_at_cutoff"] == pytest.approx(10 / 3)
    assert early.expected[MetricId.YIELD_OF_ACTIVES] == pytest.approx(1.0)
    assert early.expected[MetricId.GH_SCORE] == pytest.approx(11 / 12)

    ef = datasets["ef-fractions-v1"]
    assert ef.expected[MetricId.EF_1_PERCENT] == pytest.approx(20.0)
    assert ef.expected[MetricId.EF_2_PERCENT] == pytest.approx(20.0)
    assert ef.expected[MetricId.EF_5_PERCENT] == pytest.approx(12.0)
    assert ef.expected[MetricId.EF_10_PERCENT] == pytest.approx(8.0)

    bedroc = datasets["bedroc-alpha20-v1"]
    assert bedroc.inputs["alpha"] == pytest.approx(20.0)
    assert bedroc.expected[MetricId.BEDROC] == pytest.approx(
        0.882980342483294,
        abs=1e-12,
    )

    aac = datasets["aac-blocked-v1"]
    assert not aac.expected
    assert MetricId.AAC in aac.blocked_metrics


def test_classification_oracle_counts_and_mcc_are_independently_recomputed() -> None:
    catalog = load_oracle_catalog(REFERENCE_PATH)
    dataset = next(item for item in catalog.datasets if item.id == "classification-threshold-v1")
    labels = cast(tuple[int, ...], dataset.inputs["y_true"])
    scores = cast(tuple[float, ...], dataset.inputs["scores"])
    threshold = cast(float, dataset.inputs["threshold"])
    direction = dataset.inputs["score_direction"]
    predictions = tuple(
        int(score >= threshold) if direction == "higher_is_better" else int(score <= threshold)
        for score in scores
    )
    tp = sum(label == 1 and prediction == 1 for label, prediction in zip(labels, predictions))
    tn = sum(label == 0 and prediction == 0 for label, prediction in zip(labels, predictions))
    fp = sum(label == 0 and prediction == 1 for label, prediction in zip(labels, predictions))
    fn = sum(label == 1 and prediction == 0 for label, prediction in zip(labels, predictions))
    denominator = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    mcc = (tp * tn - fp * fn) / denominator

    assert (tp, tn, fp, fn) == (1, 2, 0, 1)
    assert dataset.expected[MetricId.TRUE_POSITIVES] == tp
    assert dataset.expected[MetricId.TRUE_NEGATIVES] == tn
    assert dataset.expected[MetricId.FALSE_POSITIVES] == fp
    assert dataset.expected[MetricId.FALSE_NEGATIVES] == fn
    assert dataset.expected[MetricId.MCC] == pytest.approx(mcc, abs=1e-15)


def test_registry_and_catalog_are_deeply_immutable() -> None:
    entry = lookup_metric(MetricId.EF_1_PERCENT)
    with pytest.raises(TypeError):
        METRIC_REGISTRY[MetricId.EF_1_PERCENT] = entry  # type: ignore[index]
    with pytest.raises(TypeError):
        entry.symbols["f"] = "changed"  # type: ignore[index]
    with pytest.raises(ValidationError):
        entry.formula = "changed"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        entry.model_copy(update={"tolerance": float("nan")})

    catalog = load_oracle_catalog(REFERENCE_PATH)
    with pytest.raises(TypeError):
        catalog.datasets[0].inputs["scores"] = (1.0,)  # type: ignore[index]
    scores = catalog.datasets[0].inputs["scores"]
    assert isinstance(scores, tuple)


@pytest.mark.parametrize(
    "update",
    [
        {"unexpected": "field"},
        {"tolerance": float("nan")},
        {"tolerance": True},
        {"references": []},
        {"edge_cases": []},
        {"symbols": {" A ": "first", "A": "collision"}},
        {"references": [{"kind": "doi", "citation": "bad", "doi": "not-a-doi"}]},
        {"references": [{"kind": "doi", "citation": "missing DOI", "url": "https://example.org"}]},
        {
            "availability": "blocked",
            "formula": "not allowed",
            "tolerance": 1e-12,
            "status_reason": "contradictory",
        },
    ],
)
def test_metric_definition_rejects_hostile_or_contradictory_payloads(
    update: dict[str, object],
) -> None:
    payload = lookup_metric(MetricId.ROC_AUC).model_dump(mode="json")
    payload.update(update)
    with pytest.raises(ValidationError):
        MetricDefinition.model_validate(payload)


def test_oracle_schema_rejects_drift_nonfinite_and_coercive_values(tmp_path: Path) -> None:
    payload = _catalog_payload()
    payload["unexpected"] = True
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    payload = _catalog_payload()
    sources = payload["sources"]
    assert isinstance(sources, list)
    first_source = sources[0]
    assert isinstance(first_source, dict)
    first_source["accessed_on"] = "2026-99-99"
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    payload = _catalog_payload()
    datasets = payload["datasets"]
    assert isinstance(datasets, list)
    first = datasets[0]
    assert isinstance(first, dict)
    expected = first["expected"]
    assert isinstance(expected, dict)
    expected[MetricId.ROC_AUC.value] = "0.75"
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    hostile = tmp_path / "nan.json"
    hostile.write_text('{"schema_version":"1.0.0","sources":[],"datasets":[NaN]}')
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        load_oracle_catalog(hostile)


@pytest.mark.parametrize(
    ("dataset_id", "field", "invalid_value"),
    [
        ("ranking-core-v1", "score_direction", 2),
        ("ranking-core-v1", "score_direction", "descending"),
        ("ranking-core-v1", "y_true", [1, 1, 1, 1]),
        ("ranking-core-v1", "y_true", [0, 1, 2, 1]),
        ("classification-threshold-v1", "scores", [0.1, 0.4]),
        ("classification-threshold-v1", "threshold", float("inf")),
        ("classification-threshold-v1", "threshold", True),
        ("bedroc-alpha20-v1", "alpha", 0),
        ("bedroc-alpha20-v1", "alpha", -5),
        ("bedroc-alpha20-v1", "active_ranks", [1, 11]),
        ("bedroc-alpha20-v1", "A", 3),
        ("ef-fractions-v1", "D", 0),
        ("ef-fractions-v1", "active_ranks", [1, 2, 2, 10, 50]),
        ("ef-fractions-v1", "A", True),
        ("ya-gh-cutoff-v1", "Ht", 0),
        ("ya-gh-cutoff-v1", "Ha", 4),
        ("ya-gh-cutoff-v1", "active_ranks", [1, 2, 12]),
        ("aac-blocked-v1", "unexpected", 1),
    ],
)
def test_oracle_schema_rejects_semantically_invalid_inputs(
    dataset_id: str,
    field: str,
    invalid_value: object,
) -> None:
    payload = _catalog_payload()
    _dataset_inputs(payload, dataset_id)[field] = invalid_value
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)


@pytest.mark.parametrize(
    ("dataset_id", "missing_key"),
    [
        ("ranking-core-v1", "score_direction"),
        ("classification-threshold-v1", "threshold"),
        ("bedroc-alpha20-v1", "alpha"),
        ("ef-fractions-v1", "active_ranks"),
        ("ya-gh-cutoff-v1", "Ha"),
    ],
)
def test_oracle_schema_rejects_missing_or_unexpected_input_keys(
    dataset_id: str,
    missing_key: str,
) -> None:
    payload = _catalog_payload()
    del _dataset_inputs(payload, dataset_id)[missing_key]
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    payload = _catalog_payload()
    _dataset_inputs(payload, dataset_id)["unexpected"] = 1
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)


def test_catalog_rejects_unknown_or_swapped_dataset_ids() -> None:
    payload = _catalog_payload()
    _dataset_payload(payload, "ranking-core-v1")["id"] = "unknown-ranking-v1"
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    payload = _catalog_payload()
    ranking = _dataset_payload(payload, "ranking-core-v1")
    classification = _dataset_payload(payload, "classification-threshold-v1")
    ranking["id"], classification["id"] = classification["id"], ranking["id"]
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)


def test_catalog_rejects_source_assignment_and_metric_family_swaps() -> None:
    payload = _catalog_payload()
    _dataset_payload(payload, "ranking-core-v1")["source_ids"] = ["manual-rational-2026-09-01"]
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)

    payload = _catalog_payload()
    ranking = _dataset_payload(payload, "ranking-core-v1")
    classification = _dataset_payload(payload, "classification-threshold-v1")
    for field in ("inputs", "expected", "tolerances", "auxiliary_expected", "blocked_metrics"):
        ranking[field], classification[field] = classification[field], ranking[field]
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "drifted_value"),
    [
        ("kind", "publication"),
        ("name", "Changed source name"),
        ("version", "1.8.1"),
        ("citation", "Changed but superficially valid citation."),
        ("url", "https://example.org/changed"),
        ("accessed_on", "2026-09-02"),
    ],
)
def test_catalog_rejects_frozen_source_provenance_drift(
    field: str,
    drifted_value: str,
) -> None:
    payload = _catalog_payload()
    _source_payload(payload, "scikit-learn-1.8.0")[field] = drifted_value
    with pytest.raises(ValidationError):
        MetricOracleCatalog.model_validate(payload)


@pytest.mark.parametrize(
    ("dataset_id", "field", "drifted_value"),
    [
        ("classification-threshold-v1", "threshold", 0.4),
        ("ranking-core-v1", "scores", [0.1, 0.4, 0.36, 0.8]),
    ],
)
def test_loader_rejects_structurally_valid_frozen_input_drift(
    tmp_path: Path,
    dataset_id: str,
    field: str,
    drifted_value: object,
) -> None:
    payload = _catalog_payload()
    _dataset_inputs(payload, dataset_id)[field] = drifted_value
    drifted = tmp_path / "drifted.json"
    drifted.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen scientific snapshot"):
        load_oracle_catalog(drifted)


def test_loader_rejects_expected_value_drift_and_accepts_whitespace_changes(tmp_path: Path) -> None:
    payload = _catalog_payload()
    classification = _dataset_payload(payload, "classification-threshold-v1")
    expected = cast(dict[str, object], classification["expected"])
    expected[MetricId.MCC.value] = 0.5
    drifted = tmp_path / "expected-drift.json"
    drifted.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen scientific snapshot"):
        load_oracle_catalog(drifted)

    reformatted = tmp_path / "reformatted.json"
    reformatted.write_text(json.dumps(_catalog_payload(), indent=4), encoding="utf-8")
    assert load_oracle_catalog(reformatted) == load_oracle_catalog(REFERENCE_PATH)


def test_frozen_catalog_digest_is_canonical_and_hardcoded() -> None:
    payload = _catalog_payload()
    assert FROZEN_ORACLE_CATALOG_SHA256 == (
        "19353f767ba1b82f058269e65ea63ca7fb81ceafd294648fad419691bc0e7561"
    )
    assert canonical_catalog_sha256(payload) == FROZEN_ORACLE_CATALOG_SHA256


@pytest.mark.parametrize(
    "mutation", ["expected", "tolerance", "blocked_reason", "auxiliary_expected", "notes"]
)
@pytest.mark.parametrize("validation_api", ["model_validate", "model_validate_json"])
def test_all_catalog_validation_apis_reject_complete_snapshot_drift(
    mutation: str,
    validation_api: str,
) -> None:
    payload = _catalog_payload()
    _apply_snapshot_mutation(payload, mutation)
    with pytest.raises(ValidationError, match="frozen scientific snapshot"):
        if validation_api == "model_validate":
            MetricOracleCatalog.model_validate(payload)
        else:
            MetricOracleCatalog.model_validate_json(json.dumps(payload))


def test_direct_catalog_validation_and_json_roundtrip_accept_frozen_snapshot() -> None:
    payload = _catalog_payload()
    catalog = MetricOracleCatalog.model_validate(payload)
    assert MetricOracleCatalog.model_validate_json(json.dumps(payload)) == catalog
    assert MetricOracleCatalog.model_validate_json(catalog.model_dump_json()) == catalog
    reordered = dict(reversed(payload.items()))
    crlf_json = json.dumps(reordered, indent=2).replace("\n", "\r\n")
    assert MetricOracleCatalog.model_validate_json(crlf_json) == catalog


def test_catalog_model_copy_cannot_bypass_coordinated_snapshot_validation() -> None:
    catalog = MetricOracleCatalog.model_validate(_catalog_payload())
    update_payload = catalog.model_dump(mode="json")
    _apply_snapshot_mutation(update_payload, "expected")
    _apply_snapshot_mutation(update_payload, "tolerance")
    with pytest.raises(ValidationError, match="frozen scientific snapshot"):
        catalog.model_copy(update={"datasets": update_payload["datasets"]})


def test_registry_model_config_hides_inputs_without_weakening_immutability() -> None:
    for model in (MetricDefinition, MetricOracleCatalog):
        config = model.model_config
        assert config.get("hide_input_in_errors") is True
        assert config.get("extra") == "forbid"
        assert config.get("frozen") is True
        assert config.get("populate_by_name") is True


@pytest.mark.parametrize("field", ["notes", "expected", "source"])
@pytest.mark.parametrize(
    "surface", ["model_validate", "model_validate_json", "constructor", "model_copy"]
)
def test_rendered_catalog_validation_errors_never_echo_payload(
    field: str,
    surface: str,
) -> None:
    payload = _catalog_payload()
    _insert_secret_marker(payload, field)
    with pytest.raises(ValidationError) as exc_info:
        _validate_catalog_surface(surface, payload)
    for rendered in (str(exc_info.value), repr(exc_info.value)):
        assert SECRET_MARKER not in rendered
        assert "input_value" not in rendered
        assert "input_type" not in rendered


@pytest.mark.parametrize("field", ["notes", "expected", "source"])
def test_loader_exposes_only_sanitized_validation_context(tmp_path: Path, field: str) -> None:
    payload = _catalog_payload()
    _insert_secret_marker(payload, field)
    hostile = tmp_path / f"hostile-{field}.json"
    hostile.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        load_oracle_catalog(hostile)
    for rendered in (str(exc_info.value), repr(exc_info.value)):
        assert "Metric oracle catalog validation failed" in rendered
        assert "type=" in rendered
        assert "location=" in rendered
        assert SECRET_MARKER not in rendered
        assert "input_value" not in rendered
        assert "input_type" not in rendered
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "document",
    [
        '{"schema_version":"' + SECRET_MARKER + '","sources":[}',
        '{"' + SECRET_MARKER + '":1,"' + SECRET_MARKER + '":2}',
    ],
)
def test_loader_sanitizes_json_parse_errors(tmp_path: Path, document: str) -> None:
    hostile = tmp_path / "malformed.json"
    hostile.write_text(document, encoding="utf-8")
    with pytest.raises(ValueError, match="strict JSON") as exc_info:
        load_oracle_catalog(hostile)
    for rendered in (str(exc_info.value), repr(exc_info.value)):
        assert SECRET_MARKER not in rendered
    assert exc_info.value.__cause__ is None


def test_docs_are_synchronized_with_registry_and_frozen_decisions() -> None:
    documentation = DOCS_PATH.read_text(encoding="utf-8")
    for entry in list_metrics():
        assert entry.id.value in documentation
        assert entry.canonical_name in documentation
    assert "AP is not PR-AUC" in documentation
    assert "Ht = ceil(f * D)" in documentation
    assert "Yield of Actives = Ha / Ht" in documentation
    assert "AAC is blocked" in documentation
    assert "10.1021/ci600426e" in documentation
    assert "10.1016/j.ddtec.2010.11.004" in documentation
    assert "scikit-learn 1.8.0" in documentation
    assert "RDKit 2026.03.5" in documentation
    assert "hide_input_in_errors=True" in documentation
    assert "ValidationError.errors()" in documentation
    assert "load_oracle_catalog" in documentation
