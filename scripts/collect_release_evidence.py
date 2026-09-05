"""Collect existing native evidence; missing or failed proof remains a release blocker."""

from __future__ import annotations

import argparse
import json
import os
import platform as native_platform
import re
import shutil
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

try:
    from . import verify_release as gate
except ImportError:
    import verify_release as gate


def _write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _copy(source: Path, destination: Path) -> None:
    gate._safe_file(source.parent, source.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, destination.open("xb") as writer:
        shutil.copyfileobj(reader, writer)


def stage_project_documents(root: Path, destination: Path) -> tuple[str, ...]:
    issues = []
    for name in ("LICENSE", "CITATION.cff", "README.md"):
        try:
            _copy(root / name, destination / name)
        except (OSError, ValueError) as error:
            issues.append(f"{name}: {error}")
    return tuple(issues)


def _single_artifact(folder: Path, platform: str) -> Path:
    extension = ".exe" if platform == "windows" else ".AppImage"
    candidates = tuple(folder.glob(f"*{extension}"))
    if len(candidates) != 1:
        raise ValueError(f"Expected exactly one native {extension} candidate in {folder}.")
    return gate._safe_file(folder, candidates[0].name)


def collect_platform(
    root: Path,
    output: Path,
    platform: str,
    artifact_dir: Path,
    suite_dir: Path,
    smoke_junit: Path,
    legal_dir: Path,
) -> dict:
    if platform not in {"windows", "linux"}:
        raise ValueError("Native platform must be windows or linux.")
    revision, clean = gate.source_identity(root)
    output.mkdir(parents=True, exist_ok=False)
    issues = [] if clean else ["Evidence was collected from a dirty source checkout."]
    document = {"schema_version": 1, "revision": revision, "suites": {}, "packages": {}}
    for name in gate.SUITES:
        locator = f"suites/{platform}/{name}.xml"
        try:
            _copy(suite_dir / f"{name}.xml", output / locator)
            document["suites"][name] = locator
        except (OSError, ValueError) as error:
            issues.append(f"{name} JUnit: {error}")
    try:
        artifact = _single_artifact(artifact_dir, platform)
        locator = f"{platform}/{artifact.name}"
        _copy(artifact, output / locator)
        package = {"archive": locator, "sha256": gate._digest(output / locator), "files": {}}
        document["packages"][platform] = package
        for name in (*gate.REQUIRED_FILES, "license-review.json"):
            if name == "license-review.json" and not (legal_dir / name).exists():
                continue  # Human review is copied only when a real document was supplied.
            try:
                destination = output / platform / name
                _copy(legal_dir / name, destination)
                package["files"][name] = gate._digest(destination)
            except (OSError, ValueError) as error:
                issues.append(f"Adjacent {name}: {error}")
        smoke_locator = f"{platform}/native-smoke.xml"
        try:
            _copy(smoke_junit, output / smoke_locator)
            package["smoke_junit"] = smoke_locator
        except (OSError, ValueError) as error:
            issues.append(f"Native smoke JUnit: {error}")
    except (OSError, ValueError) as error:
        issues.append(f"Native candidate: {error}")
    issues.extend(_validate_platform(root, output, document, platform, revision))
    if gate.source_identity(root) != (revision, True):
        issues.append("Source identity changed or remained dirty while collecting evidence.")
    result = {**document, "collection_issues": issues}
    _write_json(output / "manifest.json", result)
    return result


def _validate_platform(root, output, document, platform, revision) -> tuple[str, ...]:
    issues = ()
    for name in gate.SUITES:
        issues += gate._issue(
            name, lambda name=name: gate._suite(root, output, document, name, revision)
        )
    return issues + gate._issue(
        platform, lambda: gate._package(root, output, document, platform, revision)
    )


def merge_evidence(root: Path, inputs: tuple[Path, ...], output: Path) -> dict:
    revision, clean = gate.source_identity(root)
    output.mkdir(parents=True, exist_ok=False)
    issues = [] if clean else ["Combined evidence requires a clean source checkout."]
    combined = {
        "schema_version": 1,
        "revision": revision,
        "suites": {},
        "packages": {},
        "platform_suites": {},
    }
    for folder in inputs:
        try:
            document = gate._json(gate._safe_file(folder, "manifest.json"))
            if (
                document.get("revision") != revision
                or type(document.get("schema_version")) is not int
                or document["schema_version"] != 1
            ):
                raise ValueError("Platform evidence belongs to a different revision or schema.")
            platforms = tuple(document.get("packages", {}))
            if len(platforms) != 1 or platforms[0] not in {"windows", "linux"}:
                raise ValueError("Each input must identify one native package platform.")
            platform = platforms[0]
            if platform in combined["packages"]:
                raise ValueError(f"Duplicate {platform} evidence is ambiguous.")
            if document.get("collection_issues"):
                raise ValueError(
                    "Platform collection failed: " + "; ".join(document["collection_issues"])
                )
            package = document["packages"][platform]
            locators = tuple(document["suites"].values()) + (
                package["archive"],
                package["smoke_junit"],
            )
            for locator in locators:
                _copy(gate._safe_file(folder, locator), output / locator)
            archive_folder = Path(package["archive"]).parent.as_posix()
            for name in package["files"]:
                locator = f"{archive_folder}/{name}"
                _copy(gate._safe_file(folder, locator), output / locator)
            validation = _validate_platform(root, output, document, platform, revision)
            if validation:
                raise ValueError("Platform revalidation failed: " + "; ".join(validation))
            combined["packages"][platform] = package
            combined["platform_suites"][platform] = document["suites"]
            # The gate's canonical suite paths are deterministic; both OS sets were validated above.
            if platform == "linux" or not combined["suites"]:
                combined["suites"] = document["suites"]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            issues.append(f"{folder.name}: {error}")
    for platform in {"windows", "linux"} - combined["packages"].keys():
        issues.append(f"Missing valid native {platform} evidence.")
    if gate.source_identity(root) != (revision, True):
        issues.append("Source identity changed or remained dirty while merging evidence.")
    result = {**combined, "collection_issues": issues}
    _write_json(output / "manifest.json", result)
    return result


def run_source_suites(root: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, path in gate.SUITES.items():
        with (output / f"{name}.log").open("w", encoding="utf-8") as log:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    path,
                    f"--junitxml={output / (name + '.xml')}",
                ],
                cwd=root,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
                env={
                    **os.environ,
                    "QT_QPA_PLATFORM": "offscreen",
                    "PHARMVALIDATE_RELEASE_EVIDENCE": "1",
                },
            )
        results[name] = result.returncode
        print(f"{name}: pytest exit {result.returncode}", flush=True)
    _write_json(output / "source-suite-status.json", results)
    return results


