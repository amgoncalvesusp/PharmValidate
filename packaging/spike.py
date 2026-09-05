"""Real native packaging probe: Qt window, RDKit 3D, Matplotlib, and PDF."""

import json
import tempfile
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel
from rdkit import Chem, rdBase
from rdkit.Chem import AllChem
from reportlab.pdfgen.canvas import Canvas


def main() -> int:
    application = QApplication([])
    window = QLabel("PharmValidate packaging probe — Adriano Marques Gonçalves (UNIARA)")
    window.resize(600, 80)
    window.show()
    molecule = Chem.AddHs(Chem.MolFromSmiles("C[C@H](O)CC"))
    assert AllChem.EmbedMolecule(molecule, randomSeed=17) == 0
    assert molecule.GetNumConformers() == 1
    with tempfile.TemporaryDirectory(prefix="pharmvalidate-package-") as directory:
        root = Path(directory)
        Chem.MolToMolFile(molecule, str(root / "probe.mol"))
        canvas = Canvas(str(root / "probe.pdf"))
        canvas.drawString(30, 750, "PharmValidate native PDF smoke")
        canvas.save()
        assert (root / "probe.pdf").read_bytes().startswith(b"%PDF")
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        figure = Figure()
        FigureCanvasAgg(figure)
        figure.subplots().plot([0, 1], [0, 1])
        figure.savefig(root / "probe.png")
        assert (root / "probe.png").stat().st_size > 100
    QTimer.singleShot(50, application.quit)
    result = application.exec()
    print(
        json.dumps(
            {
                "qt": "passed",
                "rdkit": rdBase.rdkitVersion,
                "conformer": "passed",
                "pdf": "passed",
                "plot": "passed",
            }
        )
    )
    return result


if __name__ == "__main__":
    raise SystemExit(main())
