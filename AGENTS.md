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

**Decisions.** Record owner approval for tool additions/removals, caller-visible changes and
security changes, not for `spec/` paths or labels alone. Otherwise implementers and the Project
Advisor decide: pass through upstream results and report gaps. Operational authorizations,
code ownership, security approvals (permissions, settings, required contexts, rulesets),
exact-head clearance and [furnished-tag change control](spec/acceptance.md) still apply.

Implementers report to the Coordinator session (Rex pane **Project Coordinator**), which
assigns slots from #649, schedules gates and merges, and routes reviews to the Advisor.

1. **Plan.** Before coding, edit the issue body (≤150 words): Goal, observable Done when, Out
   of scope, Estimate (tests, review, gates), and Blocked on if applicable. Umbrellas may index
   permanent batch plans with the same fields, linked from each PR. Reconcile the issue to
   `spec/`. Before changing Python, read CONTRIBUTING.md's Typing conventions and name the
   constructs in the issue plan. Identify gates, HANDOFF evidence, invariant tests and expected
   fixture moves. Record required owner decisions before implementation. Survey established tools
   before building infrastructure or tooling; record build-or-adopt. Search open and closed issues by behaviour, module and
   upstream request; update matches, split with sub-issues, and link related issues checked.
2. **Implement.** Create `issue/<n>-<slug>` in a separate worktree from current `main`. For
   behaviour changes, commit `test(<scope>): … (red)` first: tests only; quote the exact failing
   node and behavioural assertion from `pdm run pytest <node>`, not a setup error. Keep red and green
   commits; edit red tests in green only for required renames. Refactors: state "no behaviour
   change" in plan and commit body; test before and after. Docs need no red commit.
