"""Lazily integrated GUI workflow modules."""

from .conformers import ConformerGenerationModule
from .datasets import DatasetValidationModule
from .decoys import DecoyAuditModule
from .molecular_conversion import MolecularConversionModule
from .pharmacophore_results import PharmacophoreResultsModule
from .validation import ValidationWorkspaceModule

__all__ = [
    "ConformerGenerationModule",
    "DatasetValidationModule",
    "DecoyAuditModule",
    "MolecularConversionModule",
    "PharmacophoreResultsModule",
    "ValidationWorkspaceModule",
]
