"""Restart the compliant child through its parent's private control socket.

The fixture owns the listener and Popen throughout its lifetime. The operator hook
supplies each scenario's environment; replacing the child never releases its endpoint.
"""

import json
import os
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from nci_sip_acceptance.owned_process import stop_child

COMPLIANT_SERVER = Path(__file__).parent / "compliant_server.py"
# Initial binding needs no polling: the child writes one line after owning its socket.
START_SECONDS = 60


def announce(server: subprocess.Popen[bytes]) -> dict[str, str | int]:
    """Read the child's readiness line; the parent cleans up any failed launch."""
    assert server.stdout is not None
    with server.stdout:
        if not select.select([server.stdout], [], [], START_SECONDS)[0]:
            raise TimeoutError("The compliant server did not announce its bound endpoint")
        line = server.stdout.readline()
        if not line:
            raise RuntimeError("The compliant server exited before announcing its endpoint")
        return json.loads(line)


def record_environment(environment: dict[str, str]) -> None:
    if record := environment.get("RESTART_RECORD"):
        seen = {
            "scenarios": environment.get("NCI_SIP_ACCEPTANCE_SCENARIOS"),
            "licenceKey": environment.get("NCI_SIP_EVS_LICENSE_KEY"),
            "credentialGiven": "NCI_SIP_ACCEPTANCE_AUTHORIZATION" in environment,
        }
        with Path(record).open("a", encoding="utf-8") as log:
            log.write(json.dumps(seen) + "\n")


class Child:
    """One parent owns both the listener and every child it starts."""

    def __init__(self, listener: socket.socket, pid_file: Path) -> None:
        self.listener = listener
        self.pid_file = pid_file
        self.process: subprocess.Popen[bytes] | None = None

    def stop(self) -> None:
        if self.process is not None:
            stop_child(self.process, seconds=10)
            self.process = None
        self.pid_file.unlink(missing_ok=True)

    def restart(
        self, environment: dict[str, str], *, initial: bool = False
    ) -> dict[str, str | int]:
        self.stop()
        record_environment(environment)
        child_environment = environment | {
            "COMPLIANT_SERVER_TRANSPORT": "http",
            "COMPLIANT_SERVER_PORT": str(self.listener.getsockname()[1]),
            "COMPLIANT_SERVER_FD": str(self.listener.fileno()),
        }
        self.process = subprocess.Popen(  # noqa: S603 - own interpreter and test stub
            [sys.executable, str(COMPLIANT_SERVER)],
            env=child_environment,
            pass_fds=(self.listener.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if initial else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pid_file.write_text(str(self.process.pid), encoding="utf-8")
        return announce(self.process) if initial else {}


class Controller(socketserver.UnixStreamServer):
    child: Child


class RestartRequest(socketserver.StreamRequestHandler):
    server: Controller

    def handle(self) -> None:
        environment = json.loads(self.rfile.readline())
        try:
            self.server.child.restart(environment)
            response = {"restarted": True}
        except OSError, RuntimeError:
            # Do not send scenario settings or exception details over the control channel.
            response = {"restarted": False}
        self.wfile.write(json.dumps(response).encode() + b"\n")


@contextmanager
def running_stub(environment: dict[str, str]) -> Iterator[dict[str, str | int]]:
    """Keep the private controller, listener and children inside the fixture lifetime."""
    # A short owner-only directory also respects macOS's Unix-socket path limit.
    with (
        tempfile.TemporaryDirectory(prefix="stub-") as directory,
        socket.create_server(("127.0.0.1", 0)) as listener,
    ):
        environment["RESTART_CONTROL"] = str(Path(directory) / "control")
        child = Child(listener, Path(environment["RESTART_PID_FILE"]))
        try:
            with Controller(environment["RESTART_CONTROL"], RestartRequest) as controller:
                controller.child = child
                endpoint = child.restart(os.environ | environment, initial=True)
                thread = threading.Thread(target=controller.serve_forever, daemon=True)
                thread.start()
                try:
                    yield endpoint
                finally:
                    controller.shutdown()
                    thread.join()
        finally:
            child.stop()


def main() -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
        control.connect(os.environ["RESTART_CONTROL"])
        with control.makefile("rwb") as stream:
            stream.write(json.dumps(dict(os.environ)).encode() + b"\n")
            stream.flush()
            if not json.loads(stream.readline())["restarted"]:
                raise RuntimeError("The compliant server restart failed")


if __name__ == "__main__":
    main()