3. **Verify.** Every PR, including test-only changes, runs full locked `pdm run verify <paths-or-nodes>`
   on the first HANDOFF head ([supersedes #1074](https://github.com/CBIIT/nci-sip-mcp/issues/1074)).
   This runs focused tests, acceptance self-tests, all-file hooks and the prepared fixture ratchet.
   Server-result changes require the whole harness and fixture ratchet. Record a distinct context
   or regression for extra full suites. Workflow changes need a green branch dispatch before merge. Watch
   exact-head CI with `gh run watch --exit-status`; its aggregate and all required checks must pass.
   [Mutation is advisory](CONTRIBUTING.md#mutation-advisory): review new or incomplete findings;
   it does not gate merges or require a per-test kill. Never weaken security or critical-feature
   testing via the allowlist; kill such survivors in the same or a tracked follow-up PR. Until
   [#907](https://github.com/CBIIT/nci-sip-mcp/issues/907) retires the legacy allowlist, record other
   additions' exact keys and reasons on the issue after Coordinator–Advisor consensus; the owner
   decides disagreements.
4. **Review.** On the local head, review code, silent failures, tests, types, and comments/docs
   once. In the type review, check the diff against the Typing conventions in CONTRIBUTING.md.
   Check reds against the [outside-in rules](#outside-in-test-design-and-review). Does changed
   spec text state the caller contract? See [spec guidance](CONTRIBUTING.md#specification-and-upstream-evidence).
   Fix real findings in one round; check fixes narrowly unless they expose a new finding.

   Copilot advises on ready PRs into `main` and new pushes; it substitutes for neither this review,
   CI nor clearance. After each PR push and before PR HANDOFF, read all GraphQL `reviewThreads`
   and latest exact-head Copilot review (except the carry under step 5). Fix verified findings
   in the PR; otherwise reply with evidence. Resolve after pushing the fix or posting evidence.
   Link every thread and verdict with `unresolved=0` in HANDOFF and record evidence in [#956](https://github.com/CBIIT/nci-sip-mcp/issues/956).
   Coordinator repeats both checks before Advisor review or merge; zero unresolved threads to merge.
5. **Land.** After steps 3–4, push the branch and post the issue HANDOFF, not a PR. Use new
   commits thereafter; never force-push. Changed pre-PR head: focused tests, all-file hooks,
   HANDOFF delta, Advisor delta recheck and full Verify only if the refresh rule requires it.
   The Advisor runs controls on the pushed head. On PASS, open a Conventional Commit PR into
   `main` at the controlled SHA and link HANDOFF in the PR body.

   Post-PR pushes are only for verified Copilot findings, required-check failures or refresh.
   Run focused tests and all-file hooks per push; PR CI stays comprehensive. Repeat full Verify
   only when the refresh rule requires it. On refresh, skip full Verify and carry prior Copilot
   review only if the before/after `main...head` HANDOFF
   digests match and the `main` delta since the last full Verify touches neither PR paths nor
   `pdm.lock`, `pyproject.toml`, `.pre-commit-config.yaml`, `tests/conftest.py`, `tests/fakes.py`,
   `tests/fixtures/` or `acceptance/`. Otherwise run one full locked Verify on the refreshed head.

   After required checks and review, Coordinator and Advisor record exact-head clearance on the
   PR by consensus; only disagreements go to the owner. Each push needs fresh checks, review and clearance.
   One merge window: refresh only the next unblocked PR to green `main`, once; verify its landing
   before refreshing another. A required-test flake stops normal merges: preserve the first failure,
   report to the Coordinator, and do not rerun. Resume only after the fix lands and `main` is green.

   Use `gh pr merge N --squash --subject "<title>" --body "" --match-head-commit <sha>`.
   Confirm landing CI, Audit, CodeQL, Release, release outcome and issue closure before the creator
   removes its branches, worktrees and processes.
6. **Communicate.** ≤100 words per comment: decision, reason, next action, evidence links. Read
   comments on resumption. `Closes #N` only if all done-when conditions are met; otherwise `Part of #N`.

   Send a direct [slot status](CONTRIBUTING.md#send-a-slot-status) to the Coordinator at transitions
   and turn end: `SLOT <slot> <TYPE> #N: state; next step`. Own-pane messages do not count. Coordinator
   may retry a status request once. GO covers work through HANDOFF unless a named stop applies.
   - Pre-PR `HANDOFF #N`: issue comment with pushed branch, full base/head SHAs, digest from
     `git diff --full-index --no-renames <base>...<head> | shasum -a 256`, `pdm run python -VV`,
     Verify counts and one review table (area, finding, resolution).
   - `HANDOFF #PR`: PR comment with exact head, issue link, done-when evidence, gates, thread
     verdicts and open questions.
   - `QUESTION`: recommendation also on issue. `DONE`: closure without PR. `IDLE`: no next assignment.
     `WAITING`: named approval or GO. `BLOCKED`: missing input. `EMPTY`: no workable issue (no `#N`).
7. **Queue.** Order only in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649). One open PR
   or pre-PR HANDOFF per slot. Start a cleared next issue only in its own current-`main` worktree
   with no shared files or dependency; no HANDOFF or PR until the earlier work merges. Prioritize
   in-review fixes, refresh, Verify and HANDOFF. Skip `blocked` (external wait); `decision` needs
   owner answer; `later` is deferred. Record estimates and target weeks, no dates for waiting work;
   edit slips in place with a one-line reason. Weekly four-line scorecard: shipped user-visible capabilities,
   successful live MCP calls and sources, open issues/net change, review findings closed.

### Periodic full review

Every two weeks in active development, monthly otherwise: one full locked Verify of current `main`
on the local interpreter and five-area review of everything merged since the last full review.
Record full `main` SHA, `pdm run python -VV` and range; start the next range at that SHA. Coordinator
schedules in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649); file findings at normal priority.
First run: 30 December 2026, `f5796da1..main`.

Owner decisions: [pre-PR](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789879115),
[parallel work](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789912210),
[refresh](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789933694),
[periodic review](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789947399),
[pushes and Verify](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7790033483).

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
