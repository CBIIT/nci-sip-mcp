import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import container_lock, image_scan

PDM_LOCK = Path(__file__).resolve().parents[1] / "pdm.lock"


def locked_version(name: str) -> str:
    """The version `pdm.lock` pins, read independently of container_lock."""
    packages = tomllib.loads(PDM_LOCK.read_text())["package"]
    return next(package["version"] for package in packages if package["name"] == name)


class ContainerGateTest(unittest.TestCase):
    def test_unrelated_pr_scan_reports_findings_without_failing_the_check(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "scan.json"
            summary = Path(directory) / "summary.md"
            output = Path(directory) / "outputs"
            report.write_text(
                json.dumps(
                    {
                        "Results": [
                            {
                                "Target": "fixture-image",
                                "Vulnerabilities": [
                                    {
                                        "Severity": "HIGH",
                                        "VulnerabilityID": "example",
                                        "PkgName": "package",
                                    }
                                ],
                            }
                        ]
                    }
                )
            )
            result = subprocess.run(  # noqa: S603 - real gate and fixed, offline scan report
                [sys.executable, image_scan.__file__, str(report), "--enforce", "false"],
                env=os.environ
                | {"GITHUB_STEP_SUMMARY": str(summary), "GITHUB_OUTPUT": str(output)},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("::warning::", result.stdout)
            self.assertIn("publishing is blocked", result.stdout)
            self.assertIn("publishing is blocked", summary.read_text())
            self.assertFalse(output.exists(), "Image scans must not publish Pages verdict outputs")

    def test_report_only_scans_still_refuse_missing_or_malformed_evidence(self):
        reports = (
            None,
            [],
            False,
            {},
            {"Results": []},
            {"Results": [{}]},
            {"Results": [[]]},
            {"Results": [{"Target": ""}]},
            {"Results": [{"Target": "image", "Vulnerabilities": None}]},
            {"Results": [{"Target": "image", "Vulnerabilities": [{}]}]},
            {"Results": [{"Target": "image", "Vulnerabilities": [None]}]},
            {"Results": [{"Target": "image", "Vulnerabilities": [{"Severity": "typo"}]}]},
            {
                "Results": [
                    {
                        "Target": "image",
                        "Vulnerabilities": [
                            {"Severity": "typo", "VulnerabilityID": "id", "PkgName": "pkg"}
                        ],
                    }
                ]
            },
            {
                "Results": [
                    {
                        "Target": "image",
                        "Vulnerabilities": [
                            {"Severity": "HIGH", "VulnerabilityID": "", "PkgName": "pkg"}
                        ],
                    }
                ]
            },
            {
                "Results": [
                    {
                        "Target": "image",
                        "Vulnerabilities": [
                            {"Severity": "HIGH", "VulnerabilityID": "id", "PkgName": 1}
                        ],
                    }
                ]
            },
        )
        for content in reports:
            with self.subTest(report=content), tempfile.TemporaryDirectory() as directory:
                report = Path(directory) / "scan.json"
                if content is not None:
                    report.write_text(json.dumps(content))
                result = subprocess.run(  # noqa: S603 - real gate with fixed invalid evidence
                    [sys.executable, image_scan.__file__, str(report), "--enforce", "false"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_generation_keeps_cpu_roots_and_hashes_for_each_resolved_dependency(self):
        pins = {"torch": "2.14.1", "numpy": "2.5.0", "sentence-transformers": "5.1.0"}
        torch_url = (
            "https://download.pytorch.org/whl/cpu/"
            f"torch-{pins['torch']}%2Bcpu-cp314-cp314-manylinux_2_28_x86_64.whl"
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "generated"
            lock = target / "requirements.txt"
            with (
                patch.object(container_lock, "versions", return_value=pins),
                patch.object(container_lock, "LOCK", lock),
                patch("sys.argv", ["container_lock.py", "prepare", str(target)]),
            ):
                container_lock.main()
                roots = (target / "roots.txt").read_text().splitlines()
                self.assertEqual(
                    roots, ["mcp", "numpy", "sentence-transformers", f"torch @ {torch_url}"]
                )
                self.assertEqual(
                    set((target / "constraints.txt").read_text().splitlines()),
                    {"torch==2.14.1", "numpy==2.5.0", "sentence-transformers==5.1.0"},
                )
                report = {
                    "install": [
                        self.resolved("torch", "2.14.1+cpu", torch_url, "a"),
                        self.resolved("NumPy", "2.5.0", "https://example.test/numpy.whl", "b"),
                    ]
                }
                resolution = target / "resolution.json"
                resolution.write_text(json.dumps(report))
                with patch("sys.argv", ["container_lock.py", "write", str(resolution)]):
                    container_lock.main()
                rendered = lock.read_bytes()
                self.assertEqual(
                    rendered.decode().splitlines()[2:],
                    [
                        "numpy==2.5.0 \\",
                        "    --hash=sha256:" + "b" * 64,
                        f"torch @ {torch_url} \\",
                        "    --hash=sha256:" + "a" * 64,
                    ],
                )
                with patch("sys.argv", ["container_lock.py", "check"]):
                    container_lock.main()
                for case, version, url, diagnostic in (
                    ("resolved version", "2.14.0+cpu", torch_url, "PDM requires"),
                    (
                        "CPU wheel origin",
                        "2.14.1+cpu",
                        "https://example.test/torch.whl",
                        "CPU wheel index",
                    ),
                ):
                    with self.subTest(case=case):
                        report["install"][0] = self.resolved("torch", version, url, "a")
                        resolution.write_text(json.dumps(report))
                        with (
                            patch("sys.argv", ["container_lock.py", "write", str(resolution)]),
                            self.assertRaisesRegex(ValueError, diagnostic),
                        ):
                            container_lock.main()
                        self.assertEqual(lock.read_bytes(), rendered)

    @staticmethod
    def resolved(name, version, url, digest):
        return {
            "metadata": {"name": name, "version": version},
            "download_info": {
                "url": url,
                "archive_info": {"hashes": {"sha256": digest * 64}},
            },
        }

    def test_scan_command_blocks_publication_with_a_nonzero_exit_status(self):
        high = {"Severity": "HIGH", "VulnerabilityID": "one", "PkgName": "one", "FixedVersion": ""}
        critical = {
            "Severity": "CRITICAL",
            "VulnerabilityID": "two",
            "PkgName": "two",
            "FixedVersion": "1.1",
        }
        medium = {"Severity": "MEDIUM", "VulnerabilityID": "three", "PkgName": "three"}
        for case, rows, status, findings in (
            ("high", [high], 1, ["HIGH one one"]),
            ("unfixed critical", [critical | {"FixedVersion": ""}], 1, ["CRITICAL two two"]),
            ("medium", [medium], 0, []),
            ("mixed", [high, critical, medium], 1, ["HIGH one one", "CRITICAL two two"]),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                report = Path(directory) / "scan.json"
                report.write_text(
                    json.dumps({"Results": [{"Target": "fixture-image", "Vulnerabilities": rows}]})
                )
                process = subprocess.run(  # noqa: S603 - local scanner with a generated report
                    [sys.executable, image_scan.__file__, str(report)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(process.returncode, status, process.stderr)
                gate = f"Publication gate: {len(findings)} High/Critical findings (fixable or not)"
                self.assertEqual(
                    process.stdout.splitlines()[: len(findings) + 1], [*findings, gate]
                )

    def test_scan_command_distinguishes_warning_findings_from_a_clean_verdict(self):
        fixtures = Path(__file__).parent / "fixtures/advisories"
        for case in ("found", "none"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "outputs"
                process = subprocess.run(  # noqa: S603 - fixed scanner and local reports
                    [
                        sys.executable,
                        image_scan.__file__,
                        str(fixtures / f"image-{case}.json"),
                        "--enforce",
                        "false",
                        "--output-advisories",
                    ],
                    env=os.environ | {"GITHUB_OUTPUT": str(output)},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(output.read_text(), f"advisories={case}\n")

    def test_current_lock_checks_and_version_or_hash_drift_fails(self):
        container_lock.check()
        original = container_lock.LOCK.read_text()
        mcp, torch = locked_version("mcp"), locked_version("torch")
        torch_pin = (
            "torch @ https://download.pytorch.org/whl/cpu/"
            f"torch-{torch}%2Bcpu-cp314-cp314-manylinux_2_28_x86_64.whl \\"
        )
        # A check of the entries present can pass even if a required root is absent.
        self.assertCountEqual(
            [line for line in original.splitlines() if line.startswith(("mcp==", "torch @ "))],
            [f"mcp=={mcp} \\", torch_pin],
        )
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "requirements.txt"
            with patch.object(container_lock, "LOCK", lock):
                for case, changed in (
                    ("PDM fingerprint", original.replace("# PDM: ", "# PDM: stale")),
                    ("MCP version", original.replace(f"mcp=={mcp}", "mcp==0.0.0")),
                    ("hash syntax", original.replace("--hash=sha256:", "--hash=sha256:invalid", 1)),
                    (
                        "CPU Torch version",
                        original.replace(f"torch-{torch}%2Bcpu", "torch-0.0.0%2Bcpu"),
                    ),
                ):
                    with self.subTest(case=case):
                        lock.write_text(changed)
                        with self.assertRaises(ValueError):
                            container_lock.check()

    def test_lock_entries_must_be_a_continued_requirement_then_an_indented_hash(self):
        digest = "--hash=sha256:" + "a" * 64
        for case, text in (
            ("missing continuation", f"mcp==2.2.0\n    {digest}\n"),
            ("short indent", f"mcp==2.2.0 \\\n  {digest}\n"),
            ("missing indent", f"mcp==2.2.0 \\\n{digest}\n"),
            ("inline hash", f"mcp==2.2.0 {digest}\nnumpy==1 {digest}\n"),
            ("unpaired tail", f"mcp==2.2.0 \\\n    {digest}\nnumpy==1\n"),
            ("digest suffix", f"mcp==2.2.0 \\\n    {digest}junk\n"),
        ):
            with self.subTest(case=case):
                with self.assertRaises(ValueError) as caught:
                    container_lock.requirements(text)
                self.assertEqual(str(caught.exception), "A dependency has no SHA-256 hash")


class BaseImageTest(unittest.TestCase):
    def test_server_copies_only_the_amd64_lock_from_the_root_build_context(self):
        instructions = Path("Dockerfile").read_text().splitlines()
        self.assertEqual(
            [
                line
                for line in instructions
                if line.startswith("COPY ") and line.endswith(" /build/requirements.txt")
            ],
            ["COPY container/requirements-amd64.txt /build/requirements.txt"],
        )
        self.assertEqual(
            [
                line
                for line in Path(".dockerignore").read_text().splitlines()
                if line.startswith("!container/")
            ],
            ["!container/", "!container/requirements-amd64.txt"],
        )

    def test_every_amazon_linux_stanza_uses_one_base_digest(self):
        root = Path(__file__).resolve().parents[1]
        base = re.compile(
            r"FROM (public\.ecr\.aws/amazonlinux/amazonlinux@sha256:[a-f0-9]{64})(.*)"
        )
        digests = set()
        for name, stages in (
            ("Dockerfile", [" AS base", "FROM base AS dependencies", "FROM base AS runtime"]),
            (
                "container/Admin.Dockerfile",
                [" AS base", "FROM base AS dependencies", "FROM base AS runtime"],
            ),
            ("container/Docs.Dockerfile", [""]),
            (
                "container/Dockerfile.resolve",
                [" AS resolve", "FROM resolve AS resolution", "FROM scratch AS report"],
            ),
        ):
            lines = (root / name).read_text().splitlines()
            with self.subTest(dockerfile=name):
                froms = [line for line in lines if line.startswith("FROM ")]
                match = base.fullmatch(froms[0])
                self.assertIsNotNone(match)
                self.assertEqual([match[2], *froms[1:]], stages)
                digests.add(match[1])
        self.assertEqual(len(digests), 1)

    def test_published_base_stages_upgrade_install_and_clean_in_one_layer(self):
        root = Path(__file__).resolve().parents[1]
        pin = (root / "container/expat-minimum.txt").read_text()
        expat = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+-[0-9]+\.amzn2023\.[0-9]+\.[0-9]+)\n", pin)
        self.assertIsNotNone(expat, "Expected one full Amazon Linux expat version in the pin file")
        minimum = expat[1]
        for name, packages in (
            ("Dockerfile", "python3.14 libgomp"),
            ("container/Admin.Dockerfile", "python3.14 libgomp"),
            ("container/Docs.Dockerfile", "python3.14"),
            ("container/Dockerfile.resolve", "python3.14 python3.14-pip"),
        ):
            source = (root / name).read_text().split("FROM base AS dependencies", 1)[0]
            with self.subTest(dockerfile=name):
                commands = [line for line in source.splitlines() if line.startswith("RUN dnf ")]
                expected = (
                    [
                        "RUN dnf -y upgrade --refresh",
                        f"RUN dnf -y install {packages}",
                    ]
                    if name.endswith(".resolve")
                    else [
                        (
                            f"RUN dnf -y upgrade --refresh && dnf -y install {packages} "
                            f"'(expat >= {minimum})' "
                            "&& dnf clean all"
                        )
                    ]
                )
                self.assertEqual(commands, expected)

    def test_server_build_removes_pip_before_copying_the_runtime_environment(self):
        source = Path("Dockerfile").read_text()
        dependencies = source.split("FROM base AS dependencies\n", 1)[1].split(
            "FROM base AS runtime\n", 1
        )[0]
        requirements_install = (
            "RUN /opt/venv/bin/python -m pip install --require-hashes --only-binary=:all: "
            "--no-compile --no-cache-dir -r /build/requirements.txt"
        )
        wheel_install = (
            "RUN --network=none /opt/venv/bin/python -m pip install "
            "--no-deps --no-index --no-compile /build/nci_sip_mcp-*.whl"
        )
        terminology_install = (
            "RUN --network=none cd /build && /opt/venv/bin/python -m pip install "
            "--no-deps --no-index --no-compile --require-hashes -r terminology-index.txt"
        )
        self.assertEqual(
            [line for line in dependencies.splitlines() if line.startswith("RUN ")],
            [
                "RUN dnf -y install python3.14-pip",
                "RUN python3.14 -m venv /opt/venv",
                requirements_install,
                terminology_install,
                wheel_install,
                "RUN /opt/venv/bin/python -m pip uninstall --yes pip",
            ],
        )