def validate_tool_source(url: str, digest: str, kind: str = "tool") -> None:
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("An explicitly approved lowercase SHA256 digest is required.")
    assets = {
        "tool": ("appimagetool", "appimagetool-x86_64.AppImage"),
        "runtime": ("type2-runtime", "runtime-x86_64"),
    }
    if kind not in assets:
        raise ValueError("Unknown AppImage asset kind.")
    repository, asset = assets[kind]
    parsed = urlsplit(url)
    match = re.fullmatch(
        rf"/AppImage/{repository}/releases/download/([A-Za-z0-9._-]+)/{re.escape(asset)}",
        parsed.path,
    )
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or parsed.query
        or parsed.fragment
        or match is None
        or match[1].casefold() in {"latest", "continuous", "nightly"}
    ):
        raise ValueError(f"{kind} must use a pinned HTTPS release from AppImage/{repository}.")


def download_tool(url: str, digest: str, destination: Path, kind: str = "tool") -> None:
    validate_tool_source(url, digest, kind)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as staged:
        observed_digest = sha256()
        with urlopen(url, timeout=120) as response:
            final = urlsplit(response.geturl())
            if final.scheme != "https" or final.hostname not in {
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }:
                raise ValueError("Tool download redirected outside official HTTPS asset hosts.")
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 200_000_000:
                    raise ValueError("Tool download exceeds the 200 MB limit.")
                staged.write(chunk)
                observed_digest.update(chunk)
        if observed_digest.hexdigest() != digest:
            raise ValueError(f"Downloaded {kind} SHA256 does not match the approved digest.")
        staged.seek(0)
        with destination.open("xb") as writer:
            shutil.copyfileobj(staged, writer)
    destination.chmod(0o755)


