# AGENTS.md

The one set of project instructions for agents and contributors. `CLAUDE.md` only imports
this file. Shared `.claude/settings.json` is tracked; personal settings and runtime artifacts
are ignored. Nothing tracked may depend on an untracked file.

## What this is

The NCI Semantic Infrastructure Program MCP server, built to production standards and likely
to become the production codebase, and the acceptance suite it and its successors are measured
by. Never describe it as a prototype, as in production, or by contract terms or documents outside
the repository. It is a lean wrapper over EVS and caDSR, plus the NCIt index, not a shadow of them.

Read the document that owns the detail rather than copying it here:

| Need | Source |
| --- | --- |
| Purpose, audiences and tool-group status | [README.md](README.md) |
| Setup, settings, tools, resources, errors and live-access policy | [QUICKSTART.md](QUICKSTART.md) |
| Commands, gates, typing and releases | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Components, implementation contracts, flows, storage and recorded EVS observations | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Dated functional evidence and upstream gaps | [Functional status](docs/functional-status.md), [upstream packages](docs/upstream/README.md) |
| Acceptance requirements, harness and ratchet | [acceptance/README.md](acceptance/README.md) |
| Delivery order and owner decisions | [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649) |

See [Specification and upstream evidence](CONTRIBUTING.md#specification-and-upstream-evidence)
for what belongs in `spec/` and how to update it. Tokens such as `A4.4`, `M2.2` and `X-22` are
specification IDs.
`OP-…` names platform operations, recorded in `acceptance/request-forms/` and `docs/upstream/`.
[Implementation plan](docs/implementation-plan.md) describes the implementation sequence.

## Engineering standards

- **The server stays a lean wrapper and invents nothing.** Never create, infer, default or
  backfill EVS/caDSR concepts, CDEs, forms, value domains, permissible values or their metadata.
  Every result value comes from this call's upstream response, the NCIt index's recorded EVS
  release, or the server's handling of the request (provenance, correlation, release pin,
  cursors, truncation and errors). An omitted upstream field stays absent. Report an upstream
  capability gap to its team and keep it visible; never rebuild it here. Workflows may bundle
  their own upstream results into responses or follow-up arguments, with provenance. Anything
  else is a caller-visible change and needs an owner decision.
- **Stay on the stated goal.** No adjacent work. Use the simplest structure that does the job:
  KISS, DRY, thin adapters over the registry, one error path, closed sets in `validation.py`,
  and no abstraction for a single use. Remove unused code, parameters, branches and files in
  the change that makes them unused, after checking consumers.
- **Tests protect behaviour, not a number.** Each checks a caller-observable result or an
  independent contract and can fail on a regression. Configuration tests assert exact property
  values, including conditions, permissions, dependencies, environments and commands, not
  substrings or list members. For version/digest pins only, read the authoritative source,
  validate full form and compare consumers instead of duplicating pins.
- **Coverage: the checked minimum is 95%, the aim is above 98%.** Local `pdm run test`
  measures core and scripts together. CI checks both the combined core-and-scripts and core-only
  minimums and warns on the combined aim; the harness checks its own minimum and aim. Cover real
  gaps, never pad coverage with assertion-free tests or tests that only check a mock was called.
- **Write maintainable code.** Functions stay below cyclomatic complexity 8, including nested
  functions and tests. Use meaningful names and comments that explain reasons.
- **Keep documentation in step.** Update it in the same change; the README answers the first
  questions briefly and links onward. Do not duplicate deeper documents.

### Architecture invariants

