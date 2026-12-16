"""Registered attached callers share presend capacity and retain observed wire progress."""

import json
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from threading import Event

import pytest
from child_pipe import read_child_lines
from http_receiver import PRODUCT_USER_AGENT, WireReceiver
from request_failure_observation import snapshot as observed_snapshot

import nci_sip_acceptance
import nci_sip_mcp
from nci_sip_acceptance.request_authorization import Authorization, Limits, RequestGrant
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.http_client import RequestPolicyError

# The first scripted fragment is independently seven bytes before the remaining five.
FRAGMENT_BYTES = 7
CHILD_MILESTONE_SECONDS = 5

CHILD = """
import json,sys
from pathlib import Path
sys.path[:0]=sys.argv[1:3]
import nci_sip_acceptance,nci_sip_mcp
from nci_sip_acceptance import request_transport
from nci_sip_acceptance.request_authorization import Authorization,Limits,RequestGrant,RunDescriptor
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_transport import ControlledHttpPolicy
from nci_sip_mcp.http_client import HttpClient,RequestPolicyError
from nci_sip_mcp.traffic_identity import product_user_agent
if sys.stdin.buffer.read(1)!=b'x':
    sys.exit(2)
descriptor=RunDescriptor.from_record(json.loads(Path(sys.argv[3]).read_text()))
origin,participant,concurrent,total=sys.argv[4:]
grant=RequestGrant('GET',origin+'/owned',(('accept','application/json'),('user-agent',product_user_agent())))
auth=Authorization((grant,),Limits(concurrent=int(concurrent),response_bytes=64,total_bytes=int(total)),'a'*64)
run=ControlledRun.attach(descriptor,auth,participant=participant)
client=HttpClient(origin,label='owned',timeout_seconds=5,max_attempts=3,retry_backoff_seconds=0,
    max_response_bytes=64,size_bound='owned',request_policy=ControlledHttpPolicy(run),user_agent=product_user_agent())
if participant == 'worker-0':
    read_chunk = request_transport._read_chunk
    seen = 0
    def announce_remainder(response, maximum):
        global seen
        if seen == 7:
            print('remainder read pending', flush=True)
        chunk = read_chunk(response, maximum)
        seen += len(chunk)
        return chunk
    request_transport._read_chunk = announce_remainder
try:
    client.get_json('/owned')
    reason=None
except RequestPolicyError as error:
    reason=error.reason
print(json.dumps(dict(reason=reason,core=nci_sip_mcp.__file__,harness=nci_sip_acceptance.__file__)))
"""


def wait_for_pending_read(child: subprocess.Popen[bytes]) -> None:
    assert child.stdout is not None
    frame = bytearray()
    read_child_lines([(child.stdout, frame)], time.monotonic() + CHILD_MILESTONE_SECONDS)
    assert frame == b"remainder read pending\n", "The owned child did not reach its pending read"


def collect_report(child: subprocess.Popen[bytes]):
    output, errors = child.communicate(timeout=CHILD_MILESTONE_SECONDS)
    assert child.returncode == 0 and errors == b"", errors
    return json.loads(output)


@pytest.mark.parametrize(
    "concurrent,total,reason", [(1, 130, "concurrency_limit"), (2, 65, "byte_limit")]
)
def test_registered_children_share_transport_capacity(tmp_path, concurrent, total, reason, request):
    released = Event()

    def partial(handler):
        handler.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{"ok": ')
        handler.wfile.flush()
        assert released.wait(5), "The parent did not release its owned response"
        handler.wfile.write(b"true}")

    with WireReceiver([partial]) as receiver, ExitStack() as resources:
        grant = RequestGrant(
            "GET",
            receiver.origin + "/owned",
            (("accept", "application/json"), ("user-agent", PRODUCT_USER_AGENT)),
        )
        auth = Authorization(
            (grant,), Limits(concurrent=concurrent, response_bytes=64, total_bytes=total), "a" * 64
        )
        owner = SupervisedRun.create(auth, tmp_path)
        descriptor = tmp_path / "descriptor.json"
        descriptor.write_text(json.dumps(owner.run.descriptor.to_record()))
        roots = [
            str(Path(package.__file__).parents[1]) for package in (nci_sip_acceptance, nci_sip_mcp)
        ]
        children = []
        try:
            with pytest.raises(RequestPolicyError) as stopped, owner:
                for index in range(2):
                    participant = f"worker-{index}"
                    child = resources.enter_context(
                        subprocess.Popen(  # noqa: S603 - owned isolated interpreter
                            [
                                sys.executable,
                                "-I",
                                "-c",
                                CHILD,
                                *roots,
                                str(descriptor),
                                receiver.origin,
                                participant,
                                str(concurrent),
                                str(total),
                            ],
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                        )
                    )
                    children.append(child)
                    owner.run.authorize_participant(participant)
                children[0].stdin.write(b"x")
                children[0].stdin.flush()

                wait_for_pending_read(children[0])
                snapshot = observed_snapshot(owner.run, request.node)
                assert (snapshot.consumed_body_bytes, snapshot.pending_receipts) == (
                    FRAGMENT_BYTES,
                    1,
                )
                children[1].stdin.write(b"x")
                children[1].stdin.flush()
                second = collect_report(children[1])
                assert second["reason"] == reason
                assert receiver.contacts == 1
                released.set()
                first = collect_report(children[0])
        finally:
            released.set()
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=CHILD_MILESTONE_SECONDS)
        assert stopped.value.reason == reason
        reports = [first, second]
        assert [report["reason"] for report in reports] == ["closed", reason]
        assert all(
            report["core"] == nci_sip_mcp.__file__
            and report["harness"] == nci_sip_acceptance.__file__
            for report in reports
        )
        assert all(
            child.returncode == 0
            and child.stdin.closed
            and child.stdout.closed
            and child.stderr.closed
            for child in children
        )
        snapshot = owner.run.snapshot()
        assert (
            snapshot.logical,
            snapshot.attempts,
            snapshot.transport_entries,
            receiver.contacts,
        ) == (2, 1, 1, 1)
        assert (snapshot.consumed_body_bytes, snapshot.active, snapshot.pending_receipts) == (
            12,
            0,
            0,
        )
        assert owner.snapshot()["state"] == "failed"
