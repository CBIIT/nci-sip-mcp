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
HOST = re.compile(r"(?<![\w.-])(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}(?![\w-]|\.\w)", re.I)
ACCOUNT = re.compile(r"(?<![a-f0-9])\d{12}(?![a-f0-9])", re.I)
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
        "cdk.out",
        "metadata.targets",
        "tool.pdm",
        "tool.pdm.scripts",
        "typing.annotated",
        "urllib.request",
        "urllib.request.proxyhandler",
        "tier.certificate",
        "profile.fixtures",
        "profile.issuer",
        "evidence.approved",
        "evidence.sharedwith",
        "release.retained",
        "release.stageseconds",
        "release.scratchgib",
    }:
        return True
    return value == "example.com" or value.endswith(
        (".test", ".invalid", ".example.com", ".whl", ".tar.gz", ".json", ".tar", ".py", ".toml")
    )


class PublicInputsTest(unittest.TestCase):
    def test_only_documentation_addresses_and_invented_accounts_and_hosts(self):
        for path in _files():
            with self.subTest(file=path.relative_to(ROOT)):
                text = path.read_text()
                self.assertFalse(any(len(set(n)) != 1 for n in ACCOUNT.findall(text)), "account")
                self.assertTrue(all(_public_ip(ip) for ip in IP.findall(text)), "IP address")
                literals = _literals(path, text)
                for line_number, line in enumerate(literals.splitlines(), 1):
                    for name in HOST.findall(line.lower()):
                        self.assertTrue(_public_name(name), f"host/email in literal {line_number}")
