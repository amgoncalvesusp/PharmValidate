import importlib.util
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import collect_release_evidence as collector

REVISION = "a" * 40


@pytest.fixture
def source(tmp_path: Path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collector.gate, "source_identity", lambda root: (REVISION, True))
    monkeypatch.setattr(collector, "_validate_platform", lambda *args: ())
    return root


def _collect(root: Path, folder: Path, platform: str):
    binary = folder / "built" / ("candidate.exe" if platform == "windows" else "candidate.AppImage")
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"a native candidate fixture")
    legal = folder / "legal"
    legal.mkdir()
    for name in collector.gate.REQUIRED_FILES:
        (legal / name).write_text("existing fixture " + name, encoding="utf-8")
    suites = folder / "suite-inputs"
    suites.mkdir()
    for name in collector.gate.SUITES:
        (suites / f"{name}.xml").write_text("raw junit " + name, encoding="utf-8")
    smoke = folder / "native.xml"
    smoke.write_text("raw native junit", encoding="utf-8")
    destination = folder / "evidence"
    document = collector.collect_platform(
        root,
        destination,
        platform,
        binary.parent,
        suites,
        smoke,
        legal,
    )
    return destination, document


def test_collector_binds_existing_bytes_and_preserves_raw_junit(source, tmp_path):
    output, manifest = _collect(source, tmp_path / "windows", "windows")
    assert manifest["revision"] == REVISION
    assert manifest["collection_issues"] == []
    package = manifest["packages"]["windows"]
    assert package["sha256"] == sha256(b"a native candidate fixture").hexdigest()
    archive = output / package["archive"]
    for name in collector.gate.REQUIRED_FILES:
        assert package["files"][name] == sha256((archive.parent / name).read_bytes()).hexdigest()
    assert (output / package["smoke_junit"]).read_text() == "raw native junit"
    assert (output / manifest["suites"]["unit"]).read_text() == "raw junit unit"


def test_collector_records_missing_artifacts_without_creating_success(source, tmp_path):
    output = tmp_path / "missing"
    manifest = collector.collect_platform(
        source,
        output,
        "linux",
        tmp_path / "no-binary",
        tmp_path / "no-suites",
        tmp_path / "no-smoke.xml",
        tmp_path / "no-legal",
    )
    assert manifest["collection_issues"]
    assert manifest["packages"] == {}
    assert (output / "manifest.json").is_file()


def test_merge_requires_both_platforms_at_one_revision(source, tmp_path):
    windows, _ = _collect(source, tmp_path / "windows", "windows")
    linux, _ = _collect(source, tmp_path / "linux", "linux")
    merged = collector.merge_evidence(source, (windows, linux), tmp_path / "merged")
    assert set(merged["packages"]) == {"windows", "linux"}
    assert merged["collection_issues"] == []
    payload = json.loads((linux / "manifest.json").read_text())
    (linux / "manifest.json").write_text(json.dumps({**payload, "revision": "b" * 40}))
    rejected = collector.merge_evidence(source, (windows, linux), tmp_path / "rejected")
    assert "linux" not in rejected["packages"]
    assert rejected["collection_issues"]


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/AppImage/appimagetool/releases/download/1.0/appimagetool-x86_64.AppImage",
        "https://example.org/appimagetool.AppImage",
        "https://github.com/other/appimagetool/releases/download/1.0/appimagetool-x86_64.AppImage",
        "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage",
    ],
)
def test_tool_download_policy_rejects_unapproved_urls(url):
    with pytest.raises(ValueError):
        collector.validate_tool_source(url, "a" * 64)


def test_missing_digest_is_never_fabricated():
    with pytest.raises(ValueError, match="SHA256"):
        collector.validate_tool_source(
            "https://github.com/AppImage/appimagetool/releases/download/1.0/appimagetool-x86_64.AppImage",
            "",
        )


@pytest.mark.parametrize("valid", [True, False])
def test_runtime_download_requires_its_own_official_release_and_digest(
    valid, tmp_path, monkeypatch
):
    payload = b"runtime fixture"
    url = "https://github.com/AppImage/type2-runtime/releases/download/2026.09/runtime-x86_64"
    if not valid:
        url = url.replace("type2-runtime", "appimagetool")
    monkeypatch.setattr(collector, "urlopen", lambda *args, **kwargs: AssetResponse(payload, url))
    output = tmp_path / "runtime"
    if valid:
        collector.download_tool(url, sha256(payload).hexdigest(), output, kind="runtime")
        assert output.read_bytes() == payload
    else:
        with pytest.raises(ValueError):
            collector.download_tool(url, sha256(payload).hexdigest(), output, kind="runtime")
        assert not output.exists()


def test_runtime_cli_uses_independent_environment_inputs(monkeypatch):
    monkeypatch.setenv("APPIMAGETOOL_URL", "wrong tool URL")
    monkeypatch.setenv("APPIMAGE_RUNTIME_URL", "approved runtime URL")
    monkeypatch.setenv("APPIMAGE_RUNTIME_SHA256", "approved runtime digest")
    calls = []
    monkeypatch.setattr(collector, "download_tool", lambda *args: calls.append(args))
    assert collector.main(["download-tool", "--kind", "runtime", "--output", "runtime"]) == 0
    assert calls == [
        ("approved runtime URL", "approved runtime digest", Path("runtime"), "runtime")
    ]


