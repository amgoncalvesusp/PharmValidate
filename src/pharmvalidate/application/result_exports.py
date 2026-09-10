"""Export immutable scientific snapshots without replacing existing files."""

import csv
import io
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pharmvalidate.version import __version__


@dataclass(frozen=True, slots=True)
class ResultExportSnapshot:
    document_json: str
    tables_json: str

    @classmethod
    def from_payload(
        cls,
        *,
        kind: str,
        payload: Mapping[str, object],
        metadata: Mapping[str, object],
        tables: Mapping[str, Sequence[Mapping[str, object]]],
    ) -> "ResultExportSnapshot":
        if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,30}", name) for name in tables):
            raise ValueError("Table names must be safe identifiers of at most 31 characters.")
        if any(name.lower() in {"metadata", "result_json"} for name in tables):
            raise ValueError("The metadata and result_json table names are reserved.")
        if len({name.lower() for name in tables}) != len(tables):
            raise ValueError("Table names must be unique ignoring case.")
        document = {
            "schema_version": 1,
            "software_version": __version__,
            "kind": kind,
            "exported_at": datetime.now(UTC).isoformat(),
            "metadata": dict(metadata),
            "result": dict(payload),
        }
        normalized = {name: [dict(row) for row in rows] for name, rows in tables.items()}
        return cls(_json(document), _json(normalized))


def export_result(snapshot: ResultExportSnapshot, destination: Path) -> Path:
    """JSON is lossless; ZIP contains CSV tables plus the same lossless JSON."""
    destination = Path(destination)
    if destination.suffix.lower() not in {".json", ".xlsx", ".zip"}:
        raise ValueError("Choose .json, .xlsx, or .zip (CSV bundle).")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Destination already exists: {destination}")
    descriptor, name = tempfile.mkstemp(prefix=".result-", dir=destination.parent)
    temporary = Path(name)
    identity = os.fstat(descriptor)
    try:
        with os.fdopen(descriptor, "w+b") as stream:
            if destination.suffix.lower() == ".json":
                stream.write(snapshot.document_json.encode("utf-8"))
            elif destination.suffix.lower() == ".zip":
                _write_csv_bundle(snapshot, stream)
            else:
                _write_workbook(snapshot, stream)
            stream.flush()
            os.fsync(stream.fileno())
        if not os.path.samestat(identity, temporary.stat(follow_symlinks=False)):
            raise OSError("Export temporary file identity changed.")
        os.link(temporary, destination, follow_symlinks=False)
    finally:
        if temporary.exists() and os.path.samestat(identity, temporary.stat(follow_symlinks=False)):
            temporary.unlink()
    return destination


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)


def _table_rows(snapshot: ResultExportSnapshot):
    document = json.loads(snapshot.document_json)
    metadata = {key: value for key, value in document.items() if key != "result"}
    return {
        "metadata": [{"field": key, "value": value} for key, value in metadata.items()],
        **json.loads(snapshot.tables_json),
    }


def _cell(value):
    return _json(value) if isinstance(value, dict | list) else value


def _write_csv_bundle(snapshot, stream):
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("result.json", snapshot.document_json)
        for name, rows in _table_rows(snapshot).items():
            headers = list(dict.fromkeys(key for row in rows for key in row))
            output = io.StringIO(newline="")
            writer = csv.DictWriter(output, fieldnames=headers)
            writer.writerow({key: _csv_cell(key) for key in headers})
            for row in rows:
                writer.writerow({key: _csv_cell(_cell(value)) for key, value in row.items()})
            archive.writestr(name + ".csv", output.getvalue().encode("utf-8-sig"))


def _csv_cell(value):
    # Spreadsheet-safe presentation; original text remains in result.json.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write_workbook(snapshot, stream):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook()
    workbook.remove(workbook.worksheets[0])
    tables = {
        **_table_rows(snapshot),
        "result_json": [
            {
                "part": index // 30_000 + 1,
                "json_text": snapshot.document_json[index : index + 30_000],
            }
            for index in range(0, len(snapshot.document_json), 30_000)
        ],
    }
    for name, rows in tables.items():
        sheet = workbook.create_sheet(name)
        headers = list(dict.fromkeys(key for row in rows for key in row))
        if len(rows) > 1_048_575 or len(headers) > 16_384:
            raise ValueError("Result exceeds XLSX limits; export the JSON or CSV bundle.")
        for values in chain((headers,), ([row.get(key) for key in headers] for row in rows)):
            cells = []
            for value in values:
                value = _cell(value)
                if isinstance(value, str) and len(value) > 32_767:
                    raise ValueError("Result exceeds XLSX cell limits; use JSON or CSV bundle.")
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
    workbook.save(stream)
