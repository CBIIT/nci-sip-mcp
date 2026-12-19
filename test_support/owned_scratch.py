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
import socket
import sys
from pathlib import Path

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
    directory, cancelled, *, exit_mode: Literal["normal", "after_eof", "hold"]
):
    worker = None
    killpg = os.killpg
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

        def send(pgid, sig):
            if worker is not None and pgid == worker.pid and sig == signal.SIGTERM:
                if exit_mode == "normal":
                    observe = os.WEXITED | os.WNOHANG | os.WNOWAIT
                    if os.waitid(os.P_PID, pgid, observe) is None:
                        raise AssertionError("Expected the normal worker to exit before TERM")
                    if sys.platform == "darwin":
                        killpg(pgid, sig)  # Expect Darwin's native denial for the zombie group.
                        raise AssertionError("Expected native zombie-only TERM denial on macOS")
                raise PermissionError(errno.EPERM, "TERM denied")
            killpg(pgid, sig)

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
