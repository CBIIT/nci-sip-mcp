"""Keep the stdlib HTTP response parser inside the call deadline and normalize its lengths."""

import io
import socket
import sys
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import TYPE_CHECKING, Any

from .bounds import check_deadline

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer


class UnrepresentableContentLength(HTTPException):
    """The HTTP parser cannot represent the declared decimal length."""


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
