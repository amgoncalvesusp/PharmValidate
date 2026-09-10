"""Release license gates exercise installed metadata and external command behavior."""

import hashlib
import json
import subprocess
import sys
from email.message import Message
from pathlib import Path

import pytest

from scripts.generate_third_party_licenses import (
    collect_inventory,
    license_status,
    normalize_reviewed_metadata,
    render_notices,
    verify_inventory,
)


@pytest.mark.parametrize(
    "name,selected",
    [
        ("contourpy", "BSD-3-Clause"),
        ("cycler", "BSD-3-Clause"),
        ("jinja2", "BSD-3-Clause"),
        ("kiwisolver", "BSD-3-Clause"),
        ("packaging", "BSD-2-Clause"),
        ("python-dateutil", "BSD-3-Clause"),
    ],
)
def test_reviewed_metadata_requires_exact_original_evidence(name, selected):
    from scripts.generate_third_party_licenses import ROOT

    original = next(
        item
        for item in json.loads((ROOT / "license-inventory.json").read_text(encoding="utf-8"))[
            "packages"
        ]
        if item["name"] == name
    )
    original = {**original, "license": "UNKNOWN"}
    normalized = normalize_reviewed_metadata(original)
    assert normalized["license"] == selected
    assert normalized["notices"] == original["notices"]
    assert normalized["license_metadata"] == original["license_metadata"]
    assert normalized["license_normalization"]["source_urls"]
    assert original["license"] == "UNKNOWN"
    unix_notices = [
        {
            **notice,
            "text": notice["text"].replace("\r\n", "\n"),
            "sha256": hashlib.sha256(
                notice["text"].replace("\r\n", "\n").encode("utf-8")
            ).hexdigest(),
        }
        for notice in original["notices"]
    ]
    assert normalize_reviewed_metadata({**original, "notices": unix_notices})["license"] == selected
    assert normalize_reviewed_metadata({**original, "version": "999"})["license"] == "UNKNOWN"
    changed = [
        {**notice, "text": notice["text"] + "Additional restrictions"}
        for notice in original["notices"]
    ]
    assert normalize_reviewed_metadata({**original, "notices": changed})["license"] == "UNKNOWN"
    changed = [
        {**notice, "sha256": hashlib.sha256(notice["text"].encode()).hexdigest()}
        for notice in changed
    ]
    assert normalize_reviewed_metadata({**original, "notices": changed})["license"] == "UNKNOWN"
    assert (
        normalize_reviewed_metadata({**original, "notices": original["notices"] * 2})["license"]
        == "UNKNOWN"
    )
    assert (
        normalize_reviewed_metadata({**original, "license_metadata": "Additional restrictions"})[
            "license"
        ]
        == "UNKNOWN"
    )
    tampered = {**normalized, "notices": changed}
    assert any(
        "reviewed metadata" in issue
        for issue in verify_inventory({"schema_version": 1, "packages": [tampered]})
    )


def test_composite_packages_are_not_blanket_normalized():
    from scripts.generate_third_party_licenses import ROOT

    inventory = json.loads((ROOT / "license-inventory.json").read_text(encoding="utf-8"))
    for package in inventory["packages"]:
        if package["name"] in {"matplotlib", "reportlab", "pandas", "scipy"}:
            assert (
                normalize_reviewed_metadata({**package, "license": "UNKNOWN"})["license"]
                == "UNKNOWN"
            )


def test_unknown_license_exits_nonzero(tmp_path):
    inventory = tmp_path / "inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "packages": [
                    {
                        "name": "fake-package",
                        "version": "1.0",
                        "license": "UNKNOWN",
                        "source_url": "https://example.org/source",
                        "notices": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "scripts/generate_third_party_licenses.py",
            "--inventory-input",
            str(inventory),
            "--output-dir",
            str(tmp_path),
            "--verify",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "fake-package 1.0" in result.stderr


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("MIT", "allowed"),
        ("BSD-3-Clause", "allowed"),
        ("LGPL-3.0-only", "review-required"),
        ("GPL-3.0-only", "review-required"),
        ("MIT AND Proprietary", "forbidden"),
        ("UNKNOWN", "unknown"),
        ("BSD", "unknown"),
        ("MIT OR Mystery-License", "unknown"),
    ],
)
def test_license_policy_is_fail_closed(expression, expected):
    assert license_status(expression) == expected


def test_collection_retains_installed_notice_and_version(tmp_path):
    notice = tmp_path / "example-1.2.dist-info" / "licenses" / "LICENSE"
    notice.parent.mkdir(parents=True)
    text = "Copyright original author\nFull license conditions.\n"
    notice.write_text(text, encoding="utf-8", newline="")

    class InstalledDistribution:
        version = "1.2"
        files = (Path("example-1.2.dist-info/licenses/LICENSE"),)
        requires = ()
        metadata = Message()
        metadata["Name"] = "example"
        metadata["License-Expression"] = "MIT"
        metadata["Project-URL"] = "Source, https://example.org/source"

        def locate_file(self, path):
            return tmp_path / path

    result = collect_inventory([InstalledDistribution()], profile="environment")
    package = result["packages"][0]
    assert package["name"] == "example"
    assert package["version"] == "1.2"
    assert package["source_url"] == "https://example.org/source"
    assert package["notices"][0]["text"] == text
    assert text in render_notices(result)
    assert verify_inventory(result) == ()


