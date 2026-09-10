"""Portable, bounded JSON plot documents; never executable Python serialization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from pharmvalidate.application.plot_editor import PlotPreviewCommand, PlotSource
from pharmvalidate.domain.plots import PlotSpecification, PlotType
from pharmvalidate.domain.validation import RocResult, ValidationInput
from pharmvalidate.validation.enrichment import EnrichmentResult
from pharmvalidate.validation.pr import PrResult

MAX_DOCUMENT_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PlotDocument:
    source: PlotSource
    specification: PlotSpecification

    def __post_init__(self) -> None:
        PlotPreviewCommand(self.source, self.specification)


def save_plot_document(
    document: PlotDocument, destination: str | Path, *, overwrite: bool = False
) -> Path:
    from pharmvalidate.plotting.export import _validated_destination, _write_bytes

    if not isinstance(document, PlotDocument):
        raise TypeError("An explicitly typed plot document is required.")
    source = document.source
    if source.plot_type in {PlotType.ROC, PlotType.PR}:
        payload = _model_payload(source.payload)
    else:
        payload = {name: _model_payload(item) for name, item in source.series.items()}
    content = json.dumps(
        {
            "schema_version": "1",
            "plot_type": source.plot_type.value,
            "source": payload,
            "specification": document.specification.model_dump(mode="json"),
        },
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
    ).encode("utf-8")
    if len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError("Editable plot documents cannot exceed 20 MiB.")
    path = _validated_destination(destination, frozenset({".json"}))
    _write_bytes(path, content, overwrite=overwrite)
    return path


def load_plot_document(path: str | Path) -> PlotDocument:
    with Path(path).open("rb") as handle:
        content = handle.read(MAX_DOCUMENT_BYTES + 1)
    if len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError("Editable plot documents cannot exceed 20 MiB.")
    try:
        payload = json.loads(
            content, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
        _check_depth(payload)
    except (RecursionError, UnicodeError) as error:
        raise ValueError("Invalid or excessively nested plot document.") from error
    expected = {"schema_version", "plot_type", "source", "specification"}
    if not isinstance(payload, dict) or set(payload) != expected:
        raise ValueError("The plot document has missing or unsupported fields.")
    if payload["schema_version"] != "1":
        raise ValueError("Unsupported editable plot document version.")
    plot_type = PlotType(payload["plot_type"])
    model = {
        PlotType.ROC: RocResult,
        PlotType.PR: PrResult,
        PlotType.ENRICHMENT: EnrichmentResult,
        PlotType.SCORE_DISTRIBUTION: ValidationInput,
    }[plot_type]
    evidence = payload["source"]
    if plot_type in {PlotType.ROC, PlotType.PR}:
        result = model.model_validate(evidence)
    else:
        if not isinstance(evidence, dict) or not 1 <= len(evidence) <= 64:
            raise ValueError("A plot document requires 1 to 64 named series.")
        result = {name: model.model_validate(item) for name, item in evidence.items()}
    return PlotDocument(
        PlotSource(plot_type, result), PlotSpecification.model_validate(payload["specification"])
    )


def _model_payload(value: object) -> dict[str, object]:
    if not isinstance(value, BaseModel):
        raise TypeError("Plot evidence must be a validated scientific result.")
    return value.model_dump(mode="json")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON fields are not allowed.")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number is not allowed: {value}.")


def _check_depth(value: object, depth: int = 0) -> None:
    if depth > 64:
        raise ValueError("Plot document nesting exceeds 64 levels.")
    if isinstance(value, dict):
        for item in value.values():
            _check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_depth(item, depth + 1)
