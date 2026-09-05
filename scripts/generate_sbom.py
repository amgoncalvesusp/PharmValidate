"""Generate reproducible CycloneDX with the installed upstream generator and validator."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def validate_sbom(document: str) -> None:
    """Use the complete CycloneDX 1.5 JSON schema, not an ad hoc key check."""
    from cyclonedx.schema import SchemaVersion
    from cyclonedx.validation.json import JsonStrictValidator

    error = JsonStrictValidator(SchemaVersion.V1_5).validate_str(document)
    if error is not None:
        raise ValueError(f"CycloneDX schema validation failed: {error}")


def generate_sbom(output: Path, *, profile: str = "runtime") -> None:
    try:
        from .generate_third_party_licenses import collect_inventory
    except ImportError:
        from generate_third_party_licenses import collect_inventory
    from packaging.utils import canonicalize_name

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclonedx_py",
            "environment",
            sys.executable,
            "--output-reproducible",
            "--sv",
            "1.5",
            "--of",
            "JSON",
            "--validate",
            "-o",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    document = json.loads(result.stdout)
    if profile == "runtime":
        inventory = collect_inventory(profile=profile)
        selected = {(package["name"], package["version"]) for package in inventory["packages"]}
        components = [
            item
            for item in document.get("components", [])
            if (canonicalize_name(item["name"]), item.get("version")) in selected
        ]
        refs = {item["bom-ref"] for item in components}
        if len(components) != len(selected):
            raise ValueError("SBOM components do not match installed runtime inventory")
        document = {
            **document,
            "components": components,
            "dependencies": [
                {**item, "dependsOn": [ref for ref in item.get("dependsOn", []) if ref in refs]}
                for item in document.get("dependencies", [])
                if item["ref"] in refs
            ],
        }
    serialized = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    validate_sbom(serialized)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(serialized, encoding="utf-8", newline="")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "sbom.json")
    parser.add_argument("--profile", choices=("runtime", "environment"), default="runtime")
    args = parser.parse_args(argv)
    try:
        generate_sbom(args.output, profile=args.profile)
    except (OSError, ValueError, ImportError, subprocess.CalledProcessError) as exc:
        print(f"SBOM generation/validation failed: {exc}", file=sys.stderr)
        return 1
    print(f"Validated CycloneDX 1.5 SBOM: {args.output.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
