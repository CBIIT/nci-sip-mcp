"""Keep the stdlib HTTP response parser inside the call deadline and normalize its lengths."""

import io
import socket
import sys
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import TYPE_CHECKING, Any

from .bounds import check_deadline, current_deadline

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer


class UnrepresentableContentLength(HTTPException):
    """The HTTP parser cannot represent the declared decimal length."""


def read_progress(response: Any, limit: int) -> bytes:
    """Check after each progress read; a stalled read can overrun by its open-time timeout.

    That timeout is at most NCI_SIP_TIMEOUT_SECONDS (the match setting for matching).
    Connection-level refresh is deferred pending evidence of live mid-body stalls.
    """
    if current_deadline() is None:
        return response.read(limit)
    chunks: list[bytes] = []
    remaining = limit
    while remaining:
        chunk = response.read1(min(65536, remaining))
        check_deadline()
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def content_length(response: Any) -> int:
    """The Content-Length of a response, or 0 when none applies."""

    # http.client ignores Content-Length for a chunked body, and so does this.
    encoding = response.headers.get("Transfer-Encoding")
    if encoding is not None and encoding.lower() == "chunked":
        return 0
    try:
        return int(response.headers.get("Content-Length") or 0)
    except ValueError:
        return 0


def status_reason(status: int) -> str:
    """Use the standard reason, never the platform-controlled status line."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


class _DeadlineSocket(io.RawIOBase):
    """Check the call deadline before each receive.

    The parser reads the status, headers, interim answers, chunk framing and trailers line by
    line, and every received byte restarts the socket timeout. Without this check a source that
    sends them slowly could hold a call for as long as it likes.
    """

    def __init__(self, raw: io.RawIOBase) -> None:
        self._raw = raw

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: WriteableBuffer, /) -> int | None:
        check_deadline()
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


class _FramedResponse(HTTPResponse):
    def __init__(self, sock: socket.socket, *args: Any, **kwargs: Any) -> None:
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(_DeadlineSocket(self.fp.detach()))

    def begin(self) -> None:
        try:
            super().begin()
        except ValueError:
            # CPython sets length to None immediately before converting the parsed header.
            if self.length is None:
                self._require_representable_length()
            raise
        # Older CPython suppressed the conversion failure, leaving an EOF-framed response.
        self._require_representable_length()

    def _require_representable_length(self) -> None:
        if self.headers is None or self.chunked:
            return
        length = self.headers.get("Content-Length", "").strip(" \t")
        limit = sys.get_int_max_str_digits()
        if 0 < limit < len(length) and length.isascii() and length.isdecimal():
            raise UnrepresentableContentLength("Unrepresentable upstream Content-Length.") from None


class FramedHTTPConnection(HTTPConnection):
    response_class = _FramedResponse  # noqa: V107 - read by HTTPConnection.getresponse.


class FramedHTTPSConnection(HTTPSConnection):
    response_class = _FramedResponse  # noqa: V107 - read by HTTPConnection.getresponse.
