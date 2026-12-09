"""The state-change hook of the self-tests that run the suite against a remote server: (re)start
the compliant server over streamable HTTP, as an operator's hook restarts a deployment.

It stops the server whose process id `RESTART_PID_FILE` holds, appends the scenario set it was
named, the licence key it was given (the scenario's setting, or none) and whether it was given the
harness's credential to the file `RESTART_RECORD` names, and starts the server again with its own
environment; then it returns at once, the server still starting, as a restart does.
"""

import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

from nci_sip_acceptance.owned_process import stop_child

COMPLIANT_SERVER = Path(__file__).parent / "compliant_server.py"
# Initial binding needs no polling: the child writes one line after owning its socket.
START_SECONDS = 60


def announce(server: subprocess.Popen[bytes], pid_file: Path) -> None:
    """Forward the initial child's bound endpoint, stopping it if announcement fails."""
    assert server.stdout is not None
    try:
        if not select.select([server.stdout], [], [], START_SECONDS)[0]:
            raise TimeoutError("The compliant server did not announce its bound endpoint")
        line = server.stdout.readline()
        if not line:
            raise RuntimeError("The compliant server exited before announcing its endpoint")
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    except BaseException:
        stop_child(server, seconds=10)
        pid_file.unlink(missing_ok=True)
        raise
    finally:
        server.stdout.close()


def stop(pid_file: Path) -> None:
    """Stop the server of `pid_file`, if it is running, and wait until it has gone."""

    if not pid_file.exists():
        return
    pid = int(pid_file.read_text(encoding="utf-8"))
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(100):
            os.kill(pid, 0)
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def main() -> None:
    pid_file = Path(os.environ["RESTART_PID_FILE"])
    stop(pid_file)
    if record := os.environ.get("RESTART_RECORD"):
        seen = {
            "scenarios": os.environ.get("NCI_SIP_ACCEPTANCE_SCENARIOS"),
            "licenceKey": os.environ.get("NCI_SIP_EVS_LICENSE_KEY"),
            "credentialGiven": "NCI_SIP_ACCEPTANCE_AUTHORIZATION" in os.environ,
        }
        with Path(record).open("a", encoding="utf-8") as log:
            log.write(json.dumps(seen) + "\n")
    initial = os.environ.get("COMPLIANT_SERVER_PORT") == "0"
    server = subprocess.Popen(  # noqa: S603 - the self-tests' own interpreter and stub
        [sys.executable, str(COMPLIANT_SERVER)],
        env=os.environ | {"COMPLIANT_SERVER_TRANSPORT": "http"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if initial else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    pid_file.write_text(str(server.pid), encoding="utf-8")
    if initial:
        announce(server, pid_file)


if __name__ == "__main__":
    main()
