# Task 1 Report - PharmValidate bootstrap

Date: 2026-08-31
Branch: `feat/pharmvalidate-v1`
Base commit: `40e7cc8191fccf2767b36b19be88dbb1a852504a`

## Scope delivered

Files created for Task 1:

- `pyproject.toml`
- `uv.lock`
- `src/pharmvalidate/__init__.py`
- `src/pharmvalidate/version.py`
- `tests/unit/test_package_import.py`
- `.github/workflows/ci.yml`
- `README.md`

## TDD record

### RED

Command:

```powershell
uv run pytest tests/unit/test_package_import.py -v
```

Result:

```text
============================= test session starts =============================
platform win32 -- Python 3.11.9, pytest-9.0.3, pluggy-1.6.0 -- C:\Users\adria\AppData\Local\Programs\Python\Python311\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\adria\OneDrive\Documents\Projetos IA\Valid_pharmacophore
plugins: anyio-4.13.0, langsmith-0.8.0, asyncio-1.3.0, cov-7.1.0, typeguard-4.4.3
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 0 items / 1 error

=================================== ERRORS ====================================
_____________ ERROR collecting tests/unit/test_package_import.py ______________
ImportError while importing test module 'C:\Users\adria\OneDrive\Documents\Projetos IA\Valid_pharmacophore\tests\unit\test_package_import.py'.
Traceback:
tests\unit\test_package_import.py:1: in <module>
    import pharmvalidate
E   ModuleNotFoundError: No module named 'pharmvalidate'
=========================== short test summary info ===========================
ERROR tests/unit/test_package_import.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
============================== 1 error in 0.51s ===============================
```

Interpretation: expected RED, because the package did not yet exist.

### GREEN

Command:

```powershell
uv run pytest tests/unit/test_package_import.py -v
```

Result:

```text
============================= test session starts =============================
platform win32 -- Python 3.12.12, pytest-8.4.2, pluggy-1.6.0 -- C:\Users\adria\OneDrive\Documents\Projetos IA\Valid_pharmacophore\.venv\Scripts\python.exe
cachedir: .pytest_cache
hypothesis profile 'default'
rootdir: C:\Users\adria\OneDrive\Documents\Projetos IA\Valid_pharmacophore
configfile: pyproject.toml
plugins: hypothesis-6.167.1, cov-5.0.0
collecting ... collected 1 item

tests/unit/test_package_import.py::test_package_exposes_semantic_version PASSED [100%]

============================== 1 passed in 0.31s ==============================
```

Interpretation: expected GREEN after exposing `pharmvalidate.__version__ = "0.1.0"`.

## Implementation notes

- Adopted `src/` layout with importable package `pharmvalidate`.
- Added `pydantic` to the core runtime dependency set.
- Declared dependency groups `dev`, `gui`, `chemistry`, `reports`, and `packaging` in `pyproject.toml`.
- Kept chemistry, GUI, reporting, and packaging tools out of the core runtime dependency list.
- Added CI workflow for Windows and Ubuntu on Python 3.12 using the required commands.
- Recorded dependency surface in the manifest and README without inventing a project license or shipping Task 35 compliance artifacts.

## Local verification gates

### Dependency sync

First attempt:

```powershell
uv sync --all-groups
```

Result:

```text
× Failed to build `pharmvalidate @ file:///C:/Users/adria/OneDrive/Documents/Projetos%20IA/Valid_pharmacophore`
╰─▶ failed to hardlink file ... os error 396
```

Interpretation: environment-specific failure caused by `uv` hardlinking under OneDrive on Windows, not by manifest resolution.

Second attempt used the same sync command with `UV_LINK_MODE=copy` set for the shell session:

```powershell
$env:UV_LINK_MODE='copy'; uv sync --all-groups
```

Result:

```text
Resolved 76 packages in 84ms
Built pharmvalidate @ file:///C:/Users/adria/OneDrive/Documents/Projetos%20IA/Valid_pharmacophore
Prepared 38 packages in 37.11s
Installed 71 packages in 35.76s
```

Interpretation: all groups resolved and installed successfully once hardlinking was disabled for this OneDrive-backed workspace.

### Required quality gates

Command:

```powershell
uv run ruff check .
```

Result:

```text
All checks passed!
```

Command:

```powershell
uv run ruff format --check .
```

Result:

```text
3 files already formatted
```

Command:

```powershell
uv run pyright
```

Result:

```text
0 errors, 0 warnings, 0 informations
```

Command:

```powershell
uv run pytest -q
```

Result:

```text
.                                                                        [100%]
1 passed in 1.69s
```

## Self-review

Checks performed:

- Verified no placeholder production markers with `rg -n "TODO|TBD|NotImplementedError|pass" src tests README.md pyproject.toml .github/workflows/ci.yml`.
- Reviewed the scoped diff for the Task 1 files only.
- Confirmed CI reproduces the four required inherited commands.
- Confirmed `uv.lock` was generated from the bootstrap manifest.

Findings:

- No placeholder markers were found in the created files.
- The only non-routine issue was the OneDrive hardlink limitation during `uv sync`; the workaround is documented above and does not require manifest changes.

## Files changed

- `pyproject.toml`
- `uv.lock`
- `src/pharmvalidate/__init__.py`
- `src/pharmvalidate/version.py`
- `tests/unit/test_package_import.py`
- `.github/workflows/ci.yml`
- `README.md`