def test_missing_notices_cannot_pass_with_an_allowed_identifier():
    inventory = {
        "schema_version": 1,
        "packages": [
            {
                "name": "example",
                "version": "1.0",
                "license": "MIT",
                "source_url": "https://example.org/source",
                "notices": [],
            }
        ],
    }
    assert any("notice" in issue for issue in verify_inventory(inventory))


def test_empty_inventory_cannot_pass():
    assert verify_inventory({"schema_version": 1, "packages": []})


def test_sbom_schema_validator_rejects_broken_document():
    from scripts.generate_sbom import validate_sbom

    with pytest.raises(ValueError, match="schema"):
        validate_sbom('{"bomFormat": "NotCycloneDX", "specVersion": "1.5"}')


def test_live_runtime_inventory_and_sbom_are_consistent_and_reproducible(tmp_path):
    from scripts.generate_sbom import generate_sbom, validate_sbom

    inventory = collect_inventory()
    names = {item["name"] for item in inventory["packages"]}
    assert {"pyside6", "pydantic", "polars-runtime-32", "reportlab"} <= names
    assert "pytest" not in names
    qt = next(item for item in inventory["packages"] if item["name"] == "pyside6")
    supplemental = [item for item in qt["notices"] if item["origin"] == "supplemental"]
    assert {item["path"] for item in supplemental} == {
        "supplemental/GPL-3.0.txt",
        "supplemental/LGPL-3.0.txt",
    }
    reportlab = next(item for item in inventory["packages"] if item["name"] == "reportlab")
    assert any("DarkGarden-copying-gpl.txt" in item["path"] for item in reportlab["notices"])
    assert collect_inventory() == inventory
    output = tmp_path / "sbom.json"
    generate_sbom(output)
    first = output.read_bytes()
    generate_sbom(output)
    assert output.read_bytes() == first
    document = first.decode("utf-8")
    validate_sbom(document)
    components = json.loads(document)["components"]
    assert {(item["name"].lower().replace("_", "-"), item["version"]) for item in components} == {
        (item["name"], item["version"]) for item in inventory["packages"]
    }


def test_inventory_cli_preserves_outputs_when_policy_blocks(tmp_path):
    from scripts.generate_third_party_licenses import main

    assert main(["--verify", "--output-dir", str(tmp_path)]) == 1
    assert (tmp_path / "THIRD_PARTY_LICENSES.txt").stat().st_size > 1000
    assert (
        len(
            json.loads((tmp_path / "license-inventory.json").read_text(encoding="utf-8"))[
                "packages"
            ]
        )
        > 10
    )


def test_malformed_inventory_fails_cleanly(tmp_path, capsys):
    from scripts.generate_third_party_licenses import main

    source = tmp_path / "bad.json"
    source.write_text("{", encoding="utf-8")
    assert main(["--inventory-input", str(source)]) == 1
    assert "License inventory failed" in capsys.readouterr().err


def test_missing_runtime_dependency_fails_collection():
    with pytest.raises(ValueError, match="Missing or incompatible"):
        collect_inventory([])


def test_sbom_cli_success_and_failure(tmp_path, monkeypatch, capsys):
    import scripts.generate_sbom as sbom

    assert sbom.main(["--output", str(tmp_path / "sbom.json")]) == 0

    def fail(*args, **kwargs):
        raise ValueError("invalid test schema")

    monkeypatch.setattr(sbom, "generate_sbom", fail)
    assert sbom.main([]) == 1
    assert "invalid test schema" in capsys.readouterr().err


def test_complete_mit_metadata_is_recognized_but_added_terms_are_not():
    from importlib.metadata import distribution

    from scripts.generate_third_party_licenses import _license

    mit_text = str(distribution("polars").metadata["License"])

    class DistributionMetadata:
        metadata = Message()
        metadata["License"] = mit_text

    assert _license(DistributionMetadata()) == ("MIT", "complete License text")
    restricted = DistributionMetadata()
    restricted.metadata = Message()
    restricted.metadata["License"] = mit_text + "\nAdditional proprietary restrictions apply."
    assert _license(restricted)[0] == "UNKNOWN"


def test_bundle_retains_own_license_and_citation_separate_from_dependency_notices(tmp_path):
    from scripts.generate_third_party_licenses import ROOT, bundle_documents

    inventory = {"schema_version": 1, "packages": []}
    bundle_documents(inventory, tmp_path)
    assert (tmp_path / "LICENSE").read_text(encoding="utf-8") == (ROOT / "LICENSE").read_text(
        encoding="utf-8"
    )
    assert "license: MIT" in (tmp_path / "CITATION.cff").read_text(encoding="utf-8")
    assert "Permission is hereby granted" not in (tmp_path / "THIRD_PARTY_LICENSES.txt").read_text(
        encoding="utf-8"
    )
