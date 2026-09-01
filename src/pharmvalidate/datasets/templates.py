from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import TypedDict

from openpyxl import Workbook


class DatasetTemplateKind(str, Enum):
    ROC_INPUT = "roc_input"
    ACTIVITY_DATASET = "activity_dataset"
    ACTIVES_DECOYS = "actives_decoys"
    PHARMACOPHORE_RESULTS = "pharmacophore_results"


class _TemplateSpec(TypedDict):
    filename: str
    sheet: str
    purpose: str
    headers: tuple[str, ...]
    rows: tuple[Mapping[str, object], ...]


_TEMPLATE_SPECS: dict[DatasetTemplateKind, _TemplateSpec] = {
    DatasetTemplateKind.ROC_INPUT: {
        "filename": "roc_input_template.xlsx",
        "sheet": "ROC_Input",
        "purpose": "Ranked binary-class input for ROC and precision-recall validation.",
        "headers": ("Molecule_ID", "Class", "Score"),
        "rows": (
            {"Molecule_ID": "ACTIVE-001", "Class": "active", "Score": 8.2},
            {"Molecule_ID": "DECOY-001", "Class": "decoy", "Score": 1.4},
        ),
    },
    DatasetTemplateKind.ACTIVITY_DATASET: {
        "filename": "activity_dataset_template.xlsx",
        "sheet": "Activity_Dataset",
        "purpose": "Experimental activity values used to define an active subset.",
        "headers": ("Molecule_ID", "SMILES", "Activity_Value", "Activity_Unit"),
        "rows": (
            {
                "Molecule_ID": "CMP-001",
                "SMILES": "CCO",
                "Activity_Value": 25.0,
                "Activity_Unit": "nM",
            },
        ),
    },
    DatasetTemplateKind.ACTIVES_DECOYS: {
        "filename": "actives_decoys_template.xlsx",
        "sheet": "Actives_Decoys",
        "purpose": "Auditable active and decoy structures for validation.",
        "headers": ("Molecule_ID", "SMILES", "Class", "Source_Active_ID"),
        "rows": (
            {
                "Molecule_ID": "ACTIVE-001",
                "SMILES": "CCO",
                "Class": "active",
                "Source_Active_ID": None,
            },
            {
                "Molecule_ID": "DECOY-001",
                "SMILES": "CCN",
                "Class": "decoy",
                "Source_Active_ID": "ACTIVE-001",
            },
        ),
    },
    DatasetTemplateKind.PHARMACOPHORE_RESULTS: {
        "filename": "pharmacophore_results_template.xlsx",
        "sheet": "Pharmacophore_Results",
        "purpose": "Pharmacophore search results with explicit score and hit evidence.",
        "headers": ("Molecule_ID", "Conformer_ID", "Score", "Hit_Status"),
        "rows": (
            {
                "Molecule_ID": "CMP-001",
                "Conformer_ID": "CMP-001__conf0001",
                "Score": 6.5,
                "Hit_Status": "hit",
            },
            {
                "Molecule_ID": "CMP-002",
                "Conformer_ID": None,
                "Score": None,
                "Hit_Status": "no_hit",
            },
        ),
    },
}


def generate_dataset_templates(output_directory: Path | str) -> tuple[Path, ...]:
    """Generate the four documented Task 8 XLSX templates."""

    output_dir = Path(output_directory)
    output_dir.mkdir(parents=True, exist_ok=True)
    return tuple(
        generate_dataset_template(
            kind,
            output_dir / str(_TEMPLATE_SPECS[kind]["filename"]),
        )
        for kind in DatasetTemplateKind
    )


def generate_dataset_template(
    kind: DatasetTemplateKind | str,
    output_path: Path | str,
    *,
    example_rows: Sequence[Mapping[str, object]] | None = None,
) -> Path:
    """Generate one workbook with README and formula-safe documented examples."""

    normalized_kind = DatasetTemplateKind(kind)
    spec = _TEMPLATE_SPECS[normalized_kind]
    path = Path(output_path)
    if path.suffix.casefold() != ".xlsx":
        raise ValueError("Dataset template output must use the .xlsx suffix.")
    path.parent.mkdir(parents=True, exist_ok=True)

    headers = tuple(str(header) for header in spec["headers"])
    rows = tuple(example_rows) if example_rows is not None else tuple(spec["rows"])
    for row in rows:
        unknown = set(row) - set(headers)
        if unknown:
            raise ValueError(
                "Template example row contains unknown columns: " + ", ".join(sorted(unknown))
            )

    workbook = Workbook()
    readme = workbook.active
    assert readme is not None
    readme.title = "README"
    readme.append([f"PharmValidate {normalized_kind.value.replace('_', ' ').title()} Template"])
    readme.append([str(spec["purpose"])])
    readme.append(["Required columns: " + ", ".join(headers)])
    readme.append(
        [
            "Example rows are provided on the data sheet. Replace them with your data; "
            "text values that could be interpreted as spreadsheet formulas are escaped."
        ]
    )

    data_sheet = workbook.create_sheet(str(spec["sheet"]))
    data_sheet.append(list(headers))
    for row in rows:
        data_sheet.append([_formula_safe_cell(row.get(header)) for header in headers])
    data_sheet.freeze_panes = "A2"
    data_sheet.auto_filter.ref = data_sheet.dimensions
    workbook.save(path)
    return path


def _formula_safe_cell(value: object) -> object:
    if not isinstance(value, str):
        return value
    stripped = value.lstrip()
    if stripped.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


__all__ = [
    "DatasetTemplateKind",
    "generate_dataset_template",
    "generate_dataset_templates",
]
