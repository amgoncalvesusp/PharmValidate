from __future__ import annotations

import csv
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from pharmvalidate.chemistry.conversion import ConversionResult
from pharmvalidate.chemistry.lineage import (
    Smiles2DockingExportRow,
    Smiles2DockingImportError,
    Smiles2DockingImportMapping,
    Smiles2DockingImportResult,
    normalize_row_data,
)
from pharmvalidate.domain.molecules import MicrospeciesRecord, MoleculeRecord

EXPORT_COLUMNS = (
    "Molecule_ID",
    "SMILES",
    "Canonical_SMILES",
    "Isomeric_SMILES",
    "Formal_Charge",
    "Parent_UUID",
)
SUPPORTED_EXPORT_FORMATS = frozenset({"csv", "smi", "xlsx"})
SUPPORTED_IMPORT_SUFFIXES = frozenset({".csv", ".smi", ".xlsx"})
RISKY_FORMULA_PREFIXES = ("=", "+", "-", "@")
RAW_SMILES_COLUMNS = frozenset({"SMILES", "Canonical_SMILES", "Isomeric_SMILES"})


class _ImportedTable:
    def __init__(
        self,
        *,
        headers: Sequence[str],
        rows: Sequence[tuple[int, Mapping[str, object]]],
    ) -> None:
        self.headers = tuple(headers)
        self.rows = tuple(rows)


def export_smiles2docking_input(
    records: Iterable[ConversionResult | MoleculeRecord],
    output_path: Path,
    format: str,
) -> Path:
    normalized_format = format.lower()
    if normalized_format not in SUPPORTED_EXPORT_FORMATS:
        raise ValueError(
            f"Unsupported SMILES2Docking export format '{format}'. "
            "Supported formats: csv, smi, xlsx."
        )

    export_rows = [Smiles2DockingExportRow.from_record(record) for record in records]
    destination = output_path.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)

    if normalized_format == "xlsx":
        return _atomic_write(destination, lambda tmp: _write_xlsx(export_rows, tmp))

    delimiter = "," if normalized_format == "csv" else "\t"
    return _atomic_write(destination, lambda tmp: _write_delimited(export_rows, tmp, delimiter))


def import_smiles2docking_results(
    path: Path,
    *,
    mapping: Smiles2DockingImportMapping | None = None,
) -> Smiles2DockingImportResult:
    source_path = path.resolve()
    if source_path.suffix.lower() not in SUPPORTED_IMPORT_SUFFIXES:
        raise ValueError(f"Unsupported SMILES2Docking results format '{source_path.suffix}'.")

    imported_table = _read_table(source_path)
    normalized_mapping = (mapping or Smiles2DockingImportMapping()).resolve(
        headers=list(imported_table.headers)
    )
    if not imported_table.rows:
        return Smiles2DockingImportResult()

    seen_user_ids: set[str] = set()
    records: list[MicrospeciesRecord] = []
    errors: list[Smiles2DockingImportError] = []

    for row_number, row in imported_table.rows:
        user_id = str(row[normalized_mapping.user_id_column]).strip()
        if not user_id:
            errors.append(
                Smiles2DockingImportError(
                    row_number=row_number,
                    message="Microspecies identifier is required.",
                    row_data=normalize_row_data(row),
                )
            )
            continue

        parent_uuid_value = str(row[normalized_mapping.parent_uuid_column]).strip()
        if not parent_uuid_value:
            errors.append(
                Smiles2DockingImportError(
                    row_number=row_number,
                    message="Parent UUID is required.",
                    row_data=normalize_row_data(row),
                )
            )
            continue

        if user_id in seen_user_ids:
            errors.append(
                Smiles2DockingImportError(
                    row_number=row_number,
                    message=f"Duplicate microspecies identifier '{user_id}'.",
                    row_data=normalize_row_data(row),
                )
            )
            continue

        try:
            charge = int(str(row[normalized_mapping.formal_charge_column]).strip())
        except ValueError:
            charge_value = row[normalized_mapping.formal_charge_column]
            errors.append(
                Smiles2DockingImportError(
                    row_number=row_number,
                    message=(
                        "Invalid formal charge " f"'{charge_value}' for microspecies '{user_id}'."
                    ),
                    row_data=normalize_row_data(row),
                )
            )
            continue

        try:
            record = MicrospeciesRecord(
                parent_uuid=UUID(parent_uuid_value),
                user_id=user_id,
                formal_charge=charge,
            )
        except (ValueError, TypeError) as exc:
            errors.append(
                Smiles2DockingImportError(
                    row_number=row_number,
                    message=str(exc),
                    row_data=normalize_row_data(row),
                )
            )
            continue

        seen_user_ids.add(record.user_id)
        records.append(record)

    return Smiles2DockingImportResult(records=tuple(records), errors=tuple(errors))


