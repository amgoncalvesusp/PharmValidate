# PDF backend decision for PharmValidate

**Status:** accepted on 2026-09-04

**Decision owner / inventor:** Adriano Marques Gonçalves (UNIARA)

**Selected backend:** ReportLab 5.0.1

## Decision

PharmValidate uses the open-source `reportlab==5.0.1` package for PDF output. It is a
pure-Python, universal-wheel backend with a permissive BSD 3-clause license. Its direct PDF
construction avoids a browser or system HTML renderer, and it imported and rendered successfully
in the current Windows 64-bit Python 3.12 environment.

The HTML and PDF renderers consume the same immutable `ReportModel` and semantic context. PDF text
uses DejaVu Sans TrueType fonts distributed by the existing Matplotlib reports dependency for
extractable Latin/Greek Unicode. PNG and single-page TIFF inputs are decoded with Pillow, bounded,
verified, and normalized to PNG before either output.
SVG input is deliberately **not accepted in version 1**: SVG can contain scripts, external
references, and parser-specific active behavior. A future SVG feature requires a separate sanitizer
and threat-model decision.

## Candidates evaluated

| Criterion | WeasyPrint 69.0 | ReportLab 5.0.1 |
| --- | --- | --- |
| Release / Python | Released 2026-06-02; Python >=3.10 | Released 2026-08-20; Python >=3.9, including 3.12 |
| License | BSD 3-Clause | BSD 3-Clause |
| Redistribution | Retain copyright, conditions, and disclaimer. A packaged runtime must also inventory and satisfy the separate notices/terms for Pango/Harfbuzz/Cairo/GLib and other bundled native components. | Retain copyright, conditions, and disclaimer in source/binary distribution materials. The selected open-source package is distinct from commercial ReportLab PLUS; no PLUS component is used. Pillow and charset-normalizer remain separately inventoried dependencies. DejaVu font copyright/trademark/permission notices must accompany redistributed font software; the fonts may be included in a larger package but not sold alone. |
| Published artifact | `weasyprint-69.0-py3-none-any.whl`, 322.9 kB, SHA-256 `475951cfd917014de6d4d005caff48c6aa867e7e42b80cd5b16a0484a1609ee6` | `reportlab-5.0.1-py3-none-any.whl`, 2.0 MB, SHA-256 `1c36e6bb0e71780c72331eba60da7f602e8d4389a8723825af71342e49d791e8` |
| Windows packaging | The Python wheel installs, but the library requires Pango >=1.44 and the official instructions require a native Pango installation (normally MSYS2) for Python-library use. A separate executable bundle is another packaging path. | `py3-none-any` wheel; ReportLab >=4 is documented as pure Python. The selected features require only ReportLab plus already-used Pillow/charset-normalizer. No compiler or system renderer was needed in the spike. |
| Ubuntu packaging | Available from distributions; a current pip installation still needs a compatible native Pango/Harfbuzz stack. This increases CI and installer parity work. No native Ubuntu execution was performed in this decision. | The same universal wheel is resolved by the repository's Ubuntu/Windows `uv sync --all-groups` CI matrix. No native Ubuntu execution was performed locally; CI is the portability gate. |
| Unicode | Pango provides broad shaping/font support. | Python Unicode is the documented default input; TrueType embedding supports Unicode/UTF-8. PharmValidate embeds Matplotlib's DejaVu Sans regular/bold fonts, whose current local SHA-256 values are `3fdf69cabf06049ea70a00b5919340e2ce1e6d02b0cc3c4b44fb6801bd1e0d22` and `b184b89e3c1075f22f6b71575b6fc20d4972b3cfd3b23322ca6fd596dcaef167`. PDF extraction tests require real `α/β` and accented author/reference text. |
| Tables / page breaks | Strong paged-media CSS and HTML-table workflow; rendering behavior can change on each major release. | Platypus `LongTable` splits rows across pages and repeats headers; `PageBreak` and flowables make appendix boundaries explicit. Complex HTML-style table spans are less convenient, but PharmValidate does not require them. |
| PNG / TIFF / SVG | Raster formats supported by Pillow and vector SVG are supported. The official security guide states that SVG uses the URL fetcher and carries the same security concerns as untrusted HTML/CSS. | PNG/TIFF are supported through Pillow. ReportLab can generate SVG graphics, but direct untrusted SVG ingestion is not part of the selected design. PharmValidate accepts PNG/TIFF only and converts both to verified PNG. |
| Offline enforcement | Possible with strict protocol/fetcher policy, but the default fetcher can access HTTP, FTP, data, and local files. The security guide calls out local-file, attachment, long-rendering, and SVG risks. | No URL fetcher is used. The API accepts bounded embedded raster bytes only; the HTML renderer emits data URIs and the PDF renderer consumes in-memory bytes. |
| Installer size / complexity | The 322.9 kB Python wheel understates the deployed footprint because native text/rendering libraries must also be present. Windows integration failed without them in the spike. | The 2.0 MB universal wheel is larger by itself but is operational without an external renderer/native Pango stack. This is the lower-complexity installer for PharmValidate. |
| Security release note | 69.0 is a security release for CVE-2026-49452 (presentational-hint CSS injection). | No HTML/CSS execution surface is used. User text is escaped before ReportLab paragraph parsing. |

