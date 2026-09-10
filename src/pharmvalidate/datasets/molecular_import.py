from __future__ import annotations

from pathlib import Path

from pharmvalidate.chemistry.io import parse_molecule_payload

GENERATED_COLUMNS = ("molecule_id", "smiles", "record_index", "molecule_name")


def molecular_table(
    source: Path,
    payload: bytes,
    *,
    max_records: int,
) -> tuple[tuple[str, ...], tuple[dict[str, object], ...]]:
    """Project chemical records into rows without inventing scientific labels/scores.

    Generated columns are stable. Raw properties retain names unless they collide
    case-insensitively; each collision gains another ``source:`` prefix. SMILES
    encode input connectivity/stereochemistry, not original coordinate ensembles.
    Record indices are 1-based chemical records, not physical text line numbers.
    Limits: 5 MB, 1,000 records, 1,000 atoms/record, 256 source property columns.
    """
    batch = parse_molecule_payload(source, payload, max_records=min(max_records, 1_000))
    if batch.failures:
        failure = batch.failures[0]
        raise ValueError(
            f"Cannot import molecular record {failure.source_locator.record_index}: "
            f"{failure.message} No records were imported; correct the source and retry."
        )
    property_names = sorted(
        {key for molecule in batch.successes for key in molecule.source_properties}
    )
    if len(property_names) > 256:
        raise ValueError(
            "Molecular dataset property-column limit exceeded (256 source properties)."
        )
    occupied = {column.casefold() for column in GENERATED_COLUMNS}
    mapped_properties: dict[str, str] = {}
    # Resolve shallow names first: smiles -> source:smiles, then source:smiles
    # -> source:source:smiles. All source values remain accessible.
    for original in sorted(property_names, key=lambda name: (name.count("source:"), name)):
        column = original
        while column.casefold() in occupied:
            column = "source:" + column
        mapped_properties[original] = column
        occupied.add(column.casefold())
    columns = (*GENERATED_COLUMNS, *mapped_properties.values())
    rows = tuple(
        {
            "molecule_id": molecule.record.user_id,
            "smiles": molecule.record.isomeric_smiles,
            "record_index": molecule.source_locator.record_index,
            "molecule_name": molecule.source_locator.record_name,
            **{
                column: molecule.source_properties.get(original)
                for original, column in mapped_properties.items()
            },
        }
        for molecule in batch.successes
    )
    return columns, rows
