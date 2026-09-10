# Dependency redistribution policy

PharmValidate's own code is licensed under the [MIT License](../../LICENSE),
copyright 2026 Adriano Marques Gonçalves. The selected license allows reuse,
modification and redistribution, including commercial use, while requiring
preservation of its copyright and permission notice. See the
[Open Source Initiative's MIT text](https://opensource.org/license/mit).

This selection applies to PharmValidate code only. Dependencies, fonts and other
bundled materials retain their own terms. It does not resolve outstanding
third-party reviews or waive Qt LGPL replacement, source and notice obligations.
The software LICENSE, software citation and third-party notices are packaged and
displayed separately.

## 0.2.0 permissive redistribution profile

The installed [redistribution guide](../../src/pharmvalidate/resources/compliance/REDISTRIBUTION.md)
states MIT for original application code, documentation and icon, without academic-only
or noncommercial restrictions. It selects the LGPL alternative for applicable Qt
modules and documents library replacement and source-delivery obligations.
It is not an artifact-specific human approval.

Six exact metadata sets have been technically classified from complete original
notices: contourpy 1.3.3, cycler 0.12.1, Jinja2 3.1.6 and kiwisolver 1.5.1
are BSD-3-Clause; packaging 24.2 selects BSD-2-Clause from its explicit alternatives;
python-dateutil 2.9.0.post0 selects the BSD-3-Clause permission covering all its code.
Primary references and complete notice/metadata hashes are in
`scripts/licenses/reviewed-metadata.json`. Changed versions, notices or metadata do
not inherit these classifications. Raw notices and alternative-license texts remain
intact. This reduces the examined runtime inventory's issues from 14 to 8; it does
not resolve the four composite distributions or four Qt review records.

Inspection of the f3459bd Linux AppImage found a previously missed
`libQt6VirtualKeyboardQml.so.6`, plus GNU Readline and its optional Python extension.
Both are unused by the application and have GPL obligations; the new packaging
profile excludes the complete VirtualKeyboard family and readline. The native
builder checks the actual output tree before creating installers and writes
`dist/compliance/bundle-files.json` with file hashes and symlink targets. This is
a file inventory, not an automatic mapping of every file to a license.

The same inspected image contained no ReportLab DarkGarden font, but did contain
Matplotlib fonts, QtPdf/PDFium, GNU numerical runtimes and Linux GUI dependencies.
Their original license/source obligations still require reconciliation against
each rebuilt artifact. A successful exclusion test does not authorize publication
or turn third-party components into MIT. Retain old candidate evidence for provenance;
never reuse its approval or hashes for a rebuilt package.

Task 35 audits installed distributions, exact versions, metadata source URLs, and
original notices. Run in the environment used to build the release:

```console
uv sync --locked --all-groups
uv run --no-sync python scripts/generate_third_party_licenses.py --verify
uv run --no-sync python scripts/generate_sbom.py
```

The runtime profile follows project dependencies plus gui, chemistry, and reports
groups and their active installed transitive requirements, markers and extras.
An absent or incompatible dependency fails collection. `--profile environment`
also audits installed developer/build packages. Neither profile claims to discover
unrecorded DLLs, fonts, or other manually bundled assets. The final installer must
compare its actual files against the inventory and add such components.

Outputs are `license-inventory.json`, `THIRD_PARTY_LICENSES.txt` and `sbom.json`.
Use `--output-dir` for notices/inventory and `--output` for SBOM. Package records
retain name, version, license expression and evidence, source URL, original license
metadata, full installed LICENSE/COPYING/NOTICE/COPYRIGHT texts, and SHA256 hashes.
Supplemental standard texts are explicitly identified with their original URLs
and content hashes. No notice is silently shortened; unreadable or oversized
notices block verification. Output has stable sorting and excludes timestamps.

## Decisions

- Allowed identifiers: MIT, MIT-0, MIT-CMU, BSD-2-Clause, BSD-3-Clause, 0BSD,
  Apache-2.0, ISC, PSF-2.0, Zlib, CC0-1.0 and Unlicense. Retain copyright,
  conditions, disclaimers and required attribution/NOTICE material. Patent and
  modification obligations still apply where specified by the original terms.
- Review required: GPL, LGPL and MPL variants recognized by the script, custom
  licenses, bundled secondary components and platform-specific redistribution
  obligations. Review is a packaging decision, not an automatic prohibition.
- Forbidden without a separately established redistribution grant: proprietary
  licenses. Unknown identifiers, ambiguous BSD variants, unspecified dual-license
  relationships, absent notices/URLs and unreviewed expressions fail closed.

The gate recalculates decisions from evidence; an inventory's `status` field is
not an approval. A reviewed version must receive a documented, evidence-backed
policy change; do not replace an unknown license with an assumed permissive label.
Do not add broad name-only exceptions. Review changes whenever version, platform,
notice content or bundled files change. Both branches of an unreviewed OR expression
are retained for review instead of silently selecting a convenient alternative.

## Qt for Python and LGPLv3

The installed PySide6, PySide6-Addons, PySide6-Essentials and shiboken6 6.11.2
metadata declares `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`. Their recorded
wheel license files contain only `LicenseRef-Qt-Commercial.txt`. This is not evidence
of a commercial entitlement. The inventory preserves that original file and
supplements the full LGPLv3 and GPLv3 texts from the FSF, cached unchanged under
`scripts/licenses/`. The declared open-source alternative remains review-required.

LGPLv3 section 4 permits combined works subject to conditions. Retain prominent
library notices and GPL/LGPL copies; permit modification of the library and reverse
engineering to debug those modifications. Provide a suitable replaceable shared
library mechanism or the required relinking materials, plus installation information
where applicable. Corresponding-source obligations for conveying the library itself
also apply. Adding license text alone does not verify these delivery obligations.
Task 40 must verify the installer permits library replacement, records exact Qt
modules, supplies applicable source access and installation instructions, and does
not accidentally bundle GPL-only modules under an LGPL assumption.

Primary sources: [Qt LGPLv3 text](https://doc.qt.io/qt-6/lgpl.html),
[Qt for Python licenses](https://doc.qt.io/qtforpython-6/licenses.html),
[FSF LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.txt), and
[FSF GPLv3](https://www.gnu.org/licenses/gpl-3.0.txt).

## Current evidence and open reviews

The Windows runtime environment examined for this implementation contained 40
distributions. Its unresolved metadata includes contourpy 1.3.3, cycler 0.12.1,
Jinja2 3.1.6, kiwisolver 1.5.1, matplotlib 3.11.1, packaging 24.2, pandas 2.3.3,
python-dateutil 2.9.0.post0, reportlab 5.0.1, scipy 1.18.1 and the four Qt packages
above. These are recorded findings, not claims of incompatible licenses.
The generated inventory is the authority for each fresh environment.
The complete canonical MIT grant, conditions and disclaimer in Polars 1.44.1's
multiline metadata are recognized as MIT; additional trailing terms prevent this
recognition. Generic classifiers do not override composite license text.

ReportLab includes DarkGarden font GPL and other copying notices plus Bitstream
Vera license text; preserve all of them. Its package-level BSD classifier does not
approve those font components. An installer may omit unused fonts only with an
explicit, tested package file profile; no exclusion is assumed by this audit.
Matplotlib and SciPy also include composite notices requiring component review.

## SBOM validation

The installed `cyclonedx-bom` generator supplies CycloneDX 1.5 components and edges.
The runtime profile restricts these to the same installed closure as the inventory,
checks exact name/version membership, and prunes out-of-scope edges. The completed
document is checked using `cyclonedx.validation.json.JsonStrictValidator` and its
upstream complete schema. CI runs the actual validator on Windows and Ubuntu.

The original development environment used cyclonedx-bom 4.6.1, where combining
`--PEP-639` and `--gather-license-texts` rejected Qt metadata containing both an
expression and other license entries. This is a historical tool finding, not a
claim about the current cyclonedx-bom 7.3.1 environment. The generator continues
using its normal supported metadata mode, with full texts retained in the
separate inventory/notices artifact. Schema
validity is not a claim that the license policy or installer obligations passed.
The gate intentionally remains red while the documented reviews are unresolved;
CI uploads evidence even on failure.

## Native packaging observations

Review of the development `Analysis-00.toc` on 2026-09-04 found
`qtvirtualkeyboardplugin.dll` and `Qt6VirtualKeyboard.dll`. Qt's own
[Virtual Keyboard licensing](https://doc.qt.io/qt-6/qtvirtualkeyboard-index.html)
offers GPLv3/commercial terms, without an LGPL alternative. The application has
no Virtual Keyboard usage. The packaging spec therefore excludes its Python
binding and filters only the Virtual Keyboard native plugin/library from the
final collection. Regression tests exercise Windows and Linux filenames and
ensure that Core, Qml and Pdf remain included. Confirm the exclusion against
the rebuilt final file tree; a spec test is not installer acceptance.

The same earlier analysis included native Hypothesis and lxml extensions outside
the 40-package runtime dependency closure, plus an older `_cffi_backend` entry
not owned by the refreshed installed environment. Python, OpenSSL, libffi,
SQLite and Microsoft runtime DLLs also fall outside that Python-distribution
inventory. These need exact version/provenance/notice reconciliation against
the final bundle; presence alone is not proof of a forbidden license. A
40-package inventory is not a complete file-level native-component SBOM.

No ReportLab font files appeared in that analysis; its installed-environment
font notices remain preserved conservatively. Matplotlib font assets and its
STIX/DejaVu notice files were present. The source review does not assert that a
subsequent rebuild has the identical file set. Qt Pdf was also present, and its
[module license explicitly includes LGPLv3](https://doc.qt.io/qt-6/qtpdf-index.html);
do not classify it as GPL-only merely because it arrives through a plugin.

## Installed GUI resources

Stage notices, the software LICENSE and the canonical citation before building a distribution:

```console
uv run --no-sync python scripts/generate_third_party_licenses.py --bundle-dir src/pharmvalidate/resources/compliance
```

The Help menu's Third-party licenses viewer reads the packaged notices as plain
text. About PharmValidate displays `CITATION.cff` and the software LICENSE in
separate tabs. Missing resources
produce an explicit unavailable message; the installed app does not silently use
an unrelated source checkout. Refresh these resources in the actual installer
environment; committed development notices are not release-environment evidence.
