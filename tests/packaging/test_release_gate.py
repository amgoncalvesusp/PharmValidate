from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from scripts import verify_release as gate

REVISION = "a" * 40


@pytest.mark.parametrize("parameter", [r"line\n", r"unit\u03bcM", r"PySide6\Qt6Core.dll"])
def test_collected_parameter_identity_preserves_literal_backslashes(
    monkeypatch, tmp_path, parameter
):
    from types import SimpleNamespace

    name = f"test_exact[{parameter}]"
    raw_node = f"tests/unit/test_identity.py::{name}"
    monkeypatch.setattr(
        gate.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=raw_node + "\n")
    )
    nodes = gate.collect_tests(tmp_path, "unit")
    assert nodes == (raw_node,)
    assert gate.case_key(nodes[0]) == ("tests.unit.test_identity", name)
    assert gate.case_key(r"tests\unit\test_identity.py::" + name) == (
        "tests.unit.test_identity",
        name,
    )


def test_gate_rejects_collector_failures_even_with_otherwise_complete_evidence(candidate):
    root, evidence, *_ = candidate
    path = evidence / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["collection_issues"] = ["A duplicate platform contained failing native tests"]
    _write_json(path, manifest)
    assert any("collection" in issue.lower() for issue in gate.verify_release(root, evidence))


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _junit(path: Path, nodes: tuple[str, ...], **properties: str) -> None:
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests=str(len(nodes)), errors="0", failures="0")
    values = ET.SubElement(suite, "properties")
    for name, value in {"revision": REVISION, "tree_clean": "true", **properties}.items():
        ET.SubElement(values, "property", name=name, value=value)
    for node in nodes:
        classname, name = gate.case_key(node)
        ET.SubElement(suite, "testcase", classname=classname, name=name)
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8")


