"""The package's storage, selection and retrieval errors, named once for this server.

Ingestion errors stay in `indexing`, their only user.
"""

from terminology_semantic_index.errors import (
    IndexCapabilityError,
    IndexCompatibilityError,
    IndexEvaluationError,
    IndexModelRevisionError,
    IndexQueryError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
    SemanticIndexError,
)

__all__ = [
    "IndexCapabilityError",
    "IndexCompatibilityError",
    "IndexEvaluationError",
    "IndexIdentityError",
    "IndexModelRevisionError",
    "IndexQueryError",
    "IndexSearchModesError",
    "IndexStateError",
    "IndexStorageError",
    "NoActiveIndexError",
    "SemanticIndexError",
]


class IndexIdentityError(IndexCompatibilityError):
    """A serving build or its records are not those of one NCIt release."""

    code: str = "other_identity"


class IndexSearchModesError(IndexCapabilityError):
    """The active index cannot serve one or more modes required by this server."""

    def __init__(self, missing_modes: tuple[str, ...]) -> None:
        super().__init__(f"Index search modes unavailable: {', '.join(missing_modes)}.")
        self.missing_modes = missing_modes
