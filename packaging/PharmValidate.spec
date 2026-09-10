# PyInstaller spec: one directory keeps Qt dynamic libraries replaceable.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
data = collect_data_files("pharmvalidate")
compliance = os.environ.get("PHARMVALIDATE_COMPLIANCE_DIR")
if compliance:
    staged = Path(compliance).resolve(strict=True)
    data = [(source, destination) for source, destination in data
            if "resources/compliance" not in destination.replace("\\", "/")]
    for name in ("LICENSE", "CITATION.cff", "THIRD_PARTY_LICENSES.txt"):
        document = staged / name
        if not document.is_file():
            raise FileNotFoundError(document)
        data.append((str(document), "pharmvalidate/resources/compliance"))
# Version lookups must work without a site-packages installation.
for distribution in ("pharmvalidate", "rdkit", "numpy", "scipy", "scikit-learn", "pydantic",
                     "pandas", "polars", "pyarrow", "openpyxl", "jinja2", "matplotlib",
                     "reportlab", "PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6"):
    data += copy_metadata(distribution)
runtime_hook = root / "packaging" / "windows" / "runtime_hook.py"
analysis = Analysis(
    [str(root / "packaging" / "desktop_entry.py")],
    pathex=[str(root / "src")], datas=data,
    hiddenimports=collect_submodules("pharmvalidate"),
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6.QtVirtualKeyboard"],
    runtime_hooks=[str(runtime_hook)] if runtime_hook.exists() else [],
)
# Qt's platform hook discovers this unused GPLv3/commercial plugin even when
# the Python binding is excluded. Keep the application's ordinary native input
# handling; do not bundle Virtual Keyboard implicitly under an LGPL assumption.
_virtual_keyboard_binaries = (
    "qt6virtualkeyboard.", "libqt6virtualkeyboard.",
    "qtvirtualkeyboardplugin.", "libqtvirtualkeyboardplugin.",
)
def _excluded_virtual_keyboard(entry):
    names = (entry[0], entry[1]) if entry[2] == "SYMLINK" else (entry[0],)
    return any(
        name.replace("\\", "/").rsplit("/", 1)[-1].lower().startswith(
            _virtual_keyboard_binaries
        ) for name in names
    )

bundle_binaries = [entry for entry in analysis.binaries if not _excluded_virtual_keyboard(entry)]
# Linux shared-library aliases can be DATA/SYMLINK entries, not only binaries.
bundle_data = [entry for entry in analysis.datas if not _excluded_virtual_keyboard(entry)]
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, [], exclude_binaries=True,
                 name="PharmValidate", console=True, upx=False,
                 icon=str(root / "src/pharmvalidate/resources/icons/pharmvalidate.ico"))
bundle = COLLECT(executable, bundle_binaries, bundle_data,
                 name="PharmValidate", upx=False)