Both licenses are compatible with the project's planned binary redistribution provided the required
notices and disclaimers are shipped. ReportLab was selected because the whole deployable dependency
shape—not merely the compressed wheel—is smaller and more predictable for Windows/Ubuntu desktop
packaging.

## Executable Windows spike

Environment:

- Windows x86-64, CPython 3.12.12, `uv 0.11.21`;
- both exact candidates installed into the same project virtual environment;
- no system Pango/MSYS2 runtime added for the test.

Commands and results:

```text
uv pip install --python .venv\Scripts\python.exe weasyprint==69.0 reportlab==5.0.1

python -c "from weasyprint import HTML; HTML(string='<h1>PharmValidate α β</h1>').write_pdf()"
-> OSError: cannot load library 'libgobject-2.0-0': error 0x7e

python -c "# ReportLab BytesIO + LongTable(120 rows) + PageBreak + Unicode"
-> b'%PDF-1.4', 4,824 bytes, 5 rendered pages
-> observed artifact SHA-256:
   d0c2245b84e2bbbfc9533147c7f2936dd25501e2d0d368c72fa69f76d47dadbf
```

The artifact hash records this individual spike invocation; ReportLab embeds creation metadata, so
repeated valid builds are not expected to be byte-identical. Semantic equivalence, not PDF-byte
identity, is the acceptance criterion. The integration suite additionally generated a long report
and extracted its text with declared development dependency `pypdf 6.17.0`, confirming at least two
pages and the required counts (including active fraction), ROC-AUC/CI, warning, real `α/β`, accented
author/reference text, and last provenance-row markers. Because `pypdf` is declared, this semantic
gate cannot silently skip in a clean CI environment.

## Security and output contract

- `ReportModel` and all nested records are frozen and revalidated at every export boundary, including
  objects created through `model_construct`; `model_copy(update=...)` also revalidates.
- Text, tuple/table counts, image bytes, dimensions, pixels, frames, HTML bytes, and PDF bytes have
  explicit bounds. NaN/infinity are rejected by typed metric validators.
- Jinja uses `StrictUndefined` plus autoescape; the rendered document is checked for active elements,
  remote resources, and `file:` references. It contains embedded CSS and `data:image/png;base64`
  plots only.
- ReportLab paragraph input is XML-escaped. It never receives filenames or URLs from report data.
- Export destinations reject traversal, unsafe parents, symlinks/reparse points, wrong extensions,
  and existing files. POSIX publication holds the verified directory descriptor and uses
  descriptor-relative create/link/stat/unlink operations. On Windows, the owned temporary handle is
  kept open across publication (preventing parent rename), with parent identity checks before and
  after the no-replace link. A detected swap removes only identity-matching owned entries.
- Full provenance is independently exportable as bounded UTF-8 JSON even when omitted from the
  publication HTML/PDF appendix. Error messages do not include report content.

## Verification boundary

This spike is a real Windows execution result. The repository CI matrix contains both
`windows-latest` and `ubuntu-latest`, installs all dependency groups, builds the wheel, and runs Ruff,
Pyright, and Pytest. That configuration provides the Ubuntu gate, but this document does **not** claim
a native local Ubuntu run. Packaged Windows and Ubuntu installers still require their own release-stage
smoke tests.

## Primary sources checked on 2026-09-04

- [WeasyPrint 69.0 PyPI files, sizes, hashes, and release date](https://pypi.org/project/weasyprint/69.0/)
- [WeasyPrint 69.0 installation and native dependency requirements](https://doc.courtbouillon.org/weasyprint/latest/first_steps.html)
- [WeasyPrint 69.0 changelog and CVE-2026-49452](https://doc.courtbouillon.org/weasyprint/latest/changelog.html#version-69-0)
- [WeasyPrint supported resources, formats, and URL fetcher](https://doc.courtbouillon.org/weasyprint/stable/api_reference.html)
- [WeasyPrint BSD 3-Clause license](https://github.com/Kozea/WeasyPrint/blob/main/LICENSE)
- [ReportLab 5.0.1 PyPI files, sizes, hashes, Python support, and license metadata](https://pypi.org/project/reportlab/)
- [ReportLab open-source installation and pure-Python status since 4.0](https://docs.reportlab.com/install/open_source_installation/)
- [ReportLab BSD 3-Clause license text](https://github.com/MrBitBucket/reportlab-mirror/blob/master/LICENSE)
- [ReportLab Unicode and TrueType font support](https://docs.reportlab.com/reportlab/userguide/ch3_fonts/)
- [ReportLab long-table splitting and repeated headers](https://docs.reportlab.com/reportlab/userguide/ch7_tables/)
- [ReportLab graphics and PNG/TIFF behavior](https://docs.reportlab.com/reportlab/userguide/ch11_graphics/)
- [DejaVu Fonts official license and redistribution conditions](https://dejavu-fonts.github.io/License.html)