def _write_delimited(
    rows: Sequence[Smiles2DockingExportRow],
    output_path: Path,
    delimiter: str,
) -> None:
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(EXPORT_COLUMNS), delimiter=delimiter)
        writer.writeheader()
        for row in _serialize_rows(rows):
            writer.writerow(cast(Any, row))


def _write_xlsx(rows: Sequence[Smiles2DockingExportRow], output_path: Path) -> None:
    workbook = Workbook()
    readme = workbook.active
    if readme is None:
        raise RuntimeError("Workbook did not create a default worksheet.")
    readme.title = "README"
    readme["A1"] = "SMILES2Docking Export"
    readme["A2"] = (
        "Required import columns: Molecule_ID or Microspecies_ID, Parent_UUID, " "Formal_Charge."
    )
    readme["A3"] = (
        "SMILES columns are written exactly as generated to avoid changing valid chemistry."
    )
    readme["A4"] = (
        "Formula injection protection prefixes risky non-SMILES text cells with an apostrophe "
        "when they begin with =, +, -, or @."
    )

    molecules_sheet = workbook.create_sheet("Molecules")
    molecules_sheet.append(list(EXPORT_COLUMNS))
    for row in _serialize_rows(rows):
        molecules_sheet.append([row[column] for column in EXPORT_COLUMNS])

    workbook.save(output_path)


def _serialize_rows(rows: Sequence[Smiles2DockingExportRow]) -> list[dict[str, object]]:
    serialized_rows: list[dict[str, object]] = []
    for row in rows:
        serialized_rows.append(
            {
                "Molecule_ID": _sanitize_text_cell(row.molecule_id, column_name="Molecule_ID"),
                "SMILES": row.smiles,
                "Canonical_SMILES": row.canonical_smiles,
                "Isomeric_SMILES": row.isomeric_smiles,
                "Formal_Charge": row.formal_charge,
                "Parent_UUID": _sanitize_text_cell(str(row.parent_uuid), column_name="Parent_UUID"),
            }
        )
    return serialized_rows


def _sanitize_text_cell(value: str, *, column_name: str) -> str:
    if column_name in RAW_SMILES_COLUMNS:
        return value
    if value.startswith(RISKY_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _read_table(path: Path) -> _ImportedTable:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        return _read_xlsx_table(path)
    if suffix in {".csv", ".smi"}:
        delimiter = "," if suffix == ".csv" else "\t"
        return _read_delimited_table(path, delimiter=delimiter)
    raise ValueError(f"Unsupported SMILES2Docking results format '{suffix}'.")


def _read_delimited_table(path: Path, *, delimiter: str) -> _ImportedTable:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=delimiter)
        if reader.fieldnames is None:
            return _ImportedTable(headers=(), rows=())
        rows = [
            (
                row_index,
                {key: (value if value is not None else "") for key, value in row.items()},
            )
            for row_index, row in enumerate(reader, start=2)
        ]
    return _ImportedTable(headers=reader.fieldnames, rows=rows)


def _read_xlsx_table(path: Path) -> _ImportedTable:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet: Worksheet | None
    if "Molecules" in workbook.sheetnames:
        sheet = workbook["Molecules"]
    else:
        sheet = workbook.active
    if sheet is None:
        return _ImportedTable(headers=(), rows=())
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return _ImportedTable(headers=(), rows=())

    header_row = _normalize_xlsx_headers(rows[0])
    normalized_rows: list[tuple[int, Mapping[str, object]]] = []
    for row_index, raw_values in enumerate(rows[1:], start=2):
        row_values = {
            header: ("" if value is None else str(value))
            for header, value in zip(header_row, raw_values, strict=False)
            if header
        }
        normalized_rows.append((row_index, row_values))
    return _ImportedTable(headers=header_row, rows=normalized_rows)


def _normalize_xlsx_headers(header_cells: Sequence[object | None]) -> list[str]:
    headers = ["" if cell is None else str(cell).strip() for cell in header_cells]
    seen_headers: set[str] = set()

    for index, header in enumerate(headers, start=1):
        if not header:
            if any(value.strip() for value in headers[index:]):
                raise ValueError(f"Empty header cell at column {index}.")
            continue
        if header in seen_headers:
            raise ValueError(f"Duplicate header '{header}' at column {index}.")
        seen_headers.add(header)

    return headers


def _atomic_write(destination: Path, writer: Callable[[Path], None]) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="w+b",
        delete=False,
        dir=destination.parent,
        prefix=f".{destination.stem}_",
        suffix=destination.suffix,
    ) as handle:
        temp_path = Path(handle.name)

    try:
        writer(temp_path)
        temp_path.replace(destination)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return destination


__all__ = [
    "Smiles2DockingImportError",
    "Smiles2DockingImportMapping",
    "Smiles2DockingImportResult",
    "export_smiles2docking_input",
    "import_smiles2docking_results",
]
