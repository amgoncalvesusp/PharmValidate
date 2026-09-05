from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from textwrap import dedent

import pytest


def _fresh_python(script: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", dedent(script)],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_root_import_does_not_load_optional_native_dependencies() -> None:
    _fresh_python(
        """
        import sys
        import pharmvalidate
        assert isinstance(pharmvalidate.__version__, str)
        for package in ('rdkit', 'numpy', 'PySide6'):
            imported = tuple(sys.modules)
            assert not any(name == package or name.startswith(package + '.') for name in imported)
        assert 'pharmvalidate.application' not in sys.modules
        assert 'pharmvalidate.adapters' not in sys.modules
        """
    )


def test_lazy_reexports_preserve_public_objects_and_unknown_attribute_semantics() -> None:
    _fresh_python(
        """
        import sys
        import pharmvalidate
        from pharmvalidate import WorkflowService
        from pharmvalidate.application import WorkflowService as ExpectedService
        from pharmvalidate import adapters, application
        assert WorkflowService is ExpectedService
        assert pharmvalidate.WorkflowService is ExpectedService
        adapter_names = {
            'Smiles2DockingImportError', 'Smiles2DockingImportMapping',
            'Smiles2DockingImportResult', 'export_smiles2docking_input',
            'import_smiles2docking_results',
        }
        for name in pharmvalidate.__all__:
            if name == '__version__':
                continue
            source = adapters if name in adapter_names else application
            assert getattr(pharmvalidate, name) is getattr(source, name), name
        assert set(pharmvalidate.__all__) <= set(dir(pharmvalidate))
        try:
            pharmvalidate.this_attribute_does_not_exist
        except AttributeError:
            pass
        else:
            raise AssertionError('Unknown package attributes must raise AttributeError')
        assert not any(name == 'PySide6' or name.startswith('PySide6.') for name in sys.modules)
        """
    )


def test_fresh_gui_import_creates_and_closes_an_offscreen_window() -> None:
    if importlib.util.find_spec("PySide6") is None:
        pytest.skip("Optional PySide6 GUI dependency is unavailable")
    _fresh_python(
        """
        from pharmvalidate.gui import create_main_window, ensure_application
        application = ensure_application([])
        window = create_main_window()
        window.show()
        application.processEvents()
        assert window.windowTitle() == 'PharmValidate'
        assert window.isVisible()
        window.close()
        application.processEvents()
        """
    )


@pytest.mark.parametrize(
    "module",
    [
        "pharmvalidate.validation.pr",
        "pharmvalidate.validation.bootstrap",
        "pharmvalidate.validation.collapse",
        "pharmvalidate.domain.validation",
        "pharmvalidate.domain.plots",
    ],
)
def test_core_modules_support_direct_fresh_import_in_any_entry_order(module: str) -> None:
    _fresh_python(
        f"""
        import importlib
        import sys
        importlib.import_module({module!r})
        from pharmvalidate import domain
        from pharmvalidate.domain.validation import ValidationInput
        from pharmvalidate.domain.plots import PlotSpecification
        assert domain.ValidationInput is ValidationInput
        assert domain.PlotSpecification is PlotSpecification
        assert set(domain.__all__) <= set(dir(domain))
        for name in domain.__all__:
            assert getattr(domain, name) is not None, name
        assert not any(name == 'PySide6' or name.startswith('PySide6.') for name in sys.modules)
        """
    )
