"""Validate a project-specific listener handover from a trusted local launcher."""

from __future__ import annotations

import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager

from .config import Settings

# Darwin's netinet/tcp_fsm.h defines TCPS_LISTEN as 1; tcp_connection_info starts
# with its one-byte tcpi_state (netinet/tcp.h). SO_ACCEPTCONN is not queryable there.
DARWIN_TCP_LISTEN = b"\x01"


def _is_listening(listener: socket.socket) -> bool:
    if sys.platform == "darwin":
        state = listener.getsockopt(socket.IPPROTO_TCP, socket.TCP_CONNECTION_INFO, 1)
        return state == DARWIN_TCP_LISTEN
    return bool(listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))


def _require_tcp(listener: socket.socket) -> None:
    if listener.family not in (socket.AF_INET, socket.AF_INET6):
        raise ValueError("NCI_SIP_HTTP_FD must refer to an IPv4 or IPv6 socket")
    if listener.type != socket.SOCK_STREAM or listener.proto not in (0, socket.IPPROTO_TCP):
        raise ValueError("NCI_SIP_HTTP_FD must refer to a TCP stream socket")
    # macOS has no SO_PROTOCOL: the kernel must accept a TCP-specific option as well.
    listener.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    if not _is_listening(listener):
        raise ValueError("NCI_SIP_HTTP_FD must already be listening")


def _require_address(listener: socket.socket, settings: Settings) -> None:
    addresses = socket.getaddrinfo(
        settings.http_host,
        settings.http_port,
        listener.family,
        socket.SOCK_STREAM,
        socket.IPPROTO_TCP,
    )
    if listener.getsockname() not in [address for *_metadata, address in addresses]:
        raise ValueError("NCI_SIP_HTTP_FD must match NCI_SIP_HTTP_HOST and NCI_SIP_HTTP_PORT")


@contextmanager
def inherited_listener(settings: Settings) -> Iterator[socket.socket | None]:
    """Own the child's descriptor for its serving lifetime, never a parent's duplicate."""
    if settings.http_fd is None:
        yield None
        return
    try:
        listener = socket.socket(fileno=settings.http_fd)
    except (OSError, OverflowError) as exc:
        raise ValueError("NCI_SIP_HTTP_FD must refer to an inherited TCP listener") from exc
    with listener:
        try:
            _require_tcp(listener)
            _require_address(listener, settings)
            listener.set_inheritable(False)
        except OSError as exc:
            raise ValueError("NCI_SIP_HTTP_FD must match the configured TCP listener") from exc
        yield listener
