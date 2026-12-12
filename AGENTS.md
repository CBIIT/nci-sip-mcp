# AGENTS.md

Guidance for coding agents and contributors working in this repository. It is the one set of
project instructions; the README, QUICKSTART, CONTRIBUTING and ARCHITECTURE documents hold the
detail.

## What this is

The NCI Semantic Infrastructure Program MCP server, and the acceptance suite it and its successors are
measured by. Describe the repository as the NCI Semantic Infrastructure Program MCP server, built to
production standards and likely to become the production codebase: never as a prototype, never
as in production, and never by contract terms or documents outside the repository. It is a lean
wrapper over EVS and caDSR (plus the NCIt index), never a shadow of them; a functional gap in
an upstream system is reported to its team and stays visible here (see the first standard
below). The caDSR credential is issued for staging only. On 10 December the reactivated
credential worked for a CDE Match call and the staging v1 context-names GET ([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512)).
Automated tests use offline fixtures. The data element API, vmMatch and Form API 2.0 offer
anonymous operations in production; live tests follow the access guidance in QUICKSTART.md.
On 2 December 2026 a collaborator's MCP run recorded five staging CDE Match, five vmMatch
and two Form API OK observations; its server version and credential identity are unknown,
and it records no lists-of-values call ([dated evidence](docs/upstream/collaborator-2026-12-02.md)).
The ordered delivery queue is in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649).
`docs/functional-status.md` gives dated functional status and evidence, linked from README.md;
QUICKSTART.md holds the usage details.

Documentation, from short to detailed: `README.md` (what the repository is, who it is for, the
status per tool group), `QUICKSTART.md` (install and run; settings, tools, resources, error
codes), `CONTRIBUTING.md` (how to work on it: commands, gates, standards, releases),
`ARCHITECTURE.md` (components, the four main flows, the SQLite schema).

The specification of the required tools and their behaviour is owned by this repository. Its
source of record is the data in `spec/` (conventions, records, tools, requirements);
`docs/specification.md` is generated from it with `pdm run spec-render` and is never edited by
hand. Tokens such as `(A4.4)`, `M2.2` or `X-22` in code, tests and documents are convention and
requirement IDs from `spec/conventions.yaml` and `spec/requirements.yaml`; `OP-…` tokens such as
`OP-C10` name platform operations: those with recorded request forms are listed in
`acceptance/request-forms/`, and those raised with an upstream team in `docs/upstream/`. `docs/implementation-plan.md` plans the implementation, and `acceptance/` holds the
acceptance suite that tests the requirements (its README says how).

## Engineering standards

These are the owner's rules. They apply to every change.

- **The server stays a lean wrapper and invents nothing.** It never creates, infers, defaults or
  backfills content that EVS or caDSR manage: no concept, CDE, form, value domain or permissible
  value, and none of their properties or metadata. Every value in a result has one of three
  origins: what upstream returned in this call, what the NCIt index holds from a recorded EVS
  release, or the server's own handling of the request (provenance, correlation, release pin,
  cursors, truncation and error records). A field upstream omits stays absent; a capability
  upstream lacks is reported as the gap it is, never rebuilt here. Workflow and orchestration
  tools may bundle the results of their own upstream calls into one response or into a follow-up
  request's arguments; that is handling, and the provenance shows it. Anything else is a `spec/`
  decision, not a code change.
- **Never lose sight of the stated goal.** Do what the task asks; do not drift into adjacent work.
- **Tests are written for their value, always.** Each test verifies behaviour a user or caller
  could observe and must be able to fail on a regression. A test of a workflow or other
  configuration file asserts the exact value of each property it protects (a job's condition,
  permissions, dependencies, environment and commands), never a substring or one member of a list.
  For version and digest pins only, tests read values from their authoritative source and assert full form and cross-consumer consistency rather than repeating them; every other configuration property retains exact-value assertions.
- **Coverage: the checked minimum is 95%, the aim is above 98%.** Local `pdm run test` checks the
  core and scripts together. CI checks both the combined core-and-scripts and core-only minimums,
  and warns on the combined core-and-scripts aim; the acceptance harness checks its own minimum
  and aim. The gaps exist so that nobody pads
  coverage to pass a threshold. Take every real opportunity to cover untested behaviour; never
  write a test whose purpose is the number (no assertion-free tests, no tests that only check that
  a mock was called).
- **Design: KISS and DRY.** The simplest structure that does the job, one place for each fact,
  and the established architecture (thin adapters over the registry, one error path, closed value
  sets in `validation.py`). No abstraction for a single use.
- **Readable, maintainable, extendable code.** Small functions (cyclomatic complexity below 8 is
  a gate), names that say what a thing is, comments that give the reason.
