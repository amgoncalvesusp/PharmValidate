"""Fail closed unless a clean release revision has complete, artifact-bound evidence."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SUITES = {
    "unit": "tests/unit",
    "scientific": "tests/scientific",
    "integration": "tests/integration",
    "golden": "tests/scientific/test_golden_validation_suite.py",
    "gui": "tests/gui",
    "docs": "tests/docs",
    "packaging": "tests/packaging",
}
ACCEPTANCE_TESTS = (
    "tests/scientific/test_roc_metrics.py::test_perfect_and_reverse_rankings_have_auc_one_and_zero",
    "tests/scientific/test_roc_metrics.py::test_positive_strictly_monotonic_transform_preserves_auc",
    "tests/scientific/test_roc_metrics.py::test_permutation_does_not_change_scientific_roc_result",
    "tests/scientific/test_roc_metrics.py::test_random_rankings_average_near_one_half_over_fixed_seeds",
    "tests/scientific/test_conformer_collapsing.py::test_five_hundred_conformers_of_one_active_parent_are_one_positive_sample",
    "tests/scientific/test_roc_metrics.py::test_hit_status_classification_excludes_missing_failed_and_counts_completed_no_hit",
    "tests/scientific/test_reference_registry.py::test_registry_has_stable_versioned_ids_and_complete_required_mapping",
    "tests/scientific/test_golden_validation_suite.py::test_frozen_scenario_metrics",
    "tests/scientific/test_golden_validation_suite.py::test_oracle_registry_has_seven_scenarios_and_no_self_oracle_generator",
    "tests/integration/test_project_roundtrip.py::test_v0_migration_is_pure_and_produces_valid_v1_manifest",
    "tests/integration/test_project_roundtrip.py::test_project_roundtrip_relocates_and_resolves_relative_artifacts",
    "tests/integration/test_project_bundle.py::test_portable_bundle_roundtrip_includes_all_allowlisted_payloads",
    "tests/integration/test_plot_exports.py::test_tiff_export_preserves_requested_dpi_and_pixel_dimensions",
    "tests/integration/test_reports.py::test_html_is_self_contained_escaped_and_contains_required_semantics",
    "tests/integration/test_reports.py::test_pdf_is_multipage_and_semantically_equivalent_when_extractor_available",
    "tests/integration/test_batch_mode.py::test_cli_executes_report_recipe_without_importing_qt",
    "tests/unit/test_lazy_imports.py::test_root_import_does_not_load_optional_native_dependencies",
    "tests/unit/test_lazy_imports.py::test_fresh_gui_import_creates_and_closes_an_offscreen_window",
)
NATIVE_TESTS = (
    "test_native_gui_launch",
    "test_native_cli_help",
    "test_native_chemistry_conversion_conformers",
    "test_native_report_plot_export",
    "test_native_license_access",
    "test_native_runtime_is_frozen",
)
REQUIRED_FILES = (
    "LICENSE",
    "CITATION.cff",
    "THIRD_PARTY_LICENSES.txt",
    "license-inventory.json",
    "sbom.json",
    "README.md",
)


@dataclass(frozen=True)
class JunitEvidence:
    properties: Mapping[str, str]
    cases: Mapping[tuple[str, str], str]


def source_identity(root: Path) -> tuple[str, bool]:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()
    return revision, not status


def collect_tests(root: Path, suite: str) -> tuple[str, ...]:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", SUITES[suite]],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=90,
        check=True,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    nodes = tuple(
        line.strip()
        for line in result.stdout.splitlines()
        if line.startswith(("tests/", "tests\\")) and "::" in line
    )
    if not nodes or len(nodes) != len(set(nodes)):
        raise ValueError(f"{suite}: pytest collection is empty or duplicated")
    return nodes


def case_key(node: str) -> tuple[str, str]:
    path, *parts = node.split("::")
    classname = path.removesuffix(".py").replace("\\", "/").replace("/", ".")
    return ".".join((classname, *parts[:-1])), parts[-1]


def _safe_file(root: Path, locator: object) -> Path:
    if not isinstance(locator, str) or not locator or "\\" in locator or ":" in locator:
        raise ValueError("Evidence locator must be a portable relative path")
    if locator.startswith("/") or any(part in {"", ".", ".."} for part in locator.split("/")):
        raise ValueError("Evidence locator must not escape its directory")
    candidate = root / locator
    for probe in (candidate, *candidate.parents):
        metadata = probe.stat(follow_symlinks=False)
        reparse = getattr(metadata, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        )
        if stat.S_ISLNK(metadata.st_mode) or reparse:
            raise ValueError("Evidence paths must not traverse links or reparse points")
    if not candidate.is_file() or not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError("Evidence must be a regular file inside its directory")
    return candidate


def _small_bytes(path: Path) -> bytes:
    if path.stat().st_size > 10_000_000:
        raise ValueError(f"Evidence metadata is too large: {path.name}")
    return path.read_bytes()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("Evidence JSON has duplicate keys")
    return dict(pairs)


def _json(path: Path) -> dict[str, Any]:
    result = json.loads(
        _small_bytes(path), object_pairs_hook=_unique_object, parse_constant=_reject_json_constant
    )
    if not isinstance(result, dict):
        raise ValueError("Evidence JSON must be an object")
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Evidence JSON contains non-finite constant {value}")


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _junit(path: Path, revision: str) -> JunitEvidence:
    payload = _small_bytes(path)
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise ValueError("JUnit must not contain document types or entities")
    root = ET.fromstring(payload)
    properties = [(item.get("name", ""), item.get("value", "")) for item in root.iter("property")]
    props = dict(properties)
    if any(props[name] != value for name, value in properties):
        raise ValueError("JUnit has conflicting properties")
    if props.get("revision") != revision or props.get("tree_clean") != "true":
        raise ValueError("JUnit revision/clean-tree provenance does not match the release")
    cases = tuple(root.iter("testcase"))
    results = {
        (case.get("classname", ""), case.get("name", "")): _case_status(case) for case in cases
    }
    if not results or len(results) != len(cases) or any(not all(key) for key in results):
        raise ValueError("JUnit has empty, missing or duplicated test identities")
    if "failed" in results.values():
        raise ValueError("JUnit contains failed/error testcases")
    for suite in root.iter("testsuite"):
        if int(suite.get("failures", "0")) or int(suite.get("errors", "0")):
            raise ValueError("JUnit suite reports errors/failures")
    return JunitEvidence(props, results)


def _case_status(case: ET.Element) -> str:
    if case.find("failure") is not None or case.find("error") is not None:
        return "failed"
    return "skipped" if case.find("skipped") is not None else "passed"


def _suite(root: Path, evidence: Path, manifest: dict, name: str, revision: str) -> None:
    locator = manifest.get("suites", {}).get(name)
    report = _junit(_safe_file(evidence, locator), revision)
    expected = frozenset(case_key(node) for node in collect_tests(root, name))
    if expected != frozenset(report.cases):
        raise ValueError(f"{name}: JUnit does not contain the complete collected suite")
    required = tuple(node for node in ACCEPTANCE_TESTS if node.startswith(SUITES[name]))
    for node in required:
        module, test = case_key(node)
        outcomes = tuple(
            status
            for (cls, item), status in report.cases.items()
            if cls == module and item.split("[", 1)[0] == test
        )
        if not outcomes or any(status != "passed" for status in outcomes):
            raise ValueError(f"Acceptance test missing or skipped: {node}")


def _package(root: Path, evidence: Path, manifest: dict, platform: str, revision: str) -> None:
    package = manifest.get("packages", {}).get(platform)
    if not isinstance(package, dict):
        raise ValueError(f"Missing native {platform} package proof")
    archive = _safe_file(evidence, package.get("archive"))
    extension = ".exe" if platform == "windows" else ".AppImage"
    if archive.suffix != extension or archive.stat().st_size == 0:
        raise ValueError(f"Native {platform} candidate must be a nonempty {extension} artifact")
    digest = _digest(archive)
    if digest != package.get("sha256"):
        raise ValueError("Release artifact hash does not match its native proof")
    report = _junit(_safe_file(evidence, package.get("smoke_junit")), revision)
    _native_report(report, platform, digest)
    files = package.get("files", {})
    for name in REQUIRED_FILES:
        path = _safe_file(archive.parent, name)
        if not path.stat().st_size or _digest(path) != files.get(name):
            raise ValueError(f"Adjacent release file is missing, empty or changed: {name}")
    _legal_files(root, archive.parent, revision, digest, files)


def _native_report(report: JunitEvidence, platform: str, digest: str) -> None:
    props = report.properties
    if props.get("platform") != platform.title() or props.get("artifact_sha256") != digest:
        raise ValueError("Native smoke platform/artifact identity does not match")
    release = props.get("os_release", "").lower()
    if not release or (
        platform == "linux" and any(word in release for word in ("microsoft", "wsl"))
    ):
        raise ValueError("Native OS proof is absent or only WSL")
    required = NATIVE_TESTS + (("test_windows_install_uninstall",) if platform == "windows" else ())
    for name in required:
        outcomes = tuple(
            status for (_, test), status in report.cases.items() if test.split("[", 1)[0] == name
        )
        if not outcomes or any(status != "passed" for status in outcomes):
            raise ValueError(f"Native smoke testcase missing or skipped: {name}")


def _legal_files(root: Path, folder: Path, revision: str, digest: str, files: dict) -> None:
    from packaging.utils import canonicalize_name

    try:
        from .generate_sbom import validate_sbom
        from .generate_third_party_licenses import verify_inventory
    except ImportError:
        from generate_sbom import validate_sbom
        from generate_third_party_licenses import verify_inventory
    inventory = _json(folder / "license-inventory.json")
    issues = verify_inventory(inventory)
    reviewed = _reviewed_licenses(folder, revision, digest, files, inventory)
    unresolved = tuple(issue for issue in issues if issue not in reviewed)
    if unresolved:
        raise ValueError("License inventory: " + "; ".join(unresolved))
    _citation(root, folder / "CITATION.cff")
    sbom_text = _small_bytes(folder / "sbom.json").decode("utf-8")
    validate_sbom(sbom_text)
    sbom = json.loads(sbom_text)
    components = {
        (canonicalize_name(item["name"]), item.get("version"))
        for item in sbom.get("components", [])
    }
    packages = {
        (canonicalize_name(item["name"]), item["version"]) for item in inventory["packages"]
    }
    if not packages or components != packages:
        raise ValueError("SBOM and license inventory package versions differ")
    notices = (folder / "THIRD_PARTY_LICENSES.txt").read_bytes().decode("utf-8")
    if any(
        notice["text"] not in notices
        for package in inventory["packages"]
        for notice in package.get("notices", [])
    ):
        raise ValueError("Original dependency notices are missing from the adjacent license file")


def _reviewed_licenses(
    folder: Path, revision: str, digest: str, files: dict, inventory: dict
) -> tuple[str, ...]:
    try:
        from .generate_third_party_licenses import license_status
    except ImportError:
        from generate_third_party_licenses import license_status
    pending = tuple(
        item
        for item in inventory.get("packages", [])
        if license_status(str(item.get("license", "UNKNOWN"))) == "review-required"
    )
    if not pending:
        return ()
    path = _safe_file(folder, "license-review.json")
    if _digest(path) != files.get("license-review.json"):
        raise ValueError("Required legal review hash is missing or changed")
    document = _json(path)
    if document.get("revision") != revision or document.get("artifact_sha256") != digest:
        raise ValueError("Legal review does not cover the release revision and artifact")
    for package in pending:
        matches = tuple(
            item
            for item in document.get("reviews", [])
            if all(item.get(key) == package[key] for key in ("name", "version", "license"))
        )
        if len(matches) != 1 or matches[0].get("decision") != "approved":
            raise ValueError(f"Required legal review is absent: {package['name']}")
        if any(
            not isinstance(matches[0].get(key), str) or not matches[0][key].strip()
            for key in ("reviewer", "reference", "obligations", "reviewed_at")
        ):
            raise ValueError("Legal review needs reviewer, reference, obligations and review date")
    return tuple(
        f"{item['name']} {item['version']}: review-required license {item['license']}"
        for item in pending
    )


def _citation(root: Path, path: Path) -> None:
    import yaml

    try:
        citation = yaml.safe_load(_small_bytes(path))
    except yaml.YAMLError as exc:
        raise ValueError("Citation metadata is invalid YAML") from exc
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    if not isinstance(citation, dict) or citation.get("cff-version") != "1.2.0":
        raise ValueError("Citation metadata must declare CFF 1.2.0")
    if citation.get("title") != "PharmValidate" or str(citation.get("version")) != version:
        raise ValueError("Citation title/version does not match the release")
    authors = citation.get("authors")
    if (
        not isinstance(authors, list)
        or not authors
        or not all(isinstance(author, dict) and author.get("family-names") for author in authors)
    ):
        raise ValueError("Citation metadata has no named authors")


def _issue(label: str, action) -> tuple[str, ...]:
    try:
        action()
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        ImportError,
        ET.ParseError,
        subprocess.SubprocessError,
    ) as exc:
        return (f"{label}: {str(exc)[:1000]}",)
    return ()


def verify_release(root: Path, evidence: Path) -> tuple[str, ...]:
    try:
        revision, clean = source_identity(root)
    except (OSError, subprocess.SubprocessError) as exc:
        return (f"Cannot verify release source revision: {exc}",)
    issues = () if clean else ("Release source checkout must be clean.",)
    try:
        manifest = _json(_safe_file(evidence, "manifest.json"))
        if (
            type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1
            or not re.fullmatch(r"[0-9a-f]{40}", revision)
        ):
            raise ValueError("Invalid evidence schema or source revision")
        if manifest.get("revision") != revision:
            raise ValueError("Evidence manifest targets a different revision")
        collection_issues = manifest.get("collection_issues", [])
        if not isinstance(collection_issues, list) or collection_issues:
            raise ValueError("Evidence collection has unresolved issues")
    except (OSError, ValueError, TypeError) as exc:
        return issues + (f"Release evidence manifest: {exc}",)
    for suite in SUITES:
        issues += _issue(
            suite, lambda suite=suite: _suite(root, evidence, manifest, suite, revision)
        )
    for platform in ("windows", "linux"):
        issues += _issue(
            platform,
            lambda platform=platform: _package(root, evidence, manifest, platform, revision),
        )
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / "release-evidence")
    parser.add_argument("--json-output", type=Path)
    args = parser.parse_args(argv)
    issues = verify_release(args.root, args.evidence_dir)
    report = {"release_ready": not issues, "issues": issues}
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    print(serialized)
    if args.json_output is not None:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(serialized + "\n", encoding="utf-8")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
