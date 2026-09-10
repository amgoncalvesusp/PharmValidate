import json
import os
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from pharmvalidate.application.validation_workspace import ModelComparisonBundle
from pharmvalidate.gui.modules.validation import ValidationWorkspaceModule
from pharmvalidate.validation.comparison import compare_models
from tests.gui.test_validation_workspace import _input, _model_bundle, _workspace


def test_validation_and_model_comparison_export_unrounded_typed_evidence(tmp_path):
    app = QApplication.instance() or QApplication([])
    widget = ValidationWorkspaceModule()
    try:
        inputs = {
            "First": _input([1, 1, 0, 0], [0.9, 0.5, 0.7, 0.1]),
            "Second": _input([1, 1, 0, 0], [0.8, 0.6, 0.7, 0.1]),
        }
        button = widget.findChild(QPushButton, "exportValidationResultsButton")
        assert button is not None and not button.isEnabled()
        assert widget.show_validation(_workspace(inputs["First"]))
        assert widget.update_threshold("user_defined", 0.625)
        comparison = ModelComparisonBundle(
            comparison=compare_models(inputs),
            models=tuple(_model_bundle(name, data) for name, data in inputs.items()),
        )
        assert widget.show_model_comparison(comparison)
        assert button.isEnabled()
        target = tmp_path / "results.json"
        assert widget.export_results(target) == target
        payload = json.loads(target.read_text(encoding="utf-8"))["result"]
        assert payload["validation"]["threshold_result"]["threshold"] == 0.625
        assert payload["comparison"] == comparison.model_dump(mode="json")
        zipped = tmp_path / "results.zip"
        assert widget.export_results(zipped) == zipped
        with ZipFile(zipped) as archive:
            assert {"result.json", "ROC_points.csv", "Model_comparison.csv", "Pairwise.csv"} <= set(
                archive.namelist()
            )
        assert widget.export_results(tmp_path / "results.xlsx") is not None
        assert widget.export_results(target) is None
    finally:
        widget.close()
        app.processEvents()
