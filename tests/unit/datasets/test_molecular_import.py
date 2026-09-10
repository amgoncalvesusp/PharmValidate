from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.chemistry.io import ChemistryInputError, parse_molecule_payload, parse_molecules
from pharmvalidate.datasets import DatasetImportError, preview_dataset

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "molecules"


def _sdf(*properties: tuple[str, str], name: str = "ethanol") -> str:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    molecule.SetProp("_Name", name)
    block = Chem.MolToMolBlock(molecule)
    return block + "".join(f">  <{key}>\n{value}\n\n" for key, value in properties) + "$$$$\n"


def test_sdf_preview_preserves_properties_and_generated_columns(tmp_path: Path) -> None:
    source = tmp_path / "screen.sdf"
    source.write_text(
        _sdf(
            ("smiles", "raw"),
            ("source:smiles", "also raw"),
            ("_Name", "property name"),
            ("Score", "001.2300"),
            ("Class", "active"),
        ),
        encoding="utf-8",
    )
    original = source.read_bytes()
    preview = preview_dataset(source)
    row = preview.source_rows[0]
    assert row["molecule_id"] == "ethanol"
    assert row["smiles"] == "CCO"
    assert row["source:smiles"] == "raw"
    assert row["source:source:smiles"] == "also raw"
    assert row["_Name"] == "property name"
    assert row["Score"] == "001.2300"
    assert preview.unique_class_values == ("active",)
    assert preview.source_format.value == "sdf"
    assert preview.source_row_numbers == (1,)
    assert row["record_index"] == 1
    assert row["molecule_name"] == "ethanol"
    assert preview.source_sha256 == sha256(original).hexdigest()
    assert source.read_bytes() == original
    with pytest.raises(TypeError):
        row["smiles"] = "N"  # type: ignore[index]


def test_multi_mol2_retains_every_record_and_names(tmp_path: Path) -> None:
    original = (FIXTURES / "ethanol_explicit.mol2").read_text(encoding="utf-8")
    source = tmp_path / "multi.mol2"
    source.write_text(original + "\n" + original, encoding="utf-8")
    preview = preview_dataset(source)
    assert preview.row_count == 2
    assert preview.source_row_numbers == (1, 2)
    assert all(row["molecule_name"] for row in preview.source_rows)
    assert all(row["smiles"] for row in preview.source_rows)
    assert "class" not in preview.source_rows[0]
    assert "score" not in preview.source_rows[0]
    assert len(preview.duplicate_candidate_ids) == 1


@pytest.mark.parametrize(
    "payload,match",
    [
        (_sdf(("Score", "1"), ("Score", "2")), "duplicate"),
        (_sdf(("", "1")), "blank"),
        (_sdf() + "invalid\n$$$$\n", "record 2"),
        ("$$$$\n" + _sdf(), "empty"),
        (_sdf() + _sdf(), "record limit"),
    ],
)
def test_molecular_preview_rejects_without_dropping_records(
    tmp_path: Path,
    payload: str,
    match: str,
) -> None:
    source = tmp_path / "bad.sdf"
    source.write_text(payload, encoding="utf-8")
    with pytest.raises(DatasetImportError, match=match):
        preview_dataset(source, max_rows=1 if match == "record limit" else 100)


def test_molecular_preview_does_not_accept_tabular_options(tmp_path: Path) -> None:
    source = tmp_path / "input.sdf"
    source.write_text(_sdf(), encoding="utf-8")
    with pytest.raises(DatasetImportError, match="header"):
        preview_dataset(source, header_row=2)
    with pytest.raises(DatasetImportError, match="worksheet"):
        preview_dataset(source, sheet_name="Data")


def test_molecular_preview_checks_atom_count_before_rdkit(tmp_path: Path) -> None:
    source = tmp_path / "large.sdf"
    source.write_text(
        "large\n\n\n  0  0  0     0  0            999 V3000\n"
        "M  V30 BEGIN CTAB\nM  V30 COUNTS 1001 0 0 0 0\n"
        "M  END\n$$$$\n",
        encoding="utf-8",
    )
    with pytest.raises(DatasetImportError, match="atom limit"):
        preview_dataset(source)


def test_snapshot_parser_never_requires_or_reopens_source(tmp_path: Path) -> None:
    source = tmp_path / "not_on_disk.sdf"
    parsed = parse_molecule_payload(source, _sdf().encode("utf-8"))
    assert parsed.success_count == 1
    assert not source.exists()


