# v1.0 release acceptance gate

Run `uv run python scripts/verify_release.py` from a clean release checkout.
The command exits zero only when the revision, source test evidence, both native
packages and their adjacent metadata pass. `--evidence-dir PATH` selects downloaded
CI evidence; `--json-output PATH` saves the same diagnostic JSON printed to stdout.
The gate validates evidence. It does not build installers, manufacture receipts,
approve licenses, or publish a release.

## Evidence manifest

The default input is `release-evidence/manifest.json`:

```json
{
  "schema_version": 1,
  "revision": "FULL_40_CHARACTER_GIT_COMMIT",
  "suites": {
    "unit": "suites/unit.xml",
    "scientific": "suites/scientific.xml",
    "integration": "suites/integration.xml",
    "golden": "suites/golden.xml",
    "gui": "suites/gui.xml",
    "docs": "suites/docs.xml",
    "packaging": "suites/packaging.xml"
  },
  "packages": {
    "windows": {
      "archive": "windows/PharmValidate-Setup.exe",
      "sha256": "SHA256_OF_ACTUAL_INSTALLER",
      "smoke_junit": "windows/smoke.xml",
      "files": {
        "LICENSE": "SHA256",
        "CITATION.cff": "SHA256",
        "THIRD_PARTY_LICENSES.txt": "SHA256",
        "license-inventory.json": "SHA256",
        "sbom.json": "SHA256",
        "README.md": "SHA256"
      }
    },
    "linux": {
      "archive": "linux/PharmValidate.AppImage",
      "sha256": "SHA256_OF_ACTUAL_APPIMAGE",
      "smoke_junit": "linux/smoke.xml",
      "files": {
        "LICENSE": "SHA256",
        "CITATION.cff": "SHA256",
        "THIRD_PARTY_LICENSES.txt": "SHA256",
        "license-inventory.json": "SHA256",
        "sbom.json": "SHA256",
        "README.md": "SHA256"
      }
    }
  }
}
```

The placeholders above document the schema and are not executable release proof.
All archive/JUnit locators are relative to the evidence directory. Legal and
documentation files are adjacent to the corresponding binary and their hashes
are independently recomputed. Traversal, symbolic links, reparse points, empty
files, altered hashes and malformed evidence fail closed.

## Source test evidence

Run complete `tests/unit`, `tests/scientific`, `tests/integration`, `tests/gui`,
`tests/docs`, and `tests/packaging` suites, plus
`tests/scientific/test_golden_validation_suite.py`, each with pytest `--junitxml`.
The gate invokes fresh `pytest --collect-only -q` on the current revision and
compares every collected test identity, including parametrizations, with the
JUnit records. A report containing only a selected subset cannot pass.

Stamp actual runner state through pytest's `record_testsuite_property`:

| Property | Required value |
| --- | --- |
| `revision` | Actual clean source Git HEAD used for the run |
| `tree_clean` | `true`, only after observing a clean checkout |

Any test error/failure blocks release. Platform-specific skipped tests remain in
the complete suite record; the explicitly required acceptance tests must all
pass, including every parameter case. A passing aggregate count cannot override
a failed or skipped required testcase.

Required passing cases cover perfect/reverse AUC, frozen random-ranking tolerance,
monotonic score transforms, row-order invariance, parent-level sample counts with
500 conformers, and explicit no-hit classification. Further required cases cover
the independent golden catalog, metric registry, schema migration, physical
project relocation, portable bundle, TIFF dimensions/DPI, multipage PDF, HTML
semantics, headless CLI execution, optional native-dependency isolation, and a
fresh offscreen GUI lifecycle. `ACCEPTANCE_TESTS` is the auditable exact mapping.

## Native package proof

Native smoke reports must stamp `revision`, `tree_clean`, `artifact_sha256`,
`platform` (`Windows` or `Linux`) and actual `os_release`. The digest must match
the installer/AppImage under test, not a developer executable or different build.
Linux proof reporting a WSL/Microsoft kernel is rejected. Required passing tests:

- `test_native_gui_launch`
- `test_native_cli_help`
- `test_native_chemistry_conversion_conformers`
- `test_native_report_plot_export`
- `test_native_license_access`
- `test_native_runtime_is_frozen`
- Windows additionally: `test_windows_install_uninstall`

Use the real installed/frozen executable and retain its self-test output alongside
the runner's JUnit. Restrict uploaded/downloaded release evidence to trusted CI
jobs: XML and JSON metadata establish consistency, not cryptographic runner or
reviewer authentication. A sanitized PATH or `sys.frozen` check alone does not
prove a clean machine without Python. Native clean-environment installation and
launch must be established by the Windows/Linux runner configuration and retained
job logs. This verifier cannot inspect a remote machine after the fact.

