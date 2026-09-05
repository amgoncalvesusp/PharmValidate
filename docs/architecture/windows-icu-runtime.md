# Windows frozen Qt ICU loading

The native PyInstaller spike initially failed on importing `PySide6.QtCore`
with Windows' “specified procedure could not be found” error. The source
interpreter ran the same spike successfully.

The frozen analysis had collected `icuuc.dll` and `icudt78.dll` from the build
host's unrelated Poppler directory on PATH. That ICU 78 binary uses versioned
exports. The installed Qt 6.11.2 `Qt6Core.dll` imports 20 unversioned ICU symbols,
including `ucnv_open` and `ucnv_close`; none of those imports exists in the
collected binary. The Windows System32 ICU provides them. A PE import/export
comparison did not find missing Qt imports in the older Arrow MSVCP140 runtime;
an MSVC override is therefore not part of this fix.

`packaging/windows/runtime_hook.py` executes before Qt's frozen initialization.
It obtains the real system directory using `GetSystemDirectoryW`, then loads its
absolute `icuuc.dll` path with `LOAD_LIBRARY_SEARCH_SYSTEM32`, retaining the
handle for the process. The absolute path matters: PyInstaller's ctypes wrapper
can rewrite a bare DLL name to `_MEIPASS` before Windows receives search flags.
The hook neither modifies installed packages nor copies/replaces OS DLLs, and
does nothing in source execution or on non-Windows platforms.

Builds should isolate PATH and avoid collecting unrelated tools' ICU binaries.
If filtering the observed contaminating binaries from `Analysis.binaries`, match
their destination basenames (`icuuc.dll`, `icudt78.dll`) **and** the observed
foreign Poppler source; do not globally remove all ICU dependencies belonging to
future scientific packages. Keep the runtime hook to make the intended Qt ABI
explicit.

The upstream platform floor is Windows 10 1809+ on x86_64 for
[Qt 6.11](https://doc.qt.io/qt-6/windows.html). The OS ICU API is available from
[Windows 10 1703](https://learn.microsoft.com/en-us/windows/win32/intl/international-components-for-unicode--icu-).
These upstream requirements do not imply that every supported Windows version
has been tested by this project. Native release acceptance remains separate from
unit tests and the packaging spike.

## Native verification

With PyInstaller 6.22.2 and the custom hook, the rebuilt
`build/packaging-spike/pyinstaller/PharmValidateSpike/PharmValidateSpike.exe`
exited 0 on Windows 11 build 26200. Its actual native probe reported Qt window,
RDKit 2025.09.6 conformer generation, ReportLab PDF, and Matplotlib PNG checks
passed. This succeeded with the original contaminating ICU binary still in the
bundle, exercising the hook's runtime precedence. Five focused hook tests also
passed, covering source/non-Windows no-op, OS-only absolute loading, retained
handle, and actionable failure without fallback. The complete desktop package
and other supported Windows versions still need their own acceptance checks.

## Separate source-test import-order issue

On 4 September 2026, default Windows pytest collection reached a native access
violation while importing `PySide6.QtWidgets` after scientific benchmark modules.
Fresh source-interpreter subprocesses isolated the trigger to PyArrow 17.0.0
followed by Qt 6.11.2, rather than RDKit or NumPy alone:

| Fresh-process import order | Original host PATH | Sanitized PATH |
| --- | --- | --- |
| QtWidgets alone | Passed | Passed |
| PyArrow, then QtWidgets | Access violation `3221225477` | Same access violation |
| QtWidgets, then PyArrow | Passed | Passed |
| System32 ICU preload, PyArrow, then QtWidgets | Access violation | Same access violation |

The sanitized subprocess PATH contained only the project virtual environment's
Scripts directory, Windows System32, and Windows. RDKit-to-Qt and NumPy-to-Qt
also passed on the original PATH. Importing PyArrow followed by QtCore alone
reproduced the crash; importing QtCore before PyArrow and QtWidgets passed.
These observations establish an order-sensitive source-runtime interaction,
not its precise native ABI cause. In particular, the frozen Poppler/ICU fix
above does not resolve this separate failure.

The pytest `testpaths` configuration now explicitly lists every existing test
group with GUI first: `gui`, `unit`, `scientific`, `integration`, `docs`,
`packaging`, and `benchmarks`. This preserves default-command collection of all
groups while avoiding the observed initialization order. It is a test-harness
workaround, not a claim that the libraries or arbitrary user-defined import
orders are fixed. No Qt preload was added to headless application paths, and no
runtime dependency was changed. Future test groups must be added to this
explicit list. Full-suite results and native package acceptance remain separate
from the import probes and collection-only check.
