"""Run explicitly against a native built/installed executable, never the source fallback."""

import hashlib
import json
import os
import platform
import subprocess
from pathlib import Path

import pytest


def _native_environment():
    system = Path(os.environ.get("SystemRoot", "/"))
    native_path = str(system / "System32") if os.name == "nt" else "/usr/bin:/bin"
    return {
        **os.environ,
        "PATH": native_path,
        "PYTHONPATH": "",
        "PYTHONHOME": "",
        "QT_QPA_PLATFORM": "offscreen",
    }


@pytest.fixture(scope="module")
def executable(record_testsuite_property):
    value = os.environ.get("PHARMVALIDATE_EXECUTABLE")
    if not value:
        pytest.skip("Native executable not supplied; this is not installed acceptance evidence.")
    path = Path(value).resolve(strict=True)
    artifact = Path(os.environ["PHARMVALIDATE_ARTIFACT"]).resolve(strict=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    clean = not subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
    for name, content in {
        "revision": revision,
        "tree_clean": str(clean).lower(),
        "platform": platform.system(),
        "os_release": platform.release(),
        "artifact_sha256": hashlib.file_digest(artifact.open("rb"), "sha256").hexdigest(),
    }.items():
        record_testsuite_property(name, content)
    return path


@pytest.fixture(scope="module")
def proof(executable, tmp_path_factory):
    root = tmp_path_factory.mktemp("native-acceptance")
    output = root / "proof.json"
    result = subprocess.run(
        [str(executable), "--self-test", "--output", str(output)],
        cwd=root,
        env=_native_environment(),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["platform"] == platform.system()
    return payload


def test_native_gui_launch(proof):
    assert proof["checks"]["gui"] is True


def test_native_chemistry_conversion_conformers(proof):
    assert proof["checks"]["chemistry"] is True


def test_native_sdf_mol2_imports_and_conformers(proof):
    assert proof["checks"]["molecular_imports"] is True


def test_native_report_plot_export(proof):
    assert proof["checks"]["reports"] is True


def test_native_license_access(proof):
    assert proof["checks"]["licenses"] is True


def test_native_runtime_is_frozen(proof):
    assert proof["runtime_is_frozen"] is True


def test_native_cli_help(executable, tmp_path):
    result = subprocess.run(
        [str(executable), "--cli", "--help"],
        cwd=tmp_path,
        env=_native_environment(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0 and "run-recipe" in result.stdout


def test_windows_install_uninstall(executable, tmp_path):
    if platform.system() != "Windows":
        pytest.skip("Windows installer acceptance applies only to Windows.")
    artifact = Path(os.environ["PHARMVALIDATE_ARTIFACT"]).resolve(strict=True)
    assert artifact.suffix.lower() == ".exe" and artifact != executable
    destination = (tmp_path / "installed").resolve()
    assert destination.is_relative_to(tmp_path.resolve()) and not destination.exists()
    result = subprocess.run(
        [
            str(artifact),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CURRENTUSER",
            f"/DIR={destination}",
        ],
        timeout=180,
    )
    assert result.returncode == 0
    installed = destination / "PharmValidate.exe"
    try:
        assert installed.is_file()
        result = subprocess.run(
            [str(installed), "--cli", "--help"],
            cwd=tmp_path,
            env=_native_environment(),
            capture_output=True,
            timeout=60,
        )
        assert result.returncode == 0
    finally:
        uninstaller = destination / "unins000.exe"
        if uninstaller.is_file():
            subprocess.run(
                [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                check=True,
                timeout=180,
            )
    assert not installed.exists()
