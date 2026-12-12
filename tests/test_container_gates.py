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
                self.assertEqual(roots[:3], ["mcp", "numpy", "sentence-transformers"])
                self.assertEqual(
                    set((target / "constraints.txt").read_text().splitlines()),
                    {"torch==2.14.1", "numpy==2.5.0", "sentence-transformers==5.1.0"},
                )
                report = {
                    "install": [
                        self.resolved("torch", "2.14.1+cpu", roots[-1].split(" @ ")[1], "a"),
                        self.resolved("NumPy", "2.5.0", "https://example.test/numpy.whl", "b"),
                    ]
                }
                resolution = target / "resolution.json"
                resolution.write_text(json.dumps(report))
                with patch("sys.argv", ["container_lock.py", "write", str(resolution)]):
                    container_lock.main()
                rendered = lock.read_text()
                self.assertEqual(
                    rendered.splitlines()[2:],
                    [
                        "numpy==2.5.0 \\",
                        "    --hash=sha256:" + "b" * 64,
                        roots[-1] + " \\",
                        "    --hash=sha256:" + "a" * 64,
                    ],
                )
                with patch("sys.argv", ["container_lock.py", "check"]):
                    container_lock.main()
                report["install"][0]["metadata"]["version"] = "wrong-version"
                resolution.write_text(json.dumps(report))
                with (
                    patch("sys.argv", ["container_lock.py", "write", str(resolution)]),
                    self.assertRaisesRegex(ValueError, "PDM requires"),
                ):
                    container_lock.main()
                self.assertEqual(lock.read_text(), rendered)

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
        for severity, status in (("HIGH", 1), ("CRITICAL", 1), ("MEDIUM", 0)):
            with self.subTest(severity=severity), tempfile.TemporaryDirectory() as directory:
                report = Path(directory) / "scan.json"
                report.write_text(
                    json.dumps(
                        {
                            "Results": [
                                {
                                    "Target": "fixture-image",
                                    "Vulnerabilities": [
                                        {
                                            "Severity": severity,
                                            "VulnerabilityID": "example",
                                            "PkgName": "package",
                                            "FixedVersion": "",
                                        }
                                    ],
                                }
                            ]
                        }
                    )
                )
                process = subprocess.run(  # noqa: S603 - local scanner with a generated report
                    [sys.executable, image_scan.__file__, str(report)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(process.returncode, status, process.stderr)
                self.assertIn(f"Publication gate: {status} High/Critical findings", process.stdout)
                if status:
                    self.assertIn(f"{severity} example package", process.stdout)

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

    def test_rendered_lock_pins_the_versions_pdm_locks(self):
        rendered = container_lock.LOCK.read_text()
        self.assertIn(f"\nmcp=={locked_version('mcp')} \\\n", rendered)
        self.assertIn(f"torch-{locked_version('torch')}%2Bcpu", rendered)

    def test_current_lock_checks_and_version_or_hash_drift_fails(self):
        container_lock.check()
        original = container_lock.LOCK.read_text()
        mcp, torch = locked_version("mcp"), locked_version("torch")
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "requirements.txt"
            with patch.object(container_lock, "LOCK", lock):
                for changed in (
                    original.replace("# PDM: ", "# PDM: stale"),
                    original.replace(f"mcp=={mcp}", "mcp==0.0.0"),
                    original.replace("--hash=sha256:", "--hash=sha256:invalid", 1),
                    original.replace(f"torch-{torch}%2Bcpu", "torch-0.0.0%2Bcpu"),
                ):
                    with self.subTest(lock=changed[:80]):
                        lock.write_text(changed)
                        with self.assertRaises(ValueError):
                            container_lock.check()

    def test_check_accepts_only_the_continuation_line_shape(self):
        original = container_lock.LOCK.read_text()
        single_line = original.replace(" \\\n    ", " ")
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "requirements.txt"
            lock.write_text(single_line)
            with patch.object(container_lock, "LOCK", lock), self.assertRaises(ValueError):
                container_lock.check()

    def test_lock_entries_must_be_a_continued_requirement_then_an_indented_hash(self):
        digest = "--hash=sha256:" + "a" * 64
        for text in (
            f"mcp==2.2.0\n    {digest}\n",
            f"mcp==2.2.0 \\\n  {digest}\n",
            f"mcp==2.2.0 \\\n{digest}\n",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                container_lock.requirements(text)
            self.assertEqual(str(caught.exception), "A dependency has no SHA-256 hash")

    def test_an_unpaired_lock_line_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            container_lock.requirements(f"mcp==2.2.0 \\\n    --hash=sha256:{'a' * 64}\nnumpy==1\n")
        self.assertEqual(str(caught.exception), "A dependency has no SHA-256 hash")

    def test_check_rejects_text_after_the_hash_digest(self):
        lines = container_lock.LOCK.read_text().splitlines(keepends=True)
        first_hash = next(i for i, line in enumerate(lines) if line.startswith("    --hash="))
        lines[first_hash] = lines[first_hash].rstrip("\n") + "junk\n"
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "requirements.txt"
            lock.write_text("".join(lines))
            with patch.object(container_lock, "LOCK", lock), self.assertRaises(ValueError):
                container_lock.check()

    def test_resolved_version_must_match_pdm_and_torch_must_be_cpu(self):
        report = {
            "install": [
                {
                    "metadata": {"name": "torch", "version": "2.14.1+cpu"},
                    "download_info": {
                        "url": "https://download.pytorch.org/whl/cpu/torch.whl",
                        "archive_info": {"hashes": {"sha256": "a" * 64}},
                    },
                }
            ]
        }
        with patch.object(container_lock, "versions", return_value={"torch": "2.14.1"}):
            text = container_lock.render(report)
            self.assertIn("torch @ https://download.pytorch.org/whl/cpu/", text)
            self.assertIn("--hash=sha256:" + "a" * 64, text)
            report["install"][0]["metadata"]["version"] = "2.14.0+cpu"
            with self.assertRaisesRegex(ValueError, "PDM requires"):
                container_lock.render(report)
            report["install"][0]["metadata"]["version"] = "2.14.1+cpu"
            report["install"][0]["download_info"]["url"] = "https://example.org/torch.whl"
            with self.assertRaisesRegex(ValueError, "CPU wheel index"):
                container_lock.render(report)

    def test_scan_blocks_high_and_critical_even_without_a_fix(self):
        vulnerabilities = [
            {"Severity": "HIGH", "VulnerabilityID": "one", "PkgName": "one", "FixedVersion": ""},
            {
                "Severity": "CRITICAL",
                "VulnerabilityID": "two",
                "PkgName": "two",
                "FixedVersion": "1.1",
            },
            {"Severity": "MEDIUM", "VulnerabilityID": "three", "PkgName": "three"},
        ]
        report = {"Results": [{"Target": "fixture-image", "Vulnerabilities": vulnerabilities}]}
        self.assertEqual(
            [v["VulnerabilityID"] for v in image_scan.findings(report)], ["one", "two"]
        )
        self.assertEqual(image_scan.findings({"Results": [{"Target": "clean"}]}), [])
        with self.assertRaises(ValueError):
            image_scan.findings(json.loads('{"Results": []}'))


class BaseImageTest(unittest.TestCase):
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
            ("container/Dockerfile.resolve", [" AS resolve", "FROM scratch AS report"]),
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
            "RUN /opt/venv/bin/python -m pip install --no-deps --no-index --no-compile /build/*.whl"
        )
        self.assertEqual(
            [line for line in dependencies.splitlines() if line.startswith("RUN ")],
            [
                "RUN dnf -y install python3.14-pip",
                "RUN python3.14 -m venv /opt/venv",
                requirements_install,
                wheel_install,
                "RUN /opt/venv/bin/python -m pip uninstall --yes pip",
            ],
        )
