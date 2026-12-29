"""The registry's one expected-error path, inside the audit correlation scope."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .audit import emit
from .bounds import (
    RequestBudgetError,
)
from .errors import (
    ErrorCode,
    InputValidationError,
    PlatformError,
    RequestPolicyError,
    serialise,
    with_next_step,
)
from .evs import (
    EVSError,
    EVSMapsNotFoundError,
    EVSNotFoundError,
    EVSReleaseMismatchError,
    EVSReleaseNotFoundError,
    EVSResponseError,
)
from .http_client import (
    UpstreamError,
    UpstreamRejectedError,
    UpstreamTimeoutError,
    UpstreamTooLargeError,
)
from .index_adapter import STORE_NAME
from .index_errors import (
    IndexCapabilityError,
    IndexCompatibilityError,
    IndexEvaluationError,
    IndexIdentityError,
    IndexModelRevisionError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
    SemanticIndexError,
)
from .release import RegistryMetadataError

logger = logging.getLogger(__name__)

# Expected failures: each exception type, the error code it is reported under, and the
# caller's next step, appended to its message (the storage error's safe message only).
# An exception gets the entry of its nearest listed class, and its `details` attribute
# (except private storage context), if any, goes into the
# record. Anything else is a bug and propagates. A `PlatformError` is reported as it is,
# with the message its raiser wrote.
_ERROR_CODES: dict[type[Exception], tuple[ErrorCode, str]] = {
    IndexCapabilityError: ("capability_unavailable", ""),
    RequestBudgetError: ("bound_exceeded", "Ask for fewer start codes or a smaller traversal."),
    InputValidationError: ("invalid_request", "Correct the argument and call again."),
    EVSNotFoundError: (
        "not_found",
        "Check the code against the current release, which `release-info` names.",
    ),
    EVSReleaseNotFoundError: (
        "release_not_available",
        "Retry later: EVS no longer serves the release the request was pinned to.",
    ),
    EVSReleaseMismatchError: (
        "release_mismatch",
        "Name a release that `resolve_release` lists; no content of another release is used.",
    ),
    UpstreamTooLargeError: (
        "bound_exceeded",
        "Ask for a smaller response or check the upstream response limit.",
    ),
    EVSMapsNotFoundError: (
        "upstream_unavailable",
        "Check the code with `get_concept`; the same call gives the same answer.",
    ),
    EVSResponseError: (
        "upstream_unavailable",
        "Retry later; if it persists, check NCI_SIP_EVS_BASE_URL.",
    ),
    UpstreamTimeoutError: ("timeout", "Retry later, or raise NCI_SIP_TIMEOUT_SECONDS."),
    EVSError: ("upstream_unavailable", "Retry later."),
    UpstreamError: ("upstream_unavailable", "Retry later."),
    RequestPolicyError: (
        "upstream_unavailable",
        "Do not repeat the call; contact the service operator to review the request.",
    ),
    UpstreamRejectedError: (
        "upstream_unavailable",
        "Check the configured base URL and credentials for this upstream.",
    ),
    RegistryMetadataError: (
        "upstream_unavailable",
        "Retry later; no registry state is used without usable metadata.",
    ),
    NoActiveIndexError: (
        "internal_error",
        (
            "For the full terminology run `index-build` and `index-activate`; for a small test "
            "run `index-sample` in a data directory of its own."
        ),
    ),
    IndexEvaluationError: (
        "internal_error",
        "Inspect `index-builds` and resolve the reported evaluation problem before retrying.",
    ),
    IndexStateError: (
        "internal_error",
        "Inspect `index-builds` and retry against an available completed build.",
    ),
    IndexIdentityError: (
        "internal_error",
        "Select a compatible NCIt snapshot or supply the correct NCIt data directory.",
    ),
    IndexModelRevisionError: (
        "internal_error",
        (
            "Serve the model files this build was embedded with, or run `index-rebuild` with the "
            "serving model and activate its evaluated build."
        ),
    ),
    IndexCompatibilityError: (
        "internal_error",
        (
            "Use the original embedding settings, or run `index-rebuild` and activate its "
            "evaluated build with `index-activate`."
        ),
    ),
    IndexStorageError: (
        "internal_error",
        (
            "Check that the index file is readable and writable, that nothing else holds it and "
            f"that the disk has space. If the file is damaged, move `{STORE_NAME}` with its `-wal` "
            "and `-shm` files out of the data directory and build again."
        ),
    ),
}
_EXPECTED_ERRORS = (*_ERROR_CODES, PlatformError)


def _public_details(exc: Exception) -> dict[str, object]:
    """The package's own details stay private, except the capability callers are told about."""
    details: dict[str, object] = getattr(exc, "details", {})
    if isinstance(exc, SemanticIndexError):
        return {key: value for key, value in details.items() if key == "capability"}
    return details


def _public_text(exc: Exception) -> str:
    """The package names the models, and a model can be a private directory."""
    if isinstance(exc, SemanticIndexError) and exc.code == "rebuild_required":
        return "The index build was made by another rule for words than this version searches by."
    if type(exc) is IndexCompatibilityError and "differences" in exc.details:
        return "The index was embedded with another model than the configured one."
    return str(exc)


def _next_step(exc: Exception) -> tuple[ErrorCode, str]:
    if isinstance(exc, SemanticIndexError) and exc.code == "unsupported_format":
        return "internal_error", (
            f"Move `{STORE_NAME}` out of the data directory, or select another directory, then "
            "build and activate a new index."
        )
    if isinstance(exc, SemanticIndexError) and exc.code == "rebuild_required":
        return "internal_error", (
            "Run `index-rebuild` with its build id from `index-builds`, which downloads nothing, "
            "and activate the new build with `index-activate`."
        )
    return next(_ERROR_CODES[cls] for cls in type(exc).__mro__ if cls in _ERROR_CODES)


def platform_error(exc: Exception) -> PlatformError:
    if isinstance(exc, PlatformError):
        return exc
    code, next_step = _next_step(exc)
    if isinstance(exc, IndexStorageError):
        # A typed file path is private operator context, not an exception message.
        # Never log str(exc): SQLite prose and file context do not belong in public errors.
        if exc.location is not None:
            emit(
                logger,
                logging.ERROR,
                "index_storage_failed",
                errorType=type(exc).__name__,
                indexFile=exc.location,
            )
        details = {}
        text = IndexStorageError.public_message
    else:
        details = _public_details(exc)
        text = _public_text(exc)
    message = with_next_step(text, next_step) if next_step else text
    return PlatformError(code, message, **details)


def error_record(exc: Exception) -> dict[str, Any]:
    """The error record of an expected failure, for a result that embeds it (no audit warning)."""

    return serialise(platform_error(exc))


def call(operation: str, action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Serialize expected failures using the correlation scope already established."""

    try:
        return action()
    except _EXPECTED_ERRORS as exc:
        error = platform_error(exc)
        emit(logger, logging.WARNING, "call_failed", tool=operation, responseCode=error.code)
        return serialise(error)
