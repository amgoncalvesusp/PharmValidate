# Dependency security disposition

Final local follow-up: the upgraded environment was used for a clean PyInstaller
and Inno build; all seven native smoke tests passed, including actual reports,
chemistry, license access and temporary install/uninstall. This supersedes the
pending local frozen-build status in the chronological review below. The candidate
still needs native-file/license reconciliation and Linux release acceptance; a
passing smoke test is not a complete binary vulnerability audit.

Review and remediation date: 2026-09-04. Scope: the original environment audit
`build/pip-audit.json`, current project call sites, Windows PyInstaller analysis,
and the post-upgrade audit `build/pip-audit-updated.json`. This is a bounded
advisory review, not a penetration test or proof that the application has no
vulnerabilities. The active source environment is remediated for the lxml and
pytest findings below; verification of a newly frozen executable is pending.

The audit includes development/build packages, not only shipped dependencies.
Duplicate lxml entries represent one advisory, not two independent flaws. The
local `pharmvalidate` package could not be matched to a PyPI audit entry; that
does not constitute an audit of the project's own code.

| Original component | Finding | Current disposition |
| --- | --- | --- |
| lxml 5.4.0 | PYSEC-2026-87 / CVE-2026-41066 / GHSA-vfmq-68hx-4jfw | Remediated in active environment by 6.1.3; new frozen build pending. |
| pyarrow 17.0.0 | PYSEC-2026-113 / CVE-2026-25087 / GHSA-rgxp-2hwp-jwgg | Not applicable to current Python-only use, per the vendor's explicit binding exclusion. |
| pytest 8.4.2 | PYSEC-2026-1845 / CVE-2025-71176 / GHSA-6w46-j5rx-g56g | Remediated by 9.0.3 in active environment and lockfile; fresh Linux CI execution is separate evidence. |

## lxml: upgraded rather than waived

