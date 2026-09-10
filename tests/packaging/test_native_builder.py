import json
import os
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import build_native as builder


def test_quality_ci_installs_linux_qt_runtime_before_tests():
    import yaml

    workflow = yaml.safe_load(
        (Path(__file__).parents[2] / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["quality"]["steps"]
    prerequisites = [
        index
        for index, step in enumerate(steps)
        if step.get("if") == "runner.os == 'Linux'"
        and "libegl1" in step.get("run", "")
        and "libopengl0" in step.get("run", "")
    ]
    assert prerequisites, "Linux GUI imports require system EGL/OpenGL libraries"
    assert prerequisites[0] < next(
        i for i, step in enumerate(steps) if step.get("name") == "Pytest"
    )


@pytest.mark.parametrize(
    "banner", ["Inno Setup 6 Command-Line Compiler", "Inno Setup 5 Command-Line Compiler"]
)
def test_compiler_discovery_checks_user_install_actual_banner(tmp_path, monkeypatch, banner):
    compiler = tmp_path / "Programs/Inno Setup 6/ISCC.exe"
    compiler.parent.mkdir(parents=True)
    compiler.write_bytes(b"fixture compiler")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "not-installed"))
    monkeypatch.setattr(builder.shutil, "which", lambda name: None)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1, stdout=banner + "\n", stderr="help usage")

    monkeypatch.setattr(builder.subprocess, "run", run)
    if "Setup 6" in banner:
        assert builder.find_inno_compiler() == compiler
    else:
        with pytest.raises(RuntimeError, match="Inno Setup 6"):
            builder.find_inno_compiler()
    assert calls == [[str(compiler), "/?"]]


def test_compiler_discovery_never_downloads_missing_compiler(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.setattr(builder.shutil, "which", lambda name: None)
    monkeypatch.setattr(builder.subprocess, "run", lambda *a, **kw: pytest.fail("No tools may run"))
    with pytest.raises(RuntimeError, match="Inno Setup 6"):
        builder.find_inno_compiler()


@pytest.mark.parametrize(
    "platform,bundle_only",
    [("Windows", False), ("Linux", False), ("Windows", True), ("Darwin", False)],
)
def test_native_builder_dispatches_only_requested_native_packaging(
    tmp_path, monkeypatch, platform, bundle_only
):
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    (tmp_path / "dist/native-build/PharmValidate").mkdir(parents=True)
    monkeypatch.setattr(builder.platform, "system", lambda: platform)
    monkeypatch.setattr(builder, "find_inno_compiler", lambda: tmp_path / "ISCC.exe")
    calls = []
    monkeypatch.setattr(builder.subprocess, "run", lambda command, **kwargs: calls.append(command))
    arguments = ["--bundle-only"] if bundle_only else []
    if platform == "Darwin":
        with pytest.raises(RuntimeError, match="Only native"):
            builder.main(arguments)
    else:
        assert builder.main(arguments) == 0
    assert "PyInstaller" in calls[0]
    assert "--clean" in calls[0], "Native candidates must not reuse stale PyInstaller code caches"
    if platform == "Darwin" or bundle_only:
        assert len(calls) == 1
    elif platform == "Windows":
        assert calls[1][0].endswith("ISCC.exe")
    else:
        assert calls[1][-1] == "scripts/build_appimage.py"


@pytest.mark.parametrize(
    "filename",
    [
        "libQt6VirtualKeyboardQml.so.6",
        "libreadline.so.8",
        "readline.cpython-312-x86_64-linux-gnu.so",
    ],
)
def test_native_guard_rejects_actual_excluded_files_and_records_failed_inventory(
    tmp_path, filename
):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / filename).write_bytes(b"unwanted binary")
    inventory = tmp_path / "compliance/bundle-files.json"
    with pytest.raises(RuntimeError, match="Excluded native component"):
        builder.audit_native_bundle(bundle, inventory)
    report = json.loads(inventory.read_text(encoding="utf-8"))
    assert report["status"] == "failed"
    assert report["files"][0]["path"] == filename


def test_native_guard_keeps_ordinary_libraries_and_records_exact_hashes(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for filename in ("libedit.so.0", "libQt6Core.so.6", "math.cpython-312.so"):
        (bundle / filename).write_bytes(filename.encode())
    inventory = tmp_path / "compliance/bundle-files.json"
    builder.audit_native_bundle(bundle, inventory)
    report = json.loads(inventory.read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert [row["path"] for row in report["files"]] == sorted(
        row["path"] for row in report["files"]
    )
    for row in report["files"]:
        assert row["size"] == len(row["path"])
        assert row["sha256"] == sha256(row["path"].encode()).hexdigest()


@pytest.mark.parametrize("outside", [False, True])
def test_native_inventory_records_links_without_reading_outside_bundle(tmp_path, outside):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    target = (tmp_path if outside else bundle) / "ordinary.so"
    target.write_bytes(b"fixture")
    link = bundle / "alias.so"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("This host cannot create symbolic links.")
    inventory = tmp_path / "bundle-files.json"
    if outside:
        with pytest.raises(RuntimeError, match="leaves the bundle"):
            builder.audit_native_bundle(bundle, inventory)
    else:
        builder.audit_native_bundle(bundle, inventory)
    report = json.loads(inventory.read_text(encoding="utf-8"))
    row = report["files"][0]
    assert row["path"] == "alias.so"
    assert row["symlink_target"] == os.readlink(link)
    assert row["sha256"] is None
    assert row["size"] is None
    assert report["status"] == ("failed" if outside else "passed")