def run_native_smoke(root: Path, artifact_dir: Path, junit: Path) -> int:
    platform = native_platform.system().lower()
    if platform not in {"windows", "linux"}:
        raise ValueError("Native smoke requires Windows or Linux.")
    artifact = _single_artifact(artifact_dir, platform)
    junit.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "PHARMVALIDATE_ARTIFACT": str(artifact.resolve()),
        "PHARMVALIDATE_RELEASE_EVIDENCE": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "APPIMAGE_EXTRACT_AND_RUN": "1",
    }
    with tempfile.TemporaryDirectory(prefix="pharmvalidate-native-install-") as temporary:
        executable = artifact
        installed = Path(temporary) / "installed"
        if platform == "windows":
            subprocess.run(
                [
                    str(artifact),
                    "/VERYSILENT",
                    "/SUPPRESSMSGBOXES",
                    "/NORESTART",
                    "/CURRENTUSER",
                    f"/DIR={installed}",
                ],
                check=True,
                timeout=180,
            )
            executable = installed / "PharmValidate.exe"
        try:
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/packaging/test_installed_app_smoke.py",
                    f"--junitxml={junit}",
                ],
                cwd=root,
                check=False,
                env={
                    **environment,
                    "PHARMVALIDATE_EXECUTABLE": str(executable.resolve(strict=True)),
                },
            ).returncode
        finally:
            uninstaller = installed / "unins000.exe"
            if platform == "windows" and uninstaller.is_file():
                subprocess.run(
                    [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                    check=True,
                    timeout=180,
                )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=gate.ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    suites = sub.add_parser("suites")
    suites.add_argument("--output-dir", type=Path, required=True)
    legal = sub.add_parser("stage-legal")
    legal.add_argument("--output-dir", type=Path, required=True)
    tool = sub.add_parser("download-tool")
    tool.add_argument("--kind", choices=("tool", "runtime"), default="tool")
    tool.add_argument("--url")
    tool.add_argument("--sha256")
    tool.add_argument("--output", type=Path, required=True)
    native = sub.add_parser("smoke")
    native.add_argument("--artifact-dir", type=Path, required=True)
    native.add_argument("--junit", type=Path, required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("--platform", choices=("windows", "linux"), required=True)
    for option in ("artifact-dir", "suite-dir", "smoke-junit", "legal-dir", "output-dir"):
        collect.add_argument("--" + option, type=Path, required=True)
    merge = sub.add_parser("merge")
    merge.add_argument("--input-dir", type=Path, action="append", required=True)
    merge.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "suites":
            return int(any(run_source_suites(args.root, args.output_dir.resolve()).values()))
        if args.command == "stage-legal":
            issues = stage_project_documents(args.root, args.output_dir)
            print(json.dumps({"issues": issues}, indent=2))
            return int(bool(issues))
        if args.command == "download-tool":
            prefix = "APPIMAGE_RUNTIME" if args.kind == "runtime" else "APPIMAGETOOL"
            download_tool(
                args.url if args.url is not None else os.environ.get(prefix + "_URL", ""),
                args.sha256 if args.sha256 is not None else os.environ.get(prefix + "_SHA256", ""),
                args.output,
                args.kind,
            )
            return 0
        if args.command == "smoke":
            return run_native_smoke(args.root, args.artifact_dir.resolve(), args.junit.resolve())
        if args.command == "collect":
            result = collect_platform(
                args.root,
                args.output_dir,
                args.platform,
                args.artifact_dir,
                args.suite_dir,
                args.smoke_junit,
                args.legal_dir,
            )
        else:
            result = merge_evidence(args.root, tuple(args.input_dir), args.output_dir)
        print(json.dumps({"collection_issues": result["collection_issues"]}, indent=2))
        return int(bool(result["collection_issues"]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Evidence operation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
