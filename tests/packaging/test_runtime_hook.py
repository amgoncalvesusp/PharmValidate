from __future__ import annotations

import ctypes
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HOOK = Path(__file__).resolve().parents[2] / "packaging/windows/runtime_hook.py"


@pytest.mark.parametrize(("platform", "frozen"), [("win32", False), ("linux", True)])
def test_icu_hook_does_not_change_source_or_nonwindows_runtime(
    monkeypatch,
    platform: str,
    frozen: bool,
) -> None:
    calls = []
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: calls.append(args), raising=False)
    result = runpy.run_path(str(HOOK))
    assert result["_pharmvalidate_system_icu"] is None
    assert calls == []


def test_frozen_windows_pins_icu_using_system32_only(monkeypatch) -> None:
    loaded = object()
    calls = []

    def get_system_directory(buffer, size):
        buffer.value = "C:\\Windows\\System32"
        return len(buffer.value)

    def loader(name: str, *, winmode: int) -> object:
        calls.append((name, winmode))
        if name == "kernel32.dll":
            return SimpleNamespace(GetSystemDirectoryW=get_system_directory)
        return loaded

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    result = runpy.run_path(str(HOOK))
    assert calls == [
        ("kernel32.dll", 0x00000800),
        ("C:\\Windows\\System32\\icuuc.dll", 0x00000800),
    ]  # LOAD_LIBRARY_SEARCH_SYSTEM32
    assert result["_pharmvalidate_system_icu"] is loaded


def test_missing_system_icu_fails_with_actionable_native_requirement(monkeypatch) -> None:
    def loader(*args, **kwargs):
        raise OSError("missing")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    with pytest.raises(RuntimeError, match="Windows system ICU"):
        runpy.run_path(str(HOOK))


def test_system_directory_failure_does_not_fall_back_to_path(monkeypatch) -> None:
    def get_system_directory(buffer, size):
        return 0

    calls = []

    def loader(name: str, *, winmode: int):
        calls.append(name)
        return SimpleNamespace(GetSystemDirectoryW=get_system_directory)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    with pytest.raises(RuntimeError, match="Windows system ICU"):
        runpy.run_path(str(HOOK))
    assert calls == ["kernel32.dll"]
