"""A timed-out native test finishes its child cleanup before deleting its snapshot."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from scripts.processes import wait_until
from scripts.validation import mutation_run
from scripts.validation.mutation_gate import execute_job
from scripts.validation.mutation_source import candidates

SOURCE = "def answer():\n    return True\n"
WRITER = """import json, os, signal, sys
from pathlib import Path
signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
control, data = map(Path, sys.argv[1:])
def publish(name, value):
    temporary = control / (name + '.partial')
    temporary.write_text(json.dumps(value))
    temporary.replace(control / name)
publish('writer', {'pid': os.getpid(), 'ppid': os.getppid(), 'sid': os.getsid(0)})
sys.stdin.buffer.read()
publish('eof', {})
with (control / 'go.fifo').open('rb', buffering=0) as pipe:
    pipe.read(1)
data.mkdir(parents=True, exist_ok=True)
(data / 'late-write').write_text('child finished')
publish('written', {})
"""
NATIVE_TEST = """import os, signal, sys, time
from pathlib import Path
import anyio
import pytest
from anyio.from_thread import start_blocking_portal
from mcp.client.stdio import StdioServerParameters, stdio_client
from scripts.processes import wait_until

CONTROL = Path({control!r})
WRITER = {writer!r}

@pytest.fixture
def server(tmp_path_factory, monkeypatch):
    data = tmp_path_factory.mktemp('child-data')
    parameters = StdioServerParameters(
        command=sys.executable, args=['-c', WRITER, str(CONTROL), str(data)])
    children = []
    open_process = anyio.open_process

    async def open_writer(*args, **kwargs):
        process = await open_process(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(anyio, 'open_process', open_writer)
    with (CONTROL / 'stderr').open('w') as errlog, start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(stdio_client(parameters, errlog=errlog)):
            try:
                yield
            finally:
                with (CONTROL / 'go.fifo').open('wb', buffering=0) as pipe:
                    pipe.write(b'g')
        (CONTROL / 'reaped').write_text(str(children[0].returncode))

def test_wait(server):
    term = {{signal.SIGTERM}}
    assert term <= signal.pthread_sigmask(signal.SIG_BLOCK, set())
    (CONTROL / 'ready').touch()
    assert wait_until((CONTROL / 'term-sent').exists, 10, interval=0.01)
    assert term <= signal.sigpending()
    (CONTROL / 'term-pending').touch()
    while True:
        try:
            time.sleep(0.1)
        finally:
            if term:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, term)
                term.clear()
    assert False, 'Only runner cancellation ends this deliberate wait'
"""


def manifest(root: Path, control: Path) -> Path:
    project = root / "project"
    (project / "src").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "src/example.py").write_text(SOURCE)
    (project / "tests/test_wait.py").write_text(
        NATIVE_TEST.format(control=str(control), writer=WRITER)
    )
    (project / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["src"]\n')
    mutants, _ = candidates("src/example.py", SOURCE.encode())
    mutant = next(row for row in mutants if row.operator == "boolean:literal")
    job = {key: value for key, value in asdict(mutant).items() if key != "before"}
    path = root / "mutations.json"
    path.write_text(
        json.dumps(
            {
                "root": str(project),
                "sources": {"src/example.py": SOURCE},
                "mutants": [{**job, "selected": {"unit": ["tests/test_wait.py::test_wait"]}}],
                "timeout": 30,
            }
        )
    )
    return path


class LateWriter:
    """Place a real SDK child's final write at the destructive cleanup boundary."""

    def __init__(self, control: Path, release: int):
        self.control = control
        self.release = release
        self.wait_exit = mutation_run._wait_exit
        self.rmdir = os.rmdir
        self.removals: list[bool] = []
        self.signals: list[signal.Signals] = []
        self.killpg = os.killpg
        self.environment = mutation_run.environment

    def runner_environment(self, scratch: Path, work: Path) -> dict[str, str]:
        # Mask before pytest can start threads. Masking only the test thread lets
        # another thread take the group TERM and makes sigpending() nondeterministic.
        env = self.environment(scratch, work)
        env["PYTHONPATH"] = str(self.control) + os.pathsep + env["PYTHONPATH"]
        return env

    def wait_for(self, name: str) -> None:
        if not wait_until((self.control / name).exists, 20, interval=0.01):
            raise RuntimeError(f"Child did not publish {name}")

    def expire_when_ready(self, pid, deadline, cancel=None):
        if cancel is not None:
            self.wait_for("ready")
            self.wait_for("writer")
            identity = json.loads((self.control / "writer").read_text())
            if not (identity["ppid"] == pid and identity["sid"] == identity["pid"] != pid):
                raise RuntimeError(f"SDK child did not own its separate session: {identity}")
            # Expire only the execution allowance, after both processes are ready.
            return self.wait_exit(pid, 0, cancel)
        return self.wait_exit(pid, deadline, cancel)

    def signal_group(self, group, sig):
        self.signals.append(sig)
        self.killpg(group, sig)
        if sig == signal.SIGTERM:
            (self.control / "term-sent").touch()

    def remove(self, path, *args, **kwargs):
        if Path(path).name == "pytest-tmp":
            self.removals.append((self.control / "reaped").exists())
            if not (self.control / "written").exists():
                # The buggy path killed pytest without closing its fixture. Release
                # the orphan only after rmtree enumerated and removed the contents.
                self.wait_for("eof")
                os.write(self.release, b"g")
                self.wait_for("written")
        return self.rmdir(path, *args, **kwargs)


