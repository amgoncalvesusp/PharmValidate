from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QPlainTextEdit

from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.licenses import (
    AboutDialog,
    ComplianceDocuments,
    ThirdPartyLicensesDialog,
    install_compliance_actions,
    load_compliance_documents,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def test_installed_notices_and_software_citation_are_separate(qapp: QApplication):
    documents = ComplianceDocuments(
        notices_text="Example dependency 1.2\nCopyright Original Author\nFull conditions.",
        citation_text="cff-version: 1.2.0\ntitle: PharmValidate",
        license_text="MIT License\nCopyright (c) 2026 Adriano Marques Gonçalves",
    )
    licenses = ThirdPartyLicensesDialog(documents=documents)
    about = AboutDialog(documents=documents)
    licenses.show()
    about.show()
    qapp.processEvents()
    notices = licenses.findChild(QPlainTextEdit, "thirdPartyNoticesText")
    citation = about.findChild(QPlainTextEdit, "softwareCitationText")
    own_license = about.findChild(QPlainTextEdit, "softwareLicenseText")
    assert notices is not None and notices.isReadOnly()
    assert citation is not None and citation.isReadOnly()
    assert own_license is not None and own_license.isReadOnly()
    assert own_license.toPlainText() == documents.license_text
    assert notices.toPlainText() == documents.notices_text
    assert citation.toPlainText() == documents.citation_text
    assert licenses.findChild(QPlainTextEdit, "softwareCitationText") is None
    assert about.findChild(QPlainTextEdit, "thirdPartyNoticesText") is None
    licenses.close()
    about.close()


def test_missing_bundle_is_explicit_and_does_not_use_checkout_files(tmp_path: Path):
    documents = load_compliance_documents(tmp_path)
    assert "unavailable" in documents.notices_text.lower()
    assert "unavailable" in documents.citation_text.lower()
    assert "unavailable" in documents.license_text.lower()
    assert "unavailable" in documents.redistribution_text.lower()


def test_redistribution_terms_are_packaged_and_visible(qapp: QApplication):
    documents = load_compliance_documents()
    assert "LGPL-3.0-only" in documents.redistribution_text
    assert "--appimage-extract" in documents.redistribution_text
    dialog = AboutDialog(documents=documents)
    try:
        viewer = dialog.findChild(QPlainTextEdit, "redistributionText")
        assert viewer is not None and viewer.isReadOnly()
        assert viewer.toPlainText() == documents.redistribution_text
    finally:
        dialog.close()


def test_bundle_loader_reads_complete_plain_text(tmp_path: Path):
    notices = "<script>literal license text</script>\nCopyright retained\n"
    (tmp_path / "THIRD_PARTY_LICENSES.txt").write_text(notices, encoding="utf-8")
    (tmp_path / "CITATION.cff").write_text("title: PharmValidate\n", encoding="utf-8")
    documents = load_compliance_documents(tmp_path)
    assert documents.notices_text == notices
    assert documents.citation_text == "title: PharmValidate\n"


def test_help_actions_open_modeless_dialogs(qapp: QApplication):
    window = QMainWindow()
    menu = QMenu("Help", window)
    install_compliance_actions(menu, window)
    license_action = window.findChild(QAction, "thirdPartyLicensesAction")
    about_action = window.findChild(QAction, "aboutAction")
    assert license_action is not None and about_action is not None
    license_action.trigger()
    about_action.trigger()
    qapp.processEvents()
    licenses = window.findChild(ThirdPartyLicensesDialog)
    about = window.findChild(AboutDialog)
    assert licenses is not None and licenses.isVisible()
    assert about is not None and about.isVisible()
    assert not licenses.isModal() and not about.isModal()
    window.close()


def test_real_package_has_full_dependency_notices():
    documents = load_compliance_documents()
    assert "PharmValidate third-party licenses" in documents.notices_text
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in documents.notices_text
    assert "reportlab" in documents.notices_text
    assert "MIT License" in documents.license_text
    assert "Copyright (c) 2026 Adriano Marques Gonçalves" in documents.license_text
