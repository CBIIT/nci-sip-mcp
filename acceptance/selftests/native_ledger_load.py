"""Temporary #771 declared-limit workload; furnished child, no network operations."""

import concurrent.futures
import json
import sys
import threading
import time
from pathlib import Path

from nci_sip_acceptance.environments import _selected
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_catalogue import compile_policy
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.http_client import RequestPolicyError, _Attempt, _TransportStart


def workload():
    authorization = compile_policy(_selected("evs-only")).authorization
    owner = SupervisedRun.create(authorization, Path("tmp/ledger-load-runs"))
    stopped, capped = threading.Event(), threading.Event()
    workers = authorization.limits.concurrent
    barrier = threading.Barrier(workers)
    grant = authorization.grants[0]
    errors = []

    def cap():
        capped.set()
        stopped.set()

    def work(run, count):
        completed = 0
        barrier.wait()
        for _ in range(count):
            if stopped.is_set():
                break
            try:
                with run.logical(grant) as logical, logical.attempt(response_limit=8) as lease:
                    lease.transport(_TransportStart(lambda: None, _Attempt(1)), lambda: None)
                    lease.read(lambda _maximum: b"", 1)
                completed += 1
            except RequestPolicyError as error:
                errors.append(
                    {
                        "participant": run.participant,
                        "type": type(error).__name__,
                        "reason": error.reason,
                    }
                )
                stopped.set()
                break
        return completed

    timer = threading.Timer(60, cap)
    began = time.monotonic()
    timer.start()
    completed = []
    outward = None
    try:
        with owner:
            runs = []
            for index in range(workers):
                name = f"load-{index}"
                owner.run.authorize_participant(name)
                runs.append(
                    ControlledRun.attach(owner.run.descriptor, authorization, participant=name)
                )
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(work, run, authorization.limits.logical // workers) for run in runs
                ]
                completed = [future.result() for future in futures]
    except RequestPolicyError as error:
        outward = type(error).__name__
    finally:
        timer.cancel()
        timer.join()
    report = {
        "workers": workers,
        "families": len(authorization.families),
        "logicalLimit": authorization.limits.logical,
        "completed": completed,
        "elapsed": time.monotonic() - began,
        "capReached": capped.is_set(),
        "workerErrors": errors,
        "outwardError": outward,
        "failureDetail": owner.run.failure_detail(),
    }
    Path("tmp/ledger-load-report.json").write_text(json.dumps(report, indent=2))
    sys.stdout.write(json.dumps(report))


if __name__ == "__main__":
    workload()
