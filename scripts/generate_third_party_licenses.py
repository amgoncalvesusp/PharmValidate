"""Inventory installed runtime distributions and retain their original license notices."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import re
import sys
import tomllib
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = frozenset(
    {
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "0BSD",
        "Apache-2.0",
        "ISC",
        "PSF-2.0",
        "Zlib",
        "CC0-1.0",
        "Unlicense",
    }
)
REVIEW = frozenset(
    {
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "GPL-2.0-only",
        "GPL-2.0-or-later",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "MPL-2.0",
        "MPL-1.1",
    }
)
CLASSIFIERS = {
    "MIT License": "MIT",
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
}
ALIASES = {
    "MIT License": "MIT",
    "MIT license": "MIT",
    "Apache 2.0": "Apache-2.0",
    "Apache Software License": "Apache-2.0",
    "PSFL": "PSF-2.0",
    "MPL 2.0": "MPL-2.0",
}
MIT_TERMS = " ".join(
    """
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
""".split()
)


@lru_cache(maxsize=256)
def license_status(expression: str) -> str:
    """Conservatively classify a complete expression; never drop an unknown branch."""
    if expression == "Proprietary" or re.search(r"\bAND Proprietary\b", expression):
        return "forbidden"
    from license_expression import ExpressionError, get_spdx_licensing

    try:
        parsed = get_spdx_licensing().parse(expression, validate=True, strict=True)
        symbols = {str(symbol) for symbol in parsed.get_symbols()} if parsed is not None else set()
    except (ExpressionError, ValueError):
        return "unknown"
    if not symbols or not symbols <= ALLOWED | REVIEW:
        return "unknown"
    return "review-required" if symbols & REVIEW else "allowed"


def runtime_distributions(installed, pyproject: Path):
    """Resolve installed versions and active transitive requirements including extras."""
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    groups = project.get("dependency-groups", {})
    requirements = list(project["project"]["dependencies"])
    requirements += [
        item for group in ("gui", "chemistry", "reports") for item in groups.get(group, [])
    ]
    by_name = {canonicalize_name(dist.metadata["Name"]): dist for dist in installed}
    pending = [(Requirement(item), frozenset()) for item in requirements]
    visited = set()
    selected = {}
    while pending:
        requirement, parent_extras = pending.pop()
        if requirement.marker and not any(
            requirement.marker.evaluate({"extra": extra}) for extra in parent_extras | {""}
        ):
            continue
        name = canonicalize_name(requirement.name)
        dist = by_name.get(name)
        if dist is None or (requirement.specifier and dist.version not in requirement.specifier):
            raise ValueError(f"Missing or incompatible installed requirement: {requirement}")
        key = (name, frozenset(requirement.extras))
        if key in visited:
            continue
        visited.add(key)
        selected[name] = dist
        pending += [(Requirement(item), key[1]) for item in dist.requires or ()]
    return tuple(selected[name] for name in sorted(selected))


def _source_url(dist) -> str:
    urls = [
        value.split(",", 1) for value in dist.metadata.get_all("Project-URL", []) if "," in value
    ]
    urls.sort(
        key=lambda pair: (pair[0].strip().lower() not in {"source", "repository"}, pair[0].lower())
    )
    candidates = [value.strip() for _, value in urls] + [dist.metadata.get("Home-page", "")]
    return next(
        (
            url
            for url in candidates
            if urlsplit(url).scheme in {"https", "http"} and urlsplit(url).netloc
        ),
        "",
    )


def _notices(dist) -> tuple[list[dict], list[str]]:
    selected = [
        path
        for path in dist.files or ()
        if path.suffix.lower() not in {".py", ".pyc", ".pyd", ".so", ".dll"}
        and any(
            re.search(r"(^|[._-])(licen[cs]e|copying|notice|copyright)([._-]|$)", part, re.I)
            or part.lower() in {"licenses", "licences"}
            for part in path.parts
        )
    ]
    notices, issues = [], []
    for path in sorted(selected, key=str):
        try:
            data = Path(dist.locate_file(path)).read_bytes()
            if len(data) > 2_000_000:
                raise ValueError("notice exceeds 2 MB; inspect and supply it separately")
            text = data.decode("utf-8-sig")
            if not text.strip():
                raise ValueError("empty notice")
            notices.append(
                {
                    "path": str(path).replace("\\", "/"),
                    "text": text,
                    "origin": "installed-wheel",
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        except (OSError, UnicodeError, ValueError) as exc:
            issues.append(f"Cannot retain notice {path}: {exc}")
    return notices, issues


def _supplemental_notices(expression: str) -> list[dict]:
    if "LGPL-3.0" not in expression:
        return []
    notices = []
    for name in ("LGPL-3.0", "GPL-3.0"):
        path = ROOT / "scripts" / "licenses" / f"{name}.txt"
        data = path.read_bytes()
        notices.append(
            {
                "path": f"supplemental/{name}.txt",
                "origin": "supplemental",
                "source_url": f"https://www.gnu.org/licenses/{name.lower()}.txt",
                "text": data.decode("utf-8"),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return notices


def _license(dist) -> tuple[str, str]:
    expression = str(dist.metadata.get("License-Expression", "")).strip()
    legacy = str(dist.metadata.get("License", "")).strip()
    if expression:
        return expression, "License-Expression"
    if legacy in ALIASES or (len(legacy) < 300 and license_status(legacy) != "unknown"):
        return ALIASES.get(legacy, legacy), "License"
    prefix, permission, suffix = legacy.partition("Permission is hereby granted")
    if (
        permission
        and prefix.strip()
        and all(
            line.startswith("Copyright ") for line in prefix.strip().splitlines() if line.strip()
        )
        and " ".join((permission + suffix).split()) == MIT_TERMS
    ):
        return "MIT", "complete License text"
    # Generic BSD and multiple classifiers do not identify variant or AND/OR semantics.
    classifiers = [
        value.rsplit(" :: ", 1)[-1]
        for value in dist.metadata.get_all("Classifier", [])
        if value.startswith("License ::")
    ]
    if len(classifiers) == 1 and classifiers[0] in CLASSIFIERS and len(legacy) < 300:
        return CLASSIFIERS[classifiers[0]], "Classifier"
    return "UNKNOWN", "unresolved installed metadata"


def normalize_reviewed_metadata(package: dict) -> dict:
    """Resolve only reviewed name/version/metadata/full-notice combinations."""
    if package.get("license") != "UNKNOWN" or package.get("issues"):
        return package
    review = json.loads(
        (ROOT / "scripts/licenses/reviewed-metadata.json").read_text(encoding="utf-8")
    )
    if review.get("schema_version") != 1:
        raise ValueError("Unsupported reviewed license metadata schema.")
    notices = package.get("notices", [])
    observed = {}
    for notice in notices:
        text = notice.get("text")
        if not isinstance(text, str) or notice.get("origin") != "installed-wheel":
            return package
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        path = notice.get("path")
        if path in observed or digest != notice.get("sha256"):
            return package
        observed[path] = digest
    metadata_digest = hashlib.sha256(
        str(package.get("license_metadata", "")).encode("utf-8")
    ).hexdigest()
    for rule in review["packages"]:
        if (
            rule["name"] == package.get("name")
            and rule["version"] == package.get("version")
            and rule["license_metadata_sha256"] == metadata_digest
            and observed in rule["notice_sets"]
            and license_status(rule["selected_license"]) == "allowed"
        ):
            return {
                **package,
                "license": rule["selected_license"],
                "license_evidence": "reviewed exact installed metadata and notices",
                "status": "allowed",
                "license_normalization": {
                    "source_urls": rule["source_urls"],
                    "basis": rule["basis"],
                    "license_metadata_sha256": metadata_digest,
                    "notice_sha256_by_path": observed,
                    "scope": review["scope"],
                },
            }
    return package


def collect_inventory(installed=None, *, profile="runtime", pyproject=ROOT / "pyproject.toml"):
    """Return sorted versioned metadata with verbatim notice text and content hashes."""
    distributions = tuple(metadata.distributions() if installed is None else installed)
    if profile == "runtime":
        distributions = runtime_distributions(distributions, pyproject)
    packages = []
    for dist in distributions:
        name = canonicalize_name(dist.metadata["Name"])
        if name == "pharmvalidate":
            continue
        notices, issues = _notices(dist)
        expression, evidence = _license(dist)
        notices = notices + _supplemental_notices(expression)
        packages.append(
            normalize_reviewed_metadata(
                {
                    "name": name,
                    "version": dist.version,
                    "license": expression,
                    "license_evidence": evidence,
                    "license_metadata": dist.metadata.get("License", ""),
                    "status": license_status(expression),
                    "source_url": _source_url(dist),
                    "notices": notices,
                    "issues": issues,
                }
            )
        )
    return {
        "schema_version": 1,
        "profile": profile,
        "packages": sorted(packages, key=lambda item: (item["name"], item["version"])),
    }


def verify_inventory(inventory: dict) -> tuple[str, ...]:
    """Recalculate policy rather than trusting an inventory's declared status."""
    if inventory.get("schema_version") != 1 or not inventory.get("packages"):
        return ("Inventory must contain versioned dependency records (schema_version 1).",)
    issues = []
    for package in inventory["packages"]:
        label = f"{package.get('name', '?')} {package.get('version', '?')}"
        status = license_status(str(package.get("license", "UNKNOWN")))
        if package.get("license_normalization") or str(
            package.get("license_evidence", "")
        ).startswith("reviewed"):
            normalized = normalize_reviewed_metadata({**package, "license": "UNKNOWN"})
            if normalized.get("license") != package.get("license") or normalized.get(
                "license_normalization"
            ) != package.get("license_normalization"):
                issues.append(f"{label}: reviewed metadata evidence no longer matches")
        if status != "allowed":
            issues.append(f"{label}: {status} license {package.get('license', 'UNKNOWN')}")
        if not package.get("name") or not package.get("version"):
            issues.append(f"{label}: missing name/version")
        source = urlsplit(package.get("source_url", ""))
        if source.scheme not in {"https", "http"} or not source.netloc:
            issues.append(f"{label}: missing source URL")
        if not package.get("notices") or any(
            not notice.get("text", "").strip() for notice in package.get("notices", [])
        ):
            issues.append(f"{label}: missing original license notices")
        issues += [f"{label}: {issue}" for issue in package.get("issues", [])]
    return tuple(issues)