Read the relevant [implementation contracts](ARCHITECTURE.md#implementation-contracts) before
changing these paths. Keep these boundaries intact:

- The core has no dependencies. MCP, NumPy and sentence-transformers stay lazy; `server.py`
  cannot import MCP at module scope because the CLI imports it. Check migration notes and
  private SDK accessors before lifting the MCP bound; keep startup failures and real-SDK guards.
- Registry signatures own inputs; handler docstrings describe the tool contract to clients.
  Update them with behaviour. Profiles select the surface and caller policy can only narrow it.
- Use the shared deadline, HTTP client, input validation, audit/correlation scope and error
  serializer. A new bound needs a named constant with reason, evidence and remeasurement
  guidance, a spec `why`, an `inputSchema` entry and a QUICKSTART limits row.
- Raise a specific mapped exception or `PlatformError`; unexpected exceptions propagate.
  Do not add broad catches, turn an error into empty data, or turn an empty result into an
  error. Preserve the exact Form-by-ID absence exception; no message matching or second request.
- Credentials go only to their client's origin and are redacted. Never log or commit a
  credential. Diagnostics are JSON on stderr, without exception messages or upstream bodies;
  required completion audit records are never suppressed. Licence and attribution text pass
  through from upstream; keep no licence data of our own.
- Pin and verify EVS content releases; never fall back to another channel or silently
  rediscover a withdrawn session pin. Explicit calls do not change the implicit pin. Keep
  registry identity and timestamps exactly as supplied; invent no identifier or timezone.
- Keep `ncit_index` independent of MCP, `Context.index` read-only and operators behind the
  public factory. Use `LocalIndex._connect` for every database access. Preserve activation
  concurrency checks, single-release builds, rollback and bounded traversal/continuations.

## Commands and execution

Use PDM with Python 3.14 or newer. [Setup](CONTRIBUTING.md#set-up) builds `.venv` from
`pdm.lock`; run tests through `pdm run`, never bare `pytest`. Do not enable PDM's `use_uv`:
it rewrites `pyproject.toml` during installation. The package must be installed because its
version comes from installed metadata; refresh the install after a new tag.

```bash
pdm run pytest tests/test_index.py       # focused checks, no coverage floor
pdm run lint                            # Ruff and basedpyright
pdm run fmt                             # Ruff formatting
pdm run pre-commit run --all-files       # all commit-stage hooks
```

The complete commands live in [Everyday commands](CONTRIBUTING.md#everyday-commands).
Use the exact [prepared fixture ratchet](CONTRIBUTING.md#complete-fixture-ratchet) command;
keep `NCI_SIP_ACCEPTANCE_PREPARE` unset for `pdm run acceptance-selftest`.
The [tooling inventory](CONTRIBUTING.md#tooling-beyond-the-server) explains script consumers;
delete an obsolete operational script and its tests only after checking those consumers.

- Inspect the executing shell, not `$SHELL` alone. Run Bash-specific scripts explicitly with
  `bash`. In zsh, `status` is read-only; use `gate_status` or `exit_code`. Before an expensive
  run, exercise any new wrapper with cheap success and failure commands in that same shell;
  verify status capture and propagation. A wrapper failure is not a test run.
- Before testing, inspect both `git diff` and `git diff --cached`; staging does not change
  what tests execute. Preserve exact command output; never call a paraphrase captured output.
- Hooks are never skipped (`--no-verify`, `SKIP=`); fix a failing hook. Python tools run from
  the PDM environment pinned by `pdm.lock`. [The gates](CONTRIBUTING.md#the-gates) lists every
  check, including generated upstream packages and the exported installer requirements.
- Run one heavy local execution at a time per machine, shared across sessions. Never edit
  the executing checkout during a run. Preserve failed-run evidence separately before retrying.
- Stop owned child processes by their PID, including a `compliant_server.py` left by an
  interrupted self-test. Wait loops end when their watched file/process disappears and never
  match their own command line.
- Before a live audit or benchmark projected over an hour, sample about 20 distinct workload
  items, or all when fewer. For an empty selection record its exact source; never fabricate a
  sample. Explain timing outliers and record the projection in the issue before the full run.
  Do not invent an estimate when no sample can run.
- If a run falls over 25% behind its projection, find the cause before waiting longer.
  A new estimate is not a cause. Stop cooperatively when cause or cost requires it.
- Follow the [upstream access policy](QUICKSTART.md#upstream-access-and-ssis-transition).
  The caDSR credential is staging-only; automated tests are offline. Live examples use a scratch
  `NCI_SIP_DATA_DIR` so they do not alter the working directory's `.nci-si-mcp/` index.
- Name roles, never people, in code, issues and pull requests.

## How work is done

The government sponsor approves changes; the NCI SIP MCP project coordinator relays that approval.

**Product and engineering decisions.** A recorded owner decision is required only to add or remove
a tool, change what a caller sees, or make a security change. A path under `spec/` or a scope label
alone does not require an owner decision. Implementers and the Project Advisor settle other product
and engineering decisions: pass through what upstream returns and report the gap.

This decision rule does not replace security approvals for permissions, repository settings,
required contexts or rulesets. Existing operational authorizations, code ownership, exact-head
clearance and [furnished-tag change control](spec/acceptance.md) still apply.

The Coordinator session (Rex pane **Project Coordinator**) assigns Slots A and B from #649,
schedules gates and merges, and routes reviews to the Project Advisor. Implementers report to
the Coordinator session, not to the Project Advisor.

**Before starting:** Use a separate worktree from current `main`, record the issue plan, write
the red test first for behaviour changes, and identify the gates and HANDOFF evidence.

1. **Plan.** Edit the issue body in place, at most 150 words: Goal, observable Done when,
   Out of scope, Estimate (including tests, review and gates), and Blocked on when applicable.
   The body is the plan; history retains older wording. An umbrella issue body may instead
   hold its goal and a batch index; each batch plan, with the same fields, is recorded
   permanently before coding and linked from its PR. Compare the issue with `spec/`, follow
   the spec and correct disagreements. Before changing Python, read CONTRIBUTING.md's Typing
   conventions and name the constructs in the issue plan. Identify invariant tests and expected
   fixture moves. Record any required owner decision before implementation.
   Before building tooling or infrastructure, survey established tools and record the
   build-or-adopt decision in the issue.

   Before opening an issue, search open and closed issues for the same behaviour, module or
   upstream request. Update a matching issue instead of opening a duplicate; use sub-issues
   when splitting work. In the issue you update or open, link the related issues you checked.
2. **Implement.** Start `issue/<n>-<slug>` from `main`. For behaviour changes, commit a
   test-only `test(<scope>): … (red)` first, quoting the exact failing node and assertion from
   `pdm run pytest <node>`. Failure must show the behaviour, not a setup error. In the green
   commit change red tests only for required renames; preserve both commits on the PR branch.
   For pure refactors, state "no behaviour change" in the plan and commit body and run existing
   tests before and after. Documentation-only changes need no red commit.
3. **Verify.** Before pushing, run focused tests, `pdm run acceptance-selftest`,
   `pdm run pre-commit run --all-files` and the prepared fixture ratchet. PR CI is the
   comprehensive test gate. A test-only change, where every path in
   `git diff --name-only --no-renames main...HEAD` is under `tests/`, may leave the acceptance
   self-test and fixture ratchet to required PR CI: run its focused tests (every test that depends
   on the changed file when `tests/conftest.py`, `tests/fakes.py` or `tests/fixtures/` changes)
   and the hooks, and list the paths in the HANDOFF. An acceptance or self-test failure in CI
   on such a PR suspends this until its cause is found.
   An extra full suite needs a distinct verification context or
   specific regression and a recorded reason. Server-result changes reach the whole harness
   and fixture ratchet, never just unit tests. Workflow changes need a green branch dispatch
   before merge. Watch exact-head CI with `gh run watch --exit-status`; require its aggregate
   and all other required checks to pass. [Mutation stays advisory](CONTRIBUTING.md#mutation-advisory):
   review new or incomplete findings; advisory results do not gate merges or require a per-test
   kill. Never allowlist an exception that weakens security or critical-feature testing. Kill
   such a survivor with a test in the same PR or, at the latest, in a tracked follow-up PR.
   Until [#907](https://github.com/CBIIT/nci-sip-mcp/issues/907) retires the legacy allowlist,
   other additions need consensus between the Coordinator session and the Project Advisor, recorded
   on the issue with the exact key and its reason. The owner decides only if they disagree.
4. **Review.** Review the diff once across code, silent failures, tests, types, and comments
   and documentation. In the type review, check the diff against the Typing conventions in
   CONTRIBUTING.md. Check red evidence against the [outside-in rules](#outside-in-test-design-and-review).
   Post one PR table: area, finding, resolution. Fix real findings in one round; repeat the
   full review only if fixes expose a new finding. Use focused checks for specific findings.
   GitHub's Copilot code review adds an advisory review to each ready PR into `main` and each
   new push. It replaces neither this review, CI nor clearance; a Copilot approval is never
   project clearance. After each push and before HANDOFF, read all threads via GraphQL
   `reviewThreads` and the latest Copilot review at the exact head. Check findings against the
   change: fix verified findings in the same PR; reply on the thread with evidence otherwise.
   Resolve only after the fix is pushed or the evidence is posted. Link every thread and its verdict
   in HANDOFF with `unresolved=0`; record evidence in [#956](https://github.com/CBIIT/nci-sip-mcp/issues/956).
   The Coordinator session repeats the thread and exact-head review check before asking the
   Project Advisor or merging. Zero unresolved threads is a merge precondition.
5. **Land.** Open a Conventional Commit PR into `main`. After required CI and review pass,
   record full consensus between the Coordinator session and the Project Advisor as clearance on
   the PR, naming the exact head. Ask the owner for a clearance decision only if they disagree.
   A push needs fresh exact-head checks, review and clearance. Keep one PR in the merge window:
   update only the next unblocked PR to green `main`, once for its window, and verify its landing before
   updating another. If a required test flakes, fix it first; nothing else merges until that
   fix lands and `main` is green.
   Use `gh pr merge N --squash --subject "<title>" --body "" --match-head-commit <sha>`.
   Confirm CI, Audit, CodeQL and Release on the landing commit, release outcome and issue
   closure. Only then does the creator remove its branches, worktrees and processes.
6. **Communicate.** Comments are at most 100 words: decision, reason, next action, evidence
   links. Check comments when resuming. Use `Closes #N` only when all done-when conditions
   are met; otherwise `Part of #N`.

   Send the Coordinator session a direct one-line [slot status](CONTRIBUTING.md#send-a-slot-status)
   at each state transition and before ending a turn: `SLOT <A|B> <TYPE> #N: state; next step`.
   Replace `<TYPE>` with `HANDOFF`, `QUESTION`, `DONE`, `IDLE`, `WAITING`, `BLOCKED` or `EMPTY`.
   `HANDOFF #PR` follows a ready-PR `HANDOFF` comment with exact head, issue link, done-when
   evidence, gates, thread verdicts and open questions. `QUESTION #N` gives a recommendation
   and goes on the issue too. `DONE` means closure without a PR; `IDLE`, no next assignment;
   `WAITING`, a named approval or GO; `BLOCKED`, a missing input; `EMPTY`, no workable issue
   (omit `#N`). A message in the slot's own pane does not count. The Coordinator session may
   retry a status request once. GO covers the task through HANDOFF unless a named stop condition occurs.
7. **Queue.** Order lives only in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649).
   One implementer, one issue in flight. Skip blocked entries; `blocked` names an external
   wait, `decision` an owner answer, `later` deferred work. Record estimates and target weeks;
   waiting work has no delivery date. Edit slips in place with a one-line reason. The four-line
   weekly scorecard records user-visible capabilities shipped, successful live MCP calls and
   sources, open issues/net change, and review findings closed.

### Acceptance and releases

No verification runs only after merge: provide a pull-request twin or an explicit tested exemption; publishing remains post-merge.

Fixture CI compares every outcome with `acceptance/expected/fixture.json`, including expected
failures. Intentional moves use `pdm run acceptance-expected update acceptance/fixture.json`
from a fresh report and `pdm run acceptance-status` in the same PR. A base `passed` outcome
that regresses or disappears also needs its exact base-bound entry in
`acceptance/expected/regressions.yaml`. Review that diff, not merely the green CI badge.
See [acceptance CI](acceptance/README.md#ci-the-ratchet-on-expected-outcomes) for the live
comparison and supported scope; fixture success is not evidence of live access.

The `Local run` workflow copies documented setup commands. Change each command and its
workflow line together; `tests/test_local_run_workflow.py` records the few CI-only exceptions.

Releasing PRs (`feat`, `fix`, `perf`, `!`) need a `release-notes/<slug>.md` fragment using
the [required headings](CONTRIBUTING.md#release-notes). Review coverage of all client-impacting
changes. Releases use eligible newly reachable non-merge messages, including bodies; the
highest bump wins. Blank-body squash commits contribute only their PR title. Accepted types
are `allowed_tags` in `pyproject.toml` and the matching title-workflow regex, not a second list.
Tags are `vX.Y.Z`; no version file or release commit is written to `main`.
[Release policy and recovery](CONTRIBUTING.md#pull-requests-and-releases) owns the details.

## Tests

Every child program, SDK call and HTTP path has at least one test that really runs it; fakes
may cover the remaining cases. Core tests are offline `unittest.TestCase` classes, using
`from fakes import ...` (`tests/` is on pytest's path). `FakeEVS` honours `include` and rotates
batch reply order; never pair upstream results by position. `test_server.py` uses a real
in-process `mcp.client.Client`. See [test levels](CONTRIBUTING.md#test-levels).

### Outside in test design and review

Apply the [pinned outside-in skill](https://gist.githubusercontent.com/imaurer/ac31f596bcfd7f46afe1c7dceedcba21/raw/faf1bfda7316a647cf0bd5a03d433dae5a7d4fa2/outside-in-tests.md);
these rules are self-contained:

- State Given/When/Then in the caller's words before implementation. Demonstrate the intended
  failure, implement, then review which tests deserve to remain.
- Prefer MCP, CLI and HTTP boundaries. Test a component directly only for its independent
  contract, such as parsing, storage or ranking.
- Before adding a test, name the observable claim, plausible regression, existing coverage
  gap and real interface. No test-only production switches.
- Give each claim one owning test. Another layer needs a distinct contract or failure
  mechanism, not a repeated assertion. Retain behaviour, boundary tables, externally relied-on
  contracts and demonstrated regressions; remove scaffolding with no distinct claim.
- Review spies, setup-derived assertions and historical groupings for coupling. Names explain
  behaviour; neither mocking nor a unit-test label proves redundancy.
- Tests must be deterministic. Let child servers bind port 0 and report it; never release a
  reserved port for a child to bind. Synchronise on events, not `time.sleep`. Patched timing
  constants keep the production ratio with at least 3× margin. Run each new or changed test
  that starts a process or thread 50 times under `-n 4` before HANDOFF.
- Use coverage to locate gaps and focused sensitivity checks where needed. Replace a sole
  behavioural check before deleting it; consolidate in small, verified batches. Fix product
  defects rather than weakening expectations to get green.