@pytest.fixture
def candidate(tmp_path: Path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    evidence = root / "release-evidence"
    manifest = {"schema_version": 1, "revision": REVISION, "suites": {}, "packages": {}}
    monkeypatch.setattr(gate, "source_identity", lambda _root: (REVISION, True))
    root.joinpath("pyproject.toml").write_text('[project]\nversion="0.1.0"\n', encoding="utf-8")
    collected = {
        name: tuple(node for node in gate.ACCEPTANCE_TESTS if node.startswith(selection))
        or (f"{selection}/test_example.py::test_passes",)
        for name, selection in gate.SUITES.items()
    }
    monkeypatch.setattr(gate, "collect_tests", lambda _root, selection: collected[selection])
    for name, nodes in collected.items():
        locator = f"suites/{name}.xml"
        _junit(evidence / locator, nodes)
        manifest["suites"][name] = locator
    for platform, extension in (("windows", "exe"), ("linux", "AppImage")):
        folder = evidence / platform
        folder.mkdir(parents=True)
        artifact = folder / f"PharmValidate.{extension}"
        artifact.write_bytes(b"synthetic test artifact, not a native release")
        digest = sha256(artifact.read_bytes()).hexdigest()
        notice = "Copyright Example\nPermission granted under MIT."
        package = {
            "name": "example",
            "version": "1.2",
            "license": "MIT",
            "issues": [],
            "source_url": "https://example.org/source",
            "notices": [{"text": notice, "sha256": sha256(notice.encode()).hexdigest()}],
        }
        _write_json(folder / "license-inventory.json", {"schema_version": 1, "packages": [package]})
        _write_json(
            folder / "sbom.json",
            {
                "bomFormat": "CycloneDX",
                "specVersion": "1.5",
                "version": 1,
                "components": [{"type": "library", "name": "example", "version": "1.2"}],
            },
        )
        folder.joinpath("CITATION.cff").write_text(
            "cff-version: 1.2.0\ntitle: PharmValidate\nversion: 0.1.0\n"
            "authors:\n  - family-names: Example\n",
            encoding="utf-8",
        )
        for name in ("LICENSE", "README.md", "THIRD_PARTY_LICENSES.txt"):
            folder.joinpath(name).write_text(notice, encoding="utf-8", newline="")
        tests = gate.NATIVE_TESTS + (
            ("test_windows_install_uninstall",) if platform == "windows" else ()
        )
        _junit(
            folder / "smoke.xml",
            tuple(f"tests/packaging/test_installed_app_smoke.py::{name}" for name in tests),
            platform=platform.title(),
            os_release="native-test-kernel",
            artifact_sha256=digest,
        )
        manifest["packages"][platform] = {
            "archive": artifact.relative_to(evidence).as_posix(),
            "sha256": digest,
            "smoke_junit": f"{platform}/smoke.xml",
            "files": {
                name: sha256(folder.joinpath(name).read_bytes()).hexdigest()
                for name in gate.REQUIRED_FILES
            },
        }
    _write_json(evidence / "manifest.json", manifest)
    return root, evidence, manifest


def test_complete_synthetic_evidence_passes_gate_logic(candidate):
    root, evidence, _manifest = candidate
    assert gate.verify_release(root, evidence) == ()


@pytest.mark.parametrize("mutation", ["missing", "failed", "skipped_required", "partial", "stale"])
def test_missing_failing_partial_and_stale_junit_cannot_pass(candidate, mutation):
    root, evidence, manifest = candidate
    report = evidence / manifest["suites"]["scientific"]
    if mutation == "missing":
        report.unlink()
    else:
        xml = ET.parse(report)
        suite = xml.find("testsuite")
        assert suite is not None
        case = suite.find("testcase")
        assert case is not None
        if mutation == "partial":
            suite.remove(case)
        elif mutation == "stale":
            prop = suite.find("properties/property[@name='revision']")
            assert prop is not None
            prop.set("value", "b" * 40)
        else:
            ET.SubElement(case, "failure" if mutation == "failed" else "skipped")
        xml.write(report, encoding="utf-8")
    assert gate.verify_release(root, evidence)


@pytest.mark.parametrize("mutation", ["artifact", "legal", "linux_missing", "wsl", "revision"])
def test_unproven_native_packages_are_rejected(candidate, mutation):
    root, evidence, manifest = candidate
    package = manifest["packages"]["linux"]
    if mutation == "artifact":
        evidence.joinpath(package["archive"]).write_bytes(b"changed after native smoke")
    elif mutation == "legal":
        evidence.joinpath("linux/LICENSE").write_text("changed", encoding="utf-8")
    elif mutation == "linux_missing":
        manifest["packages"].pop("linux")
    else:
        xml = ET.parse(evidence / package["smoke_junit"])
        name = "os_release" if mutation == "wsl" else "revision"
        prop = xml.find(f"testsuite/properties/property[@name='{name}']")
        assert prop is not None
        prop.set("value", "microsoft-standard-WSL2" if mutation == "wsl" else "b" * 40)
        xml.write(evidence / package["smoke_junit"], encoding="utf-8")
    _write_json(evidence / "manifest.json", manifest)
    assert gate.verify_release(root, evidence)


def test_unknown_license_does_not_pass_even_when_declared_allowed(candidate):
    root, evidence, manifest = candidate
    path = evidence / "windows/license-inventory.json"
    inventory = json.loads(path.read_text(encoding="utf-8"))
    inventory["packages"][0].update({"license": "UNKNOWN", "status": "allowed"})
    _write_json(path, inventory)
    manifest["packages"]["windows"]["files"][path.name] = sha256(path.read_bytes()).hexdigest()
    _write_json(evidence / "manifest.json", manifest)
    assert any("license" in issue.lower() for issue in gate.verify_release(root, evidence))


def test_dirty_checkout_and_missing_actual_evidence_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "source_identity", lambda _root: (REVISION, False))
    issues = gate.verify_release(tmp_path, tmp_path / "missing-evidence")
    assert any("clean" in issue for issue in issues)
    assert any("manifest" in issue for issue in issues)


def _refresh_hash(evidence, manifest, platform, name):
    manifest["packages"][platform]["files"][name] = sha256(
        (evidence / platform / name).read_bytes()
    ).hexdigest()
    _write_json(evidence / "manifest.json", manifest)


@pytest.mark.parametrize("review", ["absent", "incomplete", "stale", "complete"])
def test_review_required_licenses_need_exact_artifact_bound_human_record(candidate, review):
    root, evidence, manifest = candidate
    folder = evidence / "windows"
    path = folder / "license-inventory.json"
    inventory = json.loads(path.read_text(encoding="utf-8"))
    inventory["packages"][0]["license"] = "LGPL-3.0-only"
    _write_json(path, inventory)
    _refresh_hash(evidence, manifest, "windows", path.name)
    if review != "absent":
        document = {
            "revision": REVISION,
            "artifact_sha256": manifest["packages"]["windows"]["sha256"],
            "reviews": [
                {
                    "name": "example",
                    "version": "1.2",
                    "license": "LGPL-3.0-only",
                    "decision": "approved",
                    "reviewer": "Synthetic test reviewer",
                    "reference": "synthetic:unit-test-only",
                    "obligations": "Test obligations",
                    "reviewed_at": "2026-09-04",
                }
            ],
        }
        if review == "incomplete":
            document["reviews"][0]["reviewer"] = ""
        if review == "stale":
            document["artifact_sha256"] = "b" * 64
        _write_json(folder / "license-review.json", document)
        _refresh_hash(evidence, manifest, "windows", "license-review.json")
    issues = gate.verify_release(root, evidence)
    assert bool(issues) is (review != "complete")


