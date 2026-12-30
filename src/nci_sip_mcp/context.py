"""Dependencies shared by one server's handlers."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable, Iterable, Sequence
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import NamedTuple, Protocol, override

from terminology_semantic_index.embeddings import EmbeddingProvider, HashingEmbeddingProvider

from .api_starts import ApiLimits, ApiStarts
from .audit import emit
from .cadsr import CaDSRClient
from .config import Settings, normalize_embedding_settings
from .evs import LICENSE_KEY_HEADER, EVSClient
from .http_client import HttpClient
from .index_adapter import LocalIndexAdapter
from .index_errors import IndexCompatibilityError
from .index_port import IndexPort
from .ssis import SSISClient
from .traffic_identity import capture_identity, user_agent

logger = logging.getLogger(__name__)


class _SentenceTransformer(Protocol):
    def __init__(self, path: str, *, local_files_only: bool = False) -> None: ...

    def encode(
        self, texts: list[str], *, normalize_embeddings: bool, show_progress_bar: bool
    ) -> object: ...


class SentenceTransformersProvider(EmbeddingProvider):
    def __init__(self, model_name: str, *, local_files_only: bool = False) -> None:
        resolved = _local_model(model_name, local_files_only)
        self.name = "sentence-transformers"
        self.model = model_name
        # Load from the path the revision is taken from, so the record names what was loaded.
        self._model = _loaded(resolved.path)
        self.revision = _loaded_revision(model_name, resolved)

    @override
    def embed(self, texts: Iterable[str]) -> Sequence[Sequence[float]]:
        vectors = self._model.encode(
            list(texts), normalize_embeddings=True, show_progress_bar=False
        )
        # float32 rows go to storage as they are; vector_bytes packs them without Python floats.
        return list(import_module("numpy").asarray(vectors, dtype="<f4"))


def _sentence_transformer() -> type[_SentenceTransformer]:
    return _embedding_export("sentence_transformers", lambda module: module.SentenceTransformer)


def _loaded(path: str) -> _SentenceTransformer:
    load = _sentence_transformer()
    try:
        return load(path, local_files_only=True)
    except RuntimeError, ValueError, OSError:
        raise
    except Exception as exc:
        # The library and its file formats raise types of their own for a damaged model.
        raise RuntimeError(f"The embedding model cannot be loaded: {type(exc).__name__}") from exc


def _embedding_export[Export](package: str, select: Callable[[ModuleType], Export]) -> Export:
    # Keep the optional dependencies lazy and report missing exports as failed imports.
    try:
        module = import_module(package)
        try:
            return select(module)
        except AttributeError as exc:
            name = getattr(module, "__name__", None)
            file = getattr(module, "__file__", None)
            raise ImportError(
                f"cannot import name {exc.name!r} from {name or '<unknown module name>'!r} "
                f"({file or 'unknown location'})",
                name=name,
                path=file,
            ) from exc
    except ImportError as exc:
        raise RuntimeError(
            "The sentence-transformers provider needs the 'embeddings' extra. "
            "For checkout instructions, see "
            "https://github.com/CBIIT/nci-sip-mcp/blob/main/QUICKSTART.md#install. "
            f"Import failed: {exc}"
        ) from exc


class _ResolvedModel(NamedTuple):
    path: str
    is_directory: bool  # supplied as a directory, not resolved from the Hub cache


def _local_model(model_name: str, local_files_only: bool) -> _ResolvedModel:
    """The one place a model name becomes a path: a directory as given, else the cached snapshot.

    A cached snapshot wins; updating a Hub model is an explicit cache refresh. Only when online
    and nothing is cached does the library's own load by name download it, once. Both look in
    the library's cache: `SENTENCE_TRANSFORMERS_HOME` when set, else the Hub cache.
    """
    path = Path(model_name)
    if path.is_dir():
        return _ResolvedModel(str(path), True)
    if path.is_absolute():
        raise FileNotFoundError("Supply the external model directory")
    snapshot_download: Callable[..., str] = _embedding_export(
        "huggingface_hub", lambda module: module.snapshot_download
    )
    # A load by name downloads into SENTENCE_TRANSFORMERS_HOME, else the Hub cache (None); the
    # lookup must name the same folder or it finds another snapshot, or none. The library reads
    # that variable itself, so the load needs no argument.
    cache = os.environ.get("SENTENCE_TRANSFORMERS_HOME")
    try:
        return _ResolvedModel(
            snapshot_download(model_name, local_files_only=True, cache_dir=cache), False
        )
    except FileNotFoundError:
        if local_files_only:
            raise
    _sentence_transformer()(model_name)  # downloads; the object is discarded
    return _ResolvedModel(
        snapshot_download(model_name, local_files_only=True, cache_dir=cache), False
    )


def _loaded_revision(model_name: str, resolved: _ResolvedModel) -> str:
    """Identify what was loaded: a directory by its hash, a Hub snapshot by its commit."""
    if resolved.is_directory:
        return model_directory_revision(Path(resolved.path))
    commit = Path(resolved.path).name
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise IndexCompatibilityError(
            f"The cached snapshot of model {model_name} is not a commit folder; "
            "refresh the model cache from the Hub."
        )
    return commit


def model_directory_revision(path: Path) -> str:
    """Identify a model directory by its content: `sha256:` plus a hash of sorted file lines.

    Each line is `<relative POSIX path>\\0<file SHA-256 hex>\\n`. A file link counts as its
    target's content under the link's own path, because Hub snapshot folders hold links into
    `blobs/`. Location, modification time and ordering on disk do not count; a changed byte, a
    rename or an added file does. Anything that cannot be hashed as a file is refused by path.
    """
    lines = sorted(
        f"{relative}\0{_file_hash(file, relative)}\n" for relative, file in _model_files(path)
    )
    return "sha256:" + hashlib.sha256("".join(lines).encode()).hexdigest()


def _model_files(root: Path) -> Iterable[tuple[str, Path]]:
    for current, directories, names in os.walk(root, onerror=_unlistable(root)):
        here = Path(current)
        if not directories and not names:
            raise IndexCompatibilityError(f"Model directory {_relative(here, root)} is empty")
        for name in directories:
            _require_real_directory(here / name, root)
        for name in names:
            yield _relative(here / name, root), _require_file(here / name, root)


def _unlistable(root: Path) -> Callable[[OSError], None]:
    """os.walk skips a directory it cannot list unless told otherwise; hashing must not."""

    def refuse(error: OSError) -> None:
        raise IndexCompatibilityError(
            f"Model directory entry {_relative(Path(str(error.filename)), root)} cannot be listed"
        ) from error

    return refuse


def _require_real_directory(path: Path, root: Path) -> None:
    if path.is_symlink():
        raise IndexCompatibilityError(
            f"Model directory entry {_relative(path, root)} is a directory link"
        )


def _require_file(path: Path, root: Path) -> Path:
    if not path.is_file():
        raise IndexCompatibilityError(
            f"Model directory entry {_relative(path, root)} is not a regular file"
        )
    return path


def _relative(path: Path, root: Path) -> str:
    return "." if path == root else path.relative_to(root).as_posix()


def _file_hash(path: Path, relative: str) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1 << 20):
                digest.update(chunk)
    except OSError as error:
        raise IndexCompatibilityError(
            f"Model directory entry {relative} cannot be read: {error.strerror}"
        ) from error
    return digest.hexdigest()


def create_embedding_provider(
    provider: str, model: str, *, local_files_only: bool = False
) -> EmbeddingProvider:
    provider_name, model_name = normalize_embedding_settings(provider, model)
    if provider_name == "hashing":
        return HashingEmbeddingProvider()
    # Prepared assets use the exact model name already checked against the manifest.
    return SentenceTransformersProvider(
        model if local_files_only else model_name, local_files_only=local_files_only
    )


def _warn_if_retry_attempts_capped(settings: Settings) -> None:
    effective = settings.effective_evs_max_attempts
    if settings.evs_max_attempts > effective:
        emit(
            logger,
            logging.WARNING,
            "evs_retry_attempts_capped",
            setting="NCI_SIP_EVS_MAX_ATTEMPTS",
            requestedMaxAttempts=settings.evs_max_attempts,
            effectiveMaxAttempts=effective,
        )


def _require_limits(actual: ApiLimits, expected: ApiLimits) -> None:
    for variable, supplied, configured in (
        ("NCI_SIP_API_MAX_CONCURRENT_CALLS", actual.max_calls, expected.max_calls),
        ("NCI_SIP_API_MIN_PAUSE_SECONDS", actual.min_pause, expected.min_pause),
        ("NCI_SIP_API_MAX_PAUSE_SECONDS", actual.max_pause, expected.max_pause),
    ):
        if supplied != configured:
            raise ValueError(f"The supplied context's clients must use {variable}")


class Context:
    def __init__(
        self,
        settings: Settings,
        *,
        evs: EVSClient | None = None,
        cadsr: CaDSRClient | None = None,
        ssis: SSISClient | None = None,
        index: IndexPort[EmbeddingProvider] | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.settings = settings
        _warn_if_retry_attempts_capped(settings)
        # Renders the label for the clients built below (A6.2b). On the container path the label
        # was already checked at start-up, from the same environment and metadata in one process.
        agent = user_agent(capture_identity())
        self.cadsr = cadsr if cadsr is not None else CaDSRClient(settings, user_agent=agent)
        self.ssis = ssis if ssis is not None else SSISClient(settings, user_agent=agent)
        if evs is None:
            evs = EVSClient(
                settings.evs_base_url,
                settings.timeout_seconds,
                max_attempts=settings.evs_max_attempts,
                retry_backoff_seconds=settings.evs_retry_backoff_seconds,
                max_response_bytes=settings.evs_max_response_bytes,
                license_key=settings.evs_license_key,
                starts=ApiStarts(settings.evs_starts_per_second, settings.api_limits),
                user_agent=agent,
            )
        self.evs = evs
        self.index: IndexPort[EmbeddingProvider] = (
            index if index is not None else LocalIndexAdapter(settings.data_dir)
        )
        self.fhir = HttpClient(
            settings.evs_fhir_base_url,
            label="EVS_FHIR",
            starts=self.evs.http.starts,  # one allowance, also with a supplied EVS client
            timeout_seconds=settings.timeout_seconds,
            max_attempts=settings.evs_max_attempts,
            retry_backoff_seconds=settings.evs_retry_backoff_seconds,
            max_response_bytes=settings.evs_max_response_bytes,
            size_bound="NCI_SIP_EVS_MAX_RESPONSE_BYTES",
            credentials={LICENSE_KEY_HEADER: settings.evs_license_key}
            if settings.evs_license_key
            else None,
            user_agent=agent,
        )
        self.require_rates(settings)
        self.embedding_provider = embedding_provider or create_embedding_provider(
            settings.embedding_provider, settings.embedding_model
        )

    def require_rates(self, settings: Settings) -> None:
        """A supplied context has clients of its own; their limits are the ones that count."""
        limits = settings.api_limits
        for name, rate, clients in (
            (
                "NCI_SIP_EVS_STARTS_PER_SECOND",
                settings.evs_starts_per_second,
                (self.evs.http, self.fhir),
            ),
            (
                "NCI_SIP_CADSR_STARTS_PER_SECOND",
                settings.cadsr_starts_per_second,
                (self.cadsr.http, self.cadsr.match_http, self.cadsr.export_http),
            ),
            (
                "NCI_SIP_SSIS_STARTS_PER_SECOND",
                settings.ssis_starts_per_second,
                (self.ssis.sparql_http,),
            ),
        ):
            for client in clients:
                starts = client.starts
                _require_limits(starts.limits, limits)
                if rate is not None and (starts.limit != rate or starts is not clients[0].starts):
                    raise ValueError(
                        f"The supplied context's clients must share one {name} allowance"
                    )
