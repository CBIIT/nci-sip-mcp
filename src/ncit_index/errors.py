"""Failures of local storage, build selection and retrieval."""

from pathlib import Path
from typing import Any


class IndexCompatibilityError(RuntimeError):
    """A schema, release or embedding space is incompatible."""


class IndexIdentityError(IndexCompatibilityError):
    """A serving snapshot or its records have an incompatible identity."""


class IndexModelRevisionError(IndexCompatibilityError):
    """The serving model is not the revision the build was embedded with."""


class IndexBuildError(RuntimeError):
    """Invalid build input: a caller bug, not a recoverable storage failure."""


class IndexEvaluationError(IndexBuildError):
    """An operator build violates evaluation or sample-isolation policy."""


class IndexStateError(IndexBuildError):
    """An unavailable build or a concurrent activation."""


class NoActiveIndexError(RuntimeError):
    """No active search build exists."""


class IndexStorageError(RuntimeError):
    """The database file cannot be opened, read or written."""

    public_message = "Index storage is unavailable."

    def __init__(self, message: str, *, index_file: Path | None = None) -> None:
        self.index_file = index_file
        context = f"{message} ({index_file})" if index_file is not None else message
        super().__init__(context)


class IndexCapabilityError(RuntimeError):
    """The installed index cannot serve the requested operation."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


class IndexReleaseError(RuntimeError):
    def __init__(self, requested: str, served: str) -> None:
        super().__init__("The index holds another release. Rebuild it for the requested release.")
        self.details: dict[str, Any] = {
            "requested": requested,
            "served": [served],
            "source": "index",
        }


class IndexCursorError(RuntimeError):
    def __init__(self, requested: str, served: str) -> None:
        super().__init__(
            "The active index build changed. Restart the search against the active build."
        )
        self.details = {"cursorRelease": requested, "currentRelease": served}
