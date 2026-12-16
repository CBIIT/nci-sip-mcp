"""Normalize an unrepresentable HTTP response length at the stdlib parser."""

import sys
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection


class UnrepresentableContentLength(HTTPException):
    """The HTTP parser cannot represent the declared decimal length."""


class _FramedResponse(HTTPResponse):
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
