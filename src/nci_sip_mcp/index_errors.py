"""The index failures this server handles: the one place that names the package's error classes."""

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
