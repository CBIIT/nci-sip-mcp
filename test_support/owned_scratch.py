"""A real worker whose parent signal is denied while it owns job scratch."""

import errno
import os
import signal
import socket
import subprocess
import sys
from contextlib import contextmanager
from typing import Literal
from unittest.mock import patch

from scripts import operator_process, processes

WORKER = """
import os
import signal
import socket
import sys
from pathlib import Path

signal.signal(signal.SIGTERM, signal.SIG_IGN)
root = Path(sys.argv[1])
source = root / 'source'
source.mkdir()
(source / 'working.txt').write_text('source')
scratch = root / 'bundle' / 'worker-held'
scratch.mkdir(parents=True)
(scratch / 'working.txt').write_text('scratch')
with socket.socket(fileno=int(sys.argv[2])) as peer:
    peer.sendall(b'R')
    if sys.argv[3] == 'normal':
        print('worker finished')
    else:
        with os.fdopen(int(os.environ.pop('NCI_SIP_OPERATOR_LIFELINE')), 'rb') as lifeline:
            assert lifeline.read() == b''
        peer.sendall(b'E')
        if sys.argv[3] == 'hold':
            peer.recv(1)
"""


@contextmanager
def denied_scratch_worker(
    directory,
    cancelled,
    *,
    exit_mode: Literal["normal", "after_eof", "hold"],
    kill_denial: PermissionError | None = None,
):
    worker = None
    killpg = os.killpg
    denied_signal = signal.SIGTERM if kill_denial is None else signal.SIGKILL
    term_delivered = False
    peer, child = socket.socketpair()
    with peer, child:
        peer.settimeout(35)

        def launch(_command, **kwargs):
            nonlocal worker
            child_fd = child.fileno()
            kwargs["pass_fds"] = (*kwargs["pass_fds"], child_fd)
            worker = subprocess.Popen(  # noqa: S603 - fixed owned test child
                [sys.executable, "-c", WORKER, str(directory), str(child_fd), exit_mode], **kwargs
            )
            child.close()
            if peer.recv(1) != b"R":
                raise AssertionError("Worker did not create scratch")
            if exit_mode != "normal":
                cancelled.set()
            return worker

        def deny(pgid, sig):
            exited = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if kill_denial is not None:
                if not term_delivered:
                    raise AssertionError("Expected the kernel to accept TERM before KILL")
                if exited is not None:
                    raise AssertionError("Expected a live worker at denied KILL")
                raise kill_denial
            if exit_mode == "normal":
                if exited is None:
                    raise AssertionError("Expected the normal worker to exit before TERM")
                if sys.platform == "darwin":
                    killpg(pgid, sig)  # Expect Darwin's native denial for the zombie group.
                    raise AssertionError("Expected native zombie-only TERM denial on macOS")
            raise PermissionError(errno.EPERM, "TERM denied")

        def send(pgid, sig):
            nonlocal term_delivered
            if worker is None or pgid != worker.pid:
                killpg(pgid, sig)
                return
            if sig == denied_signal:
                deny(pgid, sig)
            else:
                killpg(pgid, sig)
                term_delivered = sig == signal.SIGTERM

        try:
            with (
                patch.object(operator_process, "Popen", side_effect=launch),
                patch.object(processes.os, "killpg", side_effect=send),
                # The denied-TERM reap uses twice this budget; the handshake guard is over 3x.
                patch.object(processes, "STOP_SECONDS", 5),
            ):
                yield peer
        finally:
            if worker is not None and worker.poll() is None:
                worker.kill()  # Signal the owned PID, not the group patched above.
                worker.wait(timeout=5)
