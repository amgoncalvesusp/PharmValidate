"""Pin Windows' ICU ABI before bundled Qt imports can find a foreign PATH ICU.

PyInstaller can collect an unrelated ``icuuc.dll`` from tools on the build PATH.
Qt's Windows wheel requires the unversioned OS ICU exports, while those foreign
ICU builds may export only version-suffixed symbols. Search System32 exclusively;
do not replace system DLLs or alter the source interpreter's environment.
"""

import sys


def _preload_windows_icu():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32.dll", winmode=0x00000800)
        get_system_directory = kernel32.GetSystemDirectoryW
        get_system_directory.argtypes = [wintypes.LPWSTR, wintypes.UINT]
        get_system_directory.restype = wintypes.UINT
        directory = ctypes.create_unicode_buffer(32768)
        length = get_system_directory(directory, len(directory))
        if not 0 < length < len(directory):
            raise OSError("Windows system directory could not be resolved.")
        # LOAD_LIBRARY_SEARCH_SYSTEM32 prevents CWD, PATH, and bundle shadowing.
        # Absolute existing path also prevents PyInstaller's ctypes wrapper from
        # rewriting a bare DLL name to sys._MEIPASS before Windows sees winmode.
        return ctypes.WinDLL(directory.value + "\\icuuc.dll", winmode=0x00000800)
    except OSError as error:
        raise RuntimeError(
            "PharmValidate requires Windows system ICU for its bundled Qt runtime. "
            "Use a supported, fully updated Windows installation."
        ) from error


# Retain the native handle for the entire frozen process, including Qt plugins.
_pharmvalidate_system_icu = _preload_windows_icu()
