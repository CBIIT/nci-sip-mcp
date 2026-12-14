"""A plausible report cannot substitute for evidence of the run that produced it."""

import hashlib
import json
import unittest

from scripts.evidence_envelope import EvidenceError, validate_envelope

REPORT = b'{"tests": {}}'


def envelope(**changes):
    return {
        "schema": 1,
        "access": "maintainer-admin",
        "run_id": "1" * 32,
        "kind": "acceptance",
        "runner_commit": "a" * 40,
        "catalogue_sha256": "b" * 64,
        "stories_sha256": "c" * 64,
        "expectations_sha256": "d" * 64,
        "selection_sha256": "e" * 64,
        "started_at": "2026-10-08T10:00:00Z",
        "finished_at": "2026-10-08T10:01:00Z",
        "state": "completed",
        "exit_code": 0,
        "report_sha256": hashlib.sha256(REPORT).hexdigest(),
        "server_commit": None,
    } | changes


class EvidenceEnvelopeTest(unittest.TestCase):
    def test_strict_json_and_timestamp_boundaries(self):
        raw = json.dumps(envelope()).encode()
        invalid = [
            raw.replace(b'"state": "completed"', b'"state":"failed","state":"completed"'),
            b"[" * 2000 + b"]" * 2000,
        ]
        invalid += [
            raw.replace(b'"exit_code": 0', b'"exit_code": ' + value)
            for value in (b"NaN", b"Infinity", b"-Infinity")
        ]
        for value in invalid:
            with self.subTest(raw=value[:40]), self.assertRaises(EvidenceError) as failure:
                validate_envelope(value, REPORT)
            self.assertEqual(str(failure.exception), "Invalid envelope field: envelope")
            self.assertNotIn("PRIVATE-CANARY", str(failure.exception))
        record = envelope(finished_at="2026-10-08T10:01:00.123456Z")
        self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)
        self.assert_invalid(
            envelope(finished_at="2026-10-08T10:01:00.1234567Z"), REPORT, "finished_at"
        )
        for value in ([], {}):
            self.assert_invalid(envelope(state=value), REPORT, "state")
        record = envelope(state="cancelled", exit_code=255)
        self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)
        self.assert_invalid(envelope(state="cancelled", exit_code=256), REPORT, "exit_code")

    def test_invalid_import_names_the_field_without_echoing_input(self):
        invalid = (
            [("schema", value, "schema") for value in (True, 2)]
            + [
                (name, "PRIVATE-CANARY", name)
                for name in (
                    "access",
                    "kind",
                    "state",
                    "run_id",
                    "runner_commit",
                    "catalogue_sha256",
                    "stories_sha256",
                    "expectations_sha256",
                    "selection_sha256",
                    "server_commit",
                    "report_sha256",
                    "started_at",
                    "finished_at",
                )
            ]
            + [("exit_code", value, "exit_code") for value in (False, 0.0, -1, 256, None, 1)]
            + [
                ("finished_at", "2026-10-08T09:59:59Z", "finished_at"),
                ("started_at", "2026-02-30T10:00:00Z", "started_at"),
                ("finished_at", "2026-10-08T10:01:00", "finished_at"),
                ("report_sha256", "0" * 64, "report_sha256"),
                ("state", "failed", "exit_code"),
                ("state", "unavailable", "state"),
                ("PRIVATE-CANARY", True, "envelope"),
            ]
        )
        for name, value, path in invalid:
            with self.subTest(name=name, value=value):
                self.assert_invalid(envelope(**{name: value}), REPORT, path)

    def assert_invalid(self, record, report, path):
        with self.assertRaises(EvidenceError) as failure:
            validate_envelope(json.dumps(record).encode(), report)
        self.assertEqual(str(failure.exception), f"Invalid envelope field: {path}")
        self.assertNotIn("PRIVATE-CANARY", str(failure.exception))

    def test_missing_fields_and_report_binding_name_safe_locations(self):
        for name in envelope():
            with self.subTest(name=name):
                record = envelope()
                del record[name]
                self.assert_invalid(record, REPORT, name)
        for value in ([], None):
            self.assert_invalid(value, REPORT, "envelope")
        self.assert_invalid(envelope(), None, "report_sha256")
        self.assert_invalid(envelope(report_sha256=None), REPORT, "report_sha256")
        self.assert_invalid(envelope(report_sha256=None), None, "state")
        self.assert_invalid(envelope(state="failed", exit_code=None), REPORT, "exit_code")

    def test_digest_and_exit_limits_preserve_accepted_values(self):
        for name, length in (
            ("run_id", 32),
            ("runner_commit", 40),
            ("server_commit", 40),
            ("catalogue_sha256", 64),
            ("stories_sha256", 64),
            ("expectations_sha256", 64),
            ("selection_sha256", 64),
        ):
            record = envelope(**{name: "f" * length})
            self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)
            for value in ("f" * (length - 1), "f" * (length + 1), "F" * length, None):
                if name == "server_commit" and value is None:
                    continue
                self.assert_invalid(envelope(**{name: value}), REPORT, name)
        for code in (0, 255, None):
            record = envelope(state="cancelled", exit_code=code)
            self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)
        record = envelope(finished_at=envelope()["started_at"])
        self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)

    def test_import_byte_limits_accept_the_limit_and_reject_one_past(self):
        raw = json.dumps(envelope()).encode()
        padded = raw + b" " * (65536 - len(raw))
        self.assertEqual(validate_envelope(padded, REPORT), envelope())
        with self.assertRaises(EvidenceError) as failure:
            validate_envelope(padded + b" ", REPORT)
        self.assertEqual(str(failure.exception), "Invalid envelope field: envelope")
        report = b" " * 16777216
        record = envelope(report_sha256=hashlib.sha256(report).hexdigest())
        self.assertEqual(validate_envelope(json.dumps(record).encode(), report), record)
        self.assert_invalid(record, report + b" ", "report")

    def test_valid_envelope_preserves_unknown_server_and_does_not_claim_a_pass(self):
        record = envelope()
        result = validate_envelope(json.dumps(record).encode(), REPORT)
        self.assertEqual(result, record)
        self.assertIsNone(result["server_commit"])
        self.assertNotIn("passed", result)
        self.assertNotIn("trusted", result)

    def test_supplied_report_must_be_the_exact_recorded_bytes(self):
        with self.assertRaises(EvidenceError):
            validate_envelope(json.dumps(envelope()).encode(), REPORT + b" ")

    def test_interrupted_execution_remains_interrupted_even_with_a_report(self):
        record = envelope(state="interrupted", exit_code=None)
        result = validate_envelope(json.dumps(record).encode(), REPORT)
        self.assertEqual(result["state"], "interrupted")
        self.assertIsNone(result["exit_code"])

    def test_missing_report_is_recorded_as_unavailable_without_fabricating_zero_results(self):
        record = envelope(state="unavailable", exit_code=None, report_sha256=None)
        result = validate_envelope(json.dumps(record).encode(), None)
        self.assertEqual(result["state"], "unavailable")
        self.assertIsNone(result["report_sha256"])
        self.assertNotIn("tests", result)

    def test_failed_or_cancelled_runs_can_preserve_their_partial_report(self):
        for state in ("failed", "cancelled"):
            with self.subTest(state=state):
                record = envelope(state=state, exit_code=1)
                result = validate_envelope(json.dumps(record).encode(), REPORT)
                self.assertEqual((result["state"], result["exit_code"]), (state, 1))

    def test_completed_run_requires_a_report_and_a_zero_exit_status(self):
        for changes, report in (
            ({"exit_code": 1}, REPORT),
            ({"exit_code": None}, REPORT),
            ({"report_sha256": None}, None),
        ):
            with self.subTest(changes=changes), self.assertRaises(EvidenceError):
                validate_envelope(json.dumps(envelope(**changes)).encode(), report)

    def test_failed_unavailable_and_report_presence_cannot_contradict_each_other(self):
        cases = (
            (envelope(state="failed", exit_code=0), REPORT),
            (envelope(state="unavailable"), REPORT),
            (envelope(report_sha256=None), REPORT),
            (envelope(), None),
        )
        for record, report in cases:
            with self.subTest(record=record), self.assertRaises(EvidenceError):
                validate_envelope(json.dumps(record).encode(), report)

    def test_unknown_fields_cannot_smuggle_public_or_trusted_status(self):
        for field in ("public", "trusted", "workflow", "token", "profile_url"):
            with self.subTest(field=field), self.assertRaises(EvidenceError) as failure:
                validate_envelope(json.dumps(envelope(**{field: "SECRET-CANARY"})).encode(), REPORT)
            self.assertNotIn("SECRET-CANARY", str(failure.exception))

    def test_enum_and_numeric_types_are_closed(self):
        invalid = (
            ("schema", True),
            ("schema", 2),
            ("access", "public"),
            ("kind", "shell"),
            ("state", "passed"),
            ("exit_code", False),
            ("exit_code", 0.0),
            ("exit_code", -1),
            ("exit_code", 256),
        )
        for field, value in invalid:
            with self.subTest(field=field, value=value), self.assertRaises(EvidenceError):
                validate_envelope(json.dumps(envelope(**{field: value})).encode(), REPORT)

    def test_identifiers_are_exact_digests_not_paths_or_arbitrary_labels(self):
        for field in (
            "run_id",
            "runner_commit",
            "catalogue_sha256",
            "stories_sha256",
            "expectations_sha256",
            "selection_sha256",
            "server_commit",
        ):
            with self.subTest(field=field), self.assertRaises(EvidenceError):
                validate_envelope(json.dumps(envelope(**{field: "SECRET-CANARY"})).encode(), REPORT)

    def test_a_distinct_server_commit_does_not_get_replaced_by_runner_identity(self):
        record = envelope(kind="benchmark", server_commit="f" * 40)
        result = validate_envelope(json.dumps(record).encode(), REPORT)
        self.assertEqual(result["server_commit"], "f" * 40)
        self.assertNotEqual(result["server_commit"], result["runner_commit"])

    def test_time_requires_an_offset_and_nonnegative_duration(self):
        for finished in ("2026-10-08T10:01:00", "2026-10-08", "bad", "2026-10-08T09:59:59Z"):
            with self.subTest(finished=finished), self.assertRaises(EvidenceError):
                validate_envelope(json.dumps(envelope(finished_at=finished)).encode(), REPORT)

    def test_duplicate_fields_and_nonfinite_json_are_not_silently_normalized(self):
        encoded = json.dumps(envelope())
        for raw in (
            encoded[:-1] + ', "access": "public"}',
            encoded.replace('"exit_code": 0', '"exit_code": NaN'),
            '{"broken":',
        ):
            with self.subTest(raw=raw), self.assertRaises(EvidenceError):
                validate_envelope(raw.encode(), REPORT)

    def test_valid_timezone_offsets_are_compared_as_instants(self):
        record = envelope(finished_at="2026-10-08T12:01:00+02:00")
        self.assertEqual(validate_envelope(json.dumps(record).encode(), REPORT), record)

    def test_impossible_dates_invalid_encoding_and_excessive_nesting_are_rejected(self):
        for raw in (
            json.dumps(envelope(started_at="2026-02-30T10:00:00Z")).encode(),
            b"\xff",
            b"[" * 2000 + b"]" * 2000,
        ):
            with self.subTest(size=len(raw)), self.assertRaises(EvidenceError):
                validate_envelope(raw, REPORT)

    def test_failed_execution_without_a_report_is_not_lost(self):
        record = envelope(state="failed", exit_code=2, report_sha256=None)
        self.assertEqual(validate_envelope(json.dumps(record).encode(), None), record)
