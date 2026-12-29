import hashlib
import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import app


class HandoffTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "tier"
        shutil.copytree("examples", self.folder)

    def invoke(self, *args, error=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = app.main(
                ["service", str(self.folder), "--as-of", "2026-12-29T15:00:00Z", *args]
            )
        self.assertEqual(status, int(error is not None), err.getvalue())
        self.assertEqual(err.getvalue(), "" if error is None else f"{error}. No writes made.\n")
        return out.getvalue()

    def test_handoff_accepts_only_the_authorized_service(self):
        body = self.invoke()
        path = self.folder / "handoff.json"
        path.write_text(body)
        self.assertEqual(self.invoke("--verify", str(path)), "")
        for kind in (
            "AWS::EC2::SecurityGroupIngress",
            "AWS::CloudFormation::Stack",
            "Custom::Writer",
            "AWS::IAM::Policy",
        ):
            with self.subTest(kind=kind):
                data = json.loads(body)
                data["Resources"]["Added"] = {"Type": kind}
                path.write_text(json.dumps(data))
                self.assertEqual(
                    self.invoke("--verify", str(path), error="unapproved template"), ""
                )
        data = json.loads(body)
        mcp = data["Resources"]["Task"]["Properties"]["ContainerDefinitions"][1]
        mcp["Environment"].append({"Name": "NCI_SIP_CADSR_CREDENTIAL", "Value": "synthetic"})
        path.write_text(json.dumps(data))
        self.assertEqual(self.invoke("--verify", str(path), error="unapproved template"), "")

    def test_sender_inventory_counts_rollout_jobs_and_cli_without_opening_live_access(self):
        path = self.folder / "senders.json"
        initial = path.read_text()
        for group, extra in [
            ("evs", {"cli": 1}),
            ("cadsr", {"stage": 2}),
            ("ssis", {"allCapped": False}),
        ]:
            with self.subTest(group=group):
                data = json.loads(initial)
                data[group].update(extra)
                path.write_text(json.dumps(data))
                error = io.StringIO()
                with redirect_stderr(error):
                    self.assertEqual(app.main(["shares", str(self.folder)]), 1)
                self.assertEqual(error.getvalue(), f"{group}: no safe share. No writes made.\n")
        path.write_text(initial)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(app.main(["shares", str(self.folder)]), 0)
        self.assertEqual(json.loads(out.getvalue()), {"evs": 1, "cadsr": 1, "ssis": 1})

    def test_changed_release_or_unsafe_sizing_cannot_be_handed_off(self):
        path = self.folder / "release.json"
        release = json.loads(path.read_text())
        for change, reason in [
            ({"stageSeconds": 120}, "release.stageSeconds: invalid"),
            ({"scratchGiB": 40}, "release.scratchGiB: invalid"),
            ({"retained": False}, "release.retained: invalid"),
            ({"bucket": "different-bucket"}, "unapproved release"),
        ]:
            with self.subTest(change=change):
                path.write_text(json.dumps(release | change))
                self.assertEqual(self.invoke(error=reason), "")

    def test_automatic_outputs_match_the_same_existing_service(self):
        tier_path = self.folder / "tier.json"
        evidence_path = self.folder / "evidence.json"
        tier = json.loads(tier_path.read_text())
        tier.update(tier="CI", networkOwner=tier["account"], placement="same")
        tier["tags"]["ENVIRONMENT"] = "ci"
        evidence = json.loads(evidence_path.read_text())
        evidence.update(issuedBy=tier["account"], sharedWith=None)
        profile = json.loads((self.folder / "profile.json").read_text())
        outputs = {
            "VpcOutput": tier["vpc"],
            "Subnet0Output": tier["privateSubnets"][0],
            "Subnet1Output": tier["privateSubnets"][1],
            "TaskOutput": tier["groups"]["task"],
            "AlbOutput": tier["groups"]["alb"],
        }
        path = self.folder / "outputs.json"
        path.write_text(json.dumps(outputs))
        bodies = []
        for mode in ("existing", "automatic"):
            tier["mode"] = mode
            tier_path.write_text(json.dumps(tier))
            approved = "".join(
                json.dumps(record, separators=(",", ":")) for record in (tier, profile)
            )
            evidence["inputs"] = hashlib.sha256(approved.encode()).hexdigest()
            evidence_path.write_text(json.dumps(evidence))
            bodies.append(self.invoke())
        self.assertEqual(*bodies)
        workload = json.loads(bodies[0])["Resources"]["Workload"]["Properties"]
        self.assertEqual(workload["DesiredCount"], 1)
        self.assertEqual(
            workload["DeploymentConfiguration"],
            {"MinimumHealthyPercent": 100, "MaximumPercent": 200},
        )
        path.write_text(json.dumps(outputs | {"VpcOutput": "vpc-bbbbbbbbbbbbbbbbb"}))
        self.assertEqual(self.invoke(error="CI VpcOutput: network mismatch"), "")
