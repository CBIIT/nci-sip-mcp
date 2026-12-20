# AGENTS.md

The one set of project instructions for agents and contributors. `CLAUDE.md` only imports
this file. Shared `.claude/settings.json` is tracked; personal settings and runtime artifacts
are ignored. Nothing tracked may depend on an untracked file.

Before starting work, read the [project work process](docs/process.md).
For ready PRs into `main`, Copilot is advisory, not clearance. Check the applicable Copilot review,
address each thread before resolving it, and record the disposition in the PR’s ready HANDOFF
as described in the [review step](docs/process.md#how-work-is-done).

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

- Hooks are never skipped (`--no-verify`, `SKIP=`); fix a failing hook. Python tools run from
  the PDM environment pinned by `pdm.lock`. [The gates](CONTRIBUTING.md#the-gates) lists every
  check, including generated upstream packages and the exported installer requirements.
- Required PR CI is the Verify of record. Run focused tests and hooks locally; run targeted macOS
  proof for platform-sensitive changes. Coordinate shared-resource or `main`-dependent jobs under
  the [project work process](docs/process.md#running-gates-and-collecting-evidence). Never edit the
  tested checkout during a run. Preserve the first failure and follow the flake stop rule.
- Follow the [upstream access policy](QUICKSTART.md#upstream-access-and-ssis-transition).
  The caDSR credential is staging-only; automated tests are offline. Live examples use a scratch
  `NCI_SIP_DATA_DIR` so they do not alter the working directory's `.nci-si-mcp/` index.
- Name roles, never people, in code, issues and pull requests.

## Tests

Every child program, SDK call and HTTP path has at least one test that really runs it; fakes
may cover the remaining cases. Core tests are offline `unittest.TestCase` classes, using
`from fakes import ...` (`tests/` is on pytest's path). `FakeEVS` honours `include` and rotates
batch reply order; never pair upstream results by position. `test_server.py` uses a real
in-process `mcp.client.Client`. See [test levels](CONTRIBUTING.md#test-levels).

### Outside in test design and review

Apply the [pinned outside-in skill](https://gist.githubusercontent.com/imaurer/ac31f596bcfd7f46afe1c7dceedcba21/raw/faf1bfda7316a647cf0bd5a03d433dae5a7d4fa2/outside-in-tests.md);
these rules are self-contained:

- For behaviour changes, state Given/When/Then in the caller's words before implementation.
  Demonstrate the intended failure, implement, then review which tests deserve to remain.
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
  constants keep the production ratio with at least 3× margin. Before HANDOFF, run 50 rounds
  under `-n 4` for each new or changed test that starts a process or thread or relies on real
  timing or ports. Other tests need no stability rounds.
- Use coverage to locate gaps and focused sensitivity checks where needed. Replace a sole
  behavioural check before deleting it; consolidate in small, verified batches. Fix product
  defects rather than weakening expectations to get green.
