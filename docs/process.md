# Project work process

## Running gates and collecting evidence

- Inspect the executing shell, not `$SHELL` alone. Run Bash-specific scripts explicitly with
  `bash`. In zsh, `status` is read-only; use `gate_status` or `exit_code`. Before an expensive
  run, exercise any new wrapper with cheap success and failure commands in that same shell;
  verify status capture and propagation. A wrapper failure is not a test run.
- Before testing, inspect both `git diff` and `git diff --cached`; staging does not change
  what tests execute. Preserve exact command output; never call a paraphrase captured output.
- **The shared lock is a named stop.** Ask the Coordinator before taking it, including for
  stability rounds, and wait for an explicit GO. A task GO does not grant the lock.
  [Owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7848895289).
- Use the worktree's own `.venv`. `pdm run` reuses an active `VIRTUAL_ENV`; unset it or set
  `PDM_IGNORE_ACTIVE_VENV=1` to avoid borrowing another worktree's environment.
  [Batch 18 evidence](https://github.com/CBIIT/nci-sip-mcp/issues/1267#issuecomment-7849555890).
- For scratch-archive controls, put the archive's `src` first on `PYTHONPATH`. For harness
  controls, put the archive's `acceptance/src` first, then its `src`. Print the imported module
  path in the control output and confirm it points into the archive, not the editable checkout.
  [Advisor control](https://github.com/CBIIT/nci-sip-mcp/issues/1263#issuecomment-7846225340).
- Run stability rounds as independent pytest invocations and count rounds from per-invocation JUnit.
  Pytest 9.2.0 ran a repeated node ID only once, both serially and with `-n 2`.
  [Deduplication check](https://github.com/CBIIT/nci-sip-mcp/issues/1267#issuecomment-7849555890) ·
  [Stability receipt](https://github.com/CBIIT/nci-sip-mcp/issues/929#issuecomment-7845472059).
- When changing a shared test helper, use `git grep` to find its importers and run every
  importing test module in focused checks.
  [Wire regression](https://github.com/CBIIT/nci-sip-mcp/issues/1156#issuecomment-7826831949).
- Stop owned child processes by their PID, including a `compliant_server.py` left by an
  interrupted self-test. Wait loops end when their watched file/process disappears and never
  match their own command line.
- Before a live audit or benchmark projected over an hour, sample about 20 distinct workload
  items, or all when fewer. For an empty selection record its exact source; never fabricate a
  sample. Explain timing outliers and record the projection in the issue before the full run.
  Do not invent an estimate when no sample can run.
- If a run falls over 25% behind its projection, find the cause before waiting longer.
  A new estimate is not a cause. Stop cooperatively when cause or cost requires it.

## How work is done

The government sponsor approves changes; the NCI SIP MCP project coordinator relays that approval.

**Decisions.** Record owner approval for tool additions/removals, caller-visible changes and
security changes, not for `spec/` paths or labels alone. Otherwise implementers and the Project
Advisor decide: pass through upstream results and report gaps. Operational authorizations,
code ownership, security approvals (permissions, settings, required contexts, rulesets),
exact-head clearance and [furnished-tag change control](../spec/acceptance.md) still apply.

Implementers report to the Coordinator session (Rex pane **Project Coordinator**), which
assigns slots from #649, schedules gates and merges, and routes reviews to the Advisor.

1. **Plan.** Before coding, edit the issue body (≤150 words): Goal, observable Done when, Out
   of scope, Estimate (tests, review, gates), and Blocked on if applicable. The body is the plan;
   history retains earlier wording. An umbrella body may hold its goal and index permanent
   batch plans with the same fields, linked from each PR. Follow `spec/` and correct issue
   disagreements. Before changing Python, read CONTRIBUTING.md's Typing conventions and name the
   constructs in the issue plan. Identify gates, HANDOFF evidence, invariant tests and expected
   fixture moves. Record required owner decisions before implementation. Survey established tools
   before building infrastructure or tooling; record build-or-adopt on the issue. Before opening
   an issue, search open and closed issues by behaviour, module and upstream request. Update
   matches, split with sub-issues, and link related issues checked.
2. **Implement.** Create `issue/<n>-<slug>` in a separate worktree from current `main`. For
   behaviour changes, commit `test(<scope>): … (red)` first: tests only; quote the exact failing
   node and behavioural assertion from `pdm run pytest <node>`, not a setup error. Keep red and green
   commits; edit red tests in green only for required renames. Refactors: state "no behaviour
   change" in plan and commit body; test before and after. Docs need no red commit.
3. **Verify.** Every PR, including test-only changes, runs full locked `pdm run verify` without selectors
   before its first HANDOFF, on that local head ([supersedes #1074](https://github.com/CBIIT/nci-sip-mcp/issues/1074)).
   The first step runs the whole unit suite with `pytest -n auto --dist worksteal`, without coverage.
   CI still checks coverage. Acceptance self-tests, all-file hooks and the prepared fixture ratchet follow.
   The whole-unit requirement applies to Verifies started after [#1138](https://github.com/CBIIT/nci-sip-mcp/issues/1138) lands.
   Server-result changes require the whole harness and fixture ratchet. Record a distinct context
   or specific regression as the reason for extra full suites. Workflow changes need a green
   branch dispatch before merge. Watch exact-head CI with `gh run watch --exit-status`; its
   aggregate and all required checks must pass.
   [Mutation is advisory](../CONTRIBUTING.md#mutation-advisory): it does not gate merges or require
   a per-test kill. Unchecked keys are not survivors. Never weaken security or critical-feature
   testing via the allowlist; kill such survivors with a test in the same or a tracked follow-up PR.
   Until [#907](https://github.com/CBIIT/nci-sip-mcp/issues/907) retires the legacy allowlist, record
   other additions' exact keys and reasons on the issue after Coordinator–Advisor consensus; the
   owner decides disagreements.
4. **Review.** On the local head, review code, silent failures, tests, types, and comments/docs
   once. In the type review, check the diff against the Typing conventions in CONTRIBUTING.md.
   Check reds against the [outside-in rules](../AGENTS.md#outside-in-test-design-and-review).
   Does changed spec text state the caller contract? See
   [spec guidance](../CONTRIBUTING.md#specification-and-upstream-evidence).
   Fix real findings in one round; check fixes narrowly unless they expose a new finding.

   Before the **PR HANDOFF**, the PR author records available new or incomplete Mutmut findings
   on the owning issue. If a run is still pending, link it in the PR HANDOFF. Do not wait for
   advisory results to hand off or merge. The Coordinator reviews and routes late PR findings,
   main-only or manual-only findings, and unresolved evidence before the artifacts expire. For each,
   the Coordinator records the responsible role and next action on the owning issue. For each
   confirmed survivor, the assigned role records a caller-visible test that kills it, explains
   contract equivalence, or removes dead code. The stricter security and critical-feature rule
   above still applies.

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
   `main` at the controlled SHA and link HANDOFF in the PR body. Use one PR per issue, except
   an umbrella issue may use one PR per indexed batch plan.

   Post-PR pushes are only for verified Copilot findings, required-check failures or refresh.
   Run focused tests and all-file hooks per push; PR CI stays comprehensive. Repeat full Verify
   only when the refresh rule requires it. On refresh, skip full Verify and carry prior Copilot
   review only if the before/after `main...head` HANDOFF
   digests match and the `main` delta since the last full Verify touches neither PR paths nor
   `pdm.lock`, `pyproject.toml`, `.pre-commit-config.yaml`, `tests/conftest.py`, `tests/fakes.py`,
   `tests/fixtures/` or `acceptance/`. Otherwise run one full locked Verify on the refreshed head.

   After required checks and review, Coordinator and Advisor record exact-head clearance on the
   PR by consensus; only disagreements go to the owner. Each push needs fresh checks, review and clearance.
   One merge window: only the next unblocked item may refresh, once per landing. Outside holds,
   if Verify is due and no release is expected, allow one provisional local refresh and locked
   Verify during landing checks. Watch landing independently, with an immediate cooperative stop
   and reap available. A failed landing discards Verify credit, not evidence; recovery gets the
   lock first. No push, HANDOFF, PR action or clearance until landing is green, the Release outcome
   is confirmed, and `main` and the tested head are unchanged. For expected releases, wait for the
   release and refresh the install after the tag.
   [Owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7816791043).

   The first unforced, unexplained required-test failure (including in
   locked Verify or a required dispatch), or any known flake recurrence, stops normal merges immediately.
   Preserve the first failed attempt, report to the Coordinator to assign recovery, and do not
   rerun. Resume only after the fix lands and `main` is green.

   Use `gh pr merge N --squash --subject "<title>" --body "" --match-head-commit <sha>`.
   Confirm landing CI, Audit, CodeQL, Release, release outcome and issue closure before the creator
   removes its branches, worktrees and processes.
6. **Communicate.** ≤100 words per comment: decision, reason, next action, evidence links. Read
   comments on resumption. `Closes #N` only if all done-when conditions are met; otherwise `Part of #N`.
   Never put a closing keyword (`close`, `fix`, `resolve`, or variants) next to an issue number
   unless closure is intended, even in a negation. Before clearance, check that
   `closingIssuesReferences` matches intent.
   [Accidental closure](https://github.com/CBIIT/nci-sip-mcp/issues/1139#issuecomment-7826489485).

   Send a direct [slot status](../CONTRIBUTING.md#send-a-slot-status) to the Coordinator at transitions
   and turn end: `SLOT <slot> <TYPE> #N: state; next step`. Own-pane messages do not count. Coordinator
   may retry a status request once. GO covers work through HANDOFF unless a named stop applies.
   - Pre-PR `HANDOFF #N`: issue comment with pushed branch, full base/head SHAs, digest from
     `git diff --full-index --no-renames <base>...<head> | shasum -a 256`, `pdm run python -VV`,
     Verify counts and one review table (area, finding, resolution).
   - `HANDOFF #PR`: ready-PR comment with exact head, issue link, done-when evidence, gates, thread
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
See [acceptance CI](../acceptance/README.md#ci-the-ratchet-on-expected-outcomes) for the live
comparison and supported scope; fixture success is not evidence of live access.

The `Local run` workflow copies documented setup commands. Change each command and its
workflow line together; `tests/test_local_run_workflow.py` records the few CI-only exceptions.

Releasing PRs (`feat`, `fix`, `perf`, `!`) need a `release-notes/<slug>.md` fragment using
the [required headings](../CONTRIBUTING.md#release-notes). Review coverage of all client-impacting
changes. Releases use eligible newly reachable non-merge messages, including bodies; the
highest bump wins. Blank-body squash commits contribute only their PR title. Accepted types
are `allowed_tags` in `pyproject.toml` and the matching title-workflow regex, not a second list.
Tags are `vX.Y.Z`; no version file or release commit is written to `main`.
[Release policy and recovery](../CONTRIBUTING.md#pull-requests-and-releases) owns the details.