The vendor identifies unsafe entity-resolution defaults in `iterparse()` and
`ETCompatXMLParser()` before 6.1.0. Untrusted XML can disclose local files.
Explicit `resolve_entities=False` or `'internal'` prevents this behavior.
[Official lxml advisory](https://github.com/lxml/lxml/security/advisories/GHSA-vfmq-68hx-4jfw).

The original bounded source inspection found no project calls to those lxml parsers:

- Installed openpyxl uses an explicit `XMLParser(resolve_entities=False)` for
  its lxml `fromstring` path. Its `iterparse` comes from the standard library or
  defusedxml, not lxml.
- Installed CycloneDX XML validation explicitly disables entity resolution,
  DTD loading, and network access. The project's
  [SBOM generator](../../scripts/generate_sbom.py) requests JSON and uses the
  JSON schema validator.
- Nevertheless, `build/native-build/PharmValidate/Analysis-00.toc` includes
  lxml modules. Calling lxml only a development dependency would be incorrect.
  This manifest is build evidence, not verification of every executable path.

The limited reachability review was not used to suppress this finding. The
original build-tool chain was `cyclonedx-bom 4.6.1` →
`cyclonedx-python-lib[validation] >=7.3,<8` → `lxml >=4,<6`, as recorded in the
installed package metadata. A direct `lxml>=6.1` constraint conflicted with that
chain. Upgrading CycloneDX to 7.3.1/library 11.12.0 permitted a supported lxml
6.1.3 installation without forcing incompatible dependencies.

Retain explicit safe flags on reviewed XML paths and require the
same for new XML inputs. This is a scoped mitigation, not a claim that all
third-party XML call sites or crafted spreadsheet inputs are safe.

## Arrow: advisory-specific non-applicability

The vulnerability requires the C++ IPC **file** reader's explicit
`RecordBatchFileReader::PreBufferMetadata` operation; the default disables it.
Apache states that Python, Ruby, and C GLib bindings do not expose this feature
and are not vulnerable. Arrow 23.0.1 fixes the C++ path.
[Apache security advisory](https://security.apache.org/projects/arrow/).

The project uses Python libraries; the reviewed direct persistence call in
`src/pharmvalidate/jobs/workers.py` writes a pandas Parquet manifest. No project
C++ IPC pre-buffering bridge was found. Therefore a 17-to-23 scientific/runtime
dependency migration is not warranted solely for this finding. This decision
does not cover other Arrow advisories. Reassess immediately if native IPC
reading, a C++ extension, or dependency behavior changes. Preserve the raw
audit finding and this rationale; no blanket Arrow exclusion is authorized.
The post-upgrade audit uses only `--ignore-vuln PYSEC-2026-113` for this
documented non-applicability, not a package-wide exclusion.

## pytest: development/CI exposure is still exposure

The reported flaw concerns predictable temporary directories, symbolic links,
and race conditions on UNIX. It requires a local attacker able to influence
the shared temporary location. The maintainers document the report and the
9.0.3 fix. [Original pytest report](https://github.com/pytest-dev/pytest/issues/13669),
[official changelog](https://docs.pytest.org/en/latest/changelog.html#pytest-9-0-3-2026-04-07).

The native Windows test run does not exercise this UNIX attack path. However,
[CI](../../.github/workflows/ci.yml) includes Ubuntu. Hosted-runner isolation
was not assumed sufficient to dismiss a development-only finding.

The development constraint and lockfile now select pytest 9.0.3. The full
post-upgrade native Windows suite passed; this does not claim a fresh Linux CI
run. No temporary-directory workaround was substituted for the vendor fix.

## Isolated compatibility check

An isolated uv overlay resolved `cyclonedx-bom 7.3.1`,
`cyclonedx-python-lib 11.12.0`, `lxml 6.1.3`, and `pytest 9.0.3` on Python 3.12.
The library's installed metadata permits `lxml>=4,<7`. The installed CLI help
confirms that `--sv 1.5`, `--of JSON`, `--output-reproducible`, and `--validate`
remain supported. No compatibility changes to the generator were necessary.

```powershell
uv run --no-sync --with 'cyclonedx-bom==7.3.1' --with 'lxml>=6.1,<7' --with 'pytest==9.0.3' python -m pytest tests/packaging/test_license_inventory.py -q
```

All 19 tests passed, including actual SBOM generation, byte reproducibility,
runtime-inventory equality, and rejection of invalid schema input. A separate
generator invocation produced `build/security-overlay-sbom.json`, validated as
CycloneDX 1.5 JSON with 40 runtime components. This filtered runtime SBOM is
not the frozen executable inventory or a new environment vulnerability audit.

The subsequently adopted constraints are packaging
`cyclonedx-bom>=7.3.1,<8` and `lxml>=6.1.3,<7`; development
`pytest>=9.0.3,<9.1`. The narrow pytest range initially keeps the tested 9.0
series. During this preliminary overlay check, the original `.venv` remained
unchanged. It was replaced only in the subsequent coordinated upgrade below.

## Applied remediation and current evidence

After the active work was coordinated, the original environment was preserved
at `build/venv-before-security-upgrade` following OneDrive file locks;
`uv sync --all-groups` recreated `.venv` from the updated `pyproject.toml` and
`uv.lock`. The preserved environment is historical evidence, contains the old
vulnerable versions, and must not be used for new builds or treated as patched.

Current installed metadata was verified as pytest 9.0.3, CycloneDX BOM 7.3.1,
CycloneDX library 11.12.0, lxml 6.1.3, and pyarrow 17.0.0. The coordinated full
native Windows suite completed with **1078 passed, 19 skipped in 219.42 s**.
Skipped tests are not evidence that their respective behavior passed.

```powershell
uvx pip-audit --path .venv/Lib/site-packages --ignore-vuln PYSEC-2026-113 --format json --output build/pip-audit-updated.json
```

This audit exited 0 and reported no known vulnerabilities after one ignored
advisory. The saved JSON was inspected: lxml 6.1.3 and pytest 9.0.3 have empty
finding lists, as does pyarrow after the explicit advisory-specific exclusion.
The filtered result does not mean Arrow was upgraded or has no possible
vulnerabilities. It also does not audit the preserved old environment or prove
that any previously built executable contains the upgraded packages.

A new full frozen build and its post-upgrade smoke tests/inventory checks are
still pending. Do not label an older artifact remediated on the strength of the
source environment audit or successful source tests.

## Verification and release policy

Keep runtime and environment audits separate, retain raw results, and record
advisory-specific applicability rather than treating a nonzero audit exit as
either an automatic full-project upgrade or an automatic waiver. Recheck
advisories when dependency versions or exposed workflows change.

For each future dependency update, resolve supported constraints, rerun the
audit, validate JSON SBOM generation, exercise spreadsheet import/export, and
run the test suite with the selected pytest/plugins. For the pending frozen
artifact, rebuild and smoke-test the executable, inspect its actual dependency
inventory, and regenerate notices/SBOM. Coordinate environment replacement
with active builds and benchmarks so their evidence is not mixed across versions.
