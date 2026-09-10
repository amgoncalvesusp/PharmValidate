from __future__ import annotations

import html
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from pharmvalidate.domain.validation import ThresholdResult

OutputFormat = Literal["markdown", "text"]
EFPercentage = Literal[1, 2, 5, 10]
HitListMetric = Literal["YA", "GH"]

_ADAPTER_ID = re.compile(r"^[a-z][a-z0-9_.-]*$")
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]{}()#+.!|>@])")


class _ValidatedFrozenModel(BaseModel):
    """Mixin that revalidates updates for immutable report-boundary models."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        revalidate_instances="always",
    )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        payload = self.model_dump(mode="python", round_trip=True)  # type: ignore[attr-defined]
        if update:
            payload = {**payload, **dict(update)}
        if deep:
            payload = deepcopy(payload)
        return type(self).model_validate(payload)  # type: ignore[attr-defined, no-any-return]


class _MethodsModel(_ValidatedFrozenModel):
    pass


class ConformerMethods(_MethodsModel):
    algorithm: Literal["ETKDGv3"] = "ETKDGv3"
    max_conformers: int = 500
    master_seed: int
    prune_rms_threshold: float | None = None

    @field_validator("max_conformers", "master_seed", mode="before")
    @classmethod
    def _positive_integer(cls, value: object, info) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value

    @field_validator("prune_rms_threshold", mode="before")
    @classmethod
    def _optional_threshold(cls, value: object) -> float | None:
        if value is None:
            return None
        return _positive_finite(value, field_name="prune_rms_threshold")


class ImportedPharmacophoreMethods(_MethodsModel):
    source_software: str
    adapter: str

    @field_validator("source_software", mode="before")
    @classmethod
    def _source_text(cls, value: object) -> str:
        return _safe_text(value, field_name="source_software")

    @field_validator("adapter", mode="before")
    @classmethod
    def _adapter_id(cls, value: object) -> str:
        normalized = _safe_text(value, field_name="adapter").casefold()
        if _ADAPTER_ID.fullmatch(normalized) is None:
            raise ValueError("adapter must be a stable lowercase identifier.")
        return normalized


class RocMethods(_MethodsModel):
    delong_confidence_level: float | None = None

    @field_validator("delong_confidence_level", mode="before")
    @classmethod
    def _confidence_level(cls, value: object) -> float | None:
        if value is None:
            return None
        return _unit_interval(value, field_name="delong_confidence_level")


class EnrichmentMethods(_MethodsModel):
    ef_percentages: tuple[EFPercentage, ...] = ()
    bedroc_alpha: float | None = None

    @field_validator("ef_percentages", mode="before")
    @classmethod
    def _ef_values(cls, value: object) -> tuple[int, ...]:
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("ef_percentages must be a sequence.")
        normalized = tuple(value)
        if any(isinstance(item, bool) or item not in {1, 2, 5, 10} for item in normalized):
            raise ValueError("ef_percentages may contain only 1, 2, 5, and 10.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("ef_percentages must be unique.")
        return normalized

    @field_validator("bedroc_alpha", mode="before")
    @classmethod
    def _bedroc_alpha(cls, value: object) -> float | None:
        if value is None:
            return None
        return _positive_finite(value, field_name="bedroc_alpha")

    @model_validator(mode="after")
    def _at_least_one_metric(self) -> EnrichmentMethods:
        if not self.ef_percentages and self.bedroc_alpha is None:
            raise ValueError("at least one enrichment metric must be configured.")
        return self


class BootstrapMethods(_MethodsModel):
    replicates: int
    master_seed: int
    confidence_level: float = 0.95

    @field_validator("replicates", "master_seed", mode="before")
    @classmethod
    def _positive_integer(cls, value: object, info) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value

    @field_validator("confidence_level", mode="before")
    @classmethod
    def _confidence_level(cls, value: object) -> float:
        return _unit_interval(value, field_name="confidence_level")


class HitListMethods(_MethodsModel):
    metrics: tuple[HitListMetric, ...]
    top_fraction: float

    @field_validator("metrics", mode="before")
    @classmethod
    def _metrics(cls, value: object) -> tuple[str, ...]:
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("metrics must be a sequence containing YA and/or GH.")
        normalized = tuple(value)
        if "AAC" in normalized:
            raise ValueError("AAC remains blocked because its definition is unresolved.")
        if not normalized or any(item not in {"YA", "GH"} for item in normalized):
            raise ValueError("metrics must contain YA and/or GH.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("metrics must be unique.")
        return normalized

    @field_validator("top_fraction", mode="before")
    @classmethod
    def _top_fraction(cls, value: object) -> float:
        result = _positive_finite(value, field_name="top_fraction")
        if result > 1:
            raise ValueError("top_fraction must be greater than zero and at most one.")
        return result


class MethodsTextProject(_MethodsModel):
    title: str
    conformers: ConformerMethods | None = None
    pharmacophore_results: ImportedPharmacophoreMethods | None = None
    roc: RocMethods | None = None
    enrichment: EnrichmentMethods | None = None
    bootstrap: BootstrapMethods | None = None
    hit_list: HitListMethods | None = None
    threshold: ThresholdResult | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, value: object) -> str:
        return _safe_text(value, field_name="title")

    @model_validator(mode="after")
    def _require_executed_method(self) -> MethodsTextProject:
        modules = (
            self.conformers,
            self.pharmacophore_results,
            self.roc,
            self.enrichment,
            self.bootstrap,
            self.hit_list,
            self.threshold,
        )
        if not any(module is not None for module in modules):
            raise ValueError("at least one method must have execution evidence.")
        return self


@dataclass(frozen=True)
class _Section:
    title: str
    body: str


def generate_methods_text(
    project: MethodsTextProject,
    format: OutputFormat = "markdown",
) -> str:
    """Render deterministic methods prose from validated execution evidence."""

    if format not in {"markdown", "text"}:
        raise ValueError("format must be 'markdown' or 'text'.")
    if not isinstance(project, MethodsTextProject):
        raise TypeError("project must be a MethodsTextProject.")
    validated = MethodsTextProject.model_validate(project.model_dump(mode="python"))
    sections = _build_sections(validated, format)
    return _render(validated.title, sections, format)


def _build_sections(
    project: MethodsTextProject, output_format: OutputFormat
) -> tuple[_Section, ...]:
    sections = (_foundation_section(output_format),)
    builders = (
        (project.conformers, _conformer_section),
        (project.pharmacophore_results, _pharmacophore_section),
        (project.roc, _roc_section),
        (project.enrichment, _enrichment_section),
        (project.bootstrap, _bootstrap_section),
        (project.hit_list, _hit_list_section),
        (project.threshold, _threshold_section),
    )
    for config, builder in builders:
        if config is not None:
            sections = (*sections, builder(config, output_format))  # type: ignore[arg-type]
    return sections


def _threshold_section(config: ThresholdResult, output_format: OutputFormat) -> _Section:
    direction = config.roc_result.input_data.score_direction.value
    body = (
        f"Classification used the {config.mode.value} score threshold {config.threshold!r} "
        f"with direction {direction}. The threshold was applied to the same parent-level "
        "evidence; ranking metrics were not recalculated. "
        f"Tie-break rule: {config.tie_break_rule}. "
        f"TP={config.metrics.tp}, FP={config.metrics.fp}, "
        f"TN={config.metrics.tn}, FN={config.metrics.fn}. "
        "A threshold optimized on this dataset is exploratory, not an independent validation."
    )
    return _Section("Classification threshold", _display_text(body, output_format))


def _foundation_section(output_format: OutputFormat) -> _Section:
    citation = _cite(("batista2022pharmacophore",), output_format)
    return _Section(
        "Methodological foundation",
        "The workflow was informed by the pharmacophore-validation methodology of Batista, "
        "Gonçalves, and Nascimento-Júnior (2022), but the present analysis was executed in "
        f"PharmValidate and is not a reproduction of historical results. {citation}",
    )


def _conformer_section(config: ConformerMethods, output_format: OutputFormat) -> _Section:
    pruning = (
        "without RMS pruning"
        if config.prune_rms_threshold is None
        else f"with an RMS pruning threshold of {_number(config.prune_rms_threshold)} Å"
    )
    citation = _cite(("rdkit", "riniker2015etkdg", "wang2020etkdgv3"), output_format)
    body = (
        f"Conformers were generated within PharmValidate using RDKit {config.algorithm}, "
        f"requesting at most {config.max_conformers} conformers per molecule, with random "
        f"seed {config.master_seed}, and {pruning}. {citation}"
    )
    return _Section("Conformer generation", body)


def _pharmacophore_section(
    config: ImportedPharmacophoreMethods,
    output_format: OutputFormat,
) -> _Section:
    software = _display_text(config.source_software, output_format)
    adapter = _display_text(config.adapter, output_format)
    citation = _cite(("batista2022pharmacophore",), output_format)
    body = (
        f"Pharmacophore results were generated externally with {software} and imported into "
        f"PharmValidate through the {adapter} adapter. PharmValidate did not calculate "
        f"pharmacophore matches or scores. {citation}"
    )
    return _Section("Imported pharmacophore results", body)


def _roc_section(config: RocMethods, output_format: OutputFormat) -> _Section:
    body = (
        "A receiver operating characteristic (ROC) curve and ROC area under the curve were "
        "calculated from continuous ranking scores."
    )
    citations = ("fawcett2006roc",)
    if config.delong_confidence_level is not None:
        level = _percentage(config.delong_confidence_level)
        body = (
            f"{body} A {level}% confidence interval was estimated by the nonparametric "
            "DeLong method."
        )
        citations = (*citations, "delong1988roc")
    return _Section("ROC analysis", f"{body} {_cite(citations, output_format)}")


def _enrichment_section(config: EnrichmentMethods, output_format: OutputFormat) -> _Section:
    sentences: tuple[str, ...] = ()
    citations: tuple[str, ...] = ()
    if config.ef_percentages:
        labels = _join_labels(tuple(f"EF{value}%" for value in config.ef_percentages))
        sentences = (*sentences, f"Early enrichment was quantified as {labels}.")
        citations = (*citations, "seidel2010pharmacophore")
    if config.bedroc_alpha is not None:
        sentences = (
            *sentences,
            f"BEDROC was calculated with alpha={_number(config.bedroc_alpha)}.",
        )
        citations = (*citations, "truchon2007bedroc")
    body = " ".join(sentences)
    return _Section("Early-recognition analysis", f"{body} {_cite(citations, output_format)}")


def _bootstrap_section(config: BootstrapMethods, output_format: OutputFormat) -> _Section:
    level = _percentage(config.confidence_level)
    citation = _cite(("efron1993bootstrap",), output_format)
    body = (
        f"Uncertainty was assessed with {config.replicates:,} stratified bootstrap replicates "
        f"using random seed {config.master_seed} and {level}% percentile confidence intervals. "
        f"{citation}"
    )
    return _Section("Bootstrap uncertainty", body)


def _hit_list_section(config: HitListMethods, output_format: OutputFormat) -> _Section:
    cutoff = _percentage(config.top_fraction)
    definitions = {
        "YA": "YA was defined as Ha/Ht",
        "GH": "GH used the frozen Güner-Henry equation",
    }
    selected = _join_labels(tuple(definitions[metric] for metric in config.metrics))
    citation = _cite(("seidel2010pharmacophore",), output_format)
    return _Section(
        "Hit-list metrics",
        f"At the top {cutoff}% cutoff, {selected}. {citation}",
    )


def _render(title: str, sections: tuple[_Section, ...], output_format: OutputFormat) -> str:
    rendered_title = _display_text(title, output_format)
    if output_format == "markdown":
        blocks = (f"# Methods — {rendered_title}",) + tuple(
            f"## {section.title}\n\n{section.body}" for section in sections
        )
    else:
        blocks = (f"METHODS — {rendered_title}",) + tuple(
            f"{section.title.upper()}\n{section.body}" for section in sections
        )
    return "\n\n".join(blocks).rstrip() + "\n"


def _safe_text(value: object, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text.")
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized or len(normalized) > 200:
        raise ValueError(f"{field_name} must contain between 1 and 200 characters.")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise ValueError(f"{field_name} must not contain control or format characters.")
    return normalized


def _positive_finite(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a finite positive number.")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{field_name} must be a finite positive number.")
    return result


def _unit_interval(value: object, *, field_name: str) -> float:
    result = _positive_finite(value, field_name=field_name)
    if result >= 1:
        raise ValueError(f"{field_name} must be greater than zero and less than one.")
    return result


def _display_text(value: str, output_format: OutputFormat) -> str:
    if output_format == "text":
        return value
    escaped = html.escape(value, quote=False)
    return _MARKDOWN_SPECIAL.sub(r"\\\1", escaped)


def _cite(keys: tuple[str, ...], output_format: OutputFormat) -> str:
    unique_keys = tuple(dict.fromkeys(keys))
    if output_format == "markdown":
        return "[" + "; ".join(f"@{key}" for key in unique_keys) + "]"
    return "[" + "; ".join(unique_keys) + "]"


def _number(value: float) -> str:
    return format(value, ".15g")


def _percentage(fraction: float) -> str:
    return _number(fraction * 100)


def _join_labels(values: tuple[str, ...]) -> str:
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return f"{values[0]} and {values[1]}"
    return f"{', '.join(values[:-1])}, and {values[-1]}"


__all__ = [
    "BootstrapMethods",
    "ConformerMethods",
    "EnrichmentMethods",
    "HitListMethods",
    "ImportedPharmacophoreMethods",
    "MethodsTextProject",
    "RocMethods",
    "generate_methods_text",
]
