from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    dist_dir = Path("dist")
    wheels = sorted(dist_dir.glob("pharmvalidate-*.whl"))

    if not wheels:
        raise SystemExit("Expected exactly one PharmValidate wheel in dist/, found 0.")
    if len(wheels) != 1:
        wheel_list = ", ".join(wheel.name for wheel in wheels)
        raise SystemExit(
            f"Expected exactly one PharmValidate wheel in dist/, found {len(wheels)}: {wheel_list}"
        )

    wheel_path = wheels[0].resolve()
    smoke_code = (
        "import pharmvalidate; "
        "parts = pharmvalidate.__version__.split('.'); "
        "assert len(parts) == 3 and all(part.isdigit() for part in parts); "
        "print(pharmvalidate.__version__)"
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        completed = subprocess.run(
            [
                "uv",
                "run",
                "--no-project",
                "--link-mode",
                "copy",
                "--with",
                str(wheel_path),
                "python",
                "-c",
                smoke_code,
            ],
            check=False,
            cwd=temp_dir,
        )

    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())