def render_notices(inventory: dict) -> str:
    lines = [
        "PharmValidate third-party licenses",
        "",
        f"Inventory scope: {inventory.get('profile', 'supplied inventory')}",
        "Original installed notices follow. This inventory is not release approval.",
        "",
    ]
    for package in inventory["packages"]:
        lines += [
            "=" * 78,
            f"{package['name']} {package['version']}",
            f"License: {package['license']}",
            f"Source: {package['source_url']}",
            "",
        ]
        for notice in package["notices"]:
            lines += [f"--- {notice['path']} ---"]
            if notice.get("origin") == "supplemental":
                lines += [
                    f"Supplemental license source: {notice['source_url']}",
                    f"SHA256: {notice['sha256']}",
                ]
            lines += [notice["text"], ""]
    return "\n".join(lines)


def bundle_documents(inventory: dict, destination: Path) -> None:
    """Stage dependency notices, own LICENSE and citation as distinct package data."""
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "THIRD_PARTY_LICENSES.txt").write_text(
        render_notices(inventory), encoding="utf-8", newline=""
    )
    (destination / "LICENSE").write_text(
        (ROOT / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8", newline=""
    )
    citation = ROOT / "CITATION.cff"
    if citation.is_file():
        (destination / "CITATION.cff").write_text(
            citation.read_text(encoding="utf-8"), encoding="utf-8", newline=""
        )
    else:
        print("CITATION.cff is absent; bundled software citation is unavailable.", file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("runtime", "environment"), default="runtime")
    parser.add_argument("--inventory-input", type=Path)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    parser.add_argument("--bundle-dir", type=Path, help="Stage installed GUI compliance resources")
    parser.add_argument("--verify", action="store_true", help="Fail on unresolved policy issues")
    args = parser.parse_args(argv)
    try:
        inventory = (
            json.loads(args.inventory_input.read_text(encoding="utf-8"))
            if args.inventory_input
            else collect_inventory(profile=args.profile)
        )
        issues = verify_inventory(inventory)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "license-inventory.json").write_text(
            json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline=""
        )
        (args.output_dir / "THIRD_PARTY_LICENSES.txt").write_text(
            render_notices(inventory), encoding="utf-8", newline=""
        )
        if args.bundle_dir:
            bundle_documents(inventory, args.bundle_dir)
        print(
            f"Inventoried {len(inventory['packages'])} distributions; {len(issues)} policy issues."
        )
        if args.verify:
            for issue in issues:
                print(issue, file=sys.stderr)
        return 1 if args.verify and issues else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"License inventory failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