- **Remove dead code.** Unused functions, parameters, branches and files go in the same change
  that makes them unused.
- **Documentation stays in step with the code**, in the same change. It is intuitive and layered
  (progressive disclosure): the README answers the first questions briefly and links onward.
  Less is more; nobody reads for hours.
- **One set of agent instructions; shared tool settings are tracked.** `AGENTS.md` holds every
  agent rule; `CLAUDE.md` only imports it. Shared tool settings in `.claude/settings.json` are
  tracked. Personal files and runtime artifacts are ignored, and nothing tracked may depend on
  an untracked file. A self-test in `tests/test_docs.py` enforces it.

## Commands

The project is managed with PDM (Python 3.14 or newer); `pdm install` builds `.venv` from
`pdm.lock` with the test and lint tools and the `server` and `index` extras.

```bash
pdm run test                              # whole suite, with the 95% coverage floor
pdm run pytest tests/test_index.py        # one file, no coverage floor
pdm run pytest tests/test_handlers.py -k LookupTest
pdm run lint                              # ruff check + basedpyright, the fast check
pdm run fmt                               # ruff format
pdm run pre-commit run --all-files        # every commit-stage hook, as the CI quality job runs them
pdm run mutation-gate                    # legacy local sensitivity check; CI uses a separate stock Mutmut advisory
NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE=required NCI_SIP_ACCEPTANCE_SECURITY_SERVER='python ../scripts/permissions_fixture.py' NCI_SIP_ACCEPTANCE_PREPARE='nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")' pdm run acceptance -n 4 --dist worksteal --report=fixture.json  # fixture mode, prepared as in CI
pdm run acceptance-expected check acceptance/fixture.json    # the report against the expected outcomes
pdm run acceptance-expected update acceptance/fixture.json   # rewrite the expected outcomes
pdm run acceptance-status                 # regenerate the functional-status tables
pdm run acceptance-selftest               # the acceptance harness's own tests
pdm run spec-render                       # regenerate docs/specification.md from spec/
pdm run quickstart-tools                  # regenerate the tool table of QUICKSTART.md from spec/
```

- **Know the executing shell.** At session start, use the tool's declared shell or inspect the
  current shell process; do not infer it from `$SHELL` alone. This workstation's command tool uses
  zsh. In zsh, `status` is a read-only special parameter: use `gate_status`, `exit_code` or another
  non-special name for exit-status capture. Run Bash-specific scripts explicitly with `bash`; a
  terminal tool named Bash does not imply its commands execute in Bash. Before an expensive run,
  exercise a new wrapper with cheap success and failure commands in the same shell and verify
  status capture and propagation. A syntax-only check cannot catch read-only-variable assignments.
  A wrapper failure before test launch is not a test run.
- **Distinguish the working tree from the index.** Before testing, inspect both `git diff` and
  `git diff --cached`: staging changes commit contents, not the files a test executes. Preserve
  the test command's exact output; never present a paraphrase as captured output.
- Run the tests through `pdm run` (`pdm run test`, `pdm run pytest ...`), never a bare `pytest`,
  so the project's environment and configuration apply.
- The tests are unittest-style and offline. They import shared doubles with `from fakes import
  ...`; `tests/` is on the path through the pytest configuration.
- Hooks are never skipped (`--no-verify`, `SKIP=`). A failing hook is fixed. The pre-push hook
  runs `pdm run test`. Besides Ruff and
  basedpyright (`src`, `scripts` and `acceptance/src`), the hooks run `scripts/validation/check_complexity.py`
  (every function below 8, nested ones and the tests included), `check_test_quality.py` (no test
  without a behaviour assertion; an assertion in a nested function or class that the test never
  uses does not count), vulture, gitleaks, zizmor, `scripts/upstream_requirements.py --check`
  (the upstream requirement packages are the current render of their catalogue), and the package-shipped
  installer lock exported from the `server` and `build` groups with
  `pdm export -G server -G build --no-default -o src/nci_sip_mcp/server-requirements.txt`. All Python tools run from the PDM
  environment, so `pdm.lock` decides their versions.
- `tests/test_docs.py`, `tests/test_server.py` and `tests/test_release_config.py` compare
  QUICKSTART.md, ARCHITECTURE.md and the title check with the code (settings and defaults, error
  codes, modules, tools, public arguments, resources, commit types). Change the document
  with the code.
- Do not enable PDM's uv mode (`use_uv`): it rewrites `pyproject.toml` during an install, which
  marks every installed version as locally modified.