def test_legal_staging_does_not_invent_a_project_license(source, tmp_path):
    (source / "README.md").write_text("Actual project documentation")
    destination = tmp_path / "legal"
    issues = collector.stage_project_documents(source, destination)
    assert any("LICENSE" in issue for issue in issues)
    assert not (destination / "LICENSE").exists()
    assert (destination / "README.md").read_text() == "Actual project documentation"


TOOL_URL = (
    "https://github.com/AppImage/appimagetool/releases/download/1.0/appimagetool-x86_64.AppImage"
)


class AssetResponse(BytesIO):
    def __init__(self, payload, url):
        super().__init__(payload)
        self.url = url

    def geturl(self):
        return self.url


@pytest.mark.parametrize("valid_digest", [True, False])
def test_tool_download_publishes_only_verified_bytes(tmp_path, monkeypatch, valid_digest):
    payload = b"test native tool bytes"
    monkeypatch.setattr(
        collector,
        "urlopen",
        lambda *args, **kwargs: AssetResponse(
            payload,
            "https://release-assets.githubusercontent.com/github-production-release-asset/tool",
        ),
    )
    output = tmp_path / "tool"
    digest = sha256(payload).hexdigest() if valid_digest else "a" * 64
    if valid_digest:
        collector.download_tool(TOOL_URL, digest, output)
        assert output.read_bytes() == payload
    else:
        with pytest.raises(ValueError, match="does not match"):
            collector.download_tool(TOOL_URL, digest, output)
        assert not output.exists()


def test_tool_download_rejects_redirect_to_unapproved_host(tmp_path, monkeypatch):
    monkeypatch.setattr(
        collector,
        "urlopen",
        lambda *args, **kwargs: AssetResponse(b"tool", "https://evil.invalid/tool"),
    )
    output = tmp_path / "tool"
    with pytest.raises(ValueError, match="redirected"):
        collector.download_tool(TOOL_URL, "a" * 64, output)
    assert not output.exists()


def test_source_runner_continues_after_failure_with_full_logs(source, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        collector.gate, "SUITES", {"first": "tests/first", "second": "tests/second"}
    )

    def run(command, **kwargs):
        calls.append((command, kwargs))
        kwargs["stdout"].write("real subprocess output fixture\n")
        return SimpleNamespace(returncode=1 if len(calls) == 1 else 0)

    monkeypatch.setattr(collector.subprocess, "run", run)
    output = tmp_path / "logs"
    assert collector.run_source_suites(source, output) == {"first": 1, "second": 0}
    assert len(calls) == 2
    assert calls[0][1]["env"]["PHARMVALIDATE_RELEASE_EVIDENCE"] == "1"
    assert (output / "second.log").read_text() == "real subprocess output fixture\n"


@pytest.mark.parametrize("platform", ["Linux", "Windows"])
def test_native_smoke_runs_actual_candidate_and_cleans_windows_install(
    source, tmp_path, monkeypatch, platform
):
    monkeypatch.setattr(collector.native_platform, "system", lambda: platform)
    artifact = tmp_path / ("candidate.exe" if platform == "Windows" else "candidate.AppImage")
    artifact.write_bytes(b"native fixture")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if "/CURRENTUSER" in command:
            installed = Path(next(value[5:] for value in command if value.startswith("/DIR=")))
            installed.mkdir()
            (installed / "PharmValidate.exe").write_bytes(b"installed fixture")
            (installed / "unins000.exe").write_bytes(b"uninstaller fixture")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(collector.subprocess, "run", run)
    assert collector.run_native_smoke(source, tmp_path, tmp_path / "native.xml") == 1
    pytest_call = next(call for call in calls if "pytest" in call[0])
    assert pytest_call[1]["env"]["PHARMVALIDATE_ARTIFACT"] == str(artifact.resolve())
    executable = Path(pytest_call[1]["env"]["PHARMVALIDATE_EXECUTABLE"])
    if platform == "Windows":
        assert executable.name == "PharmValidate.exe"
        assert calls[-1][0][0].endswith("unins000.exe")
        assert not executable.exists()
    else:
        assert executable == artifact


def test_merge_rejects_boolean_schema_version(source, tmp_path):
    windows, document = _collect(source, tmp_path / "windows", "windows")
    (windows / "manifest.json").write_text(json.dumps({**document, "schema_version": True}))
    result = collector.merge_evidence(source, (windows,), tmp_path / "merged")
    assert not result["packages"]


