"""Frozen executable entry point (GUI default, explicit CLI and native self-test)."""

import argparse
import multiprocessing
import sys
from pathlib import Path


def main() -> int:
    arguments = sys.argv[1:]
    if arguments[:1] == ["--cli"]:
        from pharmvalidate.cli.main import main as cli_main

        return cli_main(arguments[1:])
    if arguments[:1] == ["--self-test"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--self-test", action="store_true")
        parser.add_argument("--output", type=Path, required=True)
        options = parser.parse_args(arguments)
        from pharmvalidate.packaging_smoke import run_smoke

        frozen = bool(getattr(sys, "frozen", False) or "__compiled__" in globals())
        return run_smoke(options.output, runtime_is_frozen=frozen)
    from pharmvalidate.gui.app import run

    return run()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
