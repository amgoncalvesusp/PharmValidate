"""Build a native development candidate; this does not authorize a release."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def excluded_native_component(name: str) -> bool:
    """Unused optional GPL components; the application uses neither VK nor an interactive REPL."""
    basename = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return basename.startswith(
        (
            "qt6virtualkeyboard",
            "libqt6virtualkeyboard",
            "qtvirtualkeyboard",
            "libqtvirtualkeyboard",
            "libreadline",
            "readline.",
        )
    )


def audit_native_bundle(bundle_root: Path, inventory_path: Path) -> None:
    """Inventory actual files and fail before packaging when excluded components remain."""
    report = {
        "schema_version": 1,
        "status": "failed",
        "files": [],
        "scope": "Actual native bundle files; not a complete license review or SBOM.",
    }
    entries = []
    excluded = []
    try:
        root = bundle_root.resolve(strict=True)
        if not root.is_dir():
            raise RuntimeError("Native bundle directory is missing.")
        for path in sorted(_bundle_paths(root), key=lambda item: item.relative_to(root).as_posix()):
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or path.is_junction():
                target = os.readlink(path)
                entries.append(
                    {"path": relative, "size": None, "sha256": None, "symlink_target": target}
                )
                if not path.resolve(strict=True).is_relative_to(root):
                    raise RuntimeError(f"Native bundle symlink leaves the bundle: {relative}")
                if excluded_native_component(target):
                    excluded.append(relative)
            elif path.is_file():
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                entries.append(
                    {
                        "path": relative,
                        "size": path.stat().st_size,
                        "sha256": digest,
                        "symlink_target": None,
                    }
                )
            else:
                continue
            if excluded_native_component(path.name):
                excluded.append(relative)
        if excluded:
            raise RuntimeError(
                "Excluded native component remains in bundle: " + ", ".join(excluded)
            )
        report["status"] = "passed"
    finally:
        inventory_path.parent.mkdir(parents=True, exist_ok=True)
        inventory_path.write_text(
            json.dumps({**report, "files": entries}, indent=2), encoding="utf-8"
        )
    print(f"Native bundle audit: {len(entries)} entries checked; inventory: {inventory_path}")


def _bundle_paths(root):
    def scan_error(error):
        raise error

    for directory, subdirectories, filenames in os.walk(
        root, onerror=scan_error, followlinks=False
    ):
        parent = Path(directory)
        links = [
            name
            for name in subdirectories
            if (parent / name).is_symlink() or (parent / name).is_junction()
        ]
        # os.walk requires in-place pruning to avoid traversing directory junctions.
        subdirectories[:] = [name for name in subdirectories if name not in links]
        yield from (parent / name for name in (*filenames, *links))


def find_inno_compiler() -> Path:
    discovered = shutil.which("ISCC")
    candidates = (
        *((Path(discovered),) if discovered else ()),
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        / "Inno Setup 6/ISCC.exe",
        *(
            (Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe",)
            if os.environ.get("LOCALAPPDATA")
            else ()
        ),
    )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            result = subprocess.run(
                [str(candidate), "/?"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if re.search(r"(?m)^Inno Setup 6 Command-Line Compiler\s*$", result.stdout + result.stderr):
            return candidate
    raise RuntimeError(
        "Windows installer requires an existing Inno Setup 6 ISCC; no download attempted."
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-only", action="store_true")
    options = parser.parse_args(argv)
    environment = {**os.environ, "PYTHONPATH": ""}
    # Host utilities (e.g. PDF/Poppler) must not supply unrelated DLLs to the bundle.
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"])
        environment["PATH"] = os.pathsep.join(
            (str(Path(sys.executable).parent), str(system / "System32"), str(system))
        )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--clean",
            "--noconfirm",
            "--distpath",
            "dist/native-build",
            "--workpath",
            "build/native-build",
            "packaging/PharmValidate.spec",
        ],
        cwd=ROOT,
        env=environment,
        check=True,
    )
    audit_native_bundle(
        ROOT / "dist/native-build/PharmValidate", ROOT / "dist/compliance/bundle-files.json"
    )
    if options.bundle_only:
        return 0
    if platform.system() == "Windows":
        compiler = find_inno_compiler()
        source = ROOT / "dist/native-build/PharmValidate"
        subprocess.run(
            [str(compiler), f"/DSourceDir={source}", "packaging/windows/installer.iss"],
            cwd=ROOT,
            check=True,
        )
    elif platform.system() == "Linux":
        subprocess.run([sys.executable, "scripts/build_appimage.py"], cwd=ROOT, check=True)
    else:
        raise RuntimeError("Only native Windows and Linux packaging are supported.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
