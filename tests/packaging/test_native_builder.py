from types import SimpleNamespace

import pytest

from scripts import build_native as builder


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
