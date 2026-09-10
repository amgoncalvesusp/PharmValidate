"""Small persistent guide over the existing, independently usable tools."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class GuidedWorkflow(QGroupBox):
    import_requested = Signal()
    configure_requested = Signal()
    validate_requested = Signal()
    plot_requested = Signal()
    export_requested = Signal()

    def __init__(self, parent: QWidget):
        super().__init__("Análise guiada", parent)
        self.setObjectName("guidedWorkflow")
        layout = QVBoxLayout(self)
        steps = QLabel("Importar → Conferir → Configurar → Validar → Interpretar → Exportar", self)
        steps.setWordWrap(True)
        layout.addWidget(steps)
        self.status = QLabel(self)
        self.status.setObjectName("guidedStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        definitions = (
            ("Importar / conferir", "guidedImportButton", self.import_requested),
            ("Configurar", "guidedConfigureButton", self.configure_requested),
            ("Validar", "guidedValidateButton", self.validate_requested),
            ("Editar curva ROC", "guidedPlotButton", self.plot_requested),
            ("Exportar", "guidedExportButton", self.export_requested),
        )
        self.buttons = {}
        for text, name, signal in definitions:
            button = QPushButton(text, self)
            button.setObjectName(name)
            button.setAccessibleName(text)
            button.clicked.connect(signal.emit)
            buttons.addWidget(button)
            self.buttons[name] = button
        self.next_button = self.buttons["guidedValidateButton"]
        layout.addLayout(buttons)
        self.update_state(project=False, can_validate=False, ready=False)

    def update_state(
        self, *, project: bool, can_validate: bool, ready: bool, has_roc: bool = False
    ) -> None:
        self.next_button.setEnabled(can_validate)
        self.buttons["guidedConfigureButton"].setEnabled(project)
        self.buttons["guidedPlotButton"].setEnabled(ready and has_roc)
        self.buttons["guidedPlotButton"].setToolTip(
            "Editar curva ROC" if has_roc else "ROC indisponível para estes resultados."
        )
        self.buttons["guidedExportButton"].setEnabled(ready)
        if ready:
            message = "Análise salva. Interprete métricas e avisos; exporte resultados."
        elif can_validate:
            message = (
                "Confira classes, direção do score e avisos abaixo. Configure e clique Validar."
            )
        elif project:
            message = (
                "Importe resultados. Confirme colunas e classes; no-hit não significa dado ausente."
            )
        else:
            message = "Crie ou abra um projeto para começar. Preparação de moléculas é opcional."
        self.status.setText(message)


def configure_validation(parent: QWidget, current):
    """Return a validated policy only after an explicit dialog acceptance."""
    from pharmvalidate.application.validation_run import ValidationRunPolicy

    policy = current or ValidationRunPolicy()
    dialog = QDialog(parent)
    dialog.setWindowTitle("Configurar validação")
    form = QFormLayout(dialog)
    replicas = QSpinBox(dialog)
    replicas.setRange(1, 100000)
    replicas.setValue(policy.bootstrap_replicates)
    seed = QSpinBox(dialog)
    seed.setRange(1, 2147483647)
    seed.setValue(policy.bootstrap_seed)
    alpha = QDoubleSpinBox(dialog)
    alpha.setRange(0.001, 1000)
    alpha.setDecimals(3)
    alpha.setValue(policy.bedroc_alpha)
    for label, control in (
        ("Réplicas bootstrap", replicas),
        ("Semente reprodutível", seed),
        ("BEDROC alpha", alpha),
    ):
        control.setAccessibleName(label)
        form.addRow(label, control)
    note = QLabel("Parâmetros afetam a próxima execução, não alteram análises já salvas.", dialog)
    note.setWordWrap(True)
    form.addRow(note)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return ValidationRunPolicy(
        bootstrap_replicates=replicas.value(),
        bootstrap_seed=seed.value(),
        bedroc_alpha=alpha.value(),
    )
