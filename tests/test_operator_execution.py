"""The operator runs reviewed fixtures and rejects retired or unknown profiles."""

import errno
import json
import shutil
import sys
import threading
import unittest
from contextlib import chdir, redirect_stderr
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from unittest.mock import patch

from owned_scratch import denied_scratch_worker
from scripts import processes
from scripts.operator_evidence import finish_evidence
from scripts.operator_execution import (
    ROOT,
    _perform,
    execute_job,
    main,
)
from scripts.operator_process import run_owned
from scripts.operator_source import SOURCE_PATHS
from scripts.operator_worker import clean_environment
from scripts.portal_store import EvidenceStore


class OperatorExecutionTest(unittest.TestCase):
    def test_worker_cli_rejects_the_retired_remote_profile_before_dispatch(self):
        arguments = [
            "operator_execution",
            "--directory",
            "unused-workspace",
            "--commit",
            "a" * 40,
            "--profile",
            "benchmark-http-remote",
        ]
        stderr = StringIO()
        with (
            patch("sys.argv", arguments),
            patch("scripts.operator_execution._perform", return_value=7) as dispatch,
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as rejected,
        ):
            main()
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("invalid choice: 'benchmark-http-remote'", stderr.getvalue())
        dispatch.assert_not_called()

    def test_acceptance_worker_launch_uses_acceptance_inventory_and_fixture_profile(self):
        directory = Path("acceptance-job")
        with (
            patch("scripts.operator_execution.archive_source"),
            patch("scripts.operator_execution.bind_original"),
            patch(
                "scripts.operator_execution.subprocess.run",
                side_effect=(CompletedProcess([], 0), CompletedProcess([], 7)),
            ) as launch,
        ):
            status = _perform(directory, "a" * 40, "acceptance-http-fixture")

        self.assertEqual(status, 7)
        self.assertEqual(
            [call.args[0] for call in launch.call_args_list],
            [
                [
                    sys.executable,
                    "-m",
                    "scripts.operator_inventory",
                    "--output",
                    str(directory / "bundle"),
                    "--kind",
                    "acceptance",
                ],
                [
                    sys.executable,
                    "-m",
                    "scripts.operator_worker",
                    "acceptance-http-fixture",
                    "--output",
                    str(directory / "bundle/report.json"),
                ],
            ],
        )

    def snapshot(self, _repository, _commit, destination):
        destination.mkdir()
        for name in SOURCE_PATHS:
            source = ROOT / name
            if source.is_dir():
                # The package identity tests can rebuild .pdm-build while this copy runs.
                shutil.copytree(
                    source,
                    destination / name,
                    ignore=shutil.ignore_patterns("__pycache__", ".pdm-build"),
                )
            else:
                shutil.copy2(source, destination / name)

    def test_snapshot_keeps_acceptance_source_without_pdm_build_output(self):
        with TemporaryDirectory() as temporary:
            checkout = Path(temporary) / "checkout"
            acceptance = checkout / "acceptance"
            build = acceptance / ".pdm-build"
            build.mkdir(parents=True)
            (build / "generated.txt").write_text("build output")
            (acceptance / "pyproject.toml").write_text("[project]\n")
            for name in SOURCE_PATHS:
                if name != "acceptance":
                    (checkout / name).touch()

            destination = Path(temporary) / "snapshot"
            with patch(f"{__name__}.ROOT", checkout):
                self.snapshot(checkout, "a" * 40, destination)

            self.assertEqual((destination / "acceptance/pyproject.toml").read_text(), "[project]\n")
            self.assertFalse((destination / "acceptance/.pdm-build").exists())

    def test_fixture_pipeline_binds_real_http_measurements_to_original_inventory(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch("scripts.operator_execution.archive_source", side_effect=self.snapshot):
                code = _perform(directory, "a" * 40, "benchmark-http-fixture")
            self.assertEqual(code, 0)
            report = json.loads((directory / "bundle/report.json").read_text())
            self.assertTrue(report["complete"])
            job = {
                "run_id": "1" * 32,
                "commit": "a" * 40,
                "profile": "benchmark-http-fixture",
                "started_at": "2026-10-08T00:00:00+00:00",
            }
            store = EvidenceStore(directory / "store.sqlite")
            result = finish_evidence(
                job, directory, {"state": "completed", "exit_code": code, "reason": None}, store
            )
            self.assertEqual(result["state"], "completed")
            record = store.get(job["run_id"])
            self.assertEqual(record["evidence"]["state"], "completed")
            self.assertEqual(record["evidence"]["server_commit"], "a" * 40)

    def test_relative_workspace_is_resolved_before_child_working_directory_changes(self):
        observed = []

        def cancelled(_command, **options):
            observed.append(options["directory"])
            return {"state": "cancelled", "exit_code": None, "reason": "cancelled"}

        with TemporaryDirectory() as temporary, chdir(temporary):
            job = {"run_id": "1" * 32, "profile": "benchmark-http-fixture", "commit": "a" * 40}
            with patch("scripts.operator_execution.run_owned", side_effect=cancelled):
                execute_job(
                    job, Path("job"), threading.Event(), store=EvidenceStore(Path("store.sqlite"))
                )
        self.assertTrue(observed[0].is_absolute())

    def test_worker_launch_rejects_remote_and_unknown_profiles_before_creating_work(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = EvidenceStore(root / "store.sqlite")
            for profile in ("benchmark-http-remote", "unreviewed-command"):
                job = {"run_id": "1" * 32, "profile": profile, "commit": "a" * 40}
                with (
                    self.subTest(profile=profile),
                    patch("scripts.operator_execution.run_owned") as dispatch,
                    self.assertRaisesRegex(ValueError, "Choose an enabled reviewed profile"),
                ):
                    execute_job(job, root / "job", threading.Event(), store=store)
                dispatch.assert_not_called()
                self.assertFalse((root / "job").exists())

    def test_cancelled_worker_scratch_is_removed_without_removing_bound_evidence(self):
        def cancelled(_command, **options):
            directory = options["directory"]
            scratch = directory / "bundle/worker-interrupted"
            scratch.mkdir(parents=True)
            (scratch / "server.log").write_text("disposable diagnostics")
            (directory / "bundle/selection.json").write_text("{}")
            (directory / "source").mkdir()
            (directory / "worker.log").write_text("worker diagnostics")
            return {"state": "cancelled", "exit_code": 130, "reason": "cancelled"}

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = {"run_id": "1" * 32, "profile": "benchmark-http-fixture", "commit": "a" * 40}
            with patch("scripts.operator_execution.run_owned", side_effect=cancelled):
                result = execute_job(
                    job, root / "job", threading.Event(), store=EvidenceStore(root / "store.sqlite")
                )
            self.assertEqual(result["state"], "cancelled")
            self.assertFalse((root / "job/bundle/worker-interrupted").exists())
            self.assertFalse((root / "job/source").exists())
            self.assertEqual((root / "job/bundle/selection.json").read_text(), "{}")
            self.assertEqual((root / "job/worker.log").read_text(), "worker diagnostics")

    def test_denied_term_preserves_scratch_when_reap_times_out_after_lifeline_eof(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "job"
            job = {"run_id": "1" * 32, "profile": "benchmark-http-fixture", "commit": "a" * 40}
            cancelled = threading.Event()
            store = EvidenceStore(root / "store.sqlite")
            with denied_scratch_worker(directory, cancelled, exit_mode="hold") as peer:
                with self.assertRaises(PermissionError) as raised:
                    execute_job(job, directory, cancelled, store=store)
                self.assertEqual(peer.recv(1), b"E", "Worker did not observe lifeline EOF")
                cause = raised.exception.__cause__
                self.assertIsInstance(cause, ExceptionGroup)
                denial, reap = cause.exceptions
                self.assertIsInstance(denial, PermissionError)
                self.assertIsInstance(reap, TimeoutExpired)
                self.assertTrue((directory / "source/working.txt").is_file(), "Source removed")
                self.assertTrue((directory / "bundle/worker-held/working.txt").is_file())

    def test_normal_worker_exit_removes_scratch_and_hold_after_zombie_only_denial(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "job"
            job = {"run_id": "1" * 32, "profile": "benchmark-http-fixture", "commit": "a" * 40}
            store = EvidenceStore(root / "store.sqlite")
            cancelled = threading.Event()
            with (
                denied_scratch_worker(directory, cancelled, exit_mode="normal"),
                # This child tests cleanup, not inventory or report generation.
                patch(
                    "scripts.operator_execution.finish_evidence",
                    side_effect=lambda _job, _directory, result, _store: result,
                ),
            ):
                result = execute_job(job, directory, cancelled, store=store)
            self.assertEqual(result, {"state": "completed", "exit_code": 0, "reason": None})
            self.assertEqual((directory / "worker.log").read_text(), "worker finished\n")
            self.assertFalse(
                (directory / ".scratch-hold").exists(), "Completed worker's hold was kept"
            )
            self.assertFalse((directory / "source").exists(), "Completed worker's source was kept")
            self.assertFalse((directory / "bundle/worker-held").exists())

    def test_denied_kill_with_failed_group_inspection_keeps_scratch_and_hold(self):
        denial = PermissionError(errno.EPERM, "KILL denied")
        inspection = OSError(errno.EIO, "Group inspection failed")
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "job"
            job = {"run_id": "1" * 32, "profile": "benchmark-http-fixture", "commit": "a" * 40}
            cancelled = threading.Event()
            store = EvidenceStore(root / "store.sqlite")
            with (
                denied_scratch_worker(
                    directory, cancelled, exit_mode="after_eof", kill_denial=denial
                ),
                patch.object(processes, "terminal_group", side_effect=inspection),
                self.assertRaises((PermissionError, TimeoutExpired)) as raised,
            ):
                execute_job(job, directory, cancelled, store=store)
            self.assertIs(raised.exception, denial, "Expected the original KILL PermissionError")
            self.assertIs(raised.exception.__cause__, inspection)
            self.assertTrue((directory / ".scratch-hold").is_file(), "Denied KILL lost the hold")
            self.assertEqual((directory / "source/working.txt").read_text(), "source")
            self.assertEqual((directory / "bundle/worker-held/working.txt").read_text(), "scratch")

    def test_inventory_failure_output_reaches_the_owned_job_log(self):
        # The pipeline runs as the controller runs it, in an owned child whose output is logged.
        child = (
            "import sys\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
            "from scripts import operator_execution\n"
            "def snapshot(_repository, _commit, destination):\n"
            "    (destination / 'scripts').mkdir(parents=True)\n"
            "    (destination / 'scripts/operator_inventory.py').write_text(\n"
            "        \"import sys\\nprint('INVENTORY-OUT', flush=True)\\n\"\n"
            "        \"sys.stderr.write('INVENTORY-ERR\\\\n')\\nraise SystemExit(7)\\n\")\n"
            "with patch.object(operator_execution, 'archive_source', snapshot):\n"
            "    raise SystemExit(operator_execution._perform(\n"
            "        Path(sys.argv[1]), 'a' * 40, 'benchmark-http-fixture'))\n"
        )
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result = run_owned(
                [sys.executable, "-c", child, str(directory)],
                directory=directory,
                environment=clean_environment(directory),
                seconds=60,
                cancelled=threading.Event(),
            )
            self.assertEqual(result, {"state": "failed", "exit_code": 7, "reason": "worker_failed"})
            self.assertTrue((directory / "worker.log").is_file())
            self.assertEqual(
                (directory / "worker.log").read_text(), "INVENTORY-OUT\nINVENTORY-ERR\n"
            )

    def test_inventory_failure_prevents_worker_execution_and_binding(self):
        def snapshot(repository, commit, destination):
            self.snapshot(repository, commit, destination)
            (destination / "scripts/operator_inventory.py").write_text("raise SystemExit(7)\n")
            (destination / "scripts/operator_worker.py").write_text(
                'from pathlib import Path; Path("unexpected-worker").touch()\n'
            )

        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch("scripts.operator_execution.archive_source", side_effect=snapshot):
                code = _perform(directory, "a" * 40, "benchmark-http-fixture")
            self.assertEqual(code, 7)
            self.assertFalse((directory / "binding.json").exists())
            self.assertFalse((directory / "source/unexpected-worker").exists())
