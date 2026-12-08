"""Temporary #771 copied-tree timing capture; removed before the final fix."""

import atexit
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from nci_sip_acceptance import request_budget, request_supervision

EVENTS = []
CONNECT = sqlite3.connect


def scheduling():
    try:
        return {
            "enabled": Path("/proc/sys/kernel/sched_schedstats").read_text().strip(),
            "counters": [
                int(value)
                for value in Path(f"/proc/self/task/{threading.get_native_id()}/schedstat")
                .read_text()
                .split()
            ],
        }
    except OSError, ValueError:
        return None


def note(event, **fields):
    if event in ("wait-enter", "wait-leave"):
        fields["linux_scheduling"] = scheduling()
    EVENTS.append(
        {
            "at": time.monotonic(),
            "cpu": time.thread_time(),
            "process_cpu": time.process_time(),
            "thread": threading.current_thread().name,
            "event": event,
            **fields,
        }
    )


def save():
    directory = Path(__file__).resolve().parents[1] / "tmp/heartbeat-771"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{os.getpid()}.json").write_text(
        "[\n" + ",\n".join(map(json.dumps, EVENTS)) + "\n]"
    )


class Connection(sqlite3.Connection):
    def execute(self, query, *args, **kwargs):
        note("sql-enter", query=query)
        try:
            return super().execute(query, *args, **kwargs)
        finally:
            note("sql-leave", query=query)

    def __exit__(self, *args):
        note("commit-enter", error=args[0].__name__ if args[0] else None)
        try:
            return super().__exit__(*args)
        finally:
            note("commit-leave")


def connect(*args, **kwargs):
    return CONNECT(*args, **kwargs, factory=Connection)


def observe_wait(owner):
    original = owner._stop.wait

    def wait(timeout):
        note("wait-enter", timeout=timeout)
        try:
            return original(timeout)
        finally:
            note("wait-leave")

    owner._stop.wait = wait


def observe(cls, name):
    original = getattr(cls, name)

    def wrapped(self, *args, **kwargs):
        note(name + "-enter", participant=getattr(self, "participant", "controller"))
        try:
            result = original(self, *args, **kwargs)
            if name == "_supervision":
                note("supervision-read", enabled=result[0], heartbeat=result[1])
            if name == "__init__":
                observe_wait(self)
            return result
        except BaseException as error:
            note(name + "-error", error=type(error).__name__)
            raise
        finally:
            note(name + "-leave")

    setattr(cls, name, wrapped)


atexit.register(save)
request_budget.sqlite3 = SimpleNamespace(connect=connect, Row=sqlite3.Row, Error=sqlite3.Error)
for _method in ("enable_supervision", "_identity", "_guard", "_fresh", "_supervision", "heartbeat"):
    observe(request_budget.ControlledRun, _method)
for _method in ("__init__", "_start_observer", "_pulse", "_publish"):
    observe(request_supervision.SupervisedRun, _method)
note("probe-start", python=sys.version)
