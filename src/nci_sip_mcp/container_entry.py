"""Serve externally prepared assets; never download, build or activate them."""

from __future__ import annotations

import logging
import re
import signal
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from typing import Any, NoReturn

from .audit import emit
from .config import Settings, configure_logging, require_local_stdio_access
from .context import Context, HashingEmbeddingProvider, create_embedding_provider
from .errors import PlatformError
from .index_adapter import LocalIndexAdapter
from .index_errors import (
    IndexCapabilityError,
    IndexCompatibilityError,
    IndexSearchModesError,
    NoActiveIndexError,
)
from .server import create_mcp
from .traffic_identity import capture_identity, user_agent
from .transport import HTTPStartError, prepared_http

logger = logging.getLogger(__name__)


def startup_failure(asset: str, error: Exception) -> None:
    # Library exceptions can contain paths, URLs or secrets; retain only a setting's name.
    configure_logging("ERROR")
    logger.setLevel(logging.ERROR)  # A fatal startup diagnostic survives CRITICAL verbosity.
    fields: dict[str, str | tuple[str, ...] | None]
    if isinstance(error, PlatformError):
        # Its code and parameter are static names the specification lists, never the value.
        fields = {"code": error.code, "parameter": error.details.get("parameter")}
    elif isinstance(error, IndexSearchModesError):
        fields = {"missingModes": error.missing_modes}
    else:
        named = asset in {"settings", "server"}
        parameter = re.search(r"NCI_SIP_[A-Z_]+", str(error)) if named else None
        fields = {"parameter": parameter.group() if parameter else None}
    emit(
        logger,
        logging.ERROR,
        "container_startup_failed",
        asset=asset,
        errorType="PlatformError"
        if isinstance(error, IndexCapabilityError) and not isinstance(error, IndexSearchModesError)
        else type(error).__name__,
        **fields,
    )


def prepared_index(settings: Settings) -> LocalIndexAdapter:
    index = LocalIndexAdapter(settings.data_dir)
    manifest = index.get_active_manifest()
    if manifest is None:
        if settings.http_require_index:
            raise NoActiveIndexError("Supply a completed active index in NCI_SIP_DATA_DIR")
        return index
    # Checked by name before the model loads: an image holds no cache for a wrong model, and
    # that failure would otherwise be reported as the model's rather than the index's.
    model = (
        HashingEmbeddingProvider().model
        if settings.embedding_provider == "hashing"
        else settings.embedding_model
    )
    if not manifest.embedding_matches(settings.embedding_provider, model):
        raise IndexCompatibilityError("Configured model differs from the index manifest")
    return index


class _StoppedError(KeyboardInterrupt):
    """SIGTERM during the start. Like Ctrl-C, it is not an `Exception` that a library can catch."""


def _stop(_signum: int, _frame: object) -> NoReturn:
    raise _StoppedError


@contextmanager
def _stoppable() -> Iterator[None]:
    """As PID 1 the process ignores SIGTERM unless it has a handler, also while assets load.

    Only for the start: while serving, the transport decides how a stop ends the process.
    """
    previous = signal.signal(signal.SIGTERM, _stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def main() -> int:
    try:
        with ExitStack() as held:
            with _stoppable():
                serve = _prepared(held)
            return 1 if serve is None else _served(serve)
    except _StoppedError:
        return 128 + signal.SIGTERM


def _served(serve: Callable[[], None]) -> int:
    """An error after a good start leaves with its traceback; only a failed start is one record."""
    try:
        serve()
    except HTTPStartError as exc:
        startup_failure("server", exc)
        return 1
    return 0


def _prepared(held: ExitStack[Any]) -> Callable[[], None] | None:
    """Everything that can fail before serving, reported as one safe diagnostic."""
    asset = "settings"
    try:
        settings = Settings.from_env()
        if settings.transport == "stdio":
            require_local_stdio_access(settings)
        configure_logging(settings.log_level)
        asset = "index"
        index = prepared_index(settings)
        asset = "model"
        provider = create_embedding_provider(
            settings.embedding_provider,
            settings.embedding_model,
            local_files_only=settings.embedding_provider == "sentence-transformers",
        )
        asset = "index"
        if settings.http_require_index or index.get_active_manifest() is not None:
            index.verify_active(provider, require_search_modes=settings.http_require_index)
        asset = "identity"
        # Refuses a malformed id or an unsafe version before any client is built; Context
        # captures the same label again for the clients it creates.
        user_agent(capture_identity())
        asset = "context"
        context = Context(settings, index=index, embedding_provider=provider)
        asset = "server"
        if settings.transport == "streamable-http":
            return held.enter_context(prepared_http(settings, context))
        return create_mcp(settings, context=context).run
    except (RuntimeError, ValueError, OSError, PlatformError) as exc:
        startup_failure(asset, exc)
        return None


if __name__ == "__main__":
    raise SystemExit(main())