```bash
pdm run nci-sip-mcp release-info      # live EVS
pdm run nci-sip-mcp index-sample C3262 C2991 C40704 C153397 C116938   # live EVS
pdm run nci-sip-mcp search "kinase inhibition" --mode hybrid           # local only
pdm run nci-sip-mcp lookup C3262 --live-only
pdm run nci-sip-mcp traverse C4817 --max-depth 3 --edge-type descendant
pdm run nci-sip-mcp serve
```

Every command opens the index in the data directory, `.nci-si-mcp/` relative to the working
directory. Set `NCI_SIP_DATA_DIR` to a scratch directory for experiments.

## Tooling beyond the server

The repository deliberately holds four things: the server (`src/`), the acceptance suite
(`acceptance/`), the documentation site hosted alongside the MCP,
and the validation companion with its benchmark and evaluation tooling. `scripts/` serves the
last two and the suite's CI; each family below is operational, and what depends on it says why.

| Family | Scripts | Entry point | Depended on by |
|---|---|---|---|
| Gates | `validation/check_complexity.py`, `validation/check_test_quality.py`, `dependency_age.py`, `dependency_lock.py` | pre-commit hooks; the `audit` job; `pdm run lock` | every commit, the CI `quality` job; every committed dependency lock; reviewed dependency refreshes |
| Acceptance in CI | `acceptance_http.py`, `permissions_fixture.py`, `upstream_requirements.py`, `ssis_contracts.py` | `pdm run acceptance-http`; the `acceptance` job's environment; a pre-commit hook; `pdm run python -m scripts.ssis_contracts` | the `acceptance` and `acceptance-http` jobs, weekly `Acceptance (live)` Shared SI contracts, `docs/upstream/` |
| Server container | `container_lock.py`, `container_smoke.py`, `image_scan.py`, `image_publish.py`, `Dockerfile` | the CI `image` job, the Release workflow | the published image |
| Release notes | `release_notes.py`, `release_ci.py` | the `release.yml` prepare step; `release-notes-preview.yml`; the manual `recover` command; the `publish release` job | every release body, every draft release and its final publication |
| Documentation site | `docs_site.py`, `docs_links.py`, `docs_stories.py`, `site_assets.py`, `static_server.py`, `companion_context.py`, `companion_lock.py`, `container/Docs.Dockerfile` | `pdm run docs-build`; the `documentation` and `companions` jobs | the hosted site |
| Validation companion | `portal*.py`, `operator_*.py`, `evidence_*.py`, `companion_entry.py`, `companion_relay.py`, `companion_smoke.py`, `container/Admin.Dockerfile`, `container/compose.local.yaml` | `pdm run portal`, `pdm run operator-worker`; the `companions` job | `docs/local-validation.md`, `docs/companion-containers.md` |
| Benchmarks and evaluation | `benchmark*.py`, `http_measurement.py`, `assisted_evaluation.py`, `assisted_scoring.py` | `pdm run benchmark-http`; the companion's workers | `docs/benchmark.md`, `docs/assisted-evaluation.md` |
| Shared process helpers | `processes.py` | imported by the acceptance, container, companion, operator and benchmark scripts | every script that owns or waits for a process |
| Shared formats, vocabularies, lock lines and files | `formats.py`, `vocabulary.py`, `requirements_lock.py`, `operator_files.py` | imported by the evidence, portal, docs, operator, benchmark and lock scripts | every script that checks a hash, job id or release tag, every run and job stop reason and state, both requirement locks, and every atomic JSON write |
| Test wheel builds | `exact_tree_wheel.py` | imported by the identity wheel smoke tests | `tests/test_traffic_identity_cli.py`, `acceptance/selftests/test_traffic_identity_cli.py` (a wheel of the exact working tree, uncommitted edits included) |
| README badges | `coverage_badges.py` | the CI `coverage-badges` job | the README |
| Test reports | `junit_summary.py` | CI unit and self-test report steps | per-run summaries and JUnit artifacts |
| Workflow setup | `github_setup.py` | `pdm run github-setup` | repository maintainers; the live workflow's credential inventory |

A script that served an ephemeral purpose and is no longer needed to operate or maintain the
server, the suite or the site is removed with its tests, after verifying that nothing depends on
it.

## Acceptance suite and its CI ratchet

