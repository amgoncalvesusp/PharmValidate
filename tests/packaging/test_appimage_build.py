from hashlib import sha256

import pytest

from scripts import build_appimage as builder


@pytest.fixture
def native_build(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.platform, "system", lambda: "Linux")
    monkeypatch.setattr(builder, "__file__", str(tmp_path / "scripts/build_appimage.py"))
    bundle = tmp_path / "dist/native-build/PharmValidate"
    bundle.mkdir(parents=True)
    (bundle / "PharmValidate").write_bytes(b"native application")
    packaging = tmp_path / "packaging/linux"
    packaging.mkdir(parents=True)
    for name in ("AppRun", "pharmvalidate.desktop", "pharmvalidate.svg"):
        (packaging / name).write_text("fixture")
    for name in ("APPIMAGETOOL", "APPIMAGE_RUNTIME"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        monkeypatch.setenv(name, str(path))
        monkeypatch.setenv(name + "_SHA256", sha256(path.read_bytes()).hexdigest())
    calls = []
    monkeypatch.setattr(builder.subprocess, "run", lambda *args, **kwargs: calls.append(args[0]))
    return tmp_path, calls


def test_native_build_embeds_only_explicit_verified_runtime(native_build):
    root, calls = native_build
    assert builder.main() == 0
    assert calls == [
        [
            str(root / "APPIMAGETOOL"),
            "--appimage-extract-and-run",
            "--runtime-file",
            str(root / "APPIMAGE_RUNTIME"),
            str(root / "build/PharmValidate.AppDir"),
            str(root / "dist/release/PharmValidate.AppImage"),
        ]
    ]


@pytest.mark.parametrize("invalid", ["missing", "hash", "directory", "empty", "digest"])
def test_runtime_rejected_before_any_build(native_build, monkeypatch, invalid):
    root, calls = native_build
    if invalid == "missing":
        monkeypatch.delenv("APPIMAGE_RUNTIME")
    elif invalid == "hash":
        (root / "APPIMAGE_RUNTIME").write_bytes(b"changed bytes")
    elif invalid == "directory":
        monkeypatch.setenv("APPIMAGE_RUNTIME", str(root))
    elif invalid == "empty":
        (root / "APPIMAGE_RUNTIME").write_bytes(b"")
        monkeypatch.setenv("APPIMAGE_RUNTIME_SHA256", sha256(b"").hexdigest())
    else:
        monkeypatch.setenv("APPIMAGE_RUNTIME_SHA256", "")
    with pytest.raises((ValueError, OSError), match="APPIMAGE_RUNTIME"):
        builder.main()
    assert calls == []
    assert not (root / "build/PharmValidate.AppDir").exists()


def test_appimage_build_requires_native_linux(native_build, monkeypatch):
    monkeypatch.setattr(builder.platform, "system", lambda: "Windows")
    with pytest.raises(RuntimeError, match="native Linux"):
        builder.main()


@pytest.mark.parametrize(
    "existing", ["build/PharmValidate.AppDir", "dist/release/PharmValidate.AppImage"]
)
def test_appimage_build_does_not_overwrite_existing_candidate(native_build, existing):
    root, calls = native_build
    path = root / existing
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"existing user output")
    with pytest.raises(FileExistsError):
        builder.main()
    assert path.read_bytes() == b"existing user output"
    assert calls == []
