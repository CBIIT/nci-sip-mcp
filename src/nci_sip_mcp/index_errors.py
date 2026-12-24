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
    "IndexStateError",
    "IndexStorageError",
    "NoActiveIndexError",
    "SemanticIndexError",
]


class IndexIdentityError(IndexCompatibilityError):
    """A serving build or its records are not those of one NCIt release."""

    code: str = "other_identity"
