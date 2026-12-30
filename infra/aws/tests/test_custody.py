"""Check public files, not local environments, caches or synthesized private assemblies."""

import io
import re
import tokenize
import unittest
from ipaddress import ip_address, ip_network
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = {".venv", ".pytest_cache", ".ruff_cache", "__pycache__", "cdk.out", "tmp"}
DOC_NETS = tuple(
    map(ip_network, ["192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32"])
)
# Python tokenizes the literal suffix of an interpolated host separately, starting at '.'.
HOST = re.compile(r"(?<![\w-])(?:[a-z0-9_][a-z0-9_-]*\.)+[a-z]{2,}(?![\w-]|\.\w)", re.I)
ACCOUNT = re.compile(r"(?<![a-f0-9])(?:\d{12}|\d{4}-\d{4}-\d{4})(?![a-f0-9])", re.I)
UUID = re.compile(r"\b[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\b", re.I)
NETWORK_ID = re.compile(
    r"\b(?:(?:vpc|subnet|sg|tgw)-(?:[a-f0-9]{8}|[a-f0-9]{17})|(?:vpce|pl)-[a-f0-9]{8,17})\b",
    re.I,
)
EXAMPLE_IDS = {
    "vpc-0123456789abcdef0",
    "vpc-aaaaaaaaaaaaaaaaa",
    "vpc-bbbbbbbbbbbbbbbbb",
    "subnet-aaaaaaaaaaaaaaaaa",
    "subnet-bbbbbbbbbbbbbbbbb",
    "sg-aaaaaaaaaaaaaaaaa",
    "sg-bbbbbbbbbbbbbbbbb",
    "sg-ccccccccccccccccc",
    "sg-ddddddddddddddddd",
    "sg-eeeeeeeeeeeeeeeee",
    "vpce-aaaaaaaa",
    "pl-aaaaaaaa",
    "tgw-aaaaaaaa",
}
EXAMPLE_UUIDS = {
    "11111111-2222-3333-4444-555555555555",
    "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    "cccccccc-cccc-cccc-cccc-cccccccccccc",
}
BUCKET = re.compile(
    r"""(?:s3://|arn:aws:s3:::|["'](?:logBucket|deliveryBucket|bucket|BucketName)["']\s*:\s*["']"""
    r"""|["']access_logs\.s3\.bucket["']\s*,\s*["']Value["']\s*:\s*["']"""
    r"""|\b(?:bucket|log_bucket|BucketName)\s*=\s*["']|["']--bucket["']\s*,\s*["'])"""
    r"([a-z0-9][a-z0-9.-]{2,62})",
    re.I,
)
EXAMPLE_BUCKETS = {
    "example-stage-audit-000000000000",
    "example-assets-000000000000",
}
IP = re.compile(
    r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|(?<!\w)[a-f0-9:]*:[a-f0-9:]+:[a-f0-9:]*", re.I
)


def _files():
    for directory, children, names in ROOT.walk():
        children[:] = [name for name in children if name not in LOCAL]
        for name in names:
            if name not in {".pdm-python", ".python-version"}:
                yield directory / name


def _literals(path, text):
    if path.suffix != ".py":
        return text
    tokens = tokenize.generate_tokens(io.StringIO(text).readline)
    return "\n".join(
        item.string
        for item in tokens
        if item.type in {tokenize.STRING, tokenize.COMMENT, tokenize.FSTRING_MIDDLE}
    )


def _public_ip(value):
    try:
        ip = ip_address(value)
    except ValueError:
        return True
    return str(ip) == "127.0.0.1" or any(ip in network for network in DOC_NETS)


