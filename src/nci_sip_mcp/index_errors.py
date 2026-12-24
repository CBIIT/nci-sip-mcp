"""The package's storage, selection and retrieval errors, named once for this server.

Ingestion errors stay in `indexing`, their only user.
"""

from terminology_semantic_index.errors import (
    IndexCapabilityError,
    IndexCompatibilityError,
    IndexCursorError,
    IndexEvaluationError,
    IndexIdentityError,
    IndexModelRevisionError,
    IndexReleaseError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
)

__all__ = [
    "IndexCapabilityError",
    "IndexCompatibilityError",
    "IndexCursorError",
    "IndexEvaluationError",
    "IndexIdentityError",
    "IndexModelRevisionError",
    "IndexReleaseError",
    "IndexStateError",
    "IndexStorageError",
    "NoActiveIndexError",
]
