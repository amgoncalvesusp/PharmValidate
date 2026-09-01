from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.domain.pharmacophore import PharmacophoreImportResult, ScoreDirection

from .base import (
    HitEvidencePolicy,
    PharmacophoreAdapterConfig,
    parse_pharmacophore_record,
)


@dataclass(frozen=True, slots=True)
class GenericXLSXPharmacophoreAdapter:
    mapping: ColumnMapping
    score_direction: ScoreDirection | None = None
    evidence_policy: HitEvidencePolicy = field(default_factory=HitEvidencePolicy)
    sheet_name: str | None = None
    header_row: int = 1
    max_rows: int = 100_000
    max_file_size_bytes: int = 25_000_000
    max_source_rows_scanned: int = 250_000
    _config: PharmacophoreAdapterConfig = field(init=False, repr=False)

    def __post_init__(self) -> None:
        config = PharmacophoreAdapterConfig(
            mapping=self.mapping,
            score_direction=self.score_direction,
            evidence_policy=self.evidence_policy,
            header_row=self.header_row,
            max_rows=self.max_rows,
            max_file_size_bytes=self.max_file_size_bytes,
            max_source_rows_scanned=self.max_source_rows_scanned,
        )
        object.__setattr__(self, "_config", config)

    def read(self, path: Path | str) -> PharmacophoreImportResult:
        source = Path(path)
        if source.suffix.casefold() != ".xlsx":
            raise ValueError("Generic XLSX adapter requires a .xlsx source file.")
        dataset = preview_dataset(
            source,
            sheet_name=self.sheet_name,
            header_row=self._config.header_row,
            max_rows=self._config.max_rows,
            max_file_size_bytes=self._config.max_file_size_bytes,
            max_source_rows_scanned=self._config.max_source_rows_scanned,
        )
        return parse_pharmacophore_record(
            dataset,
            config=self._config,
            adapter_name="generic_xlsx",
        )


__all__ = ["GenericXLSXPharmacophoreAdapter"]
