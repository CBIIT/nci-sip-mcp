"""Postmerge-only work has an exact PR verifier or a bounded documented exemption."""

# ruff: noqa: E501 - exact workflow conditions and documentation rows are literal contracts.

import copy
import unittest
from pathlib import Path

import yaml
from advisory_contract import ENFORCE

ROOT = Path(__file__).resolve().parents[1]
CONDITIONS = {
    None: True,
    "always()": True,
    "github.event_name == 'pull_request'": True,
    "github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'": True,
    "github.event_name == 'pull_request' && github.base_ref == 'main'": True,
    "${{ !cancelled() }}": True,
    "${{ !cancelled() && needs.catalogue.outputs.work != '0' }}": True,
    "${{ !cancelled() && needs.resolved.result == 'success' && needs.resolved.outputs.mutants != '0' }}": True,
    "github.event_name != 'pull_request' || needs.changes.outputs.image == 'true'": True,
    "${{ !cancelled() && (github.event_name != 'pull_request' || needs.changes.outputs.companions == 'true') }}": True,
    "github.event_name == 'push' && github.ref == 'refs/heads/main'": False,
    "${{ !cancelled() && github.event_name == 'push' && github.ref == 'refs/heads/main' && needs.required.result == 'success' && needs.pages-package.result == 'success' && needs.documentation-audit.outputs.advisories == 'none' }}": False,
    "${{ !cancelled() && github.event_name == 'workflow_dispatch' && needs.required.result == 'success' && needs.pages-package.result == 'success' && needs.documentation-audit.outputs.advisories == 'none' }}": False,
    "needs.release.outputs.image_tag != ''": True,
    "needs.catalogue.outputs.work != '0'": True,
    "github.event_name == 'workflow_dispatch' || (github.event.workflow_run.conclusion == 'success' &&\n github.event.workflow_run.event == 'push' &&\n github.event.workflow_run.head_branch == 'main')": False,
    "github.event_name == 'workflow_dispatch'": False,
    "${{ !cancelled() && github.event_name == 'workflow_dispatch' && inputs.mutmut_proof }}": False,
    "github.event.pull_request.merged == true && startsWith(github.event.pull_request.head.ref, 'milestone/') && github.event.pull_request.head.repo.full_name == github.repository": False,
}
ROWS = {
    "mutation-monitor/catalogue": "ci/mutation calls the same read-only preflight on pull requests and branch dispatches; only zero production mutants and zero changed tests skip execution.",
    "mutation-monitor/baseline": "ci/mutation runs the same 4 unit, 8 self-test and 1 fixture baseline shards before merge, importing only complete same-run evidence.",
    "mutation-monitor/resolved": "ci/mutation resolves the same catalogue from all 13 same-run baseline fragments before merge, without recomputing coverage.",
    "mutation-monitor/mutation": "ci/mutation runs the same 32 fail-independent mutant shards before merge; standalone main and scheduled runs remain monitoring twins.",
    "mutation-monitor/verdict": "ci/mutation requires the same per-test report and fail-closed producer verdict before merge; tests-only zero resolved mutants never certify EMPTY.",
    "scorecard/analysis": "ci/test exact offline workflow contract; publication never runs on a PR event.",
    "ci/coverage-badges": "ci/coverage-badges-render; privileged mutation: publish rendered badge data only on main.",
    "ci/pages-deploy": "ci/pages-package; privileged mutation: deploy the same-run validated site only on fresh main.",
    "ci/pages-deploy-schedule": "ci/pages-deploy configuration test; read-only scheduling twin, run by branch dispatch, publishes nothing.",
    "ci/advisory-policy": "ci/test checks exact conditions, read-only permissions and real CLI report/error contracts; the fixture policy twin runs by branch dispatch before merge, publishes nothing.",
    "ci/mutmut-proof": "ci/test checks the exact opt-in job and Mutmut stats format; the bounded proof runs by branch dispatch before merge using that run's native coverage, publishes nothing.",
    "branch-cleanup/cleanup": "ci/test; privileged mutation: legacy cleanup after a milestone PR merges. Issue branch creators clean up after the main checks.",
    "release/release": "ci/test and pr-title/conventional; privileged mutation: create real tags and releases only after validated main.",
    "release/image": "ci/image uses the same image action; privileged mutation: registry and release publication; post-publication digest availability requires the published digest.",
    "release/local-installer": "local-installer/prepare and local-installer/local-installer use the same reusable verification; actual release tag identity is checked after tagging.",
    "release/publish": "ci/test covers the `release_notes publish` checks at the CLI boundary and the exact publish-job contract; privileged mutation: publish the assembled draft only after validated main.",
    "acceptance-live/acceptance-live": "Live drift exemption: measures real services; exact offline workflow tests run in PR CI, and workflow changes require an owner-authorized green branch dispatch before merge.",
}