def test_merge_detects_source_change_during_collection(source, tmp_path, monkeypatch):
    windows, _ = _collect(source, tmp_path / "windows", "windows")
    linux, _ = _collect(source, tmp_path / "linux", "linux")
    identities = iter([(REVISION, True), ("b" * 40, True)])
    monkeypatch.setattr(collector.gate, "source_identity", lambda root: next(identities))
    result = collector.merge_evidence(source, (windows, linux), tmp_path / "merged")
    assert result["collection_issues"]


@pytest.mark.parametrize("enabled,changed", [(False, False), (True, False), (True, True)])
def test_junit_provenance_is_opt_in_and_detects_changed_checkout(monkeypatch, enabled, changed):
    path = Path(__file__).resolve().parents[1] / "conftest.py"
    spec = importlib.util.spec_from_file_location("release_provenance_fixture", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    identities = iter([(REVISION, True), (REVISION, not changed)])
    monkeypatch.setattr(module, "_identity", lambda: next(identities))
    monkeypatch.setenv("PHARMVALIDATE_RELEASE_EVIDENCE", "1" if enabled else "0")
    recorded = []
    fixture = module.release_evidence_provenance.__wrapped__(lambda *item: recorded.append(item))
    next(fixture)
    with pytest.raises(StopIteration):
        next(fixture)
    assert recorded == (
        [("revision", REVISION), ("tree_clean", str(not changed).lower())] if enabled else []
    )
    if not enabled:
        assert next(identities) == (REVISION, True)


@pytest.mark.parametrize(
    "arguments,function,result,expected",
    [
        (["suites", "--output-dir", "out"], "run_source_suites", {"unit": 1}, 1),
        (["stage-legal", "--output-dir", "out"], "stage_project_documents", (), 0),
        (["download-tool", "--output", "out"], "download_tool", None, 0),
        (["smoke", "--artifact-dir", "dist", "--junit", "out.xml"], "run_native_smoke", 1, 1),
        (
            ["merge", "--input-dir", "one", "--output-dir", "out"],
            "merge_evidence",
            {"collection_issues": ["missing linux"]},
            1,
        ),
        (
            [
                "collect",
                "--platform",
                "linux",
                "--artifact-dir",
                "dist",
                "--suite-dir",
                "suites",
                "--smoke-junit",
                "native.xml",
                "--legal-dir",
                "legal",
                "--output-dir",
                "out",
            ],
            "collect_platform",
            {"collection_issues": []},
            0,
        ),
    ],
)
def test_cli_returns_operation_failure_status(monkeypatch, arguments, function, result, expected):
    monkeypatch.setattr(collector, function, lambda *args: result)
    assert collector.main(arguments) == expected


def test_cli_reports_filesystem_failure_without_success(monkeypatch, capsys):
    def failed(*args):
        raise OSError("fixture access denied")

    monkeypatch.setattr(collector, "download_tool", failed)
    assert collector.main(["download-tool", "--output", "out"]) == 1
    assert "access denied" in capsys.readouterr().err


def test_platform_validation_delegates_all_suites_and_native_package(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(collector.gate, "_suite", lambda *args: calls.append(("suite", args[-2])))
    monkeypatch.setattr(
        collector.gate, "_package", lambda *args: calls.append(("package", args[-2]))
    )
    assert collector._validate_platform(tmp_path, tmp_path, {}, "linux", REVISION) == ()
    assert calls == [("suite", name) for name in collector.gate.SUITES] + [("package", "linux")]


def test_candidate_workflow_is_manual_native_and_fail_closed():
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/release.yml").read_text())
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    native = workflow["jobs"]["native"]
    assert native["strategy"]["fail-fast"] is False
    assert native["strategy"]["matrix"]["include"] == [
        {"os": "windows-2022", "platform": "windows"},
        {"os": "ubuntu-22.04", "platform": "linux"},
    ]
    steps = {step["id"]: step for step in native["steps"] if "id" in step}
    assert " suites --output-dir dist/" in steps["source"]["run"]
    assert "stage-legal --output-dir dist/" in steps["legal"]["run"]
    assert "Get-Command ISCC.exe" in steps["inno"]["run"]
    assert "Inno Setup 6 Command-Line Compiler" in steps["inno"]["run"]
    assert "--kind runtime" in steps["runtime"]["run"]
    assert "steps.runtime.outcome == 'success'" in steps["build"]["if"]
    assert "APPIMAGE_RUNTIME_SHA256" in native["env"]
    assert steps["collect"]["if"] == "always()"
    assert native["steps"][-1]["if"] == "always()"
    assert set(native["steps"][-1]["env"]) >= {
        "SOURCE_OUTCOME",
        "BUILD_OUTCOME",
        "SMOKE_OUTCOME",
        "COLLECT_OUTCOME",
    }
    gate = workflow["jobs"]["gate"]
    assert gate["needs"] == "native" and gate["if"] == "always()"
    assert set(gate["steps"][-1]["env"]) == {"NATIVE_OUTCOME", "MERGE_OUTCOME", "GATE_OUTCOME"}
    for job in workflow["jobs"].values():
        uploads = [step for step in job["steps"] if "upload-artifact" in step.get("uses", "")]
        assert uploads and all(step["if"] == "always()" for step in uploads)