def _public_name(value):
    # IAM service principals and kms:ViaService identifiers are not tier hosts.
    if value in {
        "ecs-tasks.amazonaws.com",
        "cloudformation.amazonaws.com",
        "s3.us-east-1.amazonaws.com",
        "secretsmanager.us-east-1.amazonaws.com",
        "amazonaws.com",
        "com.amazonaws",
        "ecr.api",
        "ecr.dkr",
        "dkr.ecr",
        "tar.gz",
        "access_logs.s3.bucket",
        "access_logs.s3.enabled",
        "routing.http.drop_invalid_header_fields.enabled",
        "routing.http.preserve_host_header.enabled",
        "cdk.out",
        "metadata.targets",
        "tool.pdm",
        "tool.pdm.scripts",
        "typing.annotated",
        "importlib.metadata.version",
        "nci_sip_mcp.config",
        "os.environ",
        "urllib.request",
        "urllib.request.proxyhandler",
        "tier.certificate",
        "profile.evsstartspersecond",
        "profile.fixtures",
        "profile.issuer",
        "evidence.approved",
        "evidence.sharedwith",
        "release.retained",
        "release.stageseconds",
        "release.scratchgib",
        "app.py",
        "preflight.py",
        "workload.py",
        "sandbox.py",
    }:
        return True
    return value == "example.com" or value.endswith(
        (".test", ".invalid", ".example.com", ".whl", ".tar.gz", ".json", ".tar", ".toml")
    )


def _private_identifiers(text):
    if set(UUID.findall(text)) - EXAMPLE_UUIDS:
        yield "UUID"
    if any(len(set(n.replace("-", ""))) != 1 for n in ACCOUNT.findall(UUID.sub("", text))):
        yield "account"
    if set(NETWORK_ID.findall(text)) - EXAMPLE_IDS:
        yield "network ID"
    if set(BUCKET.findall(text)) - EXAMPLE_BUCKETS:
        yield "bucket"


def _violations(path, text):
    yield from _private_identifiers(text)
    if not all(_public_ip(ip) for ip in IP.findall(text)):
        yield "IP address"
    for name in HOST.findall(_literals(path, text).lower()):
        if not _public_name(name):
            yield "host/email"


class PublicInputsTest(unittest.TestCase):
    def test_only_documentation_addresses_and_invented_accounts_and_hosts(self):
        for path in _files():
            with self.subTest(file=path.relative_to(ROOT)):
                self.assertEqual(list(_violations(path, path.read_text())), [])

    def test_rejects_names_across_f_strings_and_dashed_accounts(self):
        # Assemble unapproved examples so the public-files check scans this file too.
        suffix = ".".join(("example", "org"))
        for sample, violation in [
            ('f"{N}.' + suffix + '"', "host/email"),
            ('f"https://{ELB}.' + suffix + '/a"', "host/email"),
            ('"https://gateway_a.' + suffix + '/x"', "host/email"),
            ('"gateway.' + 'py"', "host/email"),
            (repr("-".join(("1234", "5678", "9012"))), "account"),
        ]:
            with self.subTest(sample=sample):
                self.assertEqual(list(_violations(Path("app.py"), sample)), [violation])

    def test_only_named_example_network_ids_and_buckets_may_appear(self):
        for prefix in ("vpc", "subnet", "sg", "vpce", "pl", "tgw"):
            with self.subTest(prefix=prefix):
                sample = prefix + "-" + "0123abcd"
                self.assertEqual(list(_violations(Path("tier.json"), sample)), ["network ID"])
        bucket = "-".join(("private", "fixture"))
        for sample in [
            '{"bucket":"' + bucket + '"}',
            '{"logBucket": "' + bucket + '"}',
            '{"deliveryBucket":"' + bucket + '"}',
            "arn:aws:s3:::" + bucket + "/item",
            "s3://" + bucket + "/item",
            'BucketName="' + bucket + '"',
            '{"Key":"access_logs.s3.bucket","Value":"' + bucket + '"}',
        ]:
            with self.subTest(sample=sample):
                self.assertEqual(list(_violations(Path("tier.json"), sample)), ["bucket"])

    def test_rejects_unlisted_kms_key_and_acm_certificate_uuids(self):
        identifier = "-".join(("0123abcd", "abcd", "abcd", "abcd", "0123abcd4567"))
        for service, kind in (("kms", "key"), ("acm", "certificate")):
            with self.subTest(service=service):
                sample = f"arn:aws:{service}:us-east-1:000000000000:{kind}/{identifier}"
                self.assertEqual(list(_violations(Path("tier.json"), sample)), ["UUID"])