def test_properties_are_missing_not_fabricated_and_keep_multiline_text(tmp_path: Path) -> None:
    source = tmp_path / "mixed.sdf"
    source.write_text(
        _sdf(("score", "  001.500  "), ("notes", "  first  \nsecond"))
        + _sdf(("Score", "2"), name="another"),
        encoding="utf-8",
    )
    preview = preview_dataset(source)
    assert preview.source_rows[0]["source:score"] == "  001.500  "
    assert preview.source_rows[0]["notes"] == "  first  \nsecond"
    assert preview.source_rows[1]["source:score"] is None
    assert preview.missing_counts["source:score"] == 1
    assert preview.unique_class_values == ()


@pytest.mark.parametrize(
    "payload,match",
    [
        (_sdf((" score ", "1")), "whitespace"),
        (_sdf(*((f"P{index}", "1") for index in range(257))), "property limit"),
        (_sdf(("X" * 257, "value")), "property limit"),
        (_sdf(("notes", "x" * 1_000_000)), "byte limit"),
        ("\udc80", "UTF-8"),
    ],
    ids=["whitespace", "property-count", "property-name", "record-bytes", "encoding"],
)
def test_source_metadata_limits(tmp_path: Path, payload: str, match: str) -> None:
    source = tmp_path / "metadata.sdf"
    source.write_bytes(payload.encode("utf-8", errors="surrogateescape"))
    with pytest.raises(DatasetImportError, match=match):
        preview_dataset(source)


def test_dataset_union_property_limit(tmp_path: Path) -> None:
    source = tmp_path / "wide.sdf"
    source.write_text(
        _sdf(*((f"first{index}", "1") for index in range(140)))
        + _sdf(*((f"second{index}", "1") for index in range(140))),
        encoding="utf-8",
    )
    with pytest.raises(DatasetImportError, match="property-column limit"):
        preview_dataset(source)


@pytest.mark.parametrize("prefix", ["garbage\n", "@<TRIPOS>INVALID\n"])
def test_mol2_rejects_uninterpreted_preamble(tmp_path: Path, prefix: str) -> None:
    source = tmp_path / "preamble.mol2"
    source.write_text(prefix + (FIXTURES / "ethanol_explicit.mol2").read_text(), encoding="utf-8")
    with pytest.raises(DatasetImportError, match="unexpected data"):
        preview_dataset(source)


def test_mol2_rejects_bad_second_record_instead_of_truncating(tmp_path: Path) -> None:
    source = tmp_path / "partial.mol2"
    source.write_text(
        (FIXTURES / "ethanol_explicit.mol2").read_text() + "\n@<TRIPOS>MOLECULE\nbad\n",
        encoding="utf-8",
    )
    with pytest.raises(DatasetImportError, match="record 2"):
        preview_dataset(source)


def test_parser_limits_are_validated_before_reading(tmp_path: Path) -> None:
    source = tmp_path / "not_existing.sdf"
    with pytest.raises(ValueError, match="positive"):
        parse_molecules(source, max_file_size_bytes=-1)
    with pytest.raises(ValueError, match="positive"):
        parse_molecule_payload(source, b"", max_records=0)
    with pytest.raises(ChemistryInputError, match="atom limit"):
        parse_molecule_payload(source, _sdf().encode(), max_atoms_per_record=2)


def test_duplicate_summary_uses_resolved_id_even_with_raw_id_property(tmp_path: Path) -> None:
    source = tmp_path / "ids.sdf"
    source.write_text((_sdf(("ID", "cmp-1")) * 2).replace("$$$$\n", "$$$$  \n"), encoding="utf-8")
    preview = preview_dataset(source)
    assert preview.row_count == 2
    assert preview.duplicate_candidate_ids == ("cmp-1",)
    assert preview.source_rows[0]["ID"] == "cmp-1"


def test_malformed_property_header_is_not_silently_dropped(tmp_path: Path) -> None:
    source = tmp_path / "malformed.sdf"
    source.write_text(_sdf(("Score", "1")).replace(">  <Score>", "> Score"), encoding="utf-8")
    with pytest.raises(DatasetImportError, match="malformed SDF property"):
        preview_dataset(source)