`acceptance/` tests the requirements in `spec/` against the server. The CI job `acceptance
(fixture)` runs it against the recorded fixtures and compares every test's outcome with
`acceptance/expected/fixture.json`. The job stays green while tools are not implemented or fail,
and fails when an outcome differs from the expected one. A change that moves an outcome on purpose
updates that file in the same pull request, written with `pdm run acceptance-expected update` from
a fresh report, and `pdm run acceptance-status` updates the functional-status tables that follow from it; the
diff of `expected/fixture.json` is what the review reads. A base `passed` outcome that regresses or
is removed also needs its exact base-bound transition in `acceptance/expected/regressions.yaml`.
The `Acceptance (live)` workflow is configured for serial EVS/protocol cases in the `evs-only`
environment, without live preparation, by hand and every Monday. Index-dependent live cases
are NOT RUN; caDSR, cross-domain and workflow test files are not selected and remain fixture evidence.
Protocol resource cases for held surfaces report skipped with the #383 credential gap;
the mixed gate calls every permitted surface, and resource checks use the live content pin.
The separate anonymous Shared SI query-contract step still runs. Live outcomes are not ratcheted,
but the weekly run fails when a selected fixture-passing case fails live (upstream drift).
Its job timeout is checked against the recorded serial branch-dispatch duration before merge;
the weekly fixture step selects the same cases for comparison. Full fixture coverage remains
in PR CI, and workflow permissions are unchanged.
The `Local run` workflow (`local-run.yml`) walks the documented setup on `macos-latest` and
`ubuntu-24.04`: every `run:` line is copied from the document that tells a developer to run it,
and `tests/test_local_run_workflow.py` lists the few CI-only lines with their reasons. Change a
documented command and its workflow line together.
The harness has its own
tests (`pdm run acceptance-selftest`, the `selftest` CI jobs). `acceptance/README.md` has the
detail.

## Pull requests and releases

No verification runs only after merge: provide a pull-request twin or an explicit tested exemption; publishing remains post-merge.

- Every change reaches `main` through a squash-merged pull request. Use the Conventional Commit
  PR title (`feat: ...`, `fix(scope): ...`) as the landing commit subject and leave its body blank.
- After CI passes on `main`, releases follow eligible newly reachable non-merge commit
  messages since the last tag, including their bodies. For a blank-body squash commit, only the
  PR title is used. The highest eligible bump wins: `feat` bumps the minor version,
  `fix` and `perf` the patch, `!` the minor while below 1.0; other types release nothing.
  Tags are `vX.Y.Z`. Nothing is written back to `main`.
- Every pull request that can release (`feat`, `fix`, `perf`, `!`) needs a release-note fragment,
  `release-notes/<slug>.md`, with the headings in CONTRIBUTING.md's "Release notes". The Release
  workflow fails before the tag when a release is due and no valid fragment is pending; an invalid
  fragment anywhere in the tree fails it whether or not a release is due. The reviewer checks that
  the fragments cover the client-impacting changes of the release range.
- The accepted types are `allowed_tags` in `[tool.semantic_release.commit_parser_options]` and the
  regex in `.github/workflows/pr-title.yml`; a test keeps them equal. semantic-release reads no
  other list (`other_allowed_tags` alone leaves a type unparseable).
- If a release is missing although `main` is green: `gh workflow run release.yml`.
- The package version is derived from the nearest tag at install or build time; it is written in
  no file. Run `pdm install` after a new tag to refresh it.

## How work is done

