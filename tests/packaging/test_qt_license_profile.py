"""Exercise the spec's actual collection boundary without rebuilding Qt."""

from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    "library,plugin",
    (
        (
            "PySide6\\Qt6VirtualKeyboard.dll",
            "PySide6\\plugins\\platforminputcontexts\\qtvirtualkeyboardplugin.dll",
        ),
        (
            "PySide6/Qt/lib/libQt6VirtualKeyboard.so.6",
            "PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so",
        ),
    ),
)
def test_bundle_omits_unused_gpl_only_virtual_keyboard_but_preserves_other_qt(
    monkeypatch, library, plugin
):
    import PyInstaller.utils.hooks as hooks

    monkeypatch.delenv("PHARMVALIDATE_COMPLIANCE_DIR", raising=False)
    monkeypatch.setattr(hooks, "collect_data_files", lambda name: [])
    monkeypatch.setattr(hooks, "collect_submodules", lambda name: [])
    monkeypatch.setattr(hooks, "copy_metadata", lambda name: [])
    entries = [
        (library, "installed/library", "BINARY"),
        (plugin, "installed/plugin", "BINARY"),
        ("PySide6/Qt6Core.dll", "installed/core", "BINARY"),
        ("PySide6/Qt6Qml.dll", "installed/qml", "BINARY"),
        ("PySide6/Qt6Pdf.dll", "installed/pdf", "BINARY"),
    ]
    analysis_arguments = {}
    collected = []
    data_entries = [
        ("libQt6VirtualKeyboard.so.6", library, "SYMLINK"),
        ("qtvirtualkeyboardplugin.dll", plugin, "SYMLINK"),
        ("libQt6Core.so.6", "PySide6/Qt/lib/libQt6Core.so.6", "SYMLINK"),
        ("pharmvalidate/resources/compliance/LICENSE", "project/LICENSE", "DATA"),
    ]

    def analysis(*args, **kwargs):
        analysis_arguments.update(kwargs)
        return SimpleNamespace(binaries=entries, pure=[], scripts=[], datas=data_entries)

    def collect(executable, binaries, datas, **kwargs):
        collected.extend(binaries)
        collected.extend(datas)

    spec = Path(__file__).parents[2] / "packaging" / "PharmValidate.spec"
    scope = {
        "SPECPATH": str(spec.parent),
        "Analysis": analysis,
        "COLLECT": collect,
        "PYZ": lambda pure: None,
        "EXE": lambda *args, **kwargs: None,
    }
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), scope)
    assert "PySide6.QtVirtualKeyboard" in analysis_arguments["excludes"]
    assert {item[0] for item in collected} == {
        "PySide6/Qt6Core.dll",
        "PySide6/Qt6Qml.dll",
        "PySide6/Qt6Pdf.dll",
        "libQt6Core.so.6",
        "pharmvalidate/resources/compliance/LICENSE",
    }