class NativeTimeoutCleanupTest(unittest.TestCase):
    def test_timeout_reaps_stdio_child_before_removing_snapshot(self):
        # Given a selected test with an SDK child in a separate session, when its
        # allowance expires, then child teardown precedes deletion and TIMEOUT survives.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            control = root / "control"
            control.mkdir()
            (control / "sitecustomize.py").write_text(
                "import signal\nsignal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})\n"
            )
            os.mkfifo(control / "go.fifo")
            release = os.open(control / "go.fifo", os.O_RDWR | os.O_NONBLOCK)
            owner = LateWriter(control, release)
            path = manifest(root, control)
            try:
                with (
                    patch.object(mutation_run, "_wait_exit", side_effect=owner.expire_when_ready),
                    patch.object(mutation_run, "environment", side_effect=owner.runner_environment),
                    patch.object(os, "rmdir", side_effect=owner.remove),
                    patch.object(os, "killpg", side_effect=owner.signal_group),
                ):
                    execute_job(path, 0)
            finally:
                os.write(release, b"g")
                os.close(release)
            row = json.loads((root / "result-0.json").read_text())
            self.assertTrue((control / "term-pending").exists(), row)
            self.assertEqual(row["outcome"], "TIMEOUT", (row, owner.signals, owner.removals))
            self.assertTrue(row["restored"])
            self.assertEqual(owner.removals, [True])
            self.assertEqual(owner.signals, [signal.SIGTERM])
            self.assertEqual((control / "reaped").read_text(), "0")
            self.assertTrue((control / "written").exists())
            self.assertEqual((root / "project/src/example.py").read_text(), SOURCE)

    def test_repeated_term_unwinds_fixture_and_restores_embedded_callers_handler(self):
        # Given embedded pytest with a caller-owned handler, when TERM starts
        # teardown and arrives again there, then cleanup completes and ownership returns.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            marker = root / "closed"
            test = root / "test_cancel.py"
            test.write_text(
                "import os, signal\nfrom pathlib import Path\nimport pytest\n"
                "@pytest.fixture\ndef resource():\n"
                "    try:\n        yield\n"
                "    finally:\n"
                "        os.kill(os.getpid(), signal.SIGTERM)\n"
                f"        Path({str(marker)!r}).write_text('closed')\n"
                "def test_cancel(resource):\n"
                "    os.kill(os.getpid(), signal.SIGTERM)\n"
                "    assert False, 'Termination must interrupt the test'\n"
            )
            script = (
                "import json, signal, sys\nimport pytest\n"
                "def previous(signum, frame):\n    return None\n"
                "signal.signal(signal.SIGTERM, previous)\n"
                "code = pytest.main(sys.argv[1:])\n"
                "print(json.dumps({'code': int(code), "
                "'restored': signal.getsignal(signal.SIGTERM) is previous}))\n"
            )
            result = subprocess.run(  # noqa: S603 - fixed interpreter and authored child program
                [
                    sys.executable,
                    "-c",
                    script,
                    str(test),
                    "-p",
                    "scripts.validation.mutation_probe",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--no-cov",
                    "-n",
                    "0",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                json.loads(result.stdout.splitlines()[-1]), {"code": 2, "restored": True}
            )
            self.assertEqual(marker.read_text() if marker.exists() else None, "closed")
