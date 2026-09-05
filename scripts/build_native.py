"""Build a native development candidate; this does not authorize a release."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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
