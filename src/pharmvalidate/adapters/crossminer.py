from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.domain.pharmacophore import PharmacophoreImportResult, ScoreDirection

from .base import (
    HitEvidencePolicy,
    PharmacophoreAdapterConfig,
    parse_pharmacophore_record,
)


class CrossMinerScoreField(str, Enum):
    """Exact recognized exported fields and their documented ranking semantics."""

    FIT = "Fit"
    RMSD = "RMSD"

    @property
    def direction(self) -> ScoreDirection:
        if self is CrossMinerScoreField.FIT:
            return ScoreDirection.HIGHER_IS_BETTER
        return ScoreDirection.LOWER_IS_BETTER


def _recognized_mapping(score_field: CrossMinerScoreField) -> ColumnMapping:
    return ColumnMapping(
        molecule_id="Molecule_ID",
        microspecies_id="Microspecies_ID",
        stereoisomer_id="Stereoisomer_ID",
        conformer_id="Conformer_ID",
        experimental_class="Class",
        score=score_field.value,
        result_state="Result_State",
    )


def _validate_explicit_mapping(
    mapping: ColumnMapping,
    score_direction: ScoreDirection | None,
) -> ScoreDirection:
    if score_direction is None or mapping.score_direction is not None:
        raise ValueError(
            "An explicit CrossMiner mapping requires one fixed explicit score direction."
        )
    recognized = {field.value: field.direction for field in CrossMinerScoreField}
    expected = recognized.get(mapping.score or "")
    if expected is not None and score_direction is not expected:
        raise ValueError(
            f"The recognized {mapping.score} field requires {expected.value} direction."
        )
    return score_direction


@dataclass(frozen=True, slots=True)
class CrossMinerAdapter:
    """Import bounded, tabular CrossMiner exports without executing CrossMiner.

    ``Fit`` is ranked higher-is-better and ``RMSD`` lower-is-better. These names are
    exact and case-sensitive. Any other layout must be supplied as an explicit
    :class:`ColumnMapping` together with its fixed direction. Scores are never inverted.
    """

    score_field: CrossMinerScoreField | None = None
    mapping: ColumnMapping | None = None
    score_direction: ScoreDirection | None = None
    evidence_policy: HitEvidencePolicy = field(default_factory=HitEvidencePolicy)
    sheet_name: str | None = None
    header_row: int = 1
    max_rows: int = 100_000
    max_file_size_bytes: int = 25_000_000
    max_source_rows_scanned: int = 250_000
    _config: PharmacophoreAdapterConfig | None = field(init=False, repr=False, default=None)

    def __post_init__(self) -> None:
        if self.score_field is None and self.mapping is None:
            return
        if self.score_field is not None and self.mapping is not None:
            raise ValueError("Choose a recognized score_field or an explicit mapping, not both.")

        if self.score_field is not None:
            if self.score_direction not in {None, self.score_field.direction}:
                raise ValueError(
                    f"The recognized {self.score_field.value} field requires "
                    f"{self.score_field.direction.value} direction."
                )
            resolved_mapping = _recognized_mapping(self.score_field)
            resolved_direction = self.score_field.direction
            direction_basis = "recognized_crossminer_field"
        else:
            assert self.mapping is not None
            resolved_mapping = self.mapping
            resolved_direction = _validate_explicit_mapping(self.mapping, self.score_direction)
            direction_basis = "explicit_user_mapping"

        config = PharmacophoreAdapterConfig(
            mapping=resolved_mapping,
            score_direction=resolved_direction,
            evidence_policy=self.evidence_policy,
            header_row=self.header_row,
            max_rows=self.max_rows,
            max_file_size_bytes=self.max_file_size_bytes,
            max_source_rows_scanned=self.max_source_rows_scanned,
            provenance_metadata={
                "crossminer_score_field": resolved_mapping.score,
                "score_direction_basis": direction_basis,
            },
        )
        object.__setattr__(self, "mapping", resolved_mapping)
        object.__setattr__(self, "score_direction", resolved_direction)
        object.__setattr__(self, "_config", config)

    def read(self, path: Path | str) -> PharmacophoreImportResult:
        if self._config is None:
            raise ValueError(
                "CrossMinerAdapter requires a recognized score_field or an explicit mapping "
                "and direction before reading."
            )
        source = Path(path)
        suffix = source.suffix.casefold()
        if suffix not in {".csv", ".xlsx"}:
            raise ValueError("CrossMiner adapter requires a CSV or XLSX source file.")
        dataset = preview_dataset(
            source,
            sheet_name=self.sheet_name if suffix == ".xlsx" else None,
            header_row=self._config.header_row,
            max_rows=self._config.max_rows,
            max_file_size_bytes=self._config.max_file_size_bytes,
            max_source_rows_scanned=self._config.max_source_rows_scanned,
        )
        return parse_pharmacophore_record(
            dataset,
            config=self._config,
            adapter_name="crossminer",
        )


__all__ = ["CrossMinerAdapter", "CrossMinerScoreField"]
