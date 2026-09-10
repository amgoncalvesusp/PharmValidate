"""Installed third-party notices and separately displayed software citation."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pharmvalidate.version import __version__

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ComplianceDocuments:
    notices_text: str
    citation_text: str
    license_text: str = "The software license is unavailable in this installation."
    redistribution_text: str = "Redistribution information is unavailable in this installation."


def _read_document(resource: Traversable, missing_message: str) -> str:
    try:
        content = resource.read_text(encoding="utf-8")
        if content.strip():
            return content
    except (OSError, UnicodeError) as exc:
        logger.warning("Cannot read bundled compliance document %s: %s", resource.name, exc)
    return missing_message


def load_compliance_documents(resource_dir: Traversable | None = None) -> ComplianceDocuments:
    """Read installed resources; never substitute a developer checkout's inventory."""
    root = resource_dir or files("pharmvalidate").joinpath("resources", "compliance")
    return ComplianceDocuments(
        notices_text=_read_document(
            root.joinpath("THIRD_PARTY_LICENSES.txt"),
            "Third-party license notices are unavailable in this installation. "
            "Please obtain the notices accompanying this software distribution.",
        ),
        citation_text=_read_document(
            root.joinpath("CITATION.cff"),
            "The software citation is unavailable in this installation. "
            "Please consult CITATION.cff accompanying this software distribution.",
        ),
        license_text=_read_document(
            root.joinpath("LICENSE"),
            "The software license is unavailable in this installation. "
            "Please consult LICENSE accompanying this software distribution.",
        ),
        redistribution_text=_read_document(
            root.joinpath("REDISTRIBUTION.md"),
            "Redistribution information is unavailable in this installation.",
        ),
    )


def _add_plain_text(layout: QVBoxLayout, text: str, name: str, parent: QWidget) -> None:
    viewer = QPlainTextEdit(parent)
    viewer.setObjectName(name)
    viewer.setReadOnly(True)
    viewer.setPlainText(text)
    layout.addWidget(viewer)


def _add_close_button(layout: QVBoxLayout, dialog: QDialog) -> None:
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
    buttons.rejected.connect(dialog.close)
    layout.addWidget(buttons)


class ThirdPartyLicensesDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        documents: ComplianceDocuments | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("thirdPartyLicensesDialog")
        self.setWindowTitle("Third-party licenses — PharmValidate")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(800, 600)
        content = documents or load_compliance_documents()
        layout = QVBoxLayout(self)
        heading = QLabel("Bundled dependencies and original license notices", self)
        layout.addWidget(heading)
        _add_plain_text(layout, content.notices_text, "thirdPartyNoticesText", self)
        _add_close_button(layout, self)


class AboutDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        documents: ComplianceDocuments | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aboutPharmValidateDialog")
        self.setWindowTitle("About PharmValidate")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(650, 450)
        content = documents or load_compliance_documents()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"PharmValidate {__version__}", self))
        tabs = QTabWidget(self)
        from .about import about_widget

        tabs.addTab(about_widget(tabs), "Sobre")
        for title, text, name in (
            ("Software citation", content.citation_text, "softwareCitationText"),
            ("Software license", content.license_text, "softwareLicenseText"),
            ("Uso e redistribuição", content.redistribution_text, "redistributionText"),
        ):
            tab = QWidget(tabs)
            tab_layout = QVBoxLayout(tab)
            _add_plain_text(tab_layout, text, name, tab)
            tabs.addTab(tab, title)
        layout.addWidget(tabs)
        _add_close_button(layout, self)


def install_compliance_actions(menu: QMenu, parent: QWidget) -> tuple[QAction, QAction]:
    """Attach Help actions whose dialogs remain owned by the application window."""
    licenses = QAction("Third-party &licenses", parent)
    licenses.setObjectName("thirdPartyLicensesAction")
    licenses.triggered.connect(lambda checked=False: ThirdPartyLicensesDialog(parent).show())
    about = QAction("&About PharmValidate", parent)
    about.setObjectName("aboutAction")
    about.triggered.connect(lambda checked=False: AboutDialog(parent).show())
    menu.addSeparator()
    menu.addAction(licenses)
    menu.addAction(about)
    return licenses, about
