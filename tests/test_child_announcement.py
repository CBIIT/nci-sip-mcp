"""Readiness lines are framed by a newline, not by pipe read boundaries."""

import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fakes import READINESS_LINE_BYTES, STARTUP_WATCHDOG_SECONDS, child_announcement


@contextmanager
def _readiness_pipe():
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as stdout, os.fdopen(writer, "wb", buffering=0) as out:
        yield SimpleNamespace(stdout=stdout, poll=lambda: 0), out


class ChildAnnouncementTest(unittest.TestCase):
    def test_reads_through_a_fragment_boundary_before_the_newline(self):
        with TemporaryDirectory() as directory, _readiness_pipe() as (process, out):
            stderr = Path(directory) / "stderr"
            stderr.touch()
            out.write(b"ready")
            read = os.read

            def finish_after_read(fd, limit):
                fragment = read(fd, limit)
                if fragment == b"ready":
                    out.write(b"\n")
                return fragment

            with patch("fakes.os.read", side_effect=finish_after_read):
                self.assertEqual(child_announcement(process, stderr), b"ready")

    def test_refuses_eof_and_oversize_without_accepting_partial_text(self):
        cases = (
            (b"ready", "closed its pipe without a complete readiness line"),
            (b"x" * READINESS_LINE_BYTES + b"\n", f"{READINESS_LINE_BYTES}-byte"),
        )
        for data, reason in cases:
            with self.subTest(reason=reason), TemporaryDirectory() as directory:
                stderr = Path(directory) / "stderr"
                stderr.write_text("child-startup diagnostic")
                with _readiness_pipe() as (process, out):
                    out.write(data)
                    out.close()
                    with self.assertRaisesRegex(AssertionError, reason) as raised:
                        child_announcement(process, stderr)
                self.assertIn("child-startup diagnostic", str(raised.exception))

    def test_fragment_does_not_restart_the_watchdog(self):
        with TemporaryDirectory() as directory, _readiness_pipe() as (process, out):
            stderr = Path(directory) / "stderr"
            stderr.touch()
            out.write(b"ready")
            with (
                patch("fakes.monotonic", side_effect=(0, 0, STARTUP_WATCHDOG_SECONDS)),
                self.assertRaisesRegex(
                    AssertionError, "did not send a complete ping 2 reply within"
                ),
            ):
                child_announcement(process, stderr, expected="ping 2 reply")