## Legal, SBOM and citation checks

The gate recalculates dependency license policy instead of trusting declared
`status` values, requires names/versions, source URLs and original notices,
validates CycloneDX 1.5 with its complete upstream schema, and requires SBOM
package versions to exactly match the inventory. Original notice text must appear
in `THIRD_PARTY_LICENSES.txt`. Citation metadata must identify PharmValidate,
the release version, CFF 1.2.0 and named authors.

Review-required licenses additionally need adjacent `license-review.json`, included
in `files` with its digest. This human-authored document must identify the exact
`revision` and `artifact_sha256`, and a `reviews` array with one entry per relevant
dependency. Each entry requires exact `name`, `version`, `license`,
`decision: "approved"`, nonempty `reviewer`, `reference`, `obligations`, and
`reviewed_at`. Retain the referenced review record. Unknown or forbidden licenses
remain blocked even if an inventory labels them allowed. Do not create an approval
record on someone's behalf or infer review from successful packaging.

## Current acceptance boundary

### Follow-up, 6 September 2026

The resumed source snapshot passed the complete default suites on both systems:

- Windows: 1,133 passed, 25 platform/optional skips, 236.41 seconds;
  local JUnit: `build/windows-resume-tests.xml`.
- Ubuntu 24.04 under WSL2: 1,146 passed, 12 platform/optional skips,
  330.41 seconds, with branch-inclusive coverage of 87.42%
  (22,720 covered statements/branches out of 25,990).
  Local evidence: `build/wsl-tests.xml` and `build/wsl-coverage.xml`.

The Linux run used its own locked virtual environment on the WSL filesystem.
It includes real POSIX replacement/cleanup regressions and descriptor lifecycle
tests. WSL is now usable for development tests; it still does not satisfy the
native-package receipt policy above. Ruff, formatting, Pyright and actionlint
passed. The dependency audit reported no known vulnerabilities after retaining
only the previously documented `PYSEC-2026-113` non-applicability exception;
raw output is `build/pip-audit-wsl-resume.json`.

These are development results, not v1.0 release approval. Native candidate builds
must be revalidated at the committed revision, and artifact-bound third-party
license review remains outstanding. Historical results below are retained for
traceability, not substituted for current receipts.

### Earlier development evidence

Local development verification on 2026-09-04: the final default suite passed
1,126 tests with 19 explicitly skipped platform/optional cases in 207.59 seconds.
Branch-inclusive coverage was 87.43%. The coverage run initially exceeded a
Hypothesis 200 ms deadline in the monotonic-AUC property; that timing-only limit
was removed from this numerical invariant, its 11-test module passed again under
coverage, and the complete default suite above passed afterward. Scientific
assertions were unchanged; performance remains separately benchmarked.

Seven Windows native cases passed against the actual clean-built executable and
installer, including temporary installation/uninstallation. This is local
development evidence, not a passing two-platform release gate. CLI calls now
execute real services when execution arguments are supplied; no-input calls are
explicit plans. Validation with unavailable ROC returns a nonzero status while
retaining the diagnostic run and all observations.

As of 2026-09-04, local test results and Windows build experiments do not constitute
v1.0 acceptance. Native Linux proof remains absent: the available WSL attempt
failed with `HCS_E_HYPERV_NOT_INSTALLED`. At the owner's request, the private
repository `amgoncalvesusp/PharmValidate` was created for hosted validation.
Repository creation does not itself establish passing CI or native acceptance;
required artifact-specific license reviews have not been supplied.
The verifier must continue to return nonzero until the clean release revision,
both native receipts and complete legal evidence actually exist. Synthetic
temporary evidence in `test_release_gate.py` tests gate logic only; it must never
be presented as a native platform or release acceptance result.

### 0.2.0 usability and export candidate (2026-09-09)

Added the guided entry/demo, About authorship/capabilities, Murcko scaffold audit,
complete standalone result exports, saved threshold revisions and editable ROC
documents. The current-validation ZIP retains report evidence and edited ROC
files with hashes; standalone tool results remain separately exportable.
The SVG icon is the source for Windows/Linux assets, without new dependencies.

Windows branch-coverage run: 1,192 passed, 25 skipped, one failure in an old
bundle-tampering test hardcoded to version 0.1.0. That test now actually tampers
with the current manifest; its regression group and the final guided/ROC GUI
checks passed (89 passed, 6 platform skips). Coverage exceeded 87%.
Ruff, formatting, Pyright and actionlint passed. Dependency audit found no known
vulnerabilities beyond the previously documented ignored PYSEC-2026-113 advisory.
These local checks are not native installer or release approval. Hosted checks
must reference the final commit; artifact-specific legal review remains separate
and is never inferred from the 0.1.0 publication or a general request to release.
