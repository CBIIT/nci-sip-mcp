# Project work process

## Running gates and collecting evidence

- Coordinate shared-resource and `main`-dependent jobs. Run one heavy shared-resource job per
  machine at a time. A shared lock needs explicit Coordinator lock GO, not task GO. Isolated
  focused tests and hooks need no lock. Keep the tested checkout unchanged during execution.
- Inspect `git diff` and `git diff --cached` before testing. Use the worktree's own `.venv` from
  `pdm.lock`. For archive controls, print the imported module paths and verify they resolve into
  the archive.
- Preserve raw output and exit codes. Read the intended assertion in the raw failure, not a
  custom parser's paraphrase. Before an expensive run, prove a new wrapper propagates both exit
  outcomes in the executing shell. A wrapper failure is not a test run.
- When changing a shared test helper, find importers with `git grep` and run each importing test
  module ([wire regression](https://github.com/CBIIT/nci-sip-mcp/issues/1156#issuecomment-7826831949)).
- Stop owned children by PID. End wait loops when the watched file or process disappears; never
  match the wait loop's own command line.
- Before a live audit or benchmark projected over an hour, sample about 20 distinct workload
  items, or all when fewer. Record the projection and explain timing outliers on the issue before
  the full run. If selection is empty, record its exact source; without a sample, give no estimate.
- If a run falls over 25% behind its projection, find the cause before waiting longer. Stop
  cooperatively when cause or cost requires it.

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
Advisor decide: pass through upstream results and report gaps. Get separate owner approval
for required-context or ruleset changes. Operational authorizations, code ownership, security
approvals for permissions and settings, exact-head clearance and
[furnished-tag change control](../spec/acceptance.md) still apply.

The Coordinator assigns slots, schedules gates and merges, and routes reviews to the Advisor
([owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7892861154)).

The five-day dependency wait gives third-party releases time to be scrutinized. It still applies
to dependencies brought in by `terminology-semantic-index` (TSI). TSI is code we develop, so an
exact PyPI version with reviewed files and SHA-256 hashes in the locks has no age requirement.
Take a TSI security repair promptly, normally the same day, with a release of the server.
See [dependency age and security exceptions](../CONTRIBUTING.md#dependency-age-and-security-exceptions).

1. **Plan.** Before coding, edit the issue body (≤150 words): Goal, observable Done when, Out
   of scope, Estimate (tests, review, gates), and Blocked on if applicable. An umbrella body may
   index permanent batch plans with those fields; link the relevant plan from each PR. Follow
   `spec/` and correct issue disagreements. Before changing Python, read CONTRIBUTING.md's
   Typing conventions.
   Identify gates, HANDOFF evidence, invariant tests and expected fixture moves.
   Record required owner decisions before implementation. Survey established tools
   before building infrastructure or tooling; record build-or-adopt on the issue. Before opening
   an issue, search open and closed issues by behaviour, module and upstream request. Update
   matches, split with sub-issues, and link related issues checked. Plan and staging PASS are
   optional; required owner decisions still apply.
2. **Implement.** Create `issue/<n>-<slug>` in a separate worktree from current `main`. For
   behaviour changes, state Given/When/Then in the caller's words before implementation. Observe
   the intended red and retain the failing node and behavioural assertion from
   `pdm run pytest <node>`, not a setup error. Record the restored pass; no separate red commit
   is required. Refactors: state "no behaviour change" in the plan and commit body; test before
   and after.
3. **Verify.** Run focused tests and hooks locally; run targeted macOS proof for platform-sensitive
   changes. Before every draft, delta or ready HANDOFF, run `pdm run test` under the lock on the
   exact head. If the PR diff changes `acceptance/` or `test_support/`, also run
   `pdm run acceptance-selftest` under the lock. Use `--junitxml` for each suite. In the HANDOFF,
   cite the full tested SHA and each required suite's JUnit file.

   Before the same HANDOFF, run `pdm run lint` and the full docs test module
   (`pdm run pytest tests/test_docs.py`); report both results.
   Fix failing hooks; never skip them with `--no-verify` or `SKIP=`. Before HANDOFF,
   run 50 independent pytest rounds under `-n 4` for each new or changed test that starts a
   process or thread or relies on real timing or ports. Count rounds from per-invocation JUnit.
   Required PR CI is the Verify of record, including coverage and the prepared fixture ratchet.
   Server-result changes require the whole acceptance harness and fixture ratchet in CI.
   Outside the HANDOFF checks and the [periodic full review](#periodic-full-review), run a full
   local suite only for a distinct verification context or specific regression.
4. **Review locally.** On that same head, review code, silent failures, tests, types, and comments/docs
   once. In the type review, check the diff against the Typing conventions in CONTRIBUTING.md.
   Check reds against the [outside-in rules](../AGENTS.md#outside-in-test-design-and-review).
   Does changed spec text state the caller contract? See
   [spec guidance](../CONTRIBUTING.md#specification-and-upstream-evidence).
   Review which tests to keep. Fix real findings in one round; check fixes narrowly unless
   they expose a new finding.
5. **Open a draft.** After local verification, push and open a draft PR into `main`. Use a
   [Conventional Commit](https://www.conventionalcommits.org) title that reflects client impact.
   Link the issue or batch plan; use one PR per issue or indexed batch. Post the candidate HANDOFF.
   Watch exact-head CI with `gh run watch --exit-status`. The failure rules apply from draft.

   Implementers run all required controls. The Advisor reviews the diff and raw evidence once on
   the pushed draft head, then reviews substantive later deltas. Independent replay is optional,
   except that the Advisor replays every control for security and critical-feature changes. Mark
   ready after the Advisor's recorded PASS applies to the current draft head. Do not request
   Copilot review in draft.

   **Updates.** Add commits; never force-push. Address Advisor findings in draft. Once ready,
   push only for verified Copilot findings, required-check failures or refresh. Review the delta
   since the last reviewed head and the contracts it affects; expand if new findings warrant it.
   Run focused tests and hooks for the delta and the HANDOFF checks in step 3; post the evidence.
   Follow the refresh rule below for an unchanged PR diff.

   **Refresh.** Run commit hooks and require fresh passing PR CI on the merge result. Compare
   the before/after PR diffs and record the result. If the diff changes materially, obtain an
   Advisor delta review. A refresh by itself does not require full local Verify or another review
   of an unchanged diff. A HANDOFF on the refreshed head still requires the checks in step 3.
6. **Review the ready PR.** [Copilot is advisory](https://github.com/CBIIT/nci-sip-mcp/issues/956#issuecomment-7779985472);
   it does not replace local review, CI or clearance.
   When marked ready and after every subsequent push, read all GraphQL `reviewThreads` and
   the latest exact-head Copilot review before the ready HANDOFF. For a refresh with an unchanged
   reviewed diff and fresh passing CI, carry an earlier review only if there is no newer review.
   Fix verified findings in the PR; otherwise reply with evidence. Resolve only after pushing the
   fix or posting evidence.
   Link the review, each thread and its verdict with `unresolved=0` in the PR HANDOFF only.
   The Coordinator rechecks the review and threads before merge.

   **Mutation advisory.** Neither completion nor a clean verdict gates progress; no per-test
   kill or waiver is required. Route confirmed survivors. Keep `INCOMPLETE` visible and never
   call it clean. Open one follow-up for a systemic tool failure.
   See the [tool contract](../CONTRIBUTING.md#mutation-advisory).

   Kill confirmed security or critical-feature survivors in the PR or in a tracked follow-up PR;
   do not weaken that testing to dismiss a survivor.
7. **Land.** The CI aggregate and all required checks must pass, with no unresolved threads.
   Workflow changes also need a green branch dispatch. Before each merge, the Coordinator
   revalidates the final head, current base, required checks, applicable review, threads and release
   state, and records exact-head clearance on the PR. Report disagreements to the owner. A push
   invalidates clearance; revalidate before merging.

   The landing hold blocks **merges only**. Local work, pushes, PR updates and HANDOFFs may continue.
   The Coordinator watches the landing and signals any failure immediately. Merge in queue order
   after the Coordinator confirms the preceding landing is green, including its Release outcome.
   If a release was expected, wait for it and refresh the install after the tag.

   **Failures.** Preserve the first unforced, unexplained required-check failure or known-flake
   recurrence, stop the affected work, notify the Coordinator and do not rerun it. Ordinary
   explained development failures do not trigger this rule. A failure confined to a non-required
   job or non-standard local setup, including a known-flake recurrence there, blocks only the
   affected work until it reproduces in required CI or a clean standard run. A required-check
   failure isolated to a draft blocks that draft. Stop normal merges immediately only if a
   required-check failure under this rule cannot be isolated from `main` or required-check
   integrity. After a merge stop, resume only after recovery lands and `main` is green
   ([decision](https://github.com/CBIIT/nci-sip-mcp/issues/1368)).

   Use `gh pr merge N --squash --subject "<PR title>" --body "" --match-head-commit <sha>`.
   Before cleanup, confirm landing CI, Audit, CodeQL, Release, the release outcome and any
   intended issue closure. The creator removes its branches, worktrees and processes.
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
     `git diff --full-index --no-renames <base>...<head> | shasum -a 256`,
     focused test and hook results, step 3 HANDOFF check results, intended-red evidence for
     behaviour changes, and one review table (area, finding, resolution). Link required CI as the
     Verify of record once available.
   - Ready `HANDOFF #PR`: PR comment with exact head, issue link, done-when evidence, gates,
     step 3 HANDOFF check results, review and thread verdicts, and open questions.
     Link prior evidence.
   - `QUESTION`: recommendation also on issue. `DONE`: closure without PR. `IDLE`: no next assignment.
     `WAITING`: named approval or GO. `BLOCKED`: missing input. `EMPTY`: no workable issue (no `#N`).
9. **Queue.** Order only in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649). One open PR
   per slot, including drafts. Start a cleared next issue only in its own current-`main` worktree
   with no shared files or dependency; no HANDOFF or PR until the earlier work merges. Prioritize
   in-review fixes, refresh, required CI and HANDOFF. Skip `blocked` (external wait); `decision` needs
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
See the [periodic review decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7789947399).

### Acceptance and releases

No verification runs only after merge: provide a pull-request twin or an explicit tested exemption; publishing remains post-merge.

Follow the [acceptance ratchet and Local run contracts](../CONTRIBUTING.md#the-gates),
[release note rules](../CONTRIBUTING.md#release-notes) and
[release policy and recovery](../CONTRIBUTING.md#pull-requests-and-releases). Accepted commit
types come from `allowed_tags` in `pyproject.toml` and the matching title-workflow regex.
