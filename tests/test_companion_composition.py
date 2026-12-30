"""Local composition separates public docs, bounded fixture workers and serving assets."""

import shlex
import tomllib
import unittest
from pathlib import Path

import yaml
from scripts.companion_lock import render

from nci_sip_mcp.config import DEFAULT_CALL_DEADLINE_SECONDS


class CompanionCompositionTest(unittest.TestCase):
    def setUp(self):
        self.compose = yaml.safe_load(Path("container/compose.local.yaml").read_text())

    def test_local_services_publish_only_loopback_and_have_resource_boundaries(self):
        common = {
            "platform": "linux/amd64",
            "read_only": True,
            "user": "65532:65532",
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
        }
        expected = {
            "documentation": common
            | {
                "image": "nci-si-docs:local",
                "ports": ["127.0.0.1:8080:8080"],
                "networks": ["documentation"],
                "pids_limit": 32,
                "mem_limit": "256m",
                "cpus": 0.5,
                "tmpfs": ["/tmp:rw,noexec,nosuid,size=16m,mode=1777"],  # noqa: S108
            },
            "administration": common
            | {
                "image": "nci-si-admin:local",
                "networks": ["validation"],
                "pids_limit": 128,
                "mem_limit": "2g",
                "cpus": 2,
                "stop_grace_period": "20s",
                "volumes": ["evidence:/state"],
                "tmpfs": ["/tmp:rw,noexec,nosuid,size=256m,mode=1777"],  # noqa: S108
            },
            "admin-ingress": common
            | {
                "image": "nci-si-docs:local",
                "entrypoint": ["python3.14", "-m", "scripts.companion_relay"],
                "ports": ["127.0.0.1:8081:8081"],
                "networks": ["access", "validation"],
                "pids_limit": 16,
                "mem_limit": "128m",
                "cpus": 0.5,
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python3.14",
                        "-c",
                        "import urllib.request; "
                        + "urllib.request.build_opener(urllib.request.ProxyHandler({}))"
                        + ".open(urllib.request.Request('http://127.0.0.1:8082/health',"
                        + "headers={'Host':'127.0.0.1:8081'}),timeout=3).read()",
                    ],
                    "interval": "10s",
                    "timeout": "5s",
                },
            },
            "mcp": common
            | {
                "image": "nci-sip-mcp:verified",
                "ports": ["127.0.0.1:8000:8000"],
                "networks": ["serving"],
                "pids_limit": 128,
                "mem_limit": "8g",
                "cpus": 4,
                "stop_grace_period": "60s",
                "environment": {
                    "NCI_SIP_EMBEDDING_MODEL": "/model",
                    "NCI_SIP_HTTP_AUTH_MODE": "trusted-local",
                },
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python",
                        "-c",
                        "import os, urllib.request; "
                        + "urllib.request.build_opener(urllib.request.ProxyHandler({}))"
                        + ".open('http://127.0.0.1:' + "
                        + "os.getenv('NCI_SIP_HTTP_PORT', '8000') + '/ready', timeout=3).close()",
                    ],
                    "interval": "30s",
                    "timeout": "5s",
                    "start_period": "180s",
                    "retries": 3,
                },
                # SQLite needs to write WAL files in /data; only the model mount is read-only.
                "volumes": [
                    "${NCI_SIP_LOCAL_INDEX:-../tmp/serving-index}:/data",
                    "${NCI_SIP_LOCAL_MODEL:-../tmp/serving-model}:/model:ro",
                ],
                "tmpfs": [
                    "/tmp:rw,noexec,nosuid,size=256m,mode=1777",  # noqa: S108
                    "/model-cache:rw,noexec,nosuid,size=16m,mode=1777",
                ],
            },
        }
        services = self.compose["services"]
        self.assertEqual(services.keys(), expected.keys())
        self.assertIs(self.compose["networks"]["validation"]["internal"], True)
        for name, service in services.items():
            with self.subTest(service=name):
                controls = {
                    key: value
                    for key, value in service.items()
                    if key not in {"profiles", "depends_on"}
                }
                self.assertEqual(controls, expected[name])

    def test_documented_docker_stop_timeout_exceeds_the_default_call_deadline(self):
        runbook = Path("docs/container.md").read_text(encoding="utf-8")
        command = next(line for line in runbook.splitlines() if line.startswith("docker run "))
        args = shlex.split(command.removesuffix("\\"))
        timeout = int(args[args.index("--stop-timeout") + 1])
        self.assertGreater(timeout, DEFAULT_CALL_DEADLINE_SECONDS)
        self.assertEqual(self.compose["services"]["mcp"].get("stop_grace_period"), f"{timeout}s")

    def test_each_service_has_exactly_its_independent_profile_and_dependencies(self):
        self.assertEqual(
            {
                name: (service.get("profiles"), service.get("depends_on"))
                for name, service in self.compose["services"].items()
            },
            {
                "documentation": (["docs"], None),
                "administration": (["companion"], None),
                "admin-ingress": (["companion"], ["administration"]),
                "mcp": (["mcp"], None),
            },
        )

    def test_runbook_documents_exact_independent_start_and_stop_commands(self):
        guide = Path("docs/local-guide.md").read_text(encoding="utf-8")
        commands = [
            "docker compose -f container/compose.local.yaml --profile docs up -d",
            "docker compose -f container/compose.local.yaml --profile companion up -d",
            "docker compose -f container/compose.local.yaml --profile docs "
            + "--profile companion up -d",
            "docker compose -f container/compose.local.yaml stop documentation",
            "docker compose -f container/compose.local.yaml rm -f documentation",
            "docker compose -f container/compose.local.yaml stop admin-ingress administration",
            "docker compose -f container/compose.local.yaml rm -f admin-ingress administration",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(command, guide)
        runbook = Path("docs/companion-containers.md").read_text(encoding="utf-8")
        self.assertIn("docker compose -f container/compose.local.yaml stop mcp", runbook)
        self.assertIn("docker compose -f container/compose.local.yaml rm -f mcp", runbook)

    def test_the_ingress_upgrade_leaves_administration_and_its_jobs_running(self):
        command = (
            "`docker compose -f container/compose.local.yaml --profile companion up -d "
            "--no-deps --force-recreate admin-ingress`"
        )
        for path in (
            "docs/companion-containers.md",
            "release-notes/companion-probe-and-local-run.md",
        ):
            with self.subTest(path=path):
                self.assertIn(command, Path(path).read_text(encoding="utf-8"))

    def test_the_runbook_tags_the_image_the_mcp_service_runs(self):
        # The container runbook builds :local; Compose would otherwise try to pull :verified.
        runbook = Path("docs/companion-containers.md").read_text(encoding="utf-8")
        self.assertEqual(self.compose["services"]["mcp"]["image"], "nci-sip-mcp:verified")
        self.assertIn("`docker tag nci-sip-mcp:local nci-sip-mcp:verified`", runbook)

    def test_committed_companion_dependencies_match_pdm_and_exclude_models(self):
        expected = render(tomllib.loads(Path("pdm.lock").read_text()))
        self.assertEqual(Path("container/companion-requirements.txt").read_text(), expected)
        self.assertNotIn("torch==", expected)
        self.assertNotIn("sentence-transformers==", expected)
        self.assertIn("numpy==", expected)
        self.assertIn("mcp==", expected)
