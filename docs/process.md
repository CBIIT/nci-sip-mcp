# Project work process

## Running gates and collecting evidence

- **The shared lock is a named stop.** Ask the Coordinator before taking it, including for
  stability rounds, and wait for an explicit GO. A task GO does not grant the lock.
  [Owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7848895289).
- Before testing, inspect both `git diff` and `git diff --cached`. Use the worktree's own
  `.venv`. For archive controls, print the imported module paths and verify they point into the archive.
- Preserve raw output and exit codes. Read control failures at the intended assertion, not
  through a custom output parser. A paraphrase is not captured output. Before an expensive run,
  prove a new wrapper propagates both success and failure in the executing shell. A wrapper
  failure is not a test run.
- Run [stability rounds](../AGENTS.md#outside-in-test-design-and-review) as independent pytest
  invocations and count them from per-invocation JUnit.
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

### Tool pitfalls (not extra gates)

- `$SHELL` can differ from the executing shell. Use `bash` for Bash scripts and `exit_code`
  rather than zsh's read-only `status`.
- `pdm run` can reuse an active `VIRTUAL_ENV`. Unset it or set `PDM_IGNORE_ACTIVE_VENV=1`
  [to avoid borrowing another worktree's environment](https://github.com/CBIIT/nci-sip-mcp/issues/1267#issuecomment-7849555890).
- An editable install can [shadow an archive](https://github.com/CBIIT/nci-sip-mcp/issues/1263#issuecomment-7846225340).
  Put the archive's `src` first on `PYTHONPATH`, preceded by `acceptance/src` for harness controls.
- Keep `--basetemp` outside the checkout so nested pytest runs do not
  [inherit the wrong root](https://github.com/CBIIT/nci-sip-mcp/issues/1279#issuecomment-7855795081).
  Repeating a node ID can [run it just once](https://github.com/CBIIT/nci-sip-mcp/issues/929#issuecomment-7845472059).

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
   disagreements. Before changing Python, read CONTRIBUTING.md's Typing conventions.
   Identify gates, HANDOFF evidence, invariant tests and expected fixture moves.
   Record required owner decisions before implementation. Survey established tools
   before building infrastructure or tooling; record build-or-adopt on the issue. Before opening
   an issue, search open and closed issues by behaviour, module and upstream request. Update
   matches, split with sub-issues, and link related issues checked.
2. **Implement.** Create `issue/<n>-<slug>` in a separate worktree from current `main`. For
   behaviour changes, commit `test(<scope>): … (red)` first: tests only; quote the exact failing
   node and behavioural assertion from `pdm run pytest <node>`, not a setup error. Keep red and green
   commits; edit red tests in green only for required renames. Refactors: state "no behaviour
   change" in plan and commit body; test before and after. Docs need no red commit.
3. **Verify locally.** Before the first push of every PR, including test-only changes, run
   focused checks, applicable stability rounds and full locked `pdm run verify` without selectors
   on the candidate head. Verify runs the whole unit suite, acceptance self-tests, all-file hooks
   and the prepared fixture ratchet. CI checks coverage. Server-result changes require the whole
   harness and fixture ratchet. Record a distinct context or regression for any extra full suite.
4. **Review locally.** On that same head, review code, silent failures, tests, types, and comments/docs
   once. In the type review, check the diff against the Typing conventions in CONTRIBUTING.md.
   Check reds against the [outside-in rules](../AGENTS.md#outside-in-test-design-and-review).
   Does changed spec text state the caller contract? See
   [spec guidance](../CONTRIBUTING.md#specification-and-upstream-evidence).
   Fix real findings in one round; check fixes narrowly unless they expose a new finding.
5. **Open a draft.** Push the verified head and open a draft Conventional Commit PR into `main`.
   Link the issue or indexed batch plan in the body; use one PR per issue or indexed batch.
   Post the candidate HANDOFF on the draft so CI and Advisor review can run together.
   Watch exact-head CI with `gh run watch --exit-status`. The failure rules apply from draft.

   Implementers run all required controls. The Advisor reads all raw evidence and independently
   repeats one representative control on the pushed head, or all controls for inconsistent
   evidence, security or critical-feature changes, or stricter issue terms. Mark ready only
   after the Advisor records PASS on the draft's exact head. A draft push invalidates PASS:
   post the HANDOFF delta and obtain a new PASS. Do not request Copilot review in draft.

   **Updates.** Add commits; never force-push. Address Advisor findings in draft. Once ready,
   push only for verified Copilot findings, required-check failures or refresh. Review the delta
   since the last reviewed head and the contracts it affects; expand if new findings warrant it.
   Run focused tests and all-file hooks on each update except a qualifying refresh.

   **Refresh.** A refresh qualifies only if the before/after `main...head` HANDOFF digests
   match and the `main` delta since the last full Verify touches no PR paths and none of
   `pdm.lock`, `pyproject.toml`, `.pre-commit-config.yaml`, `tests/conftest.py`, `tests/fakes.py`,
   `tests/fixtures/` or `acceptance/`. Then use fresh PR CI instead of repeating focused tests,
   all-file hooks and Verify. Otherwise run one full locked Verify on the refreshed head.
   Commit hooks always run.
6. **Review the ready PR.** Copilot advises; it does not replace local review, CI or clearance.
   When marked ready and after every subsequent push, read all GraphQL `reviewThreads` and
   the latest exact-head Copilot review before the ready HANDOFF. Carry a review only for a
   qualifying refresh without a newer review. Fix verified findings
   in the PR; otherwise reply with evidence. Resolve only after pushing the fix or posting evidence.
   Link the review, each thread and its verdict with `unresolved=0` in the PR HANDOFF only.
   The Coordinator repeats both checks before Advisor clearance or merge.

   **Mutation advisory.** Use [Actions by default](../CONTRIBUTING.md#mutation-advisory).
   Neither completion nor a per-test kill gates HANDOFF or merge. Before the ready HANDOFF,
   the author records new or incomplete findings on the owning issue and links pending runs in
   the HANDOFF. The Coordinator routes late PR, main-only, manual-only and unresolved findings
   before artifacts expire, recording the responsible role and next action on the issue.
   Unchecked keys are not survivors. For each confirmed survivor, record a caller-visible test
   that kills it, explain contract equivalence or remove dead code. Never weaken security or
   critical-feature testing via the allowlist; kill such survivors in this or a tracked follow-up PR.
   Until [#907](https://github.com/CBIIT/nci-sip-mcp/issues/907) retires the legacy allowlist, record
   other additions' exact keys and reasons on the issue after Coordinator–Advisor consensus; the
   owner decides disagreements.
7. **Land.** The CI aggregate and all required checks must pass, with no unresolved threads.
   Workflow changes also need a green branch dispatch. After review, Coordinator and Advisor
   record exact-head clearance on the PR by consensus; only disagreements go to the owner.
   Each subsequent push invalidates clearance and needs fresh checks, delta review and clearance.

   One merge window: only the next unblocked item may refresh, once per landing. Outside holds,
   if Verify is due and no release is expected, allow one provisional local refresh and locked
   Verify during landing checks. Only the Coordinator watches the landing and signals any failure
   immediately. On failure, stop the provisional run cooperatively and reap its children at once.
   A failed landing discards Verify credit, not evidence; recovery gets the lock first.
   Slots wait for the Coordinator's green message, confirmed Release outcome and unchanged `main`
   and tested head before any push, HANDOFF, PR action or clearance. For expected releases, wait
   for the release and refresh the install after the tag.
   [Owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7816791043).

   The first unforced, unexplained required-test failure (including in
   locked Verify or a required dispatch), or any known flake recurrence, stops normal merges immediately.
   Preserve the first failed attempt, report to the Coordinator to assign recovery, and do not
   rerun. Resume only after the fix lands and `main` is green.

   Use `gh pr merge N --squash --subject "<title>" --body "" --match-head-commit <sha>`.
   Confirm landing CI, Audit, CodeQL, Release, release outcome and issue closure before the creator
   removes its branches, worktrees and processes.
8. **Communicate.** ≤100 words per comment: decision, reason, next action, evidence links. Read
   comments on resumption. `Closes #N` only if all done-when conditions are met; otherwise `Part of #N`.
   Never put a closing keyword (`close`, `fix`, `resolve`, or variants) next to an issue number
   unless closure is intended, even in a negation. Before clearance, check that
   `closingIssuesReferences` matches intent.
   [Accidental closure](https://github.com/CBIIT/nci-sip-mcp/issues/1139#issuecomment-7826489485).

   Send a direct [slot status](../CONTRIBUTING.md#send-a-slot-status) to the Coordinator at transitions
   and turn end: `SLOT <slot> <TYPE> #N: state; next step`. Own-pane messages do not count. Coordinator
   may retry a status request once. GO covers work through HANDOFF unless a named stop applies.
   - Draft `HANDOFF #PR`: PR comment with pushed branch, full base/head SHAs, digest from
     `git diff --full-index --no-renames <base>...<head> | shasum -a 256`, `pdm run python -VV`,
     Verify counts and one review table (area, finding, resolution).
   - Ready `HANDOFF #PR`: PR comment with exact head, issue link, done-when evidence, gates,
     review and thread verdicts, pending advisory links and open questions. Link prior evidence.
   - `QUESTION`: recommendation also on issue. `DONE`: closure without PR. `IDLE`: no next assignment.
     `WAITING`: named approval or GO. `BLOCKED`: missing input. `EMPTY`: no workable issue (no `#N`).
9. **Queue.** Order only in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649). One open PR
   per slot, including drafts. Start a cleared next issue only in its own current-`main` worktree
   with no shared files or dependency; no HANDOFF or PR until the earlier work merges. Prioritize
   in-review fixes, refresh, Verify and HANDOFF. Skip `blocked` (external wait); `decision` needs
   owner answer; `later` is deferred. Record estimates and target weeks, no dates for waiting work;
   edit slips in place with a one-line reason. Weekly four-line scorecard: shipped user-visible
   capabilities, successful live MCP calls and sources, open issues and net change (exclude PRs;
   report [API harmonization](https://github.com/CBIIT/nci-sip-mcp/milestone/159) separately
   from all other issues), review findings closed.

### Periodic full review

Every two weeks in active development, monthly otherwise: one full locked Verify of current `main`
on the local interpreter and five-area review of everything merged since the last full review.
Record full `main` SHA, `pdm run python -VV` and range; start the next range at that SHA. Coordinator
schedules in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649); file findings at normal priority.
First run: 30 December 2026, `f5796da1..main`.

Decision history: [pre-PR](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789879115),
[parallel work](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789912210),
[refresh](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789933694),
[periodic review](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789947399),
[pushes and Verify](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7790033483),
[draft review and cost reductions](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7856003993).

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
