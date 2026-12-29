import io
import json
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

import app

ACCOUNT = "000000000000"
OTHER = "111111111111"

REFUSAL = "Nothing deployed and no AWS call made; the output folder may hold partial files."


class PreflightTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "input"
        shutil.copytree(Path("examples"), self.folder)
        self.args = ["check", str(self.folder), "--as-of", "2026-12-29T15:00:00Z"]

    def check(self, message):
        before = {p: p.read_bytes() for p in self.folder.rglob("*")}
        error = io.StringIO()
        with redirect_stderr(error):
            code = app.main(self.args)
        self.assertEqual((code, error.getvalue()), (1, f"{message}. {REFUSAL}\n"))
        self.assertEqual({p: p.read_bytes() for p in self.folder.rglob("*")}, before)

    def test_rejects_wrong_or_public_subnet_and_capacity_before_writing(self):
        path = self.folder / "evidence.json"
        original = path.read_text()
        for field, value, reason in [
            ("id", "subnet-aaaaaaaaaaaaaaaaa", "wrong subnet"),
            ("vpc", "vpc-aaaaaaaaaaaaaaaaa", "wrong VPC"),
            ("zone", "use1-az1", "distinct zone IDs required"),
            ("prefix", 28, "need /27 or larger"),
            ("free", 12, "need 13 free addresses"),
            ("public", True, "public addressing"),
            ("routes", ["local", "tgw-aaaaaaaa"], "explicit route to unapproved transit"),
            ("routes", [], "missing explicit route evidence"),
            ("mainRoutes", [], "missing main route evidence"),
            ("mainRoutes", ["local", "igw-aaaaaaaa"], "main route to internet gateway"),
        ]:
            with self.subTest(field=field):
                data = json.loads(original)
                target = data if field == "mainRoutes" else data["subnets"][1]
                target[field] = value
                path.write_text(json.dumps(data))
                self.check("STAGE privateSubnets[1]: " + reason)

    def reject(self, name, field, value, reason):
        path = self.folder / f"{name}.json"
        original = path.read_bytes()
        data = json.loads(original)
        if value is None:
            del data[field]
        else:
            data[field] = value
        path.write_text(json.dumps(data))
        try:
            self.check(reason)
        finally:
            path.write_bytes(original)

    def test_missing_or_untrusted_handoff_stops_before_synthesis(self):
        tier = json.loads((self.folder / "tier.json").read_text())
        group = tier["groups"]["alb"]
        for name, field, value, reason in [
            ("tier", "mode", "automatic", "automatic mode requires DEV or CI"),
            ("tier", "placement", "same", "STAGE placement: wrong owner"),
            ("tier", "clients", [group], "client group requires sandbox"),
            ("tier", "clients", ["0." * 3 + "0/0"], "unrestricted client range"),
            (
                "tier",
                "clients",
                ["0." * 3 + "0/1", "128." + "0." * 2 + "0/1"],
                "unrestricted client range",
            ),
            ("tier", "clients", ["192." + "0." * 2 + "0/7"], "unrestricted client range"),
            ("tier", "groups", {"alb": group, "task": group}, "separate groups required"),
            ("tier", "tags", {"ENVIRONMENT": "stage"}, "missing tags"),
            ("tier", "tags", tier["tags"] | {"ENVIRONMENT": "prod"}, "wrong environment tag"),
            ("tier", "certificate", None, "tier.certificate: missing"),
            ("profile", "name", "other", "wrong security profile"),
            ("profile", "fixtures", None, "profile.fixtures: missing"),
            ("profile", "issuer", "http://example.test", "profile.issuer: invalid"),
            ("evidence", "approved", None, "evidence.approved: missing"),
            ("evidence", "rules", [], "STAGE rules: evidence mismatch"),
            ("evidence", "sharedWith", None, "evidence.sharedWith: missing"),
            ("evidence", "sharedWith", OTHER, "STAGE share: not confirmed"),
            ("evidence", "keyIds", {}, "key alias mismatch"),
            ("evidence", "observed", "2026-12-29T15:00:01Z", "STAGE evidence: not current"),
            ("evidence", "observed", "2026-12-29T11:00:00Z", "STAGE evidence: not current"),
            ("evidence", "caller", "untrusted", "STAGE caller: expected tier Preflight"),
            ("evidence", "expires", "2026-12-29T14:01:00Z", "STAGE evidence: not current"),
            ("evidence", "roles", [], "STAGE roles: evidence mismatch"),
        ]:
            with self.subTest(field=field, reason=reason):
                self.reject(name, field, value, reason)

    def test_foreign_arns_and_cadsr_secrets_are_refused_before_digest_check(self):
        for name, field, service in [
            ("tier", "certificate", "acm"),
            ("tier", "boundary", "iam"),
            ("profile", "alerts", "sns"),
            ("profile", "tlsSecret", "secretsmanager"),
            ("profile", "policySecret", "secretsmanager"),
        ]:
            with self.subTest(field=field):
                arn = json.loads((self.folder / f"{name}.json").read_bytes())[field]
                self.reject(name, field, arn.replace(ACCOUNT, OTHER), f"STAGE {service}: bad ARN")
                if service == "secretsmanager":
                    self.reject(name, field, arn.replace("example", "CaDsR"), "forbidden secret")
        profile = json.loads((self.folder / "profile.json").read_bytes())
        self.reject("profile", "tlsSecret", profile["policySecret"], "forbidden secret")

    def test_evidence_binds_each_identity_and_the_exact_role_delegations(self):
        evidence = json.loads((self.folder / "evidence.json").read_bytes())
        for field, value in {
            "issuedBy": ACCOUNT,
            "region": "us-west-2",
            "vpc": "vpc-aaaaaaaaaaaaaaaaa",
            "groupOwner": OTHER,
            "groups": {"alb": "sg-ccccccccccccccccc", "task": "sg-bbbbbbbbbbbbbbbbb"},
            "coveredHost": "other.example.test",
            "certificate": "other",
            "boundary": "other",
            "deliveryBucket": "example-assets-000000000000",
            "profile": "other",
            "passRoles": {},
        }.items():
            with self.subTest(field=field):
                self.reject("evidence", field, value, f"STAGE {field}: evidence mismatch")
        for role, grants in evidence["passRoles"].items():
            with self.subTest(role=role):
                next(iter(grants.values())).append("other")
                self.reject(
                    "evidence",
                    "passRoles",
                    evidence["passRoles"],
                    "STAGE passRoles: evidence mismatch",
                )
                next(iter(grants.values())).pop()

    def test_each_approval_must_be_affirmative(self):
        approvals = json.loads((self.folder / "evidence.json").read_bytes())["approved"]
        for field in approvals:
            with self.subTest(field=field):
                self.reject(
                    "evidence",
                    "approved",
                    approvals | {field: False},
                    f"evidence.approved.{field}: invalid",
                )

    def test_valid_but_unapproved_tier_or_profile_change_is_refused(self):
        tags = json.loads((self.folder / "tier.json").read_bytes())["tags"]
        self.reject("tier", "tags", tags | {"VERSION": "other"}, "unapproved tier or profile")
        self.reject("profile", "memoryPercent", 80, "unapproved tier or profile")

    def test_valid_shared_subnets_at_capacity_are_accepted(self):
        self.assertEqual(app.main(self.args), 0)

    def test_adjacent_ranges_cannot_combine_to_exceed_the_client_limit(self):
        ranges = [str(first) + "." + "0." * 2 + "0/8" for first in (192, 193)]
        self.reject("tier", "clients", ranges, "unrestricted client range")
        # A single /8 fits; this unapproved replacement must then fail the rules check.
        self.reject("tier", "clients", ranges[:1], "STAGE rules: evidence mismatch")
