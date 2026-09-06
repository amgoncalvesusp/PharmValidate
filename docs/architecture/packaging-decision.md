# Native packaging decision and evidence status

PharmValidate currently uses a PyInstaller one-directory bundle, an Inno Setup 6 Windows installer, and a Linux AppImage assembled from the native Linux bundle. The one-directory layout keeps Qt shared libraries separately replaceable. This is a development-candidate decision; the release gate still requires complete evidence from both native operating systems and artifact-specific legal review where applicable.

## Observed local evidence, 4 September 2026

These measurements came from the Windows development session. Build elapsed times were observed in command output, not stored as signed or artifact-bound receipts, and cannot satisfy the release gate.

| Experiment | Observed outcome | Remaining limitation |
| --- | --- | --- |
| PyInstaller 6.22.2, Python 3.12.12 spike | Initial build finished in 162.299 seconds. Its first launch hit a QtCore/ICU conflict from host Poppler DLL search paths. Replaying the executable with the corrective Windows runtime hook passed the actual Qt, chemistry, report, and plot spike. | This was a focused spike, not full installed-application acceptance. |
| Full PyInstaller application | The final clean build and Inno installer passed all seven native smoke cases: GUI, CLI, chemistry, reports/plots, licenses, frozen runtime, and temporary install/uninstall. | Local development checkout proof, not clean native Linux or artifact-specific legal approval. |
| Source self-test | Actual GUI, chemistry, reports, and plots passed in approximately 6.5 seconds during the session. | Source execution is not frozen-runtime evidence. |
| Nuitka 4.2 alternative | The native executable passed actual Qt, chemistry, conformer, PDF, and plot checks. A fresh process plus the combined self-test took 2.95 seconds; its directory contained 232,293,158 bytes. | Compilation involved 492 C files and took substantially longer; no exact complete build duration was retained. |
| Comparable PyInstaller spike replay | The native executable passed the same actual checks. A fresh process plus the combined self-test took 1.61 seconds; its directory contained 440,467,967 bytes. | Each backend was measured once. These are whole self-test durations, not isolated startup times or averages. |
| Native Linux | No native Linux validation was available in this Windows session. WSL virtualization failed with `HCS_E_HYPERV_NOT_INSTALLED`; no remote Linux execution target was configured. | Native Linux build and AppImage smoke remain required. |
| Inno Setup | User-local Inno Setup 6.7.3 compiled the final installer in 96.266 seconds. The actual version-6 banner is used because PE file version reports `0.0.0.0`. | Private development candidate; no public release or signing claim. |

A read-only directory measurement during the session found 2,761 files and 415,382,179 bytes under `dist/native-build/PharmValidate`, and 2,071 files and 440,467,967 bytes under `build/packaging-spike/pyinstaller/PharmValidateSpike`. These are mutable working-directory snapshots, not final installer sizes or immutable release inventory. Spike work is under `build/packaging-spike/`; subsequent native builds can replace these observations.

The later clean candidate contains 2,676 bundle files and no Virtual Keyboard
library/plugin. Its installer is 110,892,376 bytes, SHA256
`2b657bdde249938527978c803085fd497b6f440cac1dbcaf2a2a6fc33af3273f`.
Local evidence is `build/windows-native-final.xml` (7 passed in 27.85 seconds),
and the build log is `build/native-clean-final.log`. The test installation used
an empty temporary directory and was uninstalled; no pre-existing PharmValidate
installation was present. These ignored artifacts are not published release assets.

The builder always supplies `--clean`: a build concurrent with a source edit
demonstrated stale cached PYZ bytecode on an incremental rebuild. The final clean
archive was inspected to verify that it includes the unavailable-ROC CLI fix.

## Candidate workflow and evidence boundary

On 6 September 2026, Ubuntu 24.04 under WSL2 became operational (kernel
`6.6.87.2-microsoft-standard-WSL2`). A separate Linux environment on the WSL
filesystem was synchronized from `uv.lock`; no Windows virtual environment was
reused. All 104 focused bundle, report, Qt-profile and release-gate regressions
passed there. This supersedes the earlier WSL startup failure for development
testing, but does not replace hosted native Linux package acceptance.

The Linux fixes pin temporary-directory ownership during cleanup, verify parent
identity during descriptor-relative traversal, and preserve original failures
when another object replaces a temporary path. The package excludes both Qt
Virtual Keyboard binaries and their Linux symlink aliases. Evidence collection
normalizes test-file paths without corrupting parameter values containing literal
backslashes. These fixes do not approve third-party licenses.

`.github/workflows/release.yml` is manually dispatched and never creates a GitHub release. Windows and Linux run separately on native hosted runners against the same commit. `scripts/collect_release_evidence.py suites` reads suite names directly from `scripts/verify_release.py`; it preserves each full raw JUnit report and continues collecting other suites after a test failure.

With `PHARMVALIDATE_RELEASE_EVIDENCE=1`, `tests/conftest.py` records the actual Git revision and clean-tree state before and after each pytest session. Normal test runs do not execute these Git checks. Generated evidence, legal inventories, and binaries live under ignored `dist/` or `build/` directories; source legal documents are copied, not rewritten.

Each platform's generated runtime license inventory, CycloneDX SBOM, notices, existing project LICENSE, CITATION.cff, and README are placed next to its candidate binary and hashed. A supplied `license-review.json` is preserved without creating or inferring approvals. The merger validates both native evidence sets before admitting either package to the combined manifest. Missing files, mismatched revisions or hashes, failing source tests, unperformed native acceptance, and unresolved legal obligations remain failures. Diagnostic uploads run even after a candidate step fails.

Windows compiler selection checks existing PATH, machine-wide, and user-local Inno Setup locations and validates the actual version-6 compiler banner; it does not download a compiler implicitly. Linux requires explicit HTTPS release-asset URLs from `AppImage/appimagetool` and `AppImage/type2-runtime`, with independently approved SHA256 values for each. No default checksum is supplied. Both downloads reject rolling release labels and mismatched bytes before publishing the local asset.

The [upstream appimagetool documentation](https://github.com/AppImage/appimagetool) states that the tool downloads an AppImage runtime unless `--runtime-file` is provided. The build now requires local `APPIMAGE_RUNTIME` and `APPIMAGE_RUNTIME_SHA256` separately from `APPIMAGETOOL` and `APPIMAGETOOL_SHA256`, rejects empty/non-regular/link-backed files and mismatched hashes, and explicitly passes `--runtime-file`. The manually dispatched workflow accepts `appimage_runtime_url` and `appimage_runtime_sha256` inputs (or the corresponding uppercase repository variables), constrained to a pinned `AppImage/type2-runtime/releases/download/<tag>/runtime-x86_64` asset. Missing approval inputs stop the Linux build rather than selecting a current runtime implicitly. This pins the embedded runtime; it is not a claim that the full application build is bit-for-bit reproducible.

PyInstaller is the chosen candidate backend for its shorter observed build cycle and simpler maintenance path. Both backends passed the same Windows scientific/GUI spike; Nuitka produced the smaller directory, while PyInstaller completed the single combined process/self-test measurement sooner. This is not a general startup benchmark, and the size comparison is between spike directories, not final installers. Native Linux and full installed-application acceptance remain separate requirements; neither CI configuration nor a local bundle replaces that evidence.
