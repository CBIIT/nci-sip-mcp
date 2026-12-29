import io
import json
import shutil
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

import app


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
        self.assertEqual((code, error.getvalue()), (1, f"{message}. No writes made.\n"))
        self.assertEqual({p: p.read_bytes() for p in self.folder.rglob("*")}, before)

    def test_rejects_wrong_or_public_subnet_and_capacity_before_writing(self):
        path = self.folder / "evidence.json"
        original = path.read_text()
        for field, value, reason in [
            ("vpc", "vpc-aaaaaaaaaaaaaaaaa", "wrong VPC"),
            ("zone", "use1-az1", "distinct zone IDs required"),
            ("prefix", 28, "need /27 or larger"),
            ("free", 12, "need 13 free addresses"),
            ("public", True, "public addressing"),
            ("routes", ["local", "tgw-aaaaaaaa"], "explicit route to unapproved transit"),
            ("mainRoutes", ["local", "igw-aaaaaaaa"], "main route to internet gateway"),
        ]:
            with self.subTest(field=field):
                data = json.loads(original)
                target = data if field == "mainRoutes" else data["subnets"][1]
                target[field] = value
                path.write_text(json.dumps(data))
                self.check("STAGE privateSubnets[1]: " + reason)

    def test_missing_or_untrusted_handoff_stops_before_synthesis(self):
        for name, field, value, reason in [
            ("tier", "certificate", None, "tier.certificate: missing"),
            ("profile", "fixtures", None, "profile.fixtures: missing"),
            ("profile", "issuer", "http://example.test", "profile.issuer: invalid"),
            ("evidence", "approved", None, "evidence.approved: missing"),
            ("evidence", "rules", [], "STAGE rules: evidence mismatch"),
            ("evidence", "sharedWith", None, "evidence.sharedWith: missing"),
            ("evidence", "caller", "untrusted", "STAGE caller: expected tier Preflight"),
            ("evidence", "expires", "2026-12-29T14:01:00Z", "STAGE evidence: not current"),
            ("evidence", "roles", [], "STAGE roles: evidence mismatch"),
        ]:
            with self.subTest(field=field):
                path = self.folder / f"{name}.json"
                original = path.read_text()
                data = json.loads(original)
                if value is None:
                    del data[field]
                else:
                    data[field] = value
                path.write_text(json.dumps(data))
                try:
                    self.check(reason)
                finally:
                    path.write_text(original)

    def test_valid_shared_subnets_at_capacity_are_accepted(self):
        self.assertEqual(app.main(self.args), 0)