> **Trial, 6–13 December 2026:** the [owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7450043617) overrides this section and the clearance, closeout and queue rules for the trial. The [#906 owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/906#issuecomment-7641626836) makes mutation advisory once the existing debt is captured, while retaining the other required checks and mandatory Tests review.

1. **Delivery.** Issue → `issue/<n>-<slug>` from `main` → red commit, green commit → local
   gates → Conventional Commit PR into `main` → required CI → review → exact-head
   clearance → blank-body squash → check `main` and the release → delete the branch.

   For a behaviour change, commit a test-only `test(<scope>): … (red)` first. Quote the test
   node and failing assertion line exactly as `pdm run pytest <node>` printed them. The failure
   must demonstrate the behaviour, not a setup error. In the green commit, change red tests only
   for required renames. Preserve the two commits on the PR branch. For a pure refactor, say
   "no behaviour change" in the plan and commit body and run existing tests before and after.
   Documentation-only changes do not need a red commit.

   Run `pdm run test`, `pdm run acceptance-selftest`, `pdm run pre-commit run --all-files` and
   the prepared fixture ratchet from [Commands](#commands). If outcomes intentionally move,
   update the expected file and functional status; record any required base-bound regression.
   For a workflow change, dispatch it on the issue branch and require a green run before merge.
   Wait for all required checks to pass on the current head. Stock Mutmut runs separately on
   touched functions, using core unit tests or acceptance self-tests. Review new and incomplete
   results without treating a surviving mutant as a merge blocker or requiring a per-test kill.
   Keep independent test claims, behavioral red/green for bug fixes, and deterministic assertions.

   The government sponsor approves changes; the NCI SIP MCP project coordinator relays that
   approval.

   Merge only after the owner records clearance in the PR and names the head commit.
   A push requires fresh clearance.
   Use `gh pr merge N --squash --subject "<title>" --body "" --match-head-commit <sha>`.
   Confirm CI, Audit, CodeQL and Release on the `main` commit, the release outcome, and any issue
   closure. After those checks, the creator removes its branches, worktrees and processes.

2. **Plan.** Edit the issue body in place (at most 150 words): Goal · Done when (observable) ·
   Out of scope · Estimate (including tests, review and gates) · Blocked on (if applicable).
   The body is the plan; use its edit history for prior wording. Read the issue against `spec/`;
   when they differ, follow `spec/` and correct the issue. Before changing Python, read
   CONTRIBUTING.md's Typing conventions and name the constructs in the issue plan. Note
   expected fixture outcome moves and the tests that protect relevant invariants.
   Require a recorded owner answer before coding only for changes
   to `spec/`, security invariants, workflow permissions or scope. Do not change settings or
   rulesets without the owner's approval.

3. **Review.** Review the PR diff once across five areas: code, silent failures, tests, types,
   and comments and documentation. In the type review, check the diff against the Typing
   conventions in CONTRIBUTING.md. Check red evidence under the [outside-in test rules](#outside-in-test-design-and-review).
   Use focused tests or mutations for specific findings. Post one table in the PR: area,
   finding and resolution.
   Fix real findings in one round; repeat the full review only if the fixes expose a new finding.

4. **Comments.** At most 100 words: decision, reason, next action. Link evidence. Check for
   comments when resuming work.

5. **Issue search and links.** Before opening an issue, search open and closed issues for the same
   behaviour, module, or upstream request. Update a matching issue and use sub-issues when work
   needs to be split. In the issue you update or open, link the related issues you checked. Record
   new mutation and test-quality debt in the
   [existing register (#940)](https://github.com/CBIIT/nci-sip-mcp/issues/940).

   Use `Closes #N` only when the PR fully meets the issue's done-when. Otherwise use `Part of #N`.

6. **Legacy mutation allowlist.** The local native runner still uses this file; required CI and the
   stock advisory do not. State the count before and after in each PR. The owner must approve any
   increase. Only reviewed equivalent `SURVIVED` results qualify; `NO_TESTS` never does.

7. **Request guards.** No new behaviour in `acceptance/src/*/request_*.py` until
   [#671](https://github.com/CBIIT/nci-sip-mcp/issues/671) (NEW-B) merges. Bug fixes are allowed.

8. **Queue.** Order lives only in [#649](https://github.com/CBIIT/nci-sip-mcp/issues/649). One
   implementer, one issue in flight. Skip blocked entries. Use `blocked` for a named external
   wait, `decision` for an owner decision, and `later` for deferred work. Edit the four-line
   weekly scorecard in #649: user-visible capabilities shipped; successful live MCP calls and
   their source; open issues and net change; review findings closed.
   In #649, record an estimate and target week for each queued issue. Leave the delivery date
   blank for waiting work. If a date slips, edit #649 in place and give a one-line reason.

## Operational guardrails

- A change to what the server returns reaches the acceptance harness: run the whole
  `pdm run acceptance-selftest` and the fixture ratchet, not only the unit tests. Keep
  `NCI_SIP_ACCEPTANCE_PREPARE` unset for the self-tests; set it only on the fixture command above.
- An interrupted self-test run can leave the `compliant_server.py` stub running; find it with
  `ps` and stop it by its process id.
- A wait loop ends when the file or process it watches is gone, and never matches its own
  command line (`pgrep -f` on a string in the loop does).
- Before a live audit or benchmark projected to take over an hour, sample that run's actual
  workload: about 20 distinct items, or all distinct items once when the nonempty workload is
  smaller. If the selection is empty, record the exact source and empty selection; do not
  fabricate a sample or infer emptiness from the change type. Break down the available timing
  evidence and explain every outlier. State the projection in the issue before launching the full
  run; do not invent one when no sample can be run.
- Before delegating a mutation run, state its exact command, source/base/head, selection scope and
  count, workers, execution cap, owner and stop rule. Ordinary gates cite their existing measured
  command instead.
- When a run falls more than 25% behind its projection, find the cause before waiting longer;
  a new estimate is not a cause. Stop the run cooperatively where the cause or the cost requires it,
  never by killing blindly.
- Run one heavy local execution (full test suite, self-tests, focused mutation run, a push with its
  pre-push suite) at a time per machine; separate sessions on one machine share that one slot.
- Name roles, never people, in code, issues and pull requests.
- Licence and attribution text is passed through from what the upstream API returns; the server
  keeps no licence data of its own. A licence key or credential is never logged or committed.

## Constraints that shape the code

- The core package has no dependencies (`dependencies = []`). `mcp` and `sentence_transformers`
  are optional extras, imported lazily inside `create_mcp()` and
  `SentenceTransformersProvider.__init__`. `cli.py` imports `server.py` at module level, so nothing
  at the top level of `server.py` may import `mcp`.
- `mcp` is bounded to `>=2.0,<3` because 2.0 renamed `FastMCP` to `MCPServer` and broke the unbounded
  requirement. Check the migration notes before lifting the bound.
- Stateful HTTP release pins and secured-mode principal binding read the SDK's private
  `ServerSession._connection` (`server._session_state`). The bound does not protect a private name,
  so `create_mcp` raises a `RuntimeError` at startup when it is missing; the real-SDK HTTP session
  test is the regression guard. Ask upstream for a public accessor when lifting the bound.
- `server._serve_schemas` rewrites each tool's published schemas through the SDK's private
  `mcp._tool_manager` and `Tool.fn_metadata.output_schema`. A rename fails at startup with an
  `AttributeError`; `tests/test_server.py` compares the published schemas.
- Synchronous tool callbacks run in a worker thread through `anyio.to_thread.run_sync`, which
  copies the calling task's context. The correlation, audit record, permission, session
  release-pin and cache-decision context variables, set by server middleware, reach a handler
  only through that copy; `registry.invoke` opens the deadline and per-call release selection
  inside the worker. A value set in the worker does not flow back, hence the mutable carriers
  (the cache-decision dict of `caching.cache_call`, the `audit.Audit` record and
  `release_selection.SessionRelease`).
- The package must be installed to be imported: `__version__` reads the installed metadata.

## Architecture in brief

`cli.py` and `server.py` read `registry.SPECS`. Each `ToolSpec` declares its handler, output
union, cache policy and adapter exposure; the handler signature supplies the shared input model,
defaults and choices. Business operations live in `handlers.py` and, for the specification's
content tools, `content.py`, with injectable collaborators in `context.Context`. Closed value
sets live once in `validation.py`. A profile selects the tools, resources and prompts the server
serves (M1.5, M1.6); caller policy can only narrow that surface.

`bounds.py` owns the shared call deadline; `ToolSpec.deadline` exempts long-running index
operator commands. `validation.py` owns input bounds in `TEXT_LIMITS` and
`MAX_TEXT_TARGET_BYTES`. Every limit is a named constant with a comment stating its reason,
evidence and what to re-measure; a new limit also needs a spec `why`, an `inputSchema` entry
and a QUICKSTART limits row. Tool descriptions carry the shared deadline and input-limit
wording from one source so clients receive the same contract.

Each ToolSpec classifies its parameters as plain or hashed for audit. Undeclared parameters
default to hashed. `audit.py` emits one JSON completion record per call, including validation
failures, with correlation, result size, truncation and request counts from the HTTP client's
per-attempt instrumentation. MCP and registry scopes share the record; concurrent calls do not.
Free text is SHA-256 hashed to correlate repeated inputs, not to keep guessable text secret.
All application diagnostics are JSON on stderr; exception messages and upstream bodies are
not logged. Diagnostic verbosity does not suppress the required completion record.

### One error path

The error codes are those of the specification's error record (`spec/records.yaml`), closed in
`errors.py` as `ErrorCode`. A failure is a `PlatformError`: its code, a message that names the
caller's next step, and the `details` that `spec/records.yaml` lists for that code (`error.detail_keys`). `errors.serialise` is
the only function that turns one into the result, `{"error": {"code", "message", "details"?,
"correlationId"}}`; nothing builds that dict by hand. The audit boundary opens `errors.correlated()` once
per call (the request's `_meta.correlationId`, else generated) for tools, resources and CLI.
`registry.invoke` shares that scope and enters `invocation.call` for expected failures.
The raisers own their wording (`cadsr_matching` the match-timeout step, `cadsr_content` the
OP-C03 hint on `upstream.MaskedSuccessError` only); `invocation` never branches on a tool name.
A result that embeds an error uses `invocation.error_record`, which logs no `call_failed`.
`invocation.call` converts the expected exception types listed in `invocation._ERROR_CODES` (with the next
step appended to their message and their `details` attribute carried over) and logs a warning; an
exception gets the entry of its nearest listed class. To add a failure mode,
raise a specific exception type and add it to that table, or raise a `PlatformError` where the
message needs data (the releases served). Anything not in the table is a bug and propagates: do not
add broad `except` clauses. An empty result is never an error and an error is never empty.

`upstream.parse_upstream_json` is the one place that classifies a failure masked as a success
(webMethods `apiResponse.type` `E`, FHIR `OperationOutcome` error, HTML where JSON was asked for)
as `upstream_unavailable`; every upstream client parses its bodies through it (in `http_client.HttpClient`).

The reviewer-approved Form-by-ID exception lives in `cadsr._form_absence`: after public-id
validation, only HTTP 200 with an explicit `form: null` and `apiResponse.type: E` is `not_found`.
The recording `recorded/cadsr/form-unknown.json` has no other discriminator, so a genuine failure
in exactly that shape is indistinguishable; the upstream package (`docs/upstream/cadsr.md`,
cadsr-forms) asks caDSR for an explicit absence signal. No message
matching or second request. Every other shape, status and operation keeps common X-15 handling.

`http_client.HttpClient` is the one HTTP client. Its `Upstream*` errors reach the invocation
boundary directly; EVS errors identify only EVS-specific failures. Attempts are counted in the
completion audit and reported through structured diagnostics. A credential is a header of one client
and goes to that client's origin only;
it is redacted from every message built from what the platform said.

`ncit_index.index.LocalIndex._connect` turns SQLite failures of the database itself (locked,
unreadable, not a database) into `ncit_index.errors.IndexStorageError` naming the file;
constraint and usage errors propagate as bugs. Index exceptions belong to `ncit_index.errors`,
not MCP `errors.py`; `invocation._ERROR_CODES` maps them with existing messages and details.
A 404 from EVS means "no such concept" only for `EVSClient.get_concept`. Every other method goes
through `_get_existing`, which converts a 404 to `EVSResponseError` (a wrong base URL).

`server.py` turns an error record into a protocol-level error (`CallToolResult(is_error=True)` for
tools, `ResourceError` for resources). The handler docstrings are the contract sent to MCP clients;
update them when behaviour changes.

### Release pinning

- `release.resolve_evs_release(evs, terminology, channel)` asks EVS for the rows that are `latest`
  and tagged with the channel (`?terminology=…&latest=true&tag=…`) and requires exactly one; any
  other count is `release_not_available`, with no fallback to another channel. EVS sets `latest`
  per channel, so the unfiltered listing can show two `ncit` rows as latest. `resolve_release`
  resolves the channel once per call. NCIt content calls may omit `release`: the shared
  invocation scope resolves it once or reuses the first implicit pin of a stateful handshake
  HTTP session or stdio connection. Sessionless 2026-07-28 HTTP resolves per call regardless of
  `NCI_SIP_HTTP_SESSIONS`; callers needing stable content pass the first result's provenance
  release explicitly. Explicit
  calls never change that pin; other terminologies require release. No process-wide pin is
  retained. Stateless HTTP and CLI resolve per call. A withdrawn session pin fails closed
  without rediscovery, asking for a new session or explicit release. Completion audit names
  explicit, session-held or freshly-resolved selection.
  A 404 `Terminology not found` is `EVSReleaseNotFoundError`
  (`release_not_available`).
- `release.registry_state` is the pure part of the caDSR registry state: no registry identifier is
  ever made up. The caDSR client reads the exact distribution row in the export folder;
  its local date-time has minute precision and no timezone, which is preserved without an offset.
- Every concept request uses `release.pinned_terminology` (for example `ncit_26.09d`) as the path
  segment, and `evs.verify_content` checks the terminology and version of each full concept at the client
  boundary. Content methods require a `ReleaseContext`; compact descendant entries name the
  release addressed by their request without inventing upstream version fields.
- `lookup` returns `release_mismatch` when the index holds another release, unless `live_only`. It
  falls back to the cache only on `UpstreamUnavailableError`, and marks the result with `fallback`.
- Each index build holds one release. Activation retains the previous build for rollback.

### Index and search

The interim index is the top-level `ncit_index` package. Its modules, schema, build lifecycle and
search are described in [ARCHITECTURE.md](ARCHITECTURE.md#portable-index-package); the rules
below are the ones a change must keep. The package imports no `nci_sip_mcp` or MCP modules, and
NumPy and sentence-transformers stay lazy. Stored records and index exceptions belong to the
package; EVS normalization and protocol provenance stay MCP-side.

`Context.index` is the read-only `IndexPort` (`index_port.py`), implemented by
`LocalIndexAdapter`; `cursor.py` remains MCP-owned. Context has no operator accessor: CLI index
commands and `evaluation.py` open the package's public operator API through the small factory in
`indexing.py`, never through the read port.

`ncit_index.index.LocalIndex._connect()` commits or rolls back and then closes; use it for
every database access. Sample activation checks that another writer has not changed the active
build in the meantime; when it has, the new inactive build is deleted before the error is raised.
Release mix and missing or duplicate codes are checked once, per batch, as fields are prepared.
Model providers return float32 rows, which `vector_bytes` stores without Python floats.

### Traversal

`traverse_ncit` walks breadth-first, one depth at a time over all start codes; the walk, its
limits, the continuation checks and the `descendant` edges are described in
[ARCHITECTURE.md](ARCHITECTURE.md#traverse). Each batch is cut down to the keys the walk uses as
it is extracted, so a frontier's memory follows the node and edge limits, not the response sizes.
One table (`EDGE_KINDS`) says, per edge type, the relation list, direction, include flag and
whether it is a hierarchy link. Walks that follow inverse roles or inverse associations use
batches of 10, because those lists run to megabytes for hub concepts; a batch that exceeds the
response limit is halved. The state of a walk (limits, emitted nodes and edges) lives in the
`_Walk` object in `traversal.py`, which also builds the `TraversalProvenance` of each node and
edge. All reads share the request budget, and the first bound remains the one reported, except
that start codes the budget left unread are reported as `requests` for every selected edge type,
replacing a depth claim made without them (an earlier real bound stays).

The `level` EVS gives a descendant can be deeper than its shortest path, so a `child` walk of the
same depth can reach more concepts (59 against 56 for C3262 at depth 2). The traversal handler
calls `select_edge_types` before resolving the release, so invalid selections never reach the
network.

## Tests

Every child program, SDK call and HTTP path has at least one test that really runs it.
Fakes may cover the remaining cases.

### Outside in test design and review

Apply the [outside-in testing skill](https://gist.githubusercontent.com/imaurer/ac31f596bcfd7f46afe1c7dceedcba21/raw/faf1bfda7316a647cf0bd5a03d433dae5a7d4fa2/outside-in-tests.md)
at this pinned revision, as summarized here. This tracked guidance is self-contained.

- Describe the caller's scenario as Given/When/Then before implementation; demonstrate
  the intended failure, implement the behavior, then review the tests for retention.
- Prefer MCP, CLI and HTTP boundaries. Test a component directly when its interface owns
  an independent contract, such as parsing, storage or ranking.
- Retain observable behavior checks, boundary/input tables, externally relied-on contracts,
  and demonstrated regressions. Remove development scaffolding that protects no distinct claim.
- Identify each claim's owning test. Additional layers need a different failure mechanism
  or contract, not repetition of the same assertion.
- Before adding a test, identify its behavior, a plausible regression, the existing coverage
  gap, and a real interface through which to exercise it. Avoid test-only production switches.
- Review internal spies, setup-derived assertions and historical test groupings for coupling;
  names should explain behavior. Neither mocking nor a unit-test label alone proves redundancy.
- Use coverage to locate gaps and targeted mutations to evaluate sensitivity and uniqueness.
  Replace a sole behavioral check before removing it; consolidate in small verified batches.
  Correct product defects rather than weakening expectations to obtain green tests.

`tests/fakes.py` holds `FakeEVS`, an in-memory stand-in for `EVSClient` that records calls,
honours `include` and returns batches in the request's order rotated by one (EVS keeps no batch
order), plus `concept()` and `release()` builders. Nothing touches the network.
`test_server.py` drives the real server through an in-process `mcp.client.Client` session.

## EVS facts worth knowing

Verified live on 2026-10-01 against release 26.09d.

- An unknown code returns HTTP 404 with a JSON body whose `message` says so; the batch endpoint
  (`?list=`) silently omits unknown codes instead, and keeps no order: mostly lexicographic, but
  the same request came back in two orders a minute apart (2026-10-02). Never pair by position.
- On 2026-10-02 one machine's IPv6 route to EVS failed while IPv4 worked, and Python's urllib
  waited about 120 s per request. If live calls are that slow, check `curl -4` against `curl -6`
  and force IPv4 in a scratch wrapper; it is not a code problem.
- `/concept/{terminology}/{code}/descendants` returns every level unless `maxLevel` is given
  (15,808 concepts for C3262); each item carries its `level`.
- Responses carry no `Content-Length`, so an oversized response is only detected after reading up
  to the limit.
- The terminology listing holds every served release (33 rows), including older monthly NCIt
  releases with `latest: false`; the current monthly row can carry both `monthly` and `weekly` tags.
- `/descendants` items are ordered by name, not by level.
- A batch of 100 concepts with all six relation lists took 1.3 s and 625 KB for ordinary concepts.
