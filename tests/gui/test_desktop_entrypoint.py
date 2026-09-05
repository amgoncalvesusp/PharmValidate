import os
import runpy
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication


def test_desktop_module_delegates_to_gui_runtime():
    assert QApplication is not None
    with patch("pharmvalidate.gui.app.run", return_value=23) as runtime:
        with pytest.raises(SystemExit) as result:
            runpy.run_module("pharmvalidate.gui", run_name="__main__")
        assert result.value.code == 23
        runtime.assert_called_once_with()