def workflows():
    return {
        path.stem: yaml.safe_load(path.read_text())
        for path in (ROOT / ".github/workflows").glob("*.y*ml")
    }


def reachable(workflow, name, definitions, visiting=()):
    if name in visiting:
        raise ValueError("Cyclic workflow dependencies")
    job = workflow["jobs"][name]
    condition = job.get("if")
    allowed = CONDITIONS[condition]
    needs = job.get("needs", [])
    needs = [needs] if isinstance(needs, str) else needs
    dependencies = all(
        reachable(workflow, parent, definitions, (*visiting, name)) for parent in needs
    )
    return (
        allowed and (condition == "always()" or dependencies) and check_reusable(job, definitions)
    )


def check_reusable(job, definitions):
    if "uses" in job:
        target = Path(job["uses"]).stem
        called = definitions[target]
        if "workflow_call" not in called[True]:
            raise ValueError("Reusable workflow lacks workflow_call")
        return all(reachable(called, name, definitions) for name in called["jobs"])
    return True


def postmerge(definitions):
    found = set()
    for workflow, value in definitions.items():
        events = value[True]
        pr = events.get("pull_request", False)
        has_pr = "pull_request" in events and not (
            isinstance(pr, dict) and pr.get("types") == ["closed"]
        )
        for name in value["jobs"]:
            job_pr = reachable(value, name, definitions)
            if not (has_pr and job_pr):
                found.add(f"{workflow}/{name}")
    return found


class WorkflowTwinsTest(unittest.TestCase):
    def test_derived_postmerge_jobs_equal_the_documented_twin_or_exemption_table(self):
        self.assertEqual(postmerge(workflows()), set(ROWS))
        document = (ROOT / "CONTRIBUTING.md").read_text()
        table = document.partition("### Verification before merge\n")[2].split("\n## ", 1)[0]
        actual = {
            cells[0].strip().strip("`"): cells[1].strip()
            for line in table.splitlines()
            if line.startswith("| `")
            for cells in [line.split("|")[1:3]]
        }
        self.assertEqual(actual, ROWS)
        self.assertIn(
            "No verification runs only after merge: provide a pull-request twin or an explicit "
            "tested exemption; publishing remains post-merge.",
            (ROOT / "AGENTS.md").read_text(),
        )

    def test_unknown_conditions_and_unclassified_postmerge_jobs_cannot_pass(self):
        definitions = workflows()
        unknown = copy.deepcopy(definitions)
        unknown["ci"]["jobs"]["test"]["if"] = "new condition"
        with self.assertRaises(KeyError):
            postmerge(unknown)
        added = copy.deepcopy(definitions)
        added["release"]["jobs"]["unclassified"] = {"runs-on": "ubuntu-24.04"}
        self.assertEqual(postmerge(added) - set(ROWS), {"release/unclassified"})

    def test_release_verifiers_keep_the_same_actions_and_read_only_pr_authority(self):
        definitions = workflows()
        release = definitions["release"]["jobs"]
        self.assertEqual(
            [
                step
                for step in release["image"]["steps"]
                if step.get("uses") == "$/.github/actions/image"
            ],
            [{"uses": "$/.github/actions/image"}],
        )
        self.assertEqual(
            [
                step
                for step in definitions["ci"]["jobs"]["image"]["steps"]
                if step.get("uses") == "$/.github/actions/image"
            ],
            [{"uses": "$/.github/actions/image", "with": {"enforce": ENFORCE}}],
        )
        self.assertEqual(
            release["local-installer"]["uses"], "$/.github/workflows/local-installer.yml"
        )
        for workflow in ("ci", "local-installer", "local-run"):
            self.assertEqual(definitions[workflow]["permissions"], {"contents": "read"})
        self.assertEqual(
            definitions["local-installer"][True].get("workflow_dispatch", "absent"), None
        )
