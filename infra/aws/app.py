"""Offline CDK entry point."""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import aws_cdk as cdk
from preflight import Inventory, preflight, require
from sandbox import aliases, budget, network
from service import service

BUILDERS = {"service": service, "network": network, "aliases": aliases, "budget": budget}
INLINE_LIMIT = 51200


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record = dict(pairs)
    require(len(record) == len(pairs), "duplicate template key")
    return record


def synth(action: str, folder: Path, now: datetime, verify: Path | None) -> None:
    root = cdk.App(
        auto_synth=False,
        analytics_reporting=False,
        stack_traces=False,
        tree_metadata=False,
        context={"@aws-cdk/core:stackRelativeExports": True},
    )
    name = action.capitalize()
    stack = cdk.Stack(root, name, synthesizer=cdk.LegacyStackSynthesizer())
    BUILDERS[action](stack, folder, now)
    assembly = root.synth()
    manifest = json.loads((Path(assembly.directory) / "manifest.json").read_text())
    require(not manifest.get("missing"), "context lookup refused")
    template = assembly.get_stack_by_name(name).template
    body = json.dumps(template, separators=(",", ":"))
    require(len(body.encode()) <= INLINE_LIMIT, "template exceeds inline limit")
    if verify:
        raw = verify.read_bytes()
        require(len(raw) <= INLINE_LIMIT, "template exceeds inline limit")
        candidate = json.loads(raw, object_pairs_hook=_unique)
        require(
            json.dumps(candidate, sort_keys=True) == json.dumps(template, sort_keys=True),
            "unapproved template",
        )
    else:
        sys.stdout.write(body + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "shares", *BUILDERS])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--as-of", type=datetime.fromisoformat)
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        now = args.as_of or datetime.now(UTC)
        if args.action == "shares":
            sys.stdout.write(json.dumps(Inventory.read(args.folder, "senders").shares()) + "\n")
        elif args.action == "check":
            require(args.verify is None, "use service --verify to verify a template")
            preflight(args.folder, now)
        else:
            synth(args.action, args.folder, now, args.verify)
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"{exc}. No writes made.\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
