import errno
import io
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, call, patch

from fakes import ServerTestCase, closed_proxy_environment
from nci_sip_mcp import installer, installer_state


class LocalInstallerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_dir = Path(directory.name)
        requirements = self.data_dir / "server-requirements.txt"
        requirements.write_text(f"demo==1 \\\n+    --hash=sha256:{'a' * 64}\n")
        self.terminology_commit = installer.terminology_pin.read_commit()
        self.release = installer.ReleaseIdentity(
            "0.21.0", "a" * 40, requirements, self.terminology_commit
        )
        self.identity = patch.object(installer, "_release_identity", return_value=self.release)
        self.identity.start()
        self.addCleanup(self.identity.stop)

    @staticmethod
    def passed_prerequisite(*_):
        return (installer.Prerequisite("ready", "Repair it.", lambda: True),)

    @staticmethod
    def run_main(*arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = installer.main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def write_distribution(
        self,
        version="0.21.0",
        revision="v0.21.0",
        commit="a" * 40,
        *,
        include_terminology=True,
    ):
        site = self.data_dir / "venv" / "lib" / "python3.14" / "site-packages"
        dist = site / "nci_sip_mcp-0.21.0.dist-info"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "METADATA").write_text(
            f"Metadata-Version: 2.4\nName: nci-sip-mcp\nVersion: {version}\n",
            encoding="utf-8",
        )
        (dist / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": "https://github.com/CBIIT/nci-si-mcp",
                    "vcs_info": {
                        "vcs": "git",
                        "requested_revision": revision,
                        "commit_id": commit,
                    },
                }
            ),
            encoding="utf-8",
        )
        executable = self.data_dir / "venv" / "bin" / "python"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.touch()
        (self.data_dir / "venv" / ".installer-owned").touch()
        if include_terminology:
            self.write_terminology_distribution(site, self.terminology_commit)

    @staticmethod
    def write_terminology_distribution(
        site, commit, *, origin=installer.terminology_pin.REPOSITORY
    ):
        record = site / "terminology_semantic_index-0.1.0.dist-info"
        record.mkdir(exist_ok=True)
        (record / "METADATA").write_text(
            "Metadata-Version: 2.4\nName: terminology-semantic-index\nVersion: 0.1.0\n"
        )
        (record / "direct_url.json").write_text(
            json.dumps({"url": origin, "vcs_info": {"vcs": "git", "commit_id": commit}})
        )

    def write_completed_state(self, *, transport="stdio", profile="unified"):
        installer_state.write_state(
            self.data_dir,
            installer_state.InstallationState(
                2,
                "local",
                ("server",),
                tuple(
                    installer_state.StepOutcome(step, "completed")
                    for step in ("check_prerequisites", "install", "configure", "verify")
                ),
                transport=transport,
                profile=profile,
            ),
        )

    def test_install_uses_the_installers_commit_and_hash_locked_dependencies(self):
        calls = []
        commit = "b" * 40
        stale = self.data_dir / "venv" / "stale-package"
        stale.parent.mkdir()
        (stale.parent / ".installer-owned").touch()
        stale.touch()
        requirements = self.data_dir / "server-requirements.txt"
        requirements.write_text(
            f"pdm-backend==2.5.0 \\\n+    --hash=sha256:{'c' * 64}\n",
            encoding="utf-8",
        )

        def command(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[1:3] == ["-m", "venv"]:
                self.assertFalse(stale.exists())
                self.write_distribution()
            if argv[-1].endswith(f"@{commit}"):
                self.write_distribution(revision=commit, commit=commit)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            patch.object(installer, "__version__", "0.21.0", create=True),
            patch.object(
                installer,
                "_release_identity",
                return_value=installer.ReleaseIdentity(
                    "0.21.0", commit, requirements, self.terminology_commit
                ),
            ),
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.subprocess, "run", side_effect=command),
        ):
            code, output, error = self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

        venv_python = self.data_dir / "venv" / "bin" / "python"
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(
            json.loads(output)["completed"],
            ["check_prerequisites", "install", "configure", "verify"],
        )
        self.assertEqual(
            [argv for argv, _ in calls[:3]],
            [
                [sys.executable, "-m", "venv", str(self.data_dir / "venv")],
                [
                    str(venv_python),
                    "-m",
                    "pip",
                    "install",
                    "--require-hashes",
                    "--only-binary=:all:",
                    "-r",
                    str(requirements),
                ],
                [
                    str(venv_python),
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--no-build-isolation",
                    "--no-index",
                    "--no-cache-dir",
                    installer.terminology_pin.requirement(self.terminology_commit),
                    f"nci-sip-mcp @ git+https://github.com/CBIIT/nci-sip-mcp@{commit}",
                ],
            ],
        )
        self.assertTrue(
            any(argv[:2] == [str(venv_python), "-c"] for argv, _ in calls),
            "stdio verification must initialize the installed MCP server",
        )
        for child in ("venv", "server-data", "runtime"):
            self.assertTrue((self.data_dir / child / ".installer-owned").is_file())
        verify = next(kwargs for argv, kwargs in calls if argv[:2] == [str(venv_python), "-c"])
        self.assertEqual(verify["env"]["NCI_SIP_DATA_DIR"], str(self.data_dir / "server-data"))

    def test_unsupported_bootstrap_identity_blocks_before_any_installation_change(self):
        with (
            patch.object(installer, "__version__", "0.21.0", create=True),
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer, "_release_identity", return_value=None),
            patch.object(installer.subprocess, "run") as run,
        ):
            code, output, error = self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

        self.assertEqual((code, error), (1, ""))
        blocked = json.loads(output)["blocked"]
        self.assertEqual([item["step"] for item in blocked], ["install"])
        self.assertIn("git+https://github.com/CBIIT/nci-sip-mcp@vX.Y.Z", output)
        self.assertFalse((self.data_dir / "venv").exists())
        run.assert_not_called()

    def test_successful_pip_with_wrong_terminology_provenance_leaves_install_incomplete(self):
        site = self.data_dir / "venv/lib/python3.14/site-packages"
        marker = self.data_dir / "venv/.installer-incomplete"
        for commit, origin in (
            ("f" * 40, installer.terminology_pin.REPOSITORY),
            (self.terminology_commit, "https://github.com/fork/terminology-semantic-index"),
        ):
            with self.subTest(commit=commit, origin=origin):
                code, output, error = self.install_with_terminology(site, commit, origin)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(output)["failed"], ["install"])
                self.assertTrue(marker.is_file())
                self.assertIn(
                    "Installed terminology-semantic-index does not match the Git pin.", error
                )

    def install_with_terminology(self, site, commit, origin):
        def command(argv, **_kwargs):
            if argv[-1].endswith(f"@{self.release.commit}"):
                self.write_distribution(include_terminology=False)
                self.write_terminology_distribution(site, commit, origin=origin)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.subprocess, "run", side_effect=command),
        ):
            return self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

    def test_current_installation_is_reused_without_running_an_install_command(self):
        self.write_distribution(commit="a" * 40)
        actions = installer.LocalActions(
            self.data_dir,
            transport="stdio",
            profile="unified",
            release=self.release,
            run_command=lambda _command: self.fail("a current install must be reused"),
        )

        self.assertTrue(actions.verify("install"))

    def test_status_does_not_reuse_an_install_without_the_pinned_index(self):
        self.write_distribution(include_terminology=False)
        self.write_completed_state()
        with patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite):
            _, output, _ = self.run_main(
                "status", "--target", "local", "--data-dir", str(self.data_dir)
            )

        self.assertEqual(json.loads(output)["completed"], ["check_prerequisites"])

    def test_status_rejects_index_provenance_even_when_its_version_matches(self):
        self.write_distribution()
        self.write_completed_state()
        site = self.data_dir / "venv/lib/python3.14/site-packages"
        for commit, origin in (
            ("f" * 40, installer.terminology_pin.REPOSITORY),
            (self.terminology_commit, "https://example.invalid/terminology-semantic-index"),
        ):
            with (
                self.subTest(commit=commit, origin=origin),
                patch.object(
                    installer, "local_prerequisites", side_effect=self.passed_prerequisite
                ),
            ):
                self.write_terminology_distribution(site, commit, origin=origin)
                _, output, _ = self.run_main(
                    "status", "--target", "local", "--data-dir", str(self.data_dir)
                )
                self.assertEqual(json.loads(output)["completed"], ["check_prerequisites"])

    def test_failed_install_survives_status_until_a_successful_retry(self):
        injected_calls = []
        default_calls = []
        protected = self.data_dir / "protected"
        protected.write_text("keep", encoding="utf-8")

        def fail_install(argv):
            injected_calls.append(list(argv))
            if argv[1:3] == ["-m", "venv"]:
                self.write_distribution()
            return 1

        def default_command(argv):
            default_calls.append(list(argv))
            return 1

        with (
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer, "_run_command", side_effect=default_command),
        ):
            actions = installer.LocalActions(
                self.data_dir,
                transport="stdio",
                profile="unified",
                release=self.release,
                run_command=fail_install,
            )
            failed = installer_state.reconcile(
                self.data_dir,
                "local",
                ("server",),
                actions,
            )
            after_failure = self.run_main(
                "status", "--target", "local", "--data-dir", str(self.data_dir)
            )
        incomplete_after_failure = (self.data_dir / "venv/.installer-incomplete").is_file()

        def succeed(argv, **_kwargs):
            if argv[-1].endswith(f"@{'a' * 40}"):
                self.write_distribution()
            return subprocess.CompletedProcess(argv, 0)

        arguments = ("--target", "local", "--data-dir", str(self.data_dir))
        with (
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.subprocess, "run", side_effect=succeed),
            patch.object(installer, "_verify_stdio"),
        ):
            retried = self.run_main("run", *arguments, "--non-interactive")
            after_retry = self.run_main("status", *arguments)

        self.assertEqual(failed.outcomes[-1], installer_state.StepOutcome("install", "failed"))
        self.assertEqual(json.loads(after_failure[1])["failed"], ["install"])
        self.assertTrue(incomplete_after_failure)
        self.assertEqual(
            injected_calls,
            [[sys.executable, "-m", "venv", str(self.data_dir / "venv")]],
        )
        self.assertEqual(default_calls, [])
        self.assertEqual(protected.read_text(encoding="utf-8"), "keep")
        self.assertEqual((retried[0], retried[2]), (0, ""))
        self.assertEqual(
            json.loads(after_retry[1])["completed"],
            ["check_prerequisites", "install", "configure", "verify"],
        )
        self.assertFalse((self.data_dir / "venv/.installer-incomplete").exists())

    def test_the_next_run_repairs_an_environment_whose_delete_was_interrupted(self):
        arguments = ("--target", "local", "--data-dir", str(self.data_dir))
        installs = []

        def install(argv):
            installs.append(list(argv))
            self.write_distribution()
            return 0

        for command, installed in (("run", "0.20.0"), ("uninstall", "0.21.0")):
            with (
                self.subTest(interrupted=command),
                patch.object(
                    installer, "local_prerequisites", side_effect=self.passed_prerequisite
                ),
                patch.object(installer, "_run_command", side_effect=install),
                patch.object(installer, "_verify_stdio"),
            ):
                self.write_distribution(version=installed)
                self.write_completed_state()
                with (
                    # Files go first: the interrupt arrives at the first emptied directory.
                    patch("os.rmdir", side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.run_main(command, *arguments)
                installs.clear()

                code, output, error = self.run_main("run", *arguments, "--non-interactive")

                self.assertEqual((code, error), (0, ""))
                self.assertEqual(json.loads(output)["failed"], [])
                self.assertEqual(len(installs), 3)

    def test_marker_inspection_error_keeps_a_failed_install_failed(self):
        self.write_distribution()
        installer_state.write_state(
            self.data_dir,
            installer_state.InstallationState(
                2,
                "local",
                ("server",),
                (
                    installer_state.StepOutcome("check_prerequisites", "completed"),
                    installer_state.StepOutcome("install", "failed"),
                ),
            ),
        )
        marker = self.data_dir / "venv/.installer-incomplete"
        original_stat = os.stat
        marker_stat_reached = False

        def stat(path, *args, **kwargs):
            nonlocal marker_stat_reached
            if Path(path) == marker:
                marker_stat_reached = True
                raise OSError(errno.EIO, "marker storage unavailable")
            return original_stat(path, *args, **kwargs)

        with (
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.os, "stat", side_effect=stat),
        ):
            code, output, error = self.run_main(
                "status", "--target", "local", "--data-dir", str(self.data_dir)
            )

        self.assertTrue(marker_stat_reached)
        self.assertEqual((code, error), (1, ""))
        self.assertEqual(json.loads(output)["failed"], ["install"])

    def test_unproven_install_identity_returns_boolean_false(self):
        self.write_distribution()
        with patch.object(installer, "_release_identity", return_value=None):
            without_release = installer.LocalActions(
                self.data_dir,
                transport="stdio",
                profile="unified",
            )
        self.assertIs(without_release.verify("install"), False)

        actions = installer.LocalActions(
            self.data_dir,
            transport="stdio",
            profile="unified",
            release=self.release,
        )
        actions.install_incomplete.touch()
        self.assertIs(actions.verify("install"), False)
        actions.install_incomplete.unlink()
        with patch.object(Path, "stat", side_effect=OSError("marker unavailable")):
            self.assertIs(actions.verify("install"), False)

    def test_mismatched_metadata_after_successful_commands_reports_the_release_hint(self):
        def command(argv, **_kwargs):
            if argv[-1].endswith(f"@{'a' * 40}"):
                self.write_distribution(commit="b" * 40)
            return subprocess.CompletedProcess(argv, 0)

        with (
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.subprocess, "run", side_effect=command),
        ):
            code, output, error = self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["failed"], ["install"])
        self.assertIn("release tag may have moved", error)

    def test_install_command_keeps_child_diagnostics_out_of_json_stdout(self):
        completed = subprocess.CompletedProcess(["python"], 7)
        with patch.object(installer.subprocess, "run", return_value=completed) as run:
            result = installer._run_command(["python", "-m", "pip"])

        self.assertEqual(result, 7)
        self.assertIs(run.call_args.kwargs.get("stdout"), sys.stderr)
        self.assertFalse(run.call_args.kwargs["check"])

    def test_install_refuses_a_running_owned_server_before_deleting_the_venv(self):
        venv = self.data_dir / "venv"
        venv.mkdir()
        (venv / ".installer-owned").touch()
        (venv / "preserve").write_text("old installation")
        actions = installer.LocalActions(
            self.data_dir, transport="http", profile="unified", release=self.release
        )
        with patch.object(installer, "_owned_process", return_value=4321):
            missing = actions.missing_inputs("install")

        self.assertEqual(missing, ("Stop the owned HTTP server before reinstalling.",))
        self.assertEqual((venv / "preserve").read_text(), "old installation")

    def test_install_refuses_to_delete_the_environment_running_the_installer(self):
        actions = installer.LocalActions(
            self.data_dir, transport="stdio", profile="unified", release=self.release
        )
        with patch.object(installer.sys, "prefix", str(actions.venv)):
            missing = actions.missing_inputs("install")

        self.assertEqual(missing, ("Run the installer outside the owned server environment.",))

    def test_install_refuses_to_delete_a_nested_bootstrap_environment(self):
        venv = self.data_dir / "venv"
        bootstrap = venv / "bootstrap"
        interpreter = bootstrap / "bin" / "python"
        interpreter.parent.mkdir(parents=True)
        interpreter.write_text("running bootstrap", encoding="utf-8")
        (venv / ".installer-owned").touch()

        with (
            patch.object(installer.sys, "prefix", str(bootstrap)),
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(
                installer.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["python"], 1),
            ) as run,
        ):
            code, output, error = self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

        self.assertTrue(interpreter.is_file(), "installer deleted its running bootstrap")
        self.assertEqual((code, error), (1, ""))
        self.assertEqual(json.loads(output)["blocked"][0]["step"], "install")
        run.assert_not_called()

    def test_abbreviated_hex_bootstrap_commit_blocks_before_installation(self):
        self.identity.stop()
        self.addCleanup(self.identity.start)

        class Distribution:
            version = "0.21.0"

            @staticmethod
            def read_text(name):
                if name != "direct_url.json":
                    return None
                return json.dumps(
                    {
                        "url": installer.REPOSITORY_URL,
                        "vcs_info": {"vcs": "git", "commit_id": "abcdef1"},
                    }
                )

        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(
                installer.importlib.metadata,
                "distribution",
                return_value=Distribution(),
            ),
            patch.object(installer, "SERVER_REQUIREMENTS", self.release.requirements),
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(installer.subprocess, "run") as run,
        ):
            code, output, error = self.run_main(
                "run", "--target", "local", "--data-dir", str(self.data_dir), "--non-interactive"
            )

        self.assertEqual((code, error), (1, ""))
        self.assertFalse((self.data_dir / "venv").exists())
        self.assertEqual(json.loads(output)["blocked"][0]["step"], "install")
        run.assert_not_called()

    def test_bootstrap_identity_requires_canonical_git_commit_and_a_hashed_lock(self):
        requirements = self.data_dir / "server-requirements.txt"
        self.identity.stop()
        self.addCleanup(self.identity.start)

        class Distribution:
            def __init__(self, direct, version="0.21.0"):
                self.direct = direct
                self.version = version

            def read_text(self, name):
                return json.dumps(self.direct) if name == "direct_url.json" else None

        valid = {
            "url": "https://github.com/CBIIT/nci-si-mcp",
            "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
        }
        invalid = (
            None,
            {**valid, "url": "https://example.org/fork"},
            {**valid, "vcs_info": {"vcs": "hg", "commit_id": "a" * 40}},
            {**valid, "vcs_info": []},
            {**valid, "vcs_info": {"vcs": "git", "commit_id": 1}},
        )
        requirements.write_text(f"demo==1 \\\n+    --hash=sha256:{'b' * 64}\n")
        for direct in invalid:
            with (
                self.subTest(direct=direct),
                patch.object(installer, "__version__", "0.21.0"),
                patch.object(installer, "SERVER_REQUIREMENTS", requirements),
                patch.object(
                    installer.importlib.metadata,
                    "distribution",
                    return_value=Distribution(direct),
                ),
            ):
                self.assertIsNone(installer._release_identity())

        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "SERVER_REQUIREMENTS", requirements),
            patch.object(
                installer.importlib.metadata, "distribution", return_value=Distribution(valid)
            ),
        ):
            self.assertEqual(
                installer._release_identity(),
                installer.ReleaseIdentity(
                    "0.21.0", "a" * 40, requirements, self.terminology_commit
                ),
            )

        with patch.object(installer, "__version__", "0.21.1.dev1"):
            self.assertIsNone(installer._release_identity())
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(
                installer.importlib.metadata,
                "distribution",
                return_value=Distribution(valid, "0.20.0"),
            ),
        ):
            self.assertIsNone(installer._release_identity())

        class MalformedDistribution(Distribution):
            def read_text(self, name):
                return "{" if name == "direct_url.json" else None

        malformed = MalformedDistribution(valid)
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer.importlib.metadata, "distribution", return_value=malformed),
        ):
            self.assertIsNone(installer._release_identity())

        requirements.write_bytes(b"\xff")
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "SERVER_REQUIREMENTS", requirements),
            patch.object(
                installer.importlib.metadata,
                "distribution",
                return_value=Distribution(valid),
            ),
        ):
            self.assertIsNone(installer._release_identity())

        requirements.write_text("demo==1\n")
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "SERVER_REQUIREMENTS", requirements),
            patch.object(
                installer.importlib.metadata,
                "distribution",
                return_value=Distribution(valid),
            ),
        ):
            self.assertIsNone(installer._release_identity())

    def test_configuration_preserves_profile_and_keeps_each_transport_local(self):
        cases = {
            "stdio": {
                "NCI_SIP_DATA_DIR": str(self.data_dir / "server-data"),
                "NCI_SIP_PROFILE": "cadsr",
                "NCI_SIP_TRANSPORT": "stdio",
            },
            "http": {
                "NCI_SIP_DATA_DIR": str(self.data_dir / "server-data"),
                "NCI_SIP_PROFILE": "cadsr",
                "NCI_SIP_TRANSPORT": "streamable-http",
                "NCI_SIP_HTTP_HOST": "127.0.0.1",
                "NCI_SIP_HTTP_PORT": "8000",
                "NCI_SIP_HTTP_AUTH_MODE": "trusted-local",
                "NCI_SIP_HTTP_REQUIRE_INDEX": "0",
            },
        }
        for transport, expected in cases.items():
            with self.subTest(transport=transport):
                self.write_distribution()
                actions = installer.LocalActions(
                    self.data_dir, transport=transport, profile="cadsr"
                )
                actions.apply("configure")
                configuration = json.loads(
                    (self.data_dir / "runtime" / "server.json").read_text(encoding="utf-8")
                )
                self.assertEqual(configuration, expected)

    def test_configuration_creates_the_runtime_directory_private(self):
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        previous = os.umask(0o022)
        try:
            actions.apply("configure")
        finally:
            os.umask(previous)

        self.assertEqual(self.data_dir.joinpath("runtime").stat().st_mode & 0o777, 0o700)

        self.data_dir.joinpath("runtime").chmod(0o755)
        self.assertFalse(actions.verify("configure"))
        path = self.data_dir / "not-a-directory"
        path.write_text("content", encoding="utf-8")
        path.chmod(0o700)
        self.assertIs(installer._private_directory(path), False)

        with patch.object(Path, "is_dir", side_effect=OSError("unreadable")):
            self.assertIs(installer._private_directory(path), False)

        root = self.data_dir / "nested" / "new-private-directory"
        previous = os.umask(0)
        try:
            with (
                patch.object(Path, "chmod", side_effect=OSError("read only")),
                self.assertRaisesRegex(OSError, "read only"),
            ):
                installer._claim_child(root, mode=0o700)
        finally:
            os.umask(previous)
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)

    def test_state_identity_includes_transport_and_profile(self):
        state = cast("Any", installer_state.InstallationState)(
            2, "local", ("server",), (), transport="http", profile="evs"
        )
        installer_state.write_state(self.data_dir, state)

        self.assertEqual(
            cast("Any", installer_state.read_state)(
                self.data_dir, "local", ("server",), transport="http", profile="evs"
            ),
            state,
        )
        with self.assertRaisesRegex(installer_state.InstallerStateError, "another selection"):
            cast("Any", installer_state.read_state)(
                self.data_dir, "local", ("server",), transport="stdio", profile="evs"
            )

    def test_stdio_start_emits_the_configured_client_command(self):
        self.write_distribution()
        self.write_completed_state(profile="cadsr")
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="cadsr")
        actions.apply("configure")

        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_verify_stdio", return_value=None),
        ):
            code, output, error = self.run_main(
                "start",
                "--target",
                "local",
                "--transport",
                "stdio",
                "--profile",
                "cadsr",
                "--data-dir",
                str(self.data_dir),
            )

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(
            json.loads(output),
            {
                "command": str(self.data_dir / "venv" / "bin" / "nci-sip-mcp"),
                "args": ["serve"],
                "env": {
                    "NCI_SIP_DATA_DIR": str(self.data_dir / "server-data"),
                    "NCI_SIP_PROFILE": "cadsr",
                    "NCI_SIP_TRANSPORT": "stdio",
                },
            },
        )

    def test_start_refuses_an_incomplete_installation(self):
        installer_state.write_state(
            self.data_dir, installer_state.InstallationState(2, "local", ("server",), ())
        )
        code, output, error = self.run_main(
            "start", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("complete `run`", error)

    def test_start_refuses_truncated_runtime_configuration_without_rewriting_it(self):
        self.write_distribution()
        self.write_completed_state()
        installer.LocalActions(self.data_dir, transport="stdio", profile="unified").apply(
            "configure"
        )
        configuration = self.data_dir / "runtime" / "server.json"
        truncated = b'{"NCI_SIP_PROFILE":'
        configuration.write_bytes(truncated)

        with patch.object(installer, "__version__", "0.21.0"):
            result = self.run_main("start", "--target", "local", "--data-dir", str(self.data_dir))

        self.assertEqual(result, (2, "", "Installation is stale; complete `run` before `start`.\n"))
        self.assertEqual(configuration.read_bytes(), truncated)

    def test_start_refuses_partial_and_stale_completed_installations(self):
        cases = (
            (("check_prerequisites", "install"), "incomplete"),
            (("check_prerequisites", "install", "configure", "verify"), "stale"),
        )
        for steps, message in cases:
            with self.subTest(steps=steps), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                installer_state.write_state(
                    root,
                    installer_state.InstallationState(
                        2,
                        "local",
                        ("server",),
                        tuple(installer_state.StepOutcome(step, "completed") for step in steps),
                    ),
                )
                code, output, error = self.run_main(
                    "start", "--target", "local", "--data-dir", str(root)
                )
            self.assertEqual((code, output), (2, ""))
            self.assertIn(message, error.lower())

    def test_start_refuses_each_independent_failed_precondition(self):
        self.write_distribution()
        self.write_completed_state()
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        actions.apply("configure")
        for failed in ("install", "configure", "verify"):
            with (
                self.subTest(failed=failed),
                patch.object(
                    installer.LocalActions,
                    "verify",
                    autospec=True,
                    side_effect=lambda _self, step, failed=failed: step != failed,
                ),
            ):
                code, output, error = self.run_main(
                    "start", "--target", "local", "--data-dir", str(self.data_dir)
                )
            self.assertEqual((code, output), (2, ""))
            self.assertIn("stale", error)
        for status in ("failed", "blocked"):
            outcomes = tuple(
                installer_state.StepOutcome(
                    step,
                    status if step == "verify" else "completed",
                    ("fix",) if status == "blocked" and step == "verify" else (),
                )
                for step in ("check_prerequisites", "install", "configure", "verify")
            )
            installer_state.write_state(
                self.data_dir,
                installer_state.InstallationState(2, "local", ("server",), outcomes),
            )
            code, output, error = self.run_main(
                "start", "--target", "local", "--data-dir", str(self.data_dir)
            )
            self.assertEqual((code, output), (2, ""))
            self.assertIn("incomplete", error)

    def test_installed_version_and_commit_must_match_the_bootstrap_identity(self):
        self.assertTrue(installer.RELEASE_VERSION.pattern.endswith(r"\Z"))
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        for version, commit in (("0.21.0.dev1", "a" * 40), ("0.21.0", "b" * 40)):
            with self.subTest(version=version, commit=commit):
                self.write_distribution(version, revision="any-tag", commit=commit)
                self.assertFalse(actions.verify("install"))
                shutil.rmtree(self.data_dir / "venv")

    def test_release_metadata_requires_one_distribution_and_a_commit_id(self):
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        self.write_distribution()
        direct = next(
            (self.data_dir / "venv").glob("lib/python*/site-packages/nci_sip_mcp-*/direct_url.json")
        )
        direct.write_text('{"vcs_info":{}}')
        with patch.object(installer, "__version__", "0.21.0"):
            self.assertFalse(actions.verify("install"))
        shutil.rmtree(self.data_dir / "venv")

        self.write_distribution()
        record = self.data_dir / "venv/lib/python3.14/site-packages/nci_sip_mcp-0.21.0.dist-info"
        (record / "METADATA").write_text("Metadata-Version: 2.4\nName: nci-sip-mcp\n")
        self.assertIsNone(installer._installed_release(self.data_dir / "venv"))
        (record / "METADATA").write_text(
            "Metadata-Version: 2.4\nName: nci-sip-mcp\nVersion: 0.21.0\n"
        )
        (record / "direct_url.json").write_text('{"vcs_info":{"commit_id":1}}')
        self.assertIsNone(installer._installed_release(self.data_dir / "venv"))
        invalid_sources = (
            {
                "url": "https://example.org/fork",
                "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
            },
            {
                "url": installer.REPOSITORY_URL,
                "vcs_info": {"vcs": "hg", "commit_id": "a" * 40},
            },
        )
        for source in invalid_sources:
            with self.subTest(source=source):
                (record / "direct_url.json").write_text(json.dumps(source))
                self.assertIsNone(installer._installed_release(self.data_dir / "venv"))
        shutil.rmtree(self.data_dir / "venv")

        self.write_distribution()
        original = self.data_dir / "venv/lib/python3.14/site-packages/nci_sip_mcp-0.21.0.dist-info"
        duplicate = (
            self.data_dir / "venv/lib/python3.14/site-packages/nci_sip_mcp-duplicate.dist-info"
        )
        duplicate.mkdir()
        for name in ("METADATA", "direct_url.json"):
            shutil.copy2(original / name, duplicate / name)
        with patch.object(installer, "__version__", "0.21.0"):
            self.assertFalse(actions.verify("install"))

    def test_configuration_verifier_requires_the_exact_typed_record(self):
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        actions.apply("configure")
        (self.data_dir / "runtime/server.json").write_text("{}")
        self.assertFalse(actions.verify("configure"))
        (self.data_dir / "runtime/server.json").write_text('{"valid":"x","invalid":1}')
        self.assertIsNone(installer._configuration(self.data_dir))

    def test_stdio_verification_honors_results_environment_and_process_options(self):
        environment = {"NCI_SIP_PROFILE": "cadsr"}
        for status in (0, 1):
            with (
                self.subTest(status=status),
                patch.dict(
                    installer.os.environ, {"PATH": "/bin", "HOME": "/home/test"}, clear=True
                ),
                patch.object(
                    installer.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess([], status),
                ) as run,
            ):
                if status:
                    with self.assertRaisesRegex(installer.InstallerStateError, "server.log"):
                        installer._verify_stdio(Path("/venv/python"), self.data_dir, environment)
                else:
                    installer._verify_stdio(Path("/venv/python"), self.data_dir, environment)
                self.assertEqual(
                    run.call_args.kwargs["env"],
                    {"PATH": "/bin", "HOME": "/home/test", **environment},
                )
                self.assertEqual(run.call_args.kwargs["timeout"], 30)
                self.assertFalse(run.call_args.kwargs["check"])
                self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
                self.assertEqual(
                    Path(run.call_args.kwargs["stderr"].name), self.data_dir / "server.log"
                )

    def test_http_readiness_requires_status_200(self):
        response = MagicMock()
        response.__enter__.return_value = response
        for status, expected in ((200, True), (201, False)):
            response.status = status
            with patch.object(installer._DIRECT, "open", return_value=response):
                self.assertEqual(installer._ready(), expected)

    def test_stdio_verifier_initializes_real_server_through_real_sdk(self):
        environment = {
            "NCI_SIP_DATA_DIR": str(self.data_dir / "server-data"),
            "NCI_SIP_PROFILE": "unified",
            "NCI_SIP_TRANSPORT": "stdio",
        }
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        installer._verify_stdio(Path(sys.executable), runtime, environment)
        self.assertEqual((runtime / "server.log").read_text(encoding="utf-8"), "")

    def test_stdio_verifier_passes_configured_data_directory_to_real_server(self):
        data_path = self.data_dir / "not-a-directory"
        data_path.write_text("occupied", encoding="utf-8")
        environment = {
            "NCI_SIP_DATA_DIR": str(data_path),
            "NCI_SIP_PROFILE": "unified",
            "NCI_SIP_TRANSPORT": "stdio",
        }
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        with self.assertRaisesRegex(installer.InstallerStateError, "server.log"):
            installer._verify_stdio(Path(sys.executable), runtime, environment)
        self.assertIn(str(data_path), (runtime / "server.log").read_text(encoding="utf-8"))

    def test_stdio_verifier_appends_real_child_error_to_owned_log(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        log = runtime / "server.log"
        log.write_text("earlier HTTP diagnostic\n", encoding="utf-8")
        environment = {
            "NCI_SIP_DATA_DIR": str(self.data_dir / "server-data"),
            "NCI_SIP_PROFILE": "invalid-profile",
            "NCI_SIP_TRANSPORT": "stdio",
        }
        with self.assertRaisesRegex(installer.InstallerStateError, "server.log"):
            installer._verify_stdio(Path(sys.executable), runtime, environment)
        contents = log.read_text(encoding="utf-8")
        self.assertTrue(contents.startswith("earlier HTTP diagnostic\n"))
        self.assertIn("NCI_SIP_PROFILE", contents)

    def test_stdio_execution_failures_report_the_owned_log_without_a_traceback(self):
        self.write_distribution()
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        actions.apply("configure")
        installer_state.write_state(
            self.data_dir,
            installer_state.InstallationState(
                2,
                "local",
                ("server",),
                tuple(
                    installer_state.StepOutcome(step, "completed")
                    for step in ("check_prerequisites", "install", "configure")
                ),
            ),
        )
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "local_prerequisites", side_effect=self.passed_prerequisite),
            patch.object(
                installer.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["verify"], 30),
            ),
        ):
            code, output, error = self.run_main(
                "run",
                "--target",
                "local",
                "--data-dir",
                str(self.data_dir),
                "--non-interactive",
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("timed out", error)
        self.assertIn(str(self.data_dir / "runtime/server.log"), error)
        self.assertNotIn("Traceback", error)

    def test_stdio_timeout_has_exact_guidance_without_an_exception_cause(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        with (
            patch.object(
                installer.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["verify"], 30),
            ),
            self.assertRaises(installer.InstallerStateError) as caught,
        ):
            installer._verify_stdio(Path(sys.executable), runtime, {})
        self.assertEqual(
            str(caught.exception),
            f"Installed stdio server verification timed out; inspect {runtime / 'server.log'}.",
        )
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_stdio_missing_interpreter_reports_the_launch_cause(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        missing = self.data_dir / "missing-python"
        with self.assertRaisesRegex(
            installer.InstallerStateError,
            r"could not launch: \[Errno 2\] No such file or directory",
        ):
            installer._verify_stdio(missing, runtime, {})

    def test_stdio_log_open_failure_names_the_unavailable_log_and_cause(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        with (
            patch.object(Path, "open", side_effect=PermissionError("read only")),
            self.assertRaisesRegex(
                installer.InstallerStateError,
                r"Cannot open stdio verification log .*server\.log: read only",
            ),
        ):
            installer._verify_stdio(Path(sys.executable), runtime, {})

    def test_stdio_verify_requires_install_and_configuration(self):
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        for failed in ("install", "configure"):
            with (
                self.subTest(failed=failed),
                patch.object(
                    installer.LocalActions,
                    "verify",
                    autospec=True,
                    side_effect=lambda _self, step, failed=failed: step != failed,
                ),
                patch.object(installer, "_verify_stdio", return_value=None),
            ):
                self.assertFalse(actions._verify_server())

    def test_http_start_refuses_an_unowned_port_and_an_unready_owned_server(self):
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        with (
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=False),
            self.assertRaisesRegex(installer.InstallerStateError, "held by an unowned"),
        ):
            installer._start_http(actions)
        with (
            patch.object(installer, "_owned_process", return_value=42),
            patch.object(installer, "_ready", return_value=False),
            self.assertRaisesRegex(installer.InstallerStateError, "not ready"),
        ):
            installer._start_http(actions)

    def test_http_stop_without_an_owned_process_reports_stopped(self):
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        with patch.object(installer, "_owned_process", return_value=None):
            self.assertEqual(installer._stop_http(actions), {"status": "stopped"})

    def test_http_verification_refuses_an_owned_but_unready_server(self):
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        with (
            patch.object(installer, "_owned_process", return_value=42),
            patch.object(installer, "_ready", return_value=False),
        ):
            self.assertFalse(
                installer._verify_http(actions.python, actions.runtime, actions.environment())
            )

    def test_stdio_stop_is_refused_by_the_cli(self):
        self.write_completed_state()
        code, output, error = self.run_main(
            "stop", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("no process to stop", error)

    def test_lifecycle_refuses_semantically_invalid_outcomes(self):
        path = self.data_dir / "installer-state.json"
        self.data_dir.mkdir(exist_ok=True)
        path.write_text(
            '{"version":2,"target":"local","components":["server"],'
            '"transport":"stdio","profile":"unified",'
            '"outcomes":[{"step":"unknown","status":"completed"}]}\n'
        )
        code, output, error = self.run_main(
            "start", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("malformed", error)

    def test_stop_waits_out_a_call_at_the_deadline_and_reports_a_forced_end(self):
        self.write_completed_state(transport="http")
        # docs/installer-targets.md: allow a 50-second call and escalate within 60 seconds.
        call_deadline, grace_limit = 50, 60
        for ends_after, sent, reported in (
            (call_deadline, [signal.SIGTERM], {}),
            (float("inf"), [signal.SIGTERM, signal.SIGKILL], {"forced": True}),
        ):
            elapsed, signals = [0.0], []

            def sleep(seconds, elapsed=elapsed):
                elapsed[0] += seconds

            def kill(pid, number, elapsed=elapsed, signals=signals, ends_after=ends_after):
                self.assertEqual(pid, 42)
                self.assertIsInstance(number, int)
                if number:
                    signals.append((number, elapsed[0]))
                elif elapsed[0] >= ends_after or signals[-1][0] == signal.SIGKILL:
                    raise ProcessLookupError

            with (
                self.subTest(ends_after=ends_after),
                patch.object(installer, "_owned_process", return_value=42),
                patch.object(installer.os, "kill", kill),
                patch.object(installer.time, "sleep", sleep),
            ):
                code, output, error = self.run_main(
                    "stop",
                    "--target",
                    "local",
                    "--transport",
                    "http",
                    "--data-dir",
                    str(self.data_dir),
                )
            self.assertEqual(
                (code, json.loads(output), error), (0, {"status": "stopped"} | reported, "")
            )
            self.assertEqual([number for number, _ in signals], sent)
            if reported:
                force_time = signals[-1][1]
                self.assertGreaterEqual(force_time, call_deadline)
                self.assertLessEqual(force_time, grace_limit)

    def test_stop_escalates_and_never_reports_a_live_process_stopped(self):
        with (
            patch.object(installer.os, "kill") as kill,
            patch.object(installer.time, "sleep"),
            self.assertRaisesRegex(installer.InstallerStateError, "Cannot stop"),
        ):
            installer._wait_for_pid(42)
        self.assertIn(call(42, installer.signal.SIGKILL), kill.mock_calls)
        self.assertNotEqual(kill.mock_calls[-1], call(42, installer.signal.SIGTERM))

    def test_process_identity_comparison_and_absence_checks_are_safe(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        record = runtime / "server-process.json"
        record.write_text(json.dumps({"pid": 42, "identity": "Mon Jan 1 00:00:00 2026"}))
        seen = subprocess.CompletedProcess([], 0, stdout="Tue Jan 2 00:00:00 2026")
        with (
            patch.object(installer.subprocess, "run", return_value=seen),
            self.assertRaisesRegex(installer.InstallerStateError, "ownership"),
        ):
            installer._owned_process(runtime)
        record.write_text(json.dumps({"pid": 42, "identity": "same identity"}))
        missing = subprocess.CompletedProcess([], 1, stdout="")
        with (
            patch.object(installer.subprocess, "run", return_value=missing),
            patch.object(installer.os, "kill", side_effect=PermissionError) as kill,
            self.assertRaisesRegex(installer.InstallerStateError, "ownership"),
        ):
            installer._owned_process(runtime)
        kill.assert_called_once_with(42, 0)
        self.assertTrue(record.exists())
        self.assertEqual(installer._normalized_identity(" Mon  Jan  1 "), "Mon Jan 1")

    def test_unverifiable_process_ownership_blocks_stop_and_uninstall(self):
        self.write_completed_state(transport="http")
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        (runtime / "server-process.json").write_text(
            '{"pid":4321,"token":"owned"}\n', encoding="utf-8"
        )
        observed = subprocess.CompletedProcess(["ps"], 0, stdout="other process")
        with patch.object(installer.subprocess, "run", return_value=observed):
            stopped = self.run_main(
                "stop", "--target", "local", "--transport", "http", "--data-dir", str(self.data_dir)
            )
            removed = self.run_main(
                "uninstall",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )
        self.assertEqual(stopped[0], 2)
        self.assertEqual(removed[0], 2)
        self.assertIn("ownership", stopped[2])
        self.assertTrue((self.data_dir / "installer-state.json").is_file())

    def test_dead_record_is_removed_but_weak_ownership_records_fail_closed(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        record = runtime / "server-process.json"
        identity = "Sun Oct 18 19:59:57 2026 /owned/server"
        record.write_text(json.dumps({"pid": 4321, "identity": identity}) + "\n")
        dead = subprocess.CompletedProcess(["ps"], 1, stdout="")
        # No process answers to the pid: patched, so the result cannot depend on the host's pids.
        with (
            patch.object(installer.subprocess, "run", return_value=dead),
            patch.object(installer.os, "kill", side_effect=ProcessLookupError),
        ):
            self.assertIsNone(installer._owned_process(runtime))  # pyright: ignore[reportPrivateUsage]
        self.assertFalse(record.exists())
        for value in ({"pid": True, "identity": identity}, {"pid": 2, "identity": ""}):
            record.write_text(json.dumps(value))
            with self.assertRaisesRegex(installer.InstallerStateError, "ownership"):
                installer._owned_process(runtime)  # pyright: ignore[reportPrivateUsage]

    def test_supported_platform_observes_a_real_owned_process(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            identity = installer._process_identity(process.pid)  # pyright: ignore[reportPrivateUsage]
            installer._write_process_record(runtime, process.pid, identity)  # pyright: ignore[reportPrivateUsage]
            self.assertEqual(installer._owned_process(runtime), process.pid)  # pyright: ignore[reportPrivateUsage]
        finally:
            process.terminate()
            process.wait(timeout=30)

    def test_a_change_of_time_zone_or_language_keeps_the_owned_process(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(process.wait, timeout=30)
        self.addCleanup(process.terminate)
        with patch.dict(os.environ, {"TZ": "America/New_York", "LC_ALL": "C"}):
            identity = installer._process_identity(process.pid)  # pyright: ignore[reportPrivateUsage]
            installer._write_process_record(runtime, process.pid, identity)  # pyright: ignore[reportPrivateUsage]
        for changed in ({"TZ": "Asia/Tokyo"}, {"LC_ALL": "de_DE.UTF-8"}):
            with self.subTest(changed=changed), patch.dict(os.environ, changed):
                self.assertEqual(installer._owned_process(runtime), process.pid)  # pyright: ignore[reportPrivateUsage]

    def test_a_record_with_local_time_from_an_earlier_installer_stays_owned(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(process.wait, timeout=30)
        self.addCleanup(process.terminate)
        with patch.dict(os.environ, {"TZ": "America/New_York", "LC_ALL": "C"}):
            local = subprocess.run(  # noqa: S603 - the pid of the test's own child
                ["ps", "-p", str(process.pid), "-o", "lstart="],  # noqa: S607 - system ps
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            installer._write_process_record(runtime, process.pid, " ".join(local.split()))  # pyright: ignore[reportPrivateUsage]

            self.assertEqual(installer._owned_process(runtime), process.pid)  # pyright: ignore[reportPrivateUsage]

    def test_http_start_refuses_failed_process_inspection_even_when_it_prints_output(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        installer.LocalActions(self.data_dir, transport="http", profile="unified").apply(
            "configure"
        )
        process = MagicMock(pid=4321)
        failed = subprocess.CompletedProcess(["ps"], 1, stdout="plausible process identity")
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer.subprocess, "run", return_value=failed),
            patch.object(installer.time, "sleep"),
        ):
            code, output, error = self.run_main(
                "start",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("Cannot record server process ownership", error)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=30)
        self.assertFalse((self.data_dir / "runtime/server-process.json").exists())

    def test_http_start_failure_reaps_child_and_removes_record(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        installer.LocalActions(self.data_dir, transport="http", profile="unified").apply(
            "configure"
        )
        process = MagicMock(pid=4321)
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer, "_process_identity", return_value="identity"),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer, "_poll_ready", return_value=False),
        ):
            code, output, error = self.run_main(
                "start",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("did not become ready", error)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=30)
        self.assertFalse((self.data_dir / "runtime" / "server-process.json").exists())

    def test_http_start_refuses_an_exited_child_even_with_a_ready_response(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        installer.LocalActions(self.data_dir, transport="http", profile="unified").apply(
            "configure"
        )
        process = MagicMock(pid=4321)
        process.poll.return_value = 1
        ready = MagicMock(status=200)
        ready.__enter__.return_value = ready
        inspector = subprocess.CompletedProcess(["ps"], 0, stdout="owned identity")
        with (
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer.subprocess, "run", return_value=inspector),
            patch.object(installer._DIRECT, "open", return_value=ready),
        ):
            code, output, error = self.run_main(
                "start",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )

        self.assertEqual((code, output), (2, ""))
        log_path = self.data_dir / "runtime" / "server.log"
        self.assertEqual(error, f"The HTTP server did not become ready; inspect {log_path}.\n")
        self.assertFalse((self.data_dir / "runtime" / "server-process.json").exists())

    def test_http_start_and_stop_manage_only_the_recorded_process(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        process = MagicMock(pid=4321)
        process.poll.return_value = None
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        (self.data_dir / "runtime/server.log").write_text("before\n")
        record = self.data_dir / "runtime/server-process.json"
        start = (
            "start",
            "--target",
            "local",
            "--transport",
            "http",
            "--data-dir",
            str(self.data_dir),
        )
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_owned_process", side_effect=[None, 4321, 4321]),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer, "_process_identity", return_value="identity"),
            patch.object(installer.subprocess, "Popen", return_value=process) as popen,
            patch.object(installer._DIRECT, "open", return_value=response),
            patch.object(installer.os, "kill", side_effect=[None, ProcessLookupError]) as kill,
            patch.dict(installer.os.environ, {"PATH": "/bin", "HOME": "/home/test"}, clear=True),
        ):
            started = self.run_main(*start)
            ownership = record.read_bytes()
            code, output, error = self.run_main(*start)
            self.assertEqual((code, json.loads(output), error), (0, {"status": "running"}, ""))
            self.assertEqual(record.read_bytes(), ownership)
            self.assertEqual(popen.call_count, 1)
            stopped = self.run_main(
                "stop", "--target", "local", "--transport", "http", "--data-dir", str(self.data_dir)
            )

        self.assertEqual(json.loads(started[1]), {"status": "started", "pid": 4321})
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertEqual(popen.call_args.kwargs["env"]["NCI_SIP_HTTP_PORT"], "8000")
        self.assertEqual(popen.call_args.kwargs["env"]["PATH"], "/bin")
        self.assertEqual(
            Path(popen.call_args.kwargs["stderr"].name), self.data_dir / "runtime/server.log"
        )
        kill.assert_any_call(4321, installer.signal.SIGTERM)
        self.assertEqual(json.loads(stopped[1]), {"status": "stopped"})
        self.assertFalse(record.exists())
        self.assertEqual((self.data_dir / "runtime/server.log").read_text(), "before\n")

    def test_second_http_start_appends_to_the_existing_log(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        log = self.data_dir / "runtime/server.log"
        log.write_text("first\n")
        process = MagicMock(pid=42)
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer, "_process_identity", return_value="identity"),
            patch.object(installer, "_write_process_record"),
            patch.object(installer, "_poll_ready", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process) as popen,
        ):
            installer._start_http(actions)
        self.assertEqual(log.read_text(), "first\n")
        self.assertEqual(popen.call_args.kwargs["stderr"].mode, "ab")

    def test_http_start_reaps_child_when_the_ownership_record_cannot_be_written(self):
        self.write_distribution()
        self.write_completed_state(transport="http")
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        process = MagicMock(pid=4321)
        with (
            patch.object(installer, "__version__", "0.21.0"),
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer, "_process_identity", return_value="identity"),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer, "_write_process_record", side_effect=OSError("full")),
        ):
            code, output, error = self.run_main(
                "start",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("full", error)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=30)

    def test_uninstall_refuses_unowned_child_directories_and_symlinks(self):
        for child in ("venv", "server-data", "runtime"):
            for kind in ("directory", "symlink"):
                with (
                    self.subTest(child=child, kind=kind),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    installer_state.write_state(
                        root, installer_state.InstallationState(2, "local", ("server",), ())
                    )
                    outside = root / "outside"
                    outside.mkdir()
                    path = root / child
                    if kind == "directory":
                        path.mkdir()
                    else:
                        (outside / ".installer-owned").touch()
                        path.symlink_to(outside, target_is_directory=True)
                    code, output, error = self.run_main(
                        "uninstall", "--target", "local", "--data-dir", str(root)
                    )
                    self.assertEqual((code, output), (2, ""))
                    self.assertIn("Refusing unowned path", error)
                    self.assertTrue(path.exists())

    def test_claim_refuses_each_existing_unowned_child(self):
        for child, step in (
            ("venv", "install"),
            ("server-data", "configure"),
            ("runtime", "configure"),
        ):
            for kind in ("directory", "symlink"):
                with (
                    self.subTest(child=child, kind=kind),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    outside = root / "outside"
                    outside.mkdir()
                    path = root / child
                    if kind == "directory":
                        path.mkdir()
                    else:
                        (outside / ".installer-owned").touch()
                        path.symlink_to(outside, target_is_directory=True)
                    actions = installer.LocalActions(root, transport="stdio", profile="unified")
                    with self.assertRaisesRegex(installer.InstallerStateError, "unowned"):
                        actions.apply(step)

    def test_uninstall_refuses_malformed_state_before_deleting_children(self):
        self.write_completed_state()
        for child in ("venv", "server-data", "runtime"):
            path = self.data_dir / child
            path.mkdir()
            (path / ".installer-owned").touch()
        state_path = self.data_dir / "installer-state.json"
        state_path.write_text(
            '{"version":2,"target":"local","components":["server"],'
            '"transport":"stdio","profile":"unified",'
            '"outcomes":[{"step":"unknown","status":"completed"}]}\n'
        )
        code, _, error = self.run_main(
            "uninstall", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual(code, 2)
        self.assertIn("malformed", error)
        self.assertTrue(state_path.exists())
        for child in ("venv", "server-data", "runtime"):
            with self.subTest(child=child):
                path = self.data_dir / child
                self.assertTrue(path.is_dir(), path)
                self.assertTrue((path / ".installer-owned").is_file(), path)

    def test_uninstall_removal_failure_reports_the_os_error_and_preserves_state(self):
        self.write_completed_state()
        for child in ("venv", "server-data", "runtime"):
            path = self.data_dir / child
            path.mkdir()
            (path / ".installer-owned").touch()
        state_path = self.data_dir / "installer-state.json"
        self.write_completed_state()
        with patch.object(
            installer.shutil, "rmtree", side_effect=OSError("cannot remove")
        ) as remove:
            code, _, error = self.run_main(
                "uninstall", "--target", "local", "--data-dir", str(self.data_dir)
            )
        self.assertEqual(code, 2)
        self.assertIn("cannot remove", error)
        self.assertTrue(state_path.exists())
        self.assertFalse(remove.call_args.kwargs["ignore_errors"])

    def test_reserved_children_are_not_adopted_or_partially_deleted(self):
        outside = self.data_dir.parent / f"{self.data_dir.name}-outside"
        outside.mkdir()
        self.addCleanup(outside.rmdir)
        (self.data_dir / "runtime").symlink_to(outside, target_is_directory=True)
        actions = installer.LocalActions(self.data_dir, transport="stdio", profile="unified")
        with self.assertRaisesRegex(installer.InstallerStateError, "unowned"):
            actions.apply("configure")
        self.assertEqual(list(outside.iterdir()), [])

        (self.data_dir / "runtime").unlink()
        self.write_completed_state()
        for child in ("venv", "server-data"):
            path = self.data_dir / child
            path.mkdir(exist_ok=True)
            (path / ".installer-owned").touch()
            (path / "keep").touch()
        (self.data_dir / "runtime").symlink_to(outside, target_is_directory=True)
        code, _, _ = self.run_main(
            "uninstall", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual(code, 2)
        self.assertTrue((self.data_dir / "venv" / "keep").exists())

    def test_process_record_syncs_its_directory_and_http_uses_the_owned_log(self):
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        descriptors = []
        real_open = installer.os.open

        def open_path(*args):
            descriptor = real_open(*args)
            descriptors.append(descriptor)
            return descriptor

        with (
            patch.object(installer.os, "open", side_effect=open_path) as opened,
            patch.object(installer.os, "fsync") as fsync,
            patch.object(installer.os, "close", wraps=installer.os.close) as close,
        ):
            installer._write_process_record(runtime, 42, "identity")  # pyright: ignore[reportPrivateUsage]
        self.assertIn(call(runtime, installer.os.O_RDONLY), opened.mock_calls)
        fsync.assert_any_call(descriptors[-1])
        close.assert_called_once_with(descriptors[-1])
        self.assertEqual(installer._server_log(runtime), runtime / "server.log")

    def test_http_verification_cleans_up_a_transient_process_and_blocks_an_unowned_port(self):
        self.write_distribution()
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        process = MagicMock(pid=4321)
        process.poll.return_value = None
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with (
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer._DIRECT, "open", return_value=response),
        ):
            self.assertTrue(actions.verify("verify"))
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=30)
        self.assertFalse((self.data_dir / "runtime" / "server-process.json").exists())

        with patch.object(installer, "_port_available", return_value=False):
            missing = actions.missing_inputs("verify")
        self.assertEqual(missing, ("Free loopback port 8000; an unowned process holds it.",))

    def test_verify_http_appends_diagnostics_and_preserves_inherited_environment(self):
        self.write_distribution()
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        log = self.data_dir / "runtime/server.log"
        log.write_text("before\n")
        process = MagicMock(pid=42)
        process.poll.return_value = None
        with (
            patch.dict(installer.os.environ, {"PATH": "/bin", "HOME": "/home/test"}, clear=True),
            patch.object(installer, "_owned_process", return_value=None),
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process) as popen,
            patch.object(installer, "_poll_ready", return_value=True),
        ):
            self.assertTrue(actions.verify("verify"))
        self.assertEqual(log.read_text(), "before\n")
        self.assertEqual(Path(popen.call_args.kwargs["stderr"].name), log)
        self.assertEqual(popen.call_args.kwargs["env"]["PATH"], "/bin")
        self.assertEqual(popen.call_args.kwargs["env"]["NCI_SIP_HTTP_PORT"], "8000")

    def test_http_verification_pins_port_8000_despite_the_callers_environment(self):
        self.write_distribution()
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        process = MagicMock(pid=4321)
        process.poll.return_value = None
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with (
            patch.dict(installer.os.environ, {"NCI_SIP_HTTP_PORT": "9000"}),
            patch.object(installer, "_port_available", return_value=True) as available,
            patch.object(installer.subprocess, "Popen", return_value=process) as start,
            patch.object(installer._DIRECT, "open", return_value=response) as opened,
        ):
            self.assertTrue(actions.verify("verify"))

        available.assert_called_with(8000)
        self.assertEqual(start.call_args.kwargs["env"]["NCI_SIP_HTTP_PORT"], "8000")
        opened.assert_called_with("http://127.0.0.1:8000/ready", timeout=5)

    def test_port_probe_requires_address_reuse_and_rejects_an_owned_listener(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            with socket.create_connection(("127.0.0.1", port)) as client:
                accepted, _ = listener.accept()
                accepted.close()
                self.assertEqual(client.recv(1), b"")
            self.assertFalse(installer._port_available(port))
        observed = []

        class ObservedSocket(socket.socket):
            def bind(self, address):
                # Inspect the actual kernel option before the real bind, with no released port.
                enabled = bool(self.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR))
                observed.append((enabled, address))
                return super().bind(address)

        with patch.object(installer.socket, "socket", ObservedSocket):
            self.assertTrue(installer._port_available(0))
        self.assertEqual(observed, [(True, ("127.0.0.1", 0))])

    def test_port_probe_sees_a_foreign_listener_on_all_addresses(self):
        for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):  # noqa: S104
            with self.subTest(address=address), socket.socket(family) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                listener.bind((address, 0))
                listener.listen()
                self.assertFalse(installer._port_available(listener.getsockname()[1]))

    def test_http_verification_kills_a_transient_process_that_ignores_sigterm(self):
        self.write_distribution()
        actions = installer.LocalActions(self.data_dir, transport="http", profile="unified")
        actions.apply("configure")
        process = MagicMock(pid=4321)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired(["server"], 30), 0]
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with (
            patch.object(installer, "_port_available", return_value=True),
            patch.object(installer.subprocess, "Popen", return_value=process),
            patch.object(installer._DIRECT, "open", return_value=response),
        ):
            self.assertTrue(actions.verify("verify"))

        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_count, 2)
        self.assertFalse((self.data_dir / "runtime" / "server-process.json").exists())

    def installer_that_verifies(self, listener, preparation=""):
        """The real CLI in a process of its own, about to start a server that never gets ready."""
        self.write_distribution()
        self.write_completed_state(transport="http")
        installer.LocalActions(self.data_dir, transport="http", profile="unified").apply(
            "configure"
        )
        server = self.data_dir / "venv/bin/nci-sip-mcp"
        # Never ready. The connection stays open for as long as this process lives.
        server.write_text(
            f"#!{sys.executable}\n"
            "import os, socket, time\n"
            f"held = socket.create_connection({listener.getsockname()!r})\n"
            "held.sendall(b'%d\\n' % os.getpid())\n"
            "time.sleep(60)\n"
        )
        server.chmod(0o755)
        program = (
            "import sys\n"
            "from pathlib import Path\n"
            "from nci_sip_mcp import installer\n"
            "installer._release_identity = lambda: installer.ReleaseIdentity(\n"
            "    '0.21.0', 'a' * 40, Path(), installer.terminology_pin.read_commit())\n"
            "installer.local_prerequisites = lambda: ()\n"
            "installer.HTTP_PORT = 0\n"  # no server can answer there
            f"{preparation}\n"
            "raise SystemExit(installer.main(sys.argv[1:]))\n"
        )
        arguments = ("run", "--target", "local", "--transport", "http", "--non-interactive")
        process = subprocess.Popen(  # noqa: S603 - the installer itself, fixed arguments
            [sys.executable, "-c", program, *arguments, "--data-dir", str(self.data_dir)],
            stdout=subprocess.PIPE,
        )
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, timeout=30)
        self.addCleanup(process.kill)
        return process

    def test_sigterm_during_http_verification_stops_the_transient_server(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        listener.settimeout(30)
        process = self.installer_that_verifies(listener)
        held, _ = listener.accept()
        with held, held.makefile() as lines:
            pid = int(lines.readline())
            process.terminate()
            code = process.wait(timeout=30)
            ended, _, _ = select.select([held], [], [], 5)
            if not ended:
                os.kill(pid, signal.SIGKILL)
        self.assertTrue(ended, "the transient server is still running")
        self.assertEqual(code, 128 + signal.SIGTERM)

    def test_sigterm_beside_the_verification_stops_the_transient_server_too(self):
        interrupted = {
            "while it is being started": (
                "    def __init__(self, *arguments, **options):\n"
                "        super().__init__(*arguments, **options)\n"
                "        print(self.pid, flush=True)\n"
                "        os.kill(os.getpid(), signal.SIGTERM)\n"
            ),
            "while it is being stopped": (
                "    def terminate(self):\n"
                "        print(self.pid, flush=True)\n"
                "        os.kill(os.getpid(), signal.SIGTERM)\n"
                "        super().terminate()\n"
                "installer._poll_ready = lambda process: None\n"
            ),
        }
        for moment, method in interrupted.items():
            with self.subTest(moment=moment):
                listener = socket.create_server(("127.0.0.1", 0))
                self.addCleanup(listener.close)
                process = self.installer_that_verifies(
                    listener,
                    "import os, signal, subprocess\n"
                    f"class Interrupted(subprocess.Popen):\n{method}"
                    "installer.subprocess.Popen = Interrupted",
                )
                pid = int(process.stdout.readline())
                self.assertEqual(process.wait(timeout=60), 128 + signal.SIGTERM)
                with self.assertRaises(ProcessLookupError, msg="the server is still running"):
                    os.kill(pid, signal.SIGKILL)

    def test_uninstall_removes_only_owned_children_and_then_the_state(self):
        outside = self.data_dir / "unowned"
        outside.write_text("keep", encoding="utf-8")
        for child in ("venv", "server-data", "runtime"):
            path = self.data_dir / child
            path.mkdir()
            (path / ".installer-owned").touch()
            (path / "owned").write_text("x", encoding="utf-8")
        installer_state.write_state(
            self.data_dir, installer_state.InstallationState(2, "local", ("server",), ())
        )

        code, output, error = self.run_main(
            "uninstall", "--target", "local", "--data-dir", str(self.data_dir)
        )

        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output), {"status": "uninstalled"})
        self.assertTrue(outside.is_file())
        self.assertFalse((self.data_dir / "installer-state.json").exists())
        for child in ("venv", "server-data", "runtime"):
            self.assertFalse((self.data_dir / child).exists())

        code, output, error = self.run_main(
            "status", "--target", "local", "--data-dir", str(self.data_dir)
        )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("no installation recorded", error)

    def test_uninstall_refuses_a_running_owned_server_and_preserves_state(self):
        installer_state.write_state(
            self.data_dir,
            installer_state.InstallationState(2, "local", ("server",), (), transport="http"),
        )
        runtime = self.data_dir / "runtime"
        runtime.mkdir()
        (runtime / ".installer-owned").touch()
        (runtime / "server-process.json").write_text(
            '{"pid":4321,"token":"owned-token"}\n', encoding="utf-8"
        )

        with patch.object(installer, "_owned_process", return_value=4321):
            code, output, error = self.run_main(
                "uninstall",
                "--target",
                "local",
                "--transport",
                "http",
                "--data-dir",
                str(self.data_dir),
            )

        self.assertEqual((code, output), (1, ""))
        self.assertIn("BLOCKED", error)
        self.assertIn("stop", error)
        self.assertTrue((self.data_dir / "installer-state.json").is_file())


class ProxiedReadinessTest(ServerTestCase):
    def test_readiness_reaches_the_local_server_despite_a_configured_proxy(self):
        server = self.serve()
        with (
            closed_proxy_environment() as environment,
            patch.dict(installer.os.environ, environment, clear=True),
            patch.object(installer, "HTTP_PORT", server.server_port),
        ):
            self.assertTrue(installer._ready())
        self.assertEqual([path for path, _headers in server.seen], ["/ready"])