@pytest.mark.parametrize("change", ["sbom", "citation", "notices", "citation_yaml"])
def test_consistent_hashes_cannot_hide_inconsistent_adjacent_metadata(candidate, change):
    root, evidence, manifest = candidate
    folder = evidence / "linux"
    if change == "sbom":
        name = "sbom.json"
        document = json.loads((folder / name).read_text(encoding="utf-8"))
        document["components"][0]["version"] = "99"
        _write_json(folder / name, document)
    elif change in {"citation", "citation_yaml"}:
        name = "CITATION.cff"
        document = (folder / name).read_text(encoding="utf-8")
        changed = document.replace("0.1.0", "99.0.0") if change == "citation" else "authors: ["
        (folder / name).write_text(changed, encoding="utf-8")
    else:
        name = "THIRD_PARTY_LICENSES.txt"
        (folder / name).write_text("Original notice was dropped", encoding="utf-8")
    _refresh_hash(evidence, manifest, "linux", name)
    assert gate.verify_release(root, evidence)


def test_native_required_skips_cannot_be_called_success(candidate):
    root, evidence, manifest = candidate
    path = evidence / manifest["packages"]["windows"]["smoke_junit"]
    xml = ET.parse(path)
    case = xml.find("testsuite/testcase[@name='test_windows_install_uninstall']")
    assert case is not None
    ET.SubElement(case, "skipped")
    xml.write(path, encoding="utf-8")
    assert any(
        "test_windows_install_uninstall" in issue for issue in gate.verify_release(root, evidence)
    )


@pytest.mark.parametrize("content", ['{"revision":NaN}', '{"revision":1,"revision":2}'])
def test_nonfinite_or_ambiguous_json_is_rejected(candidate, content):
    root, evidence, _ = candidate
    (evidence / "manifest.json").write_text(content, encoding="utf-8")
    assert gate.verify_release(root, evidence)


def test_evidence_path_traversal_cannot_load_outside_receipts(candidate):
    root, evidence, manifest = candidate
    manifest["suites"]["unit"] = "../outside.xml"
    _write_json(evidence / "manifest.json", manifest)
    assert any("escape" in issue for issue in gate.verify_release(root, evidence))


def test_collection_uses_real_pytest_and_preserves_all_parameter_cases(tmp_path):
    folder = tmp_path / "tests/unit"
    folder.mkdir(parents=True)
    (folder / "test_cases.py").write_text(
        "import pytest\n@pytest.mark.parametrize('value',[1,2])\n"
        "def test_values(value):\n    assert value > 0\n",
        encoding="utf-8",
    )
    assert gate.collect_tests(tmp_path, "unit") == (
        "tests/unit/test_cases.py::test_values[1]",
        "tests/unit/test_cases.py::test_values[2]",
    )


def test_command_exit_and_saved_report_reflect_verification_result(candidate, capsys):
    root, evidence, _ = candidate
    report = evidence / "gate-result.json"
    arguments = ["--root", str(root), "--evidence-dir", str(evidence), "--json-output", str(report)]
    assert gate.main(arguments) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["release_ready"] is True
    (evidence / "linux/LICENSE").unlink()
    assert gate.main(arguments) == 1
    assert json.loads(report.read_text(encoding="utf-8"))["release_ready"] is False
    assert '"release_ready": false' in capsys.readouterr().out


def test_original_crlf_license_notices_are_compared_without_newline_normalization(candidate):
    root, evidence, manifest = candidate
    folder = evidence / "windows"
    inventory = json.loads((folder / "license-inventory.json").read_text(encoding="utf-8"))
    original = "Copyright Example\r\nFull original license notice.\r\n"
    inventory["packages"][0]["notices"][0]["text"] = original
    _write_json(folder / "license-inventory.json", inventory)
    (folder / "THIRD_PARTY_LICENSES.txt").write_bytes(original.encode("utf-8"))
    for name in ("license-inventory.json", "THIRD_PARTY_LICENSES.txt"):
        _refresh_hash(evidence, manifest, "windows", name)
    assert gate.verify_release(root, evidence) == ()
