"""Desktop presentation package for PharmValidate.

Importing :mod:`pharmvalidate` does not import this optional PySide6 package.
"""

from .app import create_main_window, ensure_application, run
from .main_window import MainWindow
from .workspace import NavigationIntent, ToolLaunchIntent, Workspace

__all__ = [
    "MainWindow",
    "NavigationIntent",
    "ToolLaunchIntent",
    "Workspace",
    "create_main_window",
    "ensure_application",
    "run",
]
