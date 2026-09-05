"""Assemble native Linux AppImage with independently hash-pinned tool and runtime."""

import hashlib
import os
import platform
import re
import shutil
import stat
import subprocess
from pathlib import Path


def _verified_file(variable: str) -> Path:
    value = os.environ.get(variable, "")
    expected = os.environ.get(variable + "_SHA256", "")
    if not value or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise ValueError(f"{variable} and its approved lowercase SHA256 are required.")
    path = Path(value).absolute()
    try:
        for probe in (path, *path.parents):
            metadata = probe.stat(follow_symlinks=False)
            reparse = getattr(metadata, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
            )
            if stat.S_ISLNK(metadata.st_mode) or reparse:
                raise ValueError(f"{variable} must not traverse links or reparse points.")
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"{variable} must be a nonempty regular file.")
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as error:
        raise ValueError(f"{variable} cannot be read: {error}") from error
    if actual != expected:
        raise ValueError(f"{variable} SHA256 does not match the approved digest.")
    return path.resolve(strict=True)


def main() -> int:
    if platform.system() != "Linux":
        raise RuntimeError("AppImage must be built and tested on native Linux.")
    root = Path(__file__).resolve().parents[1]
    tool = _verified_file("APPIMAGETOOL")
    runtime = _verified_file("APPIMAGE_RUNTIME")
    appdir = root / "build/PharmValidate.AppDir"
    if appdir.exists():
        raise FileExistsError("Use a fresh build directory; AppDir is never overwritten.")
    shutil.copytree(root / "dist/native-build/PharmValidate", appdir / "usr/bin/PharmValidate")
    for name in ("AppRun", "pharmvalidate.desktop", "pharmvalidate.svg"):
        shutil.copy2(root / "packaging/linux" / name, appdir / name)
    (appdir / "AppRun").chmod(0o755)
    output = root / "dist/release/PharmValidate.AppImage"
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    subprocess.run(
        [
            str(tool),
            "--appimage-extract-and-run",
            "--runtime-file",
            str(runtime),
            str(appdir),
            str(output),
        ],
        env={**os.environ, "ARCH": "x86_64"},
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
