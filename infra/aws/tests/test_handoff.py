import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app
from aws_cdk import CfnResource
from aws_cdk.cloud_assembly_schema import ContextProvider

REFUSAL = "Nothing deployed and no AWS call made; the output folder may hold partial files."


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
        self.assertEqual(err.getvalue(), "" if error is None else f"{error}. {REFUSAL}\n")
        return out.getvalue()

    def test_handoff_accepts_only_the_authorized_service(self):
        body = self.invoke()
        path = self.folder / "handoff.json"
        path.write_text(body)
        self.assertEqual(self.invoke("--verify", str(path)), "")
        path.write_text('{"Resources":{},' + body[1:])
        self.assertEqual(self.invoke("--verify", str(path), error="duplicate template key"), "")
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

    def test_verify_preserves_the_candidate_inside_the_assembly_directory(self):
        assembly = self.folder.parent / "assembly"
        assembly.mkdir()
        candidate = assembly / "Service.template.json"
        approved = self.invoke().encode()
        altered = json.loads(approved)
        altered["Resources"].pop("Task")
        for raw, status, error in [
            (json.dumps(altered).encode(), 1, "unapproved template"),
            (approved, 0, ""),
        ]:
            candidate.write_bytes(raw)
            result = subprocess.run(  # noqa: S603 - fixed interpreter and local fixture arguments
                [
                    sys.executable,
                    "app.py",
                    "service",
                    str(self.folder),
                    "--as-of",
                    "2026-12-29T15:00:00Z",
                    "--verify",
                    str(candidate),
                ],
                env=os.environ | {"CDK_OUTDIR": str(assembly)},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            with self.subTest(status=status, claim="verification result"):
                expected_error = f"{error}. {REFUSAL}\n" if error else ""
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr), (status, "", expected_error)
                )
            with self.subTest(status=status, claim="candidate bytes"):
                self.assertEqual(candidate.read_bytes(), raw)

    def test_stdout_is_the_compact_template(self):
        body = self.invoke()
        self.assertEqual(body, json.dumps(json.loads(body), separators=(",", ":")) + "\n")

    def test_the_inline_limit_admits_a_template_and_candidate_of_exactly_its_size(self):
        template = json.loads(self.invoke())
        template["Metadata"] = {"padding": ""}
        size = len(json.dumps(template, separators=(",", ":")).encode())
        template["Metadata"]["padding"] = "x" * (51_200 - size)
        path = self.folder / "handoff.json"
        with patch.object(app, "_template", return_value=template):
            body = self.invoke().encode()
            self.assertEqual(len(body), 51_200)
            path.write_bytes(body)
            self.assertEqual(self.invoke("--verify", str(path)), "")
            path.write_bytes(body + b" ")
            self.assertEqual(
                self.invoke("--verify", str(path), error="template exceeds inline limit"), ""
            )
            template["Metadata"]["padding"] += "x"
            self.assertEqual(self.invoke(error="template exceeds inline limit"), "")

    def test_an_unknown_action_is_refused_before_synthesis(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            app.main(["deploy", str(self.folder)])
        self.assertEqual(caught.exception.code, 2)

    def test_under_the_cdk_cli_only_the_assembly_location_changes(self):
        assembly = self.folder.parent / "assembly"
        result = subprocess.run(  # noqa: S603 - fixed interpreter and local fixture arguments
            [
                sys.executable,
                "app.py",
                "service",
                str(self.folder),
                "--as-of",
                "2026-12-29T15:00:00Z",
            ],
            env=os.environ
            | {
                "CDK_OUTDIR": str(assembly),
                "CDK_CONTEXT_JSON": json.dumps({"aws:cdk:version-reporting": True}),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, self.invoke(), ""))
        self.assertTrue((assembly / "manifest.json").is_file())
        self.assertFalse((assembly / "tree.json").exists())

    def test_service_rejects_a_factory_the_server_cannot_import(self):
        path = self.folder / "profile.json"
        profile = json.loads(path.read_bytes())
        tier = json.loads((self.folder / "tier.json").read_bytes())
        evidence_path = self.folder / "evidence.json"
        evidence = json.loads(evidence_path.read_bytes())
        for bad_factory in ("123:456", "module:fact\u0301ory"):
            with self.subTest(factory=bad_factory):
                profile["factory"] = bad_factory
                path.write_text(json.dumps(profile))
                approved = "".join(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                    for record in (tier, profile)
                )
                evidence["inputs"] = hashlib.sha256(approved.encode()).hexdigest()
                evidence_path.write_text(json.dumps(evidence))
                self.assertEqual(self.invoke(error=f"{path.stem}.factory: invalid"), "")

    def test_cli_emits_nothing_when_synthesis_needs_an_upload_or_lookup(self):
        def oversized(stack, *_):
            CfnResource(
                stack,
                "TooLarge",
                type="AWS::SSM::Parameter",
                properties={"Type": "String", "Value": "x" * 51_201},
            )

        def missing(stack, *_):
            CfnResource(stack, "NoLookup", type="AWS::S3::Bucket")
            stack.report_missing_context_key(
                key="zones",
                provider=ContextProvider.AVAILABILITY_ZONE_PROVIDER,
                props={"account": "000000000000", "region": "us-east-1"},
            )

        for builder, message in [
            (oversized, "template exceeds inline limit"),
            (missing, "context lookup refused"),
        ]:
            with (
                self.subTest(message),
                patch.dict(app.BUILDERS, service=builder),
                redirect_stdout(io.StringIO()) as output,
            ):
                with self.assertRaises(ValueError) as caught:
                    app.synth(
                        "service", self.folder, datetime.fromisoformat("2026-12-29T15:00:00Z"), None
                    )
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(output.getvalue(), "")

    def test_changed_release_or_unsafe_sizing_cannot_be_handed_off(self):
        path = self.folder / "release.json"
        release = json.loads(path.read_text())
        for change, reason in [
            ({"stageSeconds": 120}, "release.stageSeconds: invalid"),
            ({"scratchGiB": 40}, "release.scratchGiB: invalid"),
            ({"retained": False}, "release.retained: invalid"),
            ({"bucket": "example-stage-audit-000000000000"}, "unapproved release"),
        ]:
            with self.subTest(change=change):
                path.write_text(json.dumps(release | change))
                self.assertEqual(self.invoke(error=reason), "")

    def test_approved_index_and_model_must_still_be_distinct(self):
        release = self.folder / "release.json"
        data = json.loads(release.read_bytes())
        data["model"]["key"] = data["index"]["key"]
        release.write_text(json.dumps(data))
        evidence = self.folder / "evidence.json"
        snapshot = json.loads(evidence.read_bytes())
        snapshot["release"] = hashlib.sha256(release.read_bytes()).hexdigest()
        evidence.write_text(json.dumps(snapshot))
        self.assertEqual(self.invoke(error="separate model and index required"), "")

    def test_budget_needs_no_sandbox_run(self):
        (self.folder / "sandbox.json").unlink()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = app.main(["budget", str(self.folder), "--as-of", "2027-01-01T00:00:00Z"])
        self.assertEqual((result, err.getvalue()), (0, ""))
        self.assertEqual(set(json.loads(out.getvalue())["Resources"]), {"SandboxBudget"})

    def test_budget_rejects_a_topic_outside_its_account(self):
        path = self.folder / "budget.json"
        budget = json.loads(path.read_bytes())
        budget["account"] = "111111111111"
        path.write_text(json.dumps(budget))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = app.main(["budget", str(self.folder)])
        self.assertEqual(
            (result, out.getvalue(), err.getvalue()), (1, "", f"wrong ARN scope. {REFUSAL}\n")
        )

    def automatic(self, clients, egress):
        """Write a consistent automatic CI handoff for these clients and egress; return outputs."""
        tier = json.loads((self.folder / "tier.json").read_text())
        tier.update(tier="CI", mode="automatic", networkOwner=tier["account"], placement="same")
        tier.update(clients=clients, tags=tier["tags"] | {"ENVIRONMENT": "ci"})
        profile = json.loads((self.folder / "profile.json").read_text()) | {"egress": egress}
        evidence = json.loads((self.folder / "evidence.json").read_text())
        alb, task = tier["groups"]["alb"], tier["groups"]["task"]
        rules = [[client, alb, 443] for client in clients] + [[alb, task, 8443]]
        approved = "".join(json.dumps(record, separators=(",", ":")) for record in (tier, profile))
        evidence.update(
            issuedBy=tier["account"],
            sharedWith=None,
            rules=rules + [[task, destination, 443] for destination in egress],
            inputs=hashlib.sha256(approved.encode()).hexdigest(),
        )
        for name, record in [("tier", tier), ("profile", profile), ("evidence", evidence)]:
            (self.folder / f"{name}.json").write_text(json.dumps(record))
        return {
            "VpcOutput": tier["vpc"],
            "Subnet0Output": tier["privateSubnets"][0],
            "Subnet1Output": tier["privateSubnets"][1],
            "TaskOutput": task,
            "AlbOutput": alb,
            "ClientOutput": clients[0],
            "SupportOutput": egress[0],
            "EndpointOutput": egress[1],
        }

    def test_automatic_mode_needs_the_sandbox_network_shape(self):
        client, support, endpoint = (
            "sg-ddddddddddddddddd",
            "sg-ccccccccccccccccc",
            "sg-eeeeeeeeeeeeeeeee",
        )
        task, alb, prefix = "sg-bbbbbbbbbbbbbbbbb", "sg-aaaaaaaaaaaaaaaaa", "pl-aaaaaaaa"
        for clients, egress, outputs, reason in [
            (["192.0.2.0/26"], [support, endpoint, prefix], None, "expected Client group"),
            ([client], [support, endpoint, alb], None, "expected sandbox egress"),
            ([client], [task, endpoint, prefix], None, "expected five groups"),
            ([client], [support, endpoint, prefix], [], "expected network output map"),
        ]:
            with self.subTest(reason=reason):
                written = self.automatic(clients, egress)
                (self.folder / "outputs.json").write_text(
                    json.dumps(written if outputs is None else outputs)
                )
                self.assertEqual(self.invoke(error=reason), "")
                shutil.copytree("examples", self.folder, dirs_exist_ok=True)

    def test_automatic_outputs_match_the_same_existing_service(self):
        tier_path = self.folder / "tier.json"
        evidence_path = self.folder / "evidence.json"
        tier = json.loads(tier_path.read_text())
        tier.update(tier="CI", networkOwner=tier["account"], placement="same")
        tier["tags"]["ENVIRONMENT"] = "ci"
        evidence = json.loads(evidence_path.read_text())
        evidence.update(issuedBy=tier["account"], sharedWith=None)
        profile = json.loads((self.folder / "profile.json").read_text())
        tier["clients"] = ["sg-ddddddddddddddddd"]
        profile["egress"] = ["sg-ccccccccccccccccc", "sg-eeeeeeeeeeeeeeeee", "pl-aaaaaaaa"]
        (self.folder / "profile.json").write_text(json.dumps(profile))
        evidence["rules"][0][0] = tier["clients"][0]
        evidence["rules"].append([tier["groups"]["task"], profile["egress"][1], 443])
        outputs = {
            "VpcOutput": tier["vpc"],
            "Subnet0Output": tier["privateSubnets"][0],
            "Subnet1Output": tier["privateSubnets"][1],
            "TaskOutput": tier["groups"]["task"],
            "AlbOutput": tier["groups"]["alb"],
            "ClientOutput": tier["clients"][0],
            "SupportOutput": profile["egress"][0],
            "EndpointOutput": profile["egress"][1],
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
        for field in outputs:
            with self.subTest(field=field):
                path.write_text(json.dumps(outputs | {field: "other"}))
                self.assertEqual(self.invoke(error=f"CI {field}: network mismatch"), "")
        path.unlink()
        self.assertEqual(self.invoke(error="network outputs required"), "")
