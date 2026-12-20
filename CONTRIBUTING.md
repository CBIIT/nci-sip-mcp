# Contributing

How to work on this repository. What it is, and its status, is in [README.md](README.md); how to
install and run the server is in [QUICKSTART.md](QUICKSTART.md); how it is built is in
[ARCHITECTURE.md](ARCHITECTURE.md). Update the documents and diagrams with each behaviour change:
the [documentation website](docs/documentation-site.md) is built from these sources (pinned build,
local preview, reviewed page allowlist, source and version labels).
Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Set up

The [platforms and prerequisites](QUICKSTART.md#platforms-and-prerequisites) come first: Python 3.14 or newer and PDM.

```bash
pdm install                    # .venv from pdm.lock, with the test and lint tools and the server and index extras
pdm run pre-commit install     # install the commit gates
```

A commit runs the file and project gates. After updating, an existing clone can remove the old
full-suite hook with `pdm run pre-commit uninstall --hook-type pre-push`. Linked worktrees share
installed hooks, so wait until they no longer need the old hook before removing it.

The Gitleaks developer hook needs a Go compiler: pre-commit uses Go on `PATH` or downloads
a toolchain. On managed/VPN macOS, an approved local installation (for example `brew install go`)
avoids the Python downloader. Verify that the following prints `system`, then rerun all hooks:

```bash
pdm run python -c "from pre_commit.languages.golang import get_default_version; print(get_default_version())"
pdm run pre-commit run --all-files
```

If certificate verification fails, diagnose the trust chain with IT; never disable verification
or skip the hook. This is a developer bootstrap option, not a server-installer prerequisite or
a diagnosis of the underlying TLS failure.

## Everyday commands

| Command | What it does |
| --- | --- |
| `pdm run test` | The whole core-and-scripts suite with the coverage minimum, for a distinct verification context or specific regression |
| `pdm run pytest tests/test_index.py -k name` | A selection of tests, without the minimum |
| `pdm run lint` | Ruff and basedpyright: the fast check while you work |
| `pdm run mutation-gate` | Legacy local sensitivity checks for a specific claim (`--paths src/package/module.py` selects a module); the separate Mutation advisory workflow uses stock Mutmut |
| `pdm run fmt` | Format with Ruff |
| `pdm lock --exclude-newer 5d` | Refresh every Python group to the newest version admitted by the five-day release-age policy |
| `pdm run pre-commit run --all-files` | Every commit-stage hook, as the CI `quality` job runs them |
| `pdm run acceptance` | The acceptance suite against the server ([acceptance/README.md](acceptance/README.md)) |
| `pdm run acceptance-http` | Real HTTP fixture suite, managed restarts and explicit remote-contract skips ([transport details](docs/transport.md)) |
| `pdm run python -m scripts.benchmark --output tmp/benchmark.json` | Representative MCP measurements with actual outbound counts ([method and evidence](docs/benchmark.md)) |
| `pdm run python scripts/upstream_requirements.py` | Regenerate the [upstream requirements packages](docs/upstream/README.md) from the catalogue and measured reports; `--check` verifies them without writing |
| `pdm run acceptance -n 4 --dist worksteal --report=fixture.json` | The acceptance suite on four workers, with the report CI compares ([the ratchet](acceptance/README.md#ci-the-ratchet-on-expected-outcomes)) |
| `pdm run acceptance-expected check acceptance/fixture.json` | The report against `acceptance/expected/fixture.json`, test by test |
| `pdm run acceptance-status` | Regenerate the functional-status tables from fixture expected outcomes and stored scheduled-live evidence |
| `pdm run acceptance-selftest` | The acceptance harness's own tests, on available cores |
| `pdm run acceptance-index-codes` | Print the sample concept codes the suite indexes before a run |
| `pdm run acceptance-record` | Explicit environment/surface/fixture selection under the shared budget; a run needs separate approval ([guide](acceptance/fixtures/README.md#selected-recording)) |
| `pdm run acceptance-craft` | Record the digest of the crafted fixtures in the manifest; `--out DIR` writes them to read |
| `pdm run acceptance-register` | Regenerate the request-forms register (`acceptance/request-forms/`) |
| `pdm run acceptance-stories` | Regenerate [docs/behavioural-tests.md](docs/behavioural-tests.md) from the suite; `--check` verifies it |
| `pdm run spec-render` | Regenerate [docs/specification.md](docs/specification.md) from `spec/`, after any change there |
| `pdm run quickstart-tools` | Regenerate the table of tools in [QUICKSTART.md](QUICKSTART.md) from `spec/tools.yaml`; `--check` verifies it |
| `pandoc -f gfm docs/specification.md -o specification.docx` | The Word copy of the specification, a build product: never committed or edited |

### Mutation advisory

[Mutation advisory](.github/workflows/mutation-monitor.yml) is separate from required CI. It uses
the pinned stock Mutmut on touched functions in `src/` with unit tests and `acceptance/src/`
with acceptance self-tests. Changes inside a surviving function count even when they only
remove lines. For a diff wholly under `tests/` and/or `acceptance/selftests/`, the advisory instead
runs the selected changed tests serially with coverage on a clean copy of the exact head, capped
at 600 seconds per domain. It selects functions whose body lines ran in that domain's `src/` and runs
stock Mutmut against the selected tests. The artifact lists selectors, targets, verified survivor
keys, unchecked keys and omissions. A changed file with no surviving selected test and exact
deselected cases are omissions, not grounds to run the whole suite. Coverage can miss child
processes and cannot tell whether a function header or its inline body ran on a shared line,
including the last line of a multiline header. Selection ignores that shared line but can use
later body lines. Coverage shows execution, not assertion strength. Failed or timed-out coverage
does not start Mutmut. Without either scope
the report is `NO_SCOPE`. PRs and main pushes use their event's base and head; a manual dispatch
takes an explicit `base_sha`.
The ordinary test, coverage, fixture ratchet and other required checks do not depend on either
advisory job.

Use the Actions advisory by default. Run it locally on a committed candidate only to investigate
a specific concern or evidence gap, not as a prerequisite for stability rounds or Verify. Use
`--domain unit` for `tests/`, `--domain selftest` for `acceptance/selftests/`, or both in separate
commands with separate evidence directories for a mixed test-only diff:

```bash
pdm run python -m scripts.validation.mutation_advisory --base origin/main --head HEAD \
  --domain unit --evidence tmp/advisory-unit
```

Neither advisory completion nor a clean verdict gates progress. Follow the
[handoff and follow-up rules](docs/process.md#how-work-is-done) for pending runs and findings.
Fix a verified regression introduced by the diff, including lost proof.

| Advisory leg on standard Ubuntu | Coverage + `mutmut run` budget | Actions job cap |
| --- | ---: | ---: |
| PR or main push, either domain | 35 min | 45 min |
| Manual dispatch, unit | 35 min | 45 min |
| Manual dispatch, self-test | 90 min | 100 min |

For test-only diffs, deduct elapsed coverage time (rounded up to a whole second) from the run
budget before starting stock Mutmut. Production diffs have no coverage phase and retain the full
stock budget. The [#1092 replay estimate](https://github.com/CBIIT/nci-sip-mcp/issues/1100#issuecomment-7845648318)
uses 263 seconds of CI JUnit case times for 518 cases and projects about 320 seconds locally from
the partial replay. Remeasure that exact serial selection on CI and locally before changing the
coverage cap.

The manual self-test caps are experimental ceilings, not an Ubuntu runtime forecast.
The [matched 35-minute run](https://github.com/CBIIT/nci-sip-mcp/issues/1010#issuecomment-7706358512)
hit its cap during stats. Use the matched dispatch's phase evidence to evaluate coverage
within the new cap. The extra job time covers setup, result export and evidence upload.
The workflow uses the same source scope and test selection at either cap.

The advisory puts its generated snapshot one level deeper than the clean checkout. The
`mutants_dir` value is relative to the clean checkout's test project. Mutmut copies that value
to the snapshot; a fresh stats subprocess reading it there must not resolve it to its own
working directory. The stock runner still starts from the clean project and runs the selected
tests from the generated snapshot.

The unit advisory deselects only
`tests/test_typing_conventions.py::TypingConventionsTest::test_each_package_matches_its_exact_recorded_escape_counts`.
The ratchet measures clean repository source, not Mutmut's generated typing escapes. Required CI
still runs the ratchet and its parser test. Each advisory lane reports its configured exact node
IDs and reasons. An empty list of uncollected IDs means full collection found them all; `null`
means full collection did not complete.

Each job retains its exact revisions and any scope, stock results, raw exits and log it collected.
It reports completed observations, no scope, incomplete observation, baseline failure, or runner
failure. After reading the written report and validating its status, the command exits zero for
these tool outcomes, including survivors, and adds a warning annotation and job summary. Missing,
unreadable, malformed or unknown-status reports, and workflow or setup failures still fail the job.
Any evidence collected is retained on either outcome. The summary shows recorded failure and
interruption reasons and omits unexamined fields.
Runner failures can also carry incomplete evidence. The report lists any mutant keys with pytest
internal errors and any stock command timeouts by phase and limit. After a run timeout it still
attempts to export results, counts only complete stock output rows, and retains the raw files.
Stock commands use the same owned-session runner as coverage. It preserves the timeout when
macOS refuses a signal to a verified zombie-only group; a denial for a live group remains an error.
When both stock commands succeed and the export is not cut off, the report lists `zero_key_patterns`
if every selected source file has a usable stock `.meta` inventory and no selected result key is
absent from that inventory.
A listed pattern matches no generated keys in the inventory or the export. It does not by itself
make the observation `INCOMPLETE`. Missing or untrustworthy inventory, or a generated selected key
without a matching `killed` or `survived` verdict, still leaves the evidence incomplete.
Stock results are not attribution of completed behavioral assertions: subprocess coverage may be
missing, and setup or runner failures can obscure the result. Unchecked keys are not survivors.
The [frozen #906 snapshot](docs/evidence/mutation-2026-12-11/README.md) records the earlier open
debt and the owners of its aggregate and per-leg outcomes.

Test quality remains mandatory in the existing five-area Tests review. For new or changed tests,
name the distinct observable behavior or independent contract, a plausible failing regression,
the existing coverage gap and how the test is deterministic. For behavior changes, record the
observed intended failure and restored pass; a separate red commit is not required. Fix,
consolidate or drop setup echoes, duplicates, flakes and insensitive assertions.
A survivor can prompt a focused sensitivity check; it does not block by itself. There is no
per-test kill or waiver requirement.

The legacy local `pdm run mutation-gate` and its saved reports remain available pending #907;
they do not produce an advisory result or a required CI result. See the [module contract
checks](docs/mutation-contracts.md) for independently verified behavior. Do not start a duplicate
full campaign locally.

**Allowlist preflight.** `pdm run mutation-gate --base <B> --head <B>` (the same commit twice)
validates `scripts/validation/mutation-allowlist.yaml` against the working tree with the gate's own
validator and stops there: the diff is empty, so it runs no baseline and no mutant (once measured at
about 14 s on one machine, not a promised cost). Exit 0 with `{"outcome": "EMPTY", ...}` means every
entry still matches exactly one current candidate; exit 2 with an `INFRA` record names the first
stale, duplicate or ambiguous entry. It is a recommended diagnostic when a change touches an
allowlisted function, the allowlist itself, or the gate's candidate generation. Its `EMPTY`
comes from an artificial empty diff and checks only allowlist freshness; it is not a monitor result.
Only the legacy native runner reads this allowlist; stock Mutmut and required CI do not use it.
The preflight does not show that any mutant is equivalent. For a failing entry: re-key it only when
the same intended mutation is still equivalent after the source change; remove it, with review, when
the site is gone or the exemption is obsolete; when behaviour changed, the old reason cannot move to a
new key and needs a fresh equivalence review. A test that drove the real working-tree allowlist could
also catch this, but the preflight reuses the existing command and needs no new code.

Ordinary `pdm run test` stores combined coverage in `tmp/coverage/unit/.coverage`;
`pdm run acceptance-selftest` uses `tmp/coverage/harness/.coverage`. PDM supplies the required
absolute root so children and xdist workers share their command's scratch destination even
when changing directory; configuration loading without that root refuses. A successful run
combines and removes its parallel files; the next serial run replaces the combined data.
Use `pdm run coverage report` or `pdm run coverage report --rcfile=acceptance/pyproject.toml`
to read those defaults; replace `report` with `erase` only after all evidence consumers finish.
Before rerunning an interrupted or failed run, verify its owned writers have stopped and
preserve its exact coverage directory in a separately named evidence archive. Never combine
failed data into a corrected rerun. Concurrent runs need separate worktrees or explicit unique
`COVERAGE_FILE` destinations. Generated CI configurations and canonical mutation scratch retain
their explicit consumer-owned destinations and existing combination/export contracts.

Beyond the server and the suite, the repository holds the documentation site, the validation
companion and the benchmark tooling; these are their entry points.

| Command | What it does |
| --- | --- |
| `pdm run docs-build` | Build the documentation website into `tmp/docs-site` ([documentation site](docs/documentation-site.md)) |
| `pdm run portal` | Serve the local validation dashboard on loopback ([local validation](docs/local-validation.md)) |
| `pdm run operator-worker` | Run one validation job (acceptance or benchmark) the way the dashboard does, from the command line |

The server tests are `unittest.TestCase` classes, run by pytest. They are offline:
`tests/fakes.py` supplies shared doubles, and client integration tests use local HTTP fixtures.
The acceptance suite and its self-tests use pytest directly.
The unit tests ignore the developer's `NCI_SIP_*` variables (`tests/conftest.py` removes them); a
test that needs a setting sets it with `monkeypatch` or `patch.dict`.

### Explicit controlled request integration

`HttpClient(request_policy=...)` selects an explicit provider. Platform-client constructors
can instead run inside `nci_sip_mcp.request_policy.using_request_policy`; each client captures
that default, and nested scopes restore their parent. Without either opt-in, transport behavior
is unchanged. The core classifies the provider's raw `Exchange` through the existing parser and
error path; terminal refusal is `upstream_unavailable`, without cache fallback or public policy
counters. I/O errors before transport entry are terminal refusals, not fictitious attempts.

Accounting transports use the callback's `TransportStart.invoke(admit=..., operation=...)`:
final ledger admission runs before core entry accounting, then the operation is invoked.
The callback remains callable for existing explicit providers. `AttemptLease.transport`
retains a pending-entry fact until the actual entry receipt commits. A known callback refusal
settles without an entry; failed settlement or receipt retains capacity and prevents completion.
Only the core's `refused_before_entry` witness permits known non-entry settlement.
Interrupted or otherwise uncertain gate progress keeps its pending fact, closes admission,
and preserves the initiating error plus any cleanup error. The witness resets for each `invoke`.
No ledger transaction spans network I/O, and a later closure cannot erase a past entry receipt.

A provider owns exact request validation and immutable snapshots, pre-send budget reservation,
proxy/redirect controls, bounded success/error reads and sanitization of admission/cleanup errors.
It calls `on_start` once immediately at transport entry, after other admission gates, before I/O;
the callback checks the call's existing budget/deadline. Returned exchanges hide private bytes
and headers in their representation. Core classification alone proves none of the provider's
I/O guarantees. Attempt diagnostics and completion audits are observations, not enforcement.

Explicit authorization, shared accounting and owned-run supervision are described below.
`nci_sip_acceptance.request_transport.ControlledHttpPolicy` composes them for explicitly
cooperating diagnostic callers. Furnished harness,
prepare, selected stdio benchmark and direct-citation adoption remains #480, recorder adoption #449. This extension
activates no furnished caller or live access and changes no native/benchmark report schema.

### Explicit controlled HTTP transport

The server's ordinary upstream `HttpClient` refuses every 3xx, including same-origin redirects,
as `upstream_unavailable` after one entered attempt, without retry or following Location.
The per-attempt request log retains the status; completion telemetry retains its existing
response code and outbound count. Operators check the configured upstream base URL rather
than relying on redirect following. The separately implemented controlled provider below
already refuses redirects; installer, benchmark-to-MCP and other non-upstream transports do
not share this opener and are unchanged.

Given an owner-approved `authorization` and an owned `Path` directory, inject the provider
into a client inside its supervised run:

```python
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_acceptance.request_transport import ControlledHttpPolicy
from nci_sip_mcp.http_client import HttpClient
from nci_sip_mcp.traffic_identity import product_user_agent

with SupervisedRun.create(authorization, owned_directory) as owner:
    client = HttpClient(
        base_url, label="diagnostic", timeout_seconds=10, max_attempts=3,
        retry_backoff_seconds=0.25, max_response_bytes=65536,
        size_bound="diagnostic_response", request_policy=ControlledHttpPolicy(owner.run),
        user_agent=product_user_agent(),
    )
    result = client.get_json(path)
```

Every method, absolute URL/raw query, header (including correlation) and body must match a
grant exactly; `user_agent` is required, so the grant must declare the same `user-agent` header. The immutable admitted grant supplies every attempt; later Request mutation
cannot change sent bytes or attempt metadata. Attached callers use the same provider after
explicit participant authorization, following the lifecycle below.
Direct connections ignore ambient proxies, never follow redirects and verify TLS certificates
and hostnames. Caller headers cannot override `Host`, `Content-Length`, `Transfer-Encoding`,
`Connection`, `Proxy-Authorization`, `Proxy-Connection`, `Expect`, `Upgrade`, `TE`, `Trailer`,
`Accept-Encoding` or `Cookie`; these are refused even if granted. Other headers remain exact.

Each attempt reserves capacity before I/O. Framed progress is receipted before deadline checks;
the open timeout is bounded by the remaining run/call allowance, without a hard DNS/socket
cancellation guarantee. Success reads include the size sentinel; errors consume at most 4096
bytes and obey the smaller policy ceiling. Unknown read progress retains pending capacity,
closes admission and prevents a completed observation. Known incomplete error framing stays
distinct from proven empty content; existing core parsing/status handling remains authoritative.
`TransportCleanupError` is a fixed public policy refusal with separate sanitized `initiating`
and `cleanup_errors` attributes. Unexpected bugs/interrupts remain grouped with cleanup failures,
and every cleanup failure closes admission even when a caller catches its exception.

### Explicit request authorization

`nci_sip_acceptance.request_authorization` supplies frozen `RequestGrant`, `Limits`,
`Authorization` and private `RunDescriptor` values for explicitly cooperating diagnostic callers.
Grants describe one exact GET/POST method, URL, headers, body and credential destination.
`Authorization` admits only exact `RequestGrant` and `Limits` records; binding requires an exact
`Authorization`. Subclass extensions are refused locally. Binding serializes the declared
request, limit and policy fields; attachments on scalar subclasses are excluded.
Constructors snapshot tuple/list inputs into immutable values; unsupported outer containers or
header-row shapes refuse before parsing or iteration. A private unkeyed SHA256 digest covers the
complete canonical authorization, run identity/origin/supervision and release selection bindings.
It detects accidental mismatches, not keyed authenticity; it is never evidence of trusted custody.
Callers supply a reviewed nonsecret
public policy identity separately; this API validates its format and does not derive it from
credentials or the binding. Descriptor records are private IPC, including their local path;
keep them and the binding out of public reports.

These values alone enforce no budget; explicit shared accounting is described below.
Supervision/summaries are explicit opt-ins below; the
[controlled HTTP transport](#explicit-controlled-http-transport) uses these APIs.
Furnished caller adoption remains #480/#449. No furnished caller or live access is activated.

`ExactRequestFamily(grant, correlation=False)` optionally permits validated correlation
metadata while keeping the declared method, URL, other headers, body and credential destination
exact. Opting in requires the declaration to omit a fixed correlation header; the actual safe
identifier is snapshotted with the request and cannot change between retries.
`Authorization(..., families=...)` snapshots the closed declarations and includes every field
in its private binding. Omitting families retains the existing exact-grant contract.
`ConceptRequestFamily` admits only declared concept codes, full include combinations and
relation names, with canonical query encoding, no duplicate/extra parameters and the existing
1,000-code batch bound. Release-bearing families require a committed run-local selection.
`request_catalogue.compile_policy(environment)` compiles version metadata, channel discovery
and finite concept/exact recorded forms from the selected environment and tracked policy,
manifest and SSIS register. Only explicit literal fixture references are executable; fixture
ignored fields grant nothing. Missing, duplicate, unknown or malformed declarations refuse
authorization. Public identity binds nonsecret input bytes; credentials remain private.
FHIR uses only its selected origin and receives no EVS key. Recorded GO (no reviewed selection
contract), invalid-release and restricted-MDR forms remain explicitly ungranted, distinct
from unknown forms. Shared SI register/Capture checks stay offline with no transport grant.
`compiled.select_release(run, channel=...)` checks controller and compiled-authorization
identity before constructing the real EVS client inside that run's policy. Existing resolver
validation precedes the checked atomic ledger commit; no transaction spans discovery.
Display version and pinned path remain distinct. Repeat selection still spends discovery;
conflicts close admission and retain the first selection. Missing/corrupt state fails closed
without migration or reset. The explicitly guarded single native node is described in the
[acceptance guide](acceptance/README.md#bounded-serial-execution); other caller adoption
remains #480/#449.

### Explicit shared request accounting

`nci_sip_acceptance.request_budget.ControlledRun` owns a private SQLite ledger for explicitly
cooperating callers. `create` starts with admission closed; the controller opens once,
authorizes participant identities and terminally closes. `attach` opens existing state only.
Existing ledger operations refuse missing or ambiguous run records before using their fields.
Creation requires a `Path`; create/attach require exact authorization/descriptor records and
refuse unsupported shapes before reading their fields.
`logical` and `attempt` reserve shared call/attempt/concurrency and response-plus-sentinel
capacity before the caller declares actual entry and reads through its lease. A reservation,
local transport entry, committed byte receipt and independently observed receiver contact
are different observations. Known bytes remain recorded after a later admission refusal;
unknown read/receipt progress retains capacity. Only known unused body allowance is refunded.
Invalid clocks or snapshot counters close shared admission. Known receipts may still commit
without waiting on an invalid clock; counters are never clamped to manufacture a valid snapshot.
Retired lease identities remain bounded by admitted attempts. Repeat release validates authority
before returning without a second refund/decrement; unknown or foreign leases still refuse.
Snapshots are private immutable typed accounting records, not public summaries or proof of upstream work.
`timeout(maximum)` uses the verified run origin and current admission; `refuse(reason)`
closes admission while retaining the first shared failure. Private ledgers use SQLite
`user_version = 2`; incompatible versions or shapes refuse rather than being migrated or reset.
No key file is created or required. Dated ledger evidence is not rewritten.
Callers own, join and reap their children and retain needed private ledger evidence outside
managed scratch before pruning. This API supplies no automatic supervisor, owner-death
observation, production transport or furnished-caller protection; those successors remain above.

### Explicit owned-run supervision

`request_supervision.SupervisedRun.create(authorization, owned_directory)` wraps the ledger
for an explicitly cooperating diagnostic caller. Enter its context before using `.run`:
initial strict `summary.json` publication succeeds before controller admission opens.
Supervised participants refuse stale heartbeats under the documented
[controller-liveness policy](acceptance/README.md#bounded-serial-execution). This is
cooperative observation, not instantaneous death detection.
Existing explicitly unmanaged accounting callers retain their current behavior.

Authorize attached participants with `owner.run.authorize_participant(...)` before releasing
their start barriers. The caller retains child custody, joins/reaps children and closes streams;
there is no legacy child registry. Native resource owners use `register_completion` for actual
settlement, never a success boolean. Shutdown closes admission before joining the observer.
With no completion owners, the observer join gets up to two seconds and completion remains a
ledger observation; no child custody is inferred. Once a completion owner has been registered,
resource waits share one 20-second `CleanupDeadline`; pending owners prevent complete observation.
See [bounded serial execution](acceptance/README.md#bounded-serial-execution). Both allowances
exclude ledger operations and filesystem/OS scheduling; neither is a hard real-time guarantee.
Intentional termination is not reported as successful worker completion. Initiating and cleanup
failures remain distinct.
Even a terminal ledger refusal caught inside the context produces one outer `RequestPolicyError` with the
ledger's original reason. Observer notification does not duplicate that failure. An initiating
caller exception remains first when additional cleanup failures require a `BaseExceptionGroup`.

`owner.run.failure_detail()` reads the first refusal's sanitized `failed.detail` record.
For `accounting`/`category: other`, `origin` identifies the module, function, source line,
participant and process/thread; available numeric heartbeat values accompany it.
For validated SQLite BUSY/LOCKED codes, `lock_holders` reports transactions observed in this
process, with `lock_holder_scope: process` and `lock_holder_status: observed` or `unobserved`.
Holder locations are the recorded acquisition sites of still-observed transactions, not live
execution positions. Participant labels are sanitized when captured and when read back.
These observations are not OS-wide lock attribution: an external holder, an unavailable
observation or a transaction that has already ended may be unobserved. Capture performs no
diagnostic SQLite queries or retries. `capture_error: true` marks failed refusal-time capture;
diagnostic files remain best-effort and never grant admission or replace the refusal.
`request_failure.py` owns this closed diagnostic format; the ledger retains admission authority.

The controller alone publishes initial/final summaries; the observer never writes them.
Failed final publication preserves the last file and reports a failed public snapshot.
`request_summary.read_summary(path, run_id=..., policy_sha256=...)` validates the separate
exact diagnostic schema v2 and identity; malformed serialized records refuse with `accounting`.
V2 omits the unmeasured `denials` placeholder. V1, mixed and unknown shapes are rejected;
the reader never upgrades or rewrites dated summaries.
Known bytes remain known after failure; unresolved receipts retain capacity and prevent
completion. Private descriptors, ledger files and raw synthetic evidence are separate from
these sanitized summaries. This API activates no production transport or furnished caller.

## Tooling beyond the server

The repository holds the server (`src/`), acceptance suite (`acceptance/`), documentation site,
and validation companion with benchmark/evaluation tooling. `scripts/` supports their operation
and CI. This inventory records why each family is retained, not an invitation to build new tools.

| Family | Scripts | Entry point | Depended on by |
|---|---|---|---|
| Gates | `validation/check_complexity.py`, `validation/check_test_quality.py`, `dependency_age.py` | pre-commit hooks; the `audit` job | every commit, the CI `quality` job; every committed dependency lock |
| Local Verify | PDM composite in `pyproject.toml` | `pdm run verify` without selectors; see [periodic review](docs/process.md#periodic-full-review) | periodic full review or a distinct verification context; returns the first failing gate's status |
| Acceptance in CI | `acceptance_http.py`, `permissions_fixture.py`, `upstream_requirements.py` | `pdm run acceptance-http`; the `acceptance` job's environment; a pre-commit hook | the `acceptance` and `acceptance-http` jobs, `docs/upstream/` |
| Server container | `container_lock.py`, `container_smoke.py`, `image_scan.py`, `image_publish.py`, `Dockerfile` | the CI `image` job, the Release workflow | the published image |
| Release notes | `release_notes.py`, `release_ci.py` | the `release.yml` prepare step; `release-notes-preview.yml`; the manual `recover` command; the `publish release` job | every release body, every draft release and its final publication |
| Documentation site | `docs_site.py`, `docs_links.py`, `docs_stories.py`, `site_assets.py`, `static_server.py`, `companion_context.py`, `companion_lock.py`, `container/Docs.Dockerfile` | `pdm run docs-build`; the `documentation` and `companions` jobs | the hosted site |
| Validation companion | `portal*.py`, `operator_*.py`, `evidence_*.py`, `companion_entry.py`, `companion_relay.py`, `companion_smoke.py`, `container/Admin.Dockerfile`, `container/compose.local.yaml` | `pdm run portal`, `pdm run operator-worker`; the `companions` job | `docs/local-validation.md`, `docs/companion-containers.md` |
| Benchmarks and evaluation | `benchmark*.py`, `http_measurement.py`, `assisted_evaluation.py`, `assisted_scoring.py` | `pdm run python -m scripts.benchmark`; `pdm run python -m scripts.assisted_evaluation`; the companion's workers | `docs/benchmark.md`, `docs/assisted-evaluation.md` |
| Shared process helpers | `processes.py` | imported by the acceptance, container, companion, operator and benchmark scripts | every script that owns or waits for a process |
| Shared formats, vocabularies, lock lines and files | `formats.py`, `vocabulary.py`, `requirements_lock.py`, `operator_files.py` | imported by the evidence, portal, docs, operator, benchmark and lock scripts | every script that checks a hash, job id or release tag, every run and job stop reason and state, both requirement locks, and every atomic JSON write |
| Test wheel builds | `exact_tree_wheel.py` | imported by the identity wheel smoke tests | `tests/test_traffic_identity_cli.py`, `acceptance/selftests/test_traffic_identity_cli.py` (a wheel of the exact working tree, uncommitted edits included) |
| README badges | `coverage_badges.py` | the CI `coverage-badges` job | the README |

## Test levels

The [behavioural story catalogue](docs/behavioural-tests.md) documents every MCP acceptance
case for domain reviewers. Keep its authored narratives and function assignments in
`acceptance/stories.yaml` aligned with test changes, then run `pdm run acceptance-stories`.
`pdm run acceptance-stories --check` verifies completeness and freshness; the harness
self-tests enforce the same check in CI.

Give each behavior an owning test at the interface its caller uses. Keep component tests
for independent contracts and broader tests for distinct integration failures; do not repeat
the same claim at every layer. Describe Given/When/Then before implementation, observe the
intended failure, and remove redundant development scaffolding with evidence before landing.
The outside-in review rules are in [AGENTS.md](AGENTS.md#outside-in-test-design-and-review).
This preserves the
[test pyramid](https://testing.googleblog.com/2015/04/just-say-no-to-more-end-to-end-tests.html);
parameterized contract cases do not need an arbitrary ratio of test counts.

| Level | What exercises it here |
| --- | --- |
| Unit | Parsers, validation, ranking, truncation and report verdicts in `tests/` and `acceptance/selftests/` |
| Integration | Real SQLite migrations/builds/rollback, HTTP retries against local servers, and owned subprocess cleanup |
| API | The real MCP client in `tests/test_server.py`; HTTP authentication, sessions and health in `tests/test_transport.py` |
| End to end | Prepared fixture acceptance through the real stdio server; `pdm run acceptance-http` through a listening HTTP server; the CI container smoke through the built image, external model/index, readiness and graceful shutdown |

The companion follows the same pyramid: unit tests verify evidence projection, historical
story mapping and rendering; real SQLite/filesystem/subprocess tests verify import,
atomic history and bounded worker lifecycle; loopback HTTP tests verify controls and error
responses. The `companion containers (amd64)` CI job builds both images and exercises a real
fixture benchmark, result display, network/mount isolation and shutdown independence.
Automated Chromium journeys cover responsive search, requirement links, result filtering and
native run/cancel forms. The worker is controlled in the browser tests; separate integration
tests exercise real worker termination. See the
[assurance record](docs/government-site-assurance.md#automated-browser-regression-journeys)
for setup commands, manual checks and limitations.

The migrated real-PDM tests (the mutation gate and coverage, the dependency audit's real export,
the locked-release dry-run and the acceptance `run_expected`) launch through `pdm_run` and
`pdm_command` in `test_support/pdm_launch.py`, which both pytest configurations reach through
`pythonpath`; it is test-only: the root source distribution carries it with the tests that import
it, and no wheel carries either. The launch selects an owned project (a copy of the
checkout's `pyproject.toml` whose `.pdm-python` names the interpreter; the running one unless a
test binds another), an allowlisted environment (the coverage keys a nested baseline needs are
listed in `INHERITED`) and owned PDM configuration and cache, so an inherited `PDM_PROJECT`,
`PDM_PYTHON`, `VIRTUAL_ENV` or configuration cannot redirect it to the suite's own project. The
project selector `--project` follows the subcommand, never the forwarded arguments. The audit
test's shell wrapper adds it before forwarding the workflow's `pdm export` arguments. The launch
runs the absolute `pdm` found on the child's PATH, and on a timeout ends the process group it
created, addressed by that process only: a descendant that leaves the group (a new session or
`setpgid`) is not reached. For each launch it writes the argv, directory, project, interpreter
identity, UTC times, outcome and captured output, never the environment, to stderr. With
`junit_logging = "system-err"` in `pyproject.toml` and `acceptance/pyproject.toml`, the unit and
self-test JUnit XML keep that text for a failing test (`tests/test_pdm_isolation.py` and
`acceptance/selftests/test_pdm_evidence.py` run each configuration to show it). The
dependency-update tests launch no PDM: they assert the argv of a patched `pdm lock`.

Coverage includes lines, branches and Python subprocesses for the server and harness suites.
It identifies execution gaps, not missing assertions: use a targeted mutation when an
assertion's sensitivity is uncertain. Image-only checks run in the container CI job. The
fixtures verify contracts, including crafted caDSR responses; they do not establish live
upstream support. Some caDSR endpoints permit anonymous access; protected endpoints require
issued credentials. The separate live workflow checks only cases marked `live_capable` and
does not treat skipped cases as drift. It covers protocol/discovery, selected local validation
and unavailable-capability contracts, and bounded EVS, anonymous CDE and cross-domain content
checks; [the suite README](acceptance/README.md#writing-a-test) maintains the exact live scope.
Validation refusals are not evidence of working upstream retrieval; credentials alone do not
enable the fixture-only cases. This remains limited live coverage, not full content conformance.

On pull requests, `scripts/ci_images.py` skips an image job only when every changed path
is a known noninput for that image. Unknown paths, an empty or unavailable diff, and all
pushes to `main` select both image jobs. The event's full base/head change set includes
deleted paths and both sides of renames; changes confined to `tests/` can avoid both image
builds, as can changes confined to the tracked `.github/pull_request_template.md`.
Other lower-case lookalikes remain unknown inputs. Acceptance self-tests are packaged in Admin,
and public documentation and checked source links feed the companion site. The root README
also feeds server wheel metadata.
Other CI gates are unchanged.

### Mutation gate

This describes the legacy local `pdm run mutation-gate` command and its saved reports. For the
current workflow and artifact contract, see [Mutation advisory](#mutation-advisory).

A single selected owning call that passed the baseline is `KILLED` when it fails,
with `kind: assertion` or `kind: error`. Multiple unittest subtest reports become one owning
call record; mixed assertion and error subtest failures are `KILLED` with `kind: error`.
A collection exception whose traceback reaches the mutated file is a `kind: import`
kill after a clean baseline, including pytest's exit 1 for whole-module selection and exit 4
when precise node selection cannot collect that node because of the mutated import. When the
owners span several files, pytest
`-x` then stops collecting and reports that stop as a further failed collection of the session;
the probe marks only that exception (`Session.Failed` carrying the session's own stop reason,
read in `pytest_make_collect_report` before pytest discards `report.call`), and the kill keeps
such notices as `stop_notices`. Exit 4 without that collection evidence
stays infrastructure failure. Unrelated collection failures, `SystemExit`, setup,
teardown, internal and baseline failures stay infrastructure errors.
Evidence collection loads an immutable controller copy, even when testing the probe.
Mutation snapshots preserve current source files but exclude transient `.pdm-build` and
`.hypothesis` directories at every depth, so parallel build cleanup and cache publication
cannot invalidate the copy.
Baseline Python children inherit their parent's test-phase coverage context. Call contexts
select their exact owning tests. A span with the empty import/collection context selects all
call owners in that domain that execute any line of the same file, so consumers of constants
and decorators need not repeat imports. With no identifiable call owner, the whole domain runs.
Only a parameter-default site with no coverage on its own span falls back to the owning
function's body lines, including positional and keyword-only defaults of named functions,
async functions and methods. Directly covered defaults and ordinary sites keep their existing
coverage selection. In addition, a site outside function or lambda bodies selects whole test
modules that directly import its source module, across all three domains. This retains schema,
constant and decorator consumers whose imports have no call context, including parametrized
and inherited tests. Absolute imports name production modules; relative imports stay in the
separate test packages. Transitive and dynamic imports are not followed. Sites inside function
bodies retain their precise coverage selection. A default
with neither body coverage nor direct importers still has no selected owner; this does not
exempt `NO_TESTS` or change verdict policy.
Unrecognized contexts fail mapping. Each result names its `fallback_domains`; shard
summaries count fallback mutants overall and per domain, alongside outcomes and kill kinds.
For production-only selection, domains run in unit, self-test, then fixture order.
A domain result of `NO_TESTS` is skipped so
later selected domains can provide evidence; a kill or infrastructure/timeout result still
terminates measurement, and survivors are retained while later domains run. The fixture domain
runs the tests the selection rules above choose; a fixture domain with neither selected baseline
contexts nor direct importers is not run. A selected fixture run confirms only when it returns `KILLED` or
`SURVIVED`. `confirmation: unreached` means no valid fixture confirmation was established: either
the fixture domain was not run, or it returned `NO_TESTS`, `TIMEOUT` or `INFRA`. An overall
`NO_TESTS` means no selected domain established an owner; it fails the gate and cannot be
allowlisted. Inspect selection and call evidence before
concluding the code is unreachable.
When tests changed, their selected calls first run exhaustively (without `-x`, with `--maxfail=0`)
in domain order,
retaining every call-kill owner and domain trace. A completed kill remains `KILLED` after a later
optional domain timeout; a later infrastructure failure remains `INFRA` with the earlier trace.
If no changed test kills the mutant, ordinary production-only routing establishes its native
outcome. Coverage, collection failures and reviewed equivalences never supply per-test call credit.
An exhaustive run with both call failures and setup/teardown failures remains `INFRA`, regardless
of which failure occurred first; its phase traces remain visible without per-test kill credit.
Qualifying import failures across several changed-test modules remain native import kills with
every primary failure retained; they grant no per-test call-kill credit.
Long-lived fixture servers retain the setup context present when they start; later RPCs
cannot inherit changes to the parent's environment. Their setup-only lines therefore use
the whole-fixture fallback, counted like the other domains, rather than claiming per-RPC ownership.
`runner_seconds_by_domain`, `runner_seconds` and `runner_hours` sum measured mutant test-process
durations, excluding baseline and scratch setup; they are distinct from shard wall time.
If their aggregate exceeds reporting range, the shard SUMMARY retains counts and fallback
accounting but omits those three numeric fields and states `cost_error`; structured `INFRA`
follows and the command exits 2. Candidate evidence stays unchanged: this reporting failure
is not fabricated as a candidate-level result, and missing costs are never reported as zero.

Mutation JSON rows record monotonic `elapsed_seconds` for the whole mutant (including scratch
setup) and a `domains` list of measured test-run durations and outcomes. The scheduler stores
each source once, span/replacement edits and preselected test routes; it does not duplicate
the baseline coverage map per worker. The probe consumes its launch-only evidence destination
at configuration; only declared xdist workers receive it, so nested pytest programs cannot
append to the parent's records.
When a baseline test invokes a nested mutation controller, scheduler workers retain the outer
test's coverage startup and context for the original controller source. Scratch-mutated subject
processes still clear that baseline configuration and data-file environment. Scheduler item names
must not replace the outer test's baseline ownership.

Persisted mutation keys use the Python 3.14 default structural AST rendering on every supported
interpreter: present named fields retain `Load` and `Store`; optional `None` and declared empty-list
defaults and source locations are omitted.

The mutation runner supports Darwin and Linux. `mutation_run.program()` verifies that its
direct child leads a new session and process group, observes exit with `waitid(WNOWAIT)` without
reaping, then owns TERM, grace, final KILL if needed and actual-parent reap. The unreaped child
reserves the original PID/PGID until cleanup finishes; a consumed or missing anchor fails the
ownership contract. A broken launch contract uses direct-child cleanup only and fails.

While the anchor is live, exit observation needs no `ps`. After early leader exit, and when
diagnosing denied group signals, inspection uses `/bin/ps -g PID` on Darwin or `/bin/ps -s PID`
on Linux, filtering the latter's session rows to the original PGID. Both request
`pid,ppid,pgid,uid,ruid,state` fields with numeric identities; Linux also requests `sid`.
A complete, nonempty snapshot must contain the actual-parent anchor, have unique PIDs,
and show only zombies with the expected
PGID and effective/real UID (and Linux SID) before further signals can stop. Darwin zombie SID
is unavailable: the retained session/group leader anchors membership because POSIX groups
cannot cross sessions. `waitid`'s `si_uid` is not ownership evidence.
Snapshots are non-atomic and establish no durable ownership or containment. Signals target
only the original anchored group, never PIDs discovered by inspection. Live, mixed, foreign or
unknown state cannot suppress a permission denial; failed inspection retains that denial.
If inspection fails after successful TERM, cleanup still attempts final KILL through the
verified anchor and retains the inspection error. Only the direct child is reaped here;
descendants require their actual parents, including workers owning separate-session runners.

`--timeout` defaults to 600 seconds per mutant domain run; `--baseline-timeout` defaults to
1,800 seconds per baseline domain. The scheduler execution limit is
`timeout × (candidate count + 2) × 3`. Cleanup has a separate single monotonic deadline:
ordinary runners allow 10 seconds of TERM grace within 20 seconds total; the scheduler's
`worker_cleanup=True` allows 21 seconds of grace within 31 seconds total so workers can finish
nested cleanup. Inspection takes at most one second or the remaining cleanup time, whichever
is smaller; polls and inspections never reset the deadline. `TIMEOUT` counts as killed by
policy, not assertion-strength evidence; cleanup failures remain diagnostic failures.

Each scheduler run prints its unique `tmp/mutation-runs/run-*` directory under the selected
root to stderr as soon as it exists. Inspect `mutations.json`, `scheduler.log` and
`result-N.json` there; worker results are published atomically. Scheduler failures and
cooperative cancellation retain `traceback.txt`, including combined initiating/cleanup errors,
and exit nonzero even if all candidates finished. Completed result bytes remain intact.
Missing results receive explicit `INFRA` rows; corrupt JSON remains byte-for-byte in the
original file, with its synthesized row in `result-N.infra.json`. Corruption fails the command
even after scheduler exit zero; file permission failures remain diagnostic. An incomplete row
never counts as a kill or verified scratch restoration. Retained runs are never resumed automatically.
True `EMPTY` work creates no scheduler directory or baseline.
`--catalogue-only` prints candidate counts and, when tests changed, their count and
`coverage_required` on stdout as `CATALOGUE` (or `EMPTY` for no candidates and no changed tests).
It executes no baseline or mutant. When tests changed, it reports `coverage_required: true`
and refuses to freeze an unresolved catalogue. An ordinary run resolves changed-test sites
with a local baseline; `--catalogue-output` freezes the resolved catalogue in an existing
parent directory. Site diagnostics go to stderr in catalogue-only mode. Ordinary mutation mode
keeps its diagnostic stream.

## Coverage badges

CI runs the unit suite in four sorted round-robin partitions, each using its runner's available
cores with a 15-minute hang guard. `--unit-shard K/N` selects a partition without affecting nested
pytest child collection.
Each partition retains JUnit evidence and one-day coverage data. The `unit-coverage` job
requires all four files, combines them, enforces 95% floors over the core-and-scripts measurement
and separately over `src/nci_sip_mcp` plus `src/ncit_index`, and reports the above-98% aim over
the combined measurement; individual partitions do not enforce a partial coverage floor. Local
`pdm run test` checks the complete core-and-scripts suite. The legacy local mutation command's
unit baseline also covers the complete suite, unsharded, on four xdist workers.

CI exports separate JSON coverage reports for the combined unit suite and the combined harness
self-tests. The harness keeps eight sorted round-robin shards, each using its runner's available
cores and retaining its ten-minute hang guard. Revisit balancing from the measured job timings.
A read-only job renders the three badge JSON files; a separate writer downloads
that run's data without checking out or executing repository code. After every CI gate
passes on a push to `main`, the writer publishes measured
line-plus-branch percentages and their source counts, commit and run URL to the dedicated
`coverage-badges` branch. It never commits to `main`, publishes from a PR, or replaces data
from a newer main commit with an older run. Failed runs leave the previous measurements
visible; use the adjacent CI badge to see main's current status.

The README uses [Shields endpoint badges](https://shields.io/badges/endpoint-badge), so no
coverage-service account, extra credential or manual percentage update is needed. GitHub and
Shields cache images, so a successful publication may take a few minutes to appear. Before
the first successful publication, the endpoints do not exist. Do not delete `coverage-badges`
during feature-branch cleanup; it is generated publication data.

## Standards

1. **Stay on the goal.** A change does what its task asks.
2. **Tests are written for their value.** Each one checks behaviour that a user or a caller can
   observe, and can fail when that behaviour breaks.
3. **Coverage: 95% is the checked minimum, above 98% is the aim.** The gap is deliberate: it
   keeps anyone from writing tests for the number. Cover untested behaviour whenever you can.
   Never add a test that asserts nothing, or only that a mock was called. Local `pdm run test`
   checks the minimum over `src/nci_sip_mcp`, `src/ncit_index` and every script in `scripts/`
   except those `omit`ted in `pyproject.toml`. CI checks both the combined core-and-scripts and
   core-only minimums, and reports the aim over the combined measurement. Harness self-tests
   check their own 95% minimum and above-98% aim. Omit nothing to raise a number.
4. **Keep it simple, and say each thing once.** Follow the structure in ARCHITECTURE.md: thin
   adapters over the service, one error path, closed value sets in `validation.py`. No
   abstraction for a single use.
5. **Write code to be read.** Small functions, names that say what a thing is, comments that
   give the reason.
6. **Remove dead code** in the change that makes it dead.
7. **Keep the documentation in step, and short.** Update it in the same change. The README
   answers the first questions and links onward; details belong in the deeper documents.

### Specification and upstream evidence

`spec/` holds the tool contract: tool names, public input and output names and shapes, and the core
rules. Invent nothing, preserve provenance, pin releases, use the closed error set and protect
credentials. Put upstream observations (routes, upstream field spellings, quirks and dated probes)
in [docs/upstream/](docs/upstream/README.md) and [fixtures](acceptance/fixtures/README.md), not in
`spec/`. Write new and changed requirements in contract form. Move upstream observations out of
existing requirements only when touching them for another reason; keep the testable obligations
and their requirement IDs in `spec/`.

After editing `spec/`, run `pdm run spec-render` to regenerate `docs/specification.md`; never edit
the generated document by hand.

### Adding a tool

1. Specify it in `spec/tools.yaml` first; run `pdm run spec-render` and `pdm run quickstart-tools`.
2. Write the handler with the `Context` as its first positional parameter, public inputs typed
   with `parameters.py`, and a docstring that describes the tool contract to clients.
3. Add its result `TypedDict` to `results.py` and declare a `ToolSpec` in `registry.SPECS`: its
   `group`, `name` and `title` (without a `name` it is not served as a tool), the output union with
   `ErrorResult`, cache `resolution` or a handler-owned cache hint, an `audit` class per
   parameter, and a `_CLI_FLAGS` spelling for any `True`-default boolean.
4. Rely on the scopes `registry.invoke` and the server open for every call (permission, input
   limits, cache decision, release selection, deadline, audited correlation); never reopen them.
5. Add its scenario to `tests/test_registry_contracts.py` and update QUICKSTART.md; if outcomes
   move, commit `acceptance/expected/fixture.json` from a fresh fixture run and run
   `pdm run acceptance-status`.

### Typing conventions

These are the target conventions for new and changed code, not a claim that legacy upstream
dictionaries have already been migrated. Validate at the owning boundary; keep the core free
of dependencies (`dependencies = []`). Existing typing escapes need a reason; the exact-count
ratchet in `tests/test_typing_conventions.py` prevents growth and requires reductions to lower
their recorded counts in the same commit.

| Status | Situation | Use |
| --- | --- | --- |
| Standard | MCP inputs | `Annotated[T, metadata]`; the optional MCP SDK builds and validates parameter schemas. |
| Project convention | MCP output | `TypedDict` records in `results.py`; the SDK's `RootModel` builds structured-output schemas. |
| Standard | Trust boundaries | Validate once into the fields' typed shape: SDK inputs, frozen `Settings`, index schema checks, and upstream `parse_upstream_json` plus field checks. Upstream parsing may use `dict[str, Any]`; do not add Pydantic to the core. |
| Project convention | Internal data | `dataclass`, frozen and slotted where immutable. |
| Standard | JSON records | `TypedDict` for plain dictionaries leaving as JSON; `NotRequired` preserves upstream omissions, never invented defaults. |
| Standard | Interfaces | Structural `Protocol`, without `@abstractmethod`; use an ABC only when its base supplies shared behavior. |
| Project convention | Closed sets | `Literal`, once in `validation.py` (error codes in `errors.py`), checked through `get_args`; `StrEnum` only for named runtime constants. |
| Standard | Distinct identifiers | `NewType` where mixing identifiers is a bug; migration is separate work. |
| Project convention | Storage | stdlib `sqlite3` through `LocalIndex._connect`, parameterized SQL, and index dataclasses at the storage edge. |
| Project convention | Escapes | No new `cast`, `pyright: ignore`, `type: ignore`, or `dict[str, Any]` outside upstream parsing. Remove an escape rather than replace it with an alias; existing counts only go down. |

## The gates

The commit hook runs file and project gates, and CI runs the same hooks on all files. Required PR
CI is the Verify of record. Locally run focused tests and hooks, applicable stability rounds, and
targeted macOS proof for platform-sensitive changes. Follow the [work process](docs/process.md#how-work-is-done)
for refresh and review rules. Keep [periodic local Verify](docs/process.md#periodic-full-review);
give any extra full-suite run a distinct context or regression reason. Fix a failing gate; never
use `--no-verify` or `SKIP=` to skip it.

Quality, test and dependency-audit jobs run independently for faster feedback. Within the
quality job, pre-commit runs its hooks sequentially. Each gate must pass before merge; scheduling does not weaken
that requirement. Unit and harness jobs retain each shard's original pytest JUnit XML, including
after a failed test step. Cancelled jobs skip the XML upload. Local report files live under
ignored `tmp/` directories.

| Gate | What it enforces |
| --- | --- |
| Ruff format and lint | Style, imports, likely bugs, security patterns, ungrouped adjacent string literals in collections (ISC004), a bare `print` outside the gate scripts, a broad `except` that neither passes the exception on nor logs the traceback. `ncit_index` cannot import the server or MCP (TID251); `src` loads MCP, NumPy and sentence-transformers on demand (TID253), with individual MCP imports exempted only in the two on-demand SDK adapters. |
| basedpyright | Types, over `src`, `scripts` and `acceptance/src` |
| Complexity and length | Every function below cyclomatic complexity 8, including nested functions in `src`, `scripts`, `tests`, `acceptance` and `test_support`. The same checker enforces the physical bounds below. |
| Test quality | No test without an assertion, or with only mock or `callable` assertions. In test and support Python, reject returning a port from its owning socket context or using it after release (`scripts/validation/check_test_quality.py`). |
| Dead code | Vulture flags unused functions, classes and variables at confidence 60 or above in `src`, `scripts`, `tests`, `acceptance` and `test_support`, with explicit dynamic-use exceptions. |
| gitleaks, zizmor | No secrets; safe GitHub Actions workflows |
| actionlint, shellcheck | Workflow syntax, expressions and shell scripts; both binaries are pinned in the PDM lint group. Only the unsupported `$/` self-repository diagnostics are ignored in `.github/actionlint.yaml`; local target existence is tested separately. |
| Upstream requirement packages | `docs/upstream/*.md` are the current render of `docs/upstream/catalogue.yaml` (`scripts/upstream_requirements.py --check`) |
| Installer requirements | The package-shipped server lock is the current PDM export of the `server` and `build` groups: `pdm export -G server -G build --no-default -o src/nci_sip_mcp/server-requirements.txt` |
| PDM bootstrap requirements | `container/pdm-bootstrap-requirements.txt` holds the four pinned PDM roots and their closure with wheel hashes, apart from `pdm.lock`; its header gives the refresh recipe, and the five-day age check covers it. Keep PDM, hishel, unearth and virtualenv as a compatible HTTP/cache stack; exercise real install, lock check and export when advancing it (#547) |
| Pin consistency | Tests read mutable versions, action SHAs and image digests from their owning manifests, validate their full form and compare consumers. Non-pin workflow expectations remain exact independent values. The Trivy image reference lives in `container/trivy-image.txt`; each standalone Dockerfile retains its own Amazon Linux base reference, checked for equality. |
| Acceptance ratchet (CI) | Every fixture-mode test has the outcome in `acceptance/expected/fixture.json`. An intentional move updates that file in the same pull request; a base `passed` outcome that regresses or is removed also needs its exact base-bound transition in `acceptance/expected/regressions.yaml`. `pdm run acceptance-expected update acceptance/fixture.json` writes current outcomes from a fresh report, and `pdm run acceptance-status` updates the functional-status tables. |
| Tests and coverage | PR CI runs the full core-and-scripts suite and acceptance self-tests, fails below the coverage minimum of standard 3, and warns when the aim is missed |
| Local run (CI only) | The documented setup, walked literally on `macos-latest` and `ubuntu-24.04` (`.github/workflows/local-run.yml`, on pushes to `main`, weekly, by hand, and on pull requests that touch the install paths). Every command is copied from the document that gives it; the test of the workflow compares the two, so change a documented command and its workflow line together. Not a required check: it uses live EVS |
| Documentation npm advisory audit (CI only) | JSON from `npm audit --prefix docs/site-assets --audit-level high --json` distinguishes findings from execution errors. The documentation-audit job reports verified findings; Pages requires `advisories == 'none'`. Errors fail. Audit's separate npm job uses the change scope below. Npm findings gate Pages, not server releases |
| Dependency audit (CI only) | The five-day age policy remains enforcing. Both Python audit producers run: every external PDM-locked group/platform (only the local acceptance project is excluded) and the installed PDM tool environment. Their validated reports and actual exit codes distinguish findings from errors. Audits use the change scope below. Dependency review still rejects High-severity introductions. Dependabot groups weekly updates for Actions, Docker and npm after a seven-day cooldown. [SECURITY.md](SECURITY.md) gives vulnerability reporting |

`scripts/validation/check_complexity.py` also caps Python files under `src`, `scripts` and
`acceptance/src` at 1,200 physical lines per module and 130 per function. Module counts include
blank and comment lines; a final line ending does not add a line. Function spans run from the
`def` or `async def` line through the last syntax line, including intervening blank and comment
lines but not preceding decorators. Nested functions and methods are checked independently.
Only `acceptance/src/nci_sip_acceptance/craft.py` (1,763) and `src/nci_sip_mcp/content.py`
(1,323) have separate module caps; their function and complexity limits still apply. The
checker fails on incomplete scans and feeds the existing pre-commit `quality` → `required` route.

### Advisory findings and publication

```text
A producing change set → dependency flag → CI image and Audit enforcement
B main Audit's clean Python verdict → newest-run/latest-attempt guard → release preparation
C exact-main server scan clean → release preparation → rebuilt Release image scan → publication
D same-run npm verdict none → fresh-main check → Pages deployment
L Local run PR setup → Audit owns npm verdict; main/manual/scheduled setup → documented npm audit
```

At A–D, **a finding blocks publication of the artifact that contains it**. CI image scans and
Audit enforce findings when the producing change set touches dependency-bearing paths; otherwise
verified findings produce warning annotations and summaries. The maintainer records new findings
in the release-blocker issue. Execution errors still fail. Image selection and required-check
names stay unchanged. Workflow and Action-definition edits do not count as dependency paths.

At A, `scripts/ci_images.py` matches these families, including both endpoints of a rename:

| Family | Paths |
| --- | --- |
| Python manifests/lock | `pyproject.toml`, `pdm.lock`, `acceptance/pyproject.toml` |
| Python install locks | `container/requirements-amd64.txt`, `container/companion-requirements.txt`, `container/pdm-bootstrap-requirements.txt`, `src/nci_sip_mcp/server-requirements.txt` |
| npm | `docs/site-assets/package.json`, `docs/site-assets/package-lock.json` |
| Docker | `Dockerfile`, `**/Dockerfile`, `**/Dockerfile.*`, `**/*.Dockerfile` |

At A, the selector uses the PR merge-base diff, the complete main-push before/head diff, or the
scheduled Audit's first-parent diff for the checked-out main commit. Manual dispatch still enforces.
Unavailable or incomplete Git evidence fails selection; an empty, valid change set is distinct.
Selection failure still runs both Audit jobs with enforcement, preserving the required contexts.
`scripts/advisory_gate.py` validates Python/npm report inventories and producer exit codes.
`scripts/image_scan.py` retains the zero High/Critical rule,
including unfixable findings. Missing, skipped or malformed evidence is not a finding or a clean
audit. Python reports are retained as `python-audit-evidence`; npm JSON is in its producer log.

At B, `scripts/release_ci.py --audit` requires a successful Python job and its explicit clean
verdict for both Python reports. It verifies the newest Audit run for the checked-out main SHA and
uses that run's latest attempt; an older success cannot hide a newer failure or warning. Missing,
unfinished, failed or warning-only evidence refuses preparation: wait for a clean Python audit,
then run `gh workflow run release.yml`. Automatic, manual and image-retry paths share this guard
before release tooling, using the existing read permission. At C, automatic and manual Release
also require the newest exact-main CI run to succeed and its latest attempt to record a clean
server image verdict before preparation. A warning-only scan with findings cannot start tagging.
The rebuilt Release image still enforces zero High/Critical before publishing. At D, npm remains
Pages-only; npm failure of the overall Audit workflow does not override a clean Python verdict at B.

At A, the branch-dispatched `advisory-policy` twin uses real Git change sets and fixed reports
for finding/clean/error × dependency-changing/unrelated cases. It has read-only authority,
exercises the normal gate interfaces and publishes nothing. No ledger, schedule or automatic
issue creation is added. The Audit npm job remains unrequired. Follow the project process for
[required checks and clearance](docs/process.md#how-work-is-done).

The [`$/` self-repository syntax](https://github.blog/changelog/2026-07-30-reference-same-repository-actions-with-self-repository-syntax/)
resolves local actions and reusable workflows at the running commit without a checkout.

A dependency security fix inside the five-day window is an exception only when the owner records
its exact version and GHSA, CVE or PYSEC advisory in `[tool.nci-si.dependency-age.exceptions]`.
The audit reads that list and fails with “remove this exception” once the fixed release is five
days old; remove the entry then. An exception never admits another version in the audit.

Run `pdm lock --exclude-newer 5d`; the project lock options select all groups (`-G :all`).
Only for a recorded exception, verify the newest distribution upload timestamp for the exact
approved version in the package index. Pass `--exclude-newer-override NAME=TIMESTAMP` alongside
the five-day cutoff for that package, using the UTC timestamp. The override is a cutoff, not a
version pin: check that the resulting lock selects the approved version. Do not disable the cutoff
or commit its timestamp. Treat a re-lock as a separate reviewed dependency refresh with an
old → new version table in its PR, never as a side effect of feature work.

Direct-URL wheels are checked by their index's upload time, matching the filename and locked
SHA-256; a missing or unverifiable index record fails the audit.

A finding is fixed in the code. Where a rule does not fit, it is suppressed as narrowly as
possible (a line, then a file or a directory, then the project, in `pyproject.toml`), with the
reason beside the suppression, or once in the module when it repeats.

### Required checks

The owner approves changes to required contexts or repository rulesets separately from the PR.

| Exact context | Producer |
| --- | --- |
| `required` | CI |
| `conventional commit subject` | PR title |
| `dependency review` | Audit |
| `CodeQL` | GitHub default setup (integration 57789) |
| `pip-audit` | Audit |

`required` waits for its declared test, build and coverage producers and rejects failures,
cancellations and unrecognized results. The separate Mutation advisory workflow is not an input.
Only `image`, `companions` and `coverage-badges` may skip under their declared conditions on any
event.
Dependencies of conditional jobs are also gate inputs, so a failed producer still fails the gate.
Branch-dispatched scheduling/policy twins remain separate verification checks, not publishing
inputs. Local run and Local installer remain unrequired because their PR triggers are
path-filtered. CodeQL is GitHub-managed default setup, not a workflow file in this checkout.

### Applied branch protections

```text
PR head → required checks + resolved threads + security/secret rules → lane-specific merge
```

At the PR head, the active default-branch ruleset requires a pull request, resolved review
threads and an up-to-date branch. Read-only readback on 6 December 2026
(`gh api repos/CBIIT/nci-sip-mcp/rulesets/24348347` and
`gh api repos/CBIIT/nci-sip-mcp/rules/branches/main`) reports
`strict_required_status_checks_policy: true`, the five contexts above, no bypass actors,
and protection against branch deletion and non-fast-forward pushes. The base approving-review
count remains zero; code-owner review, stale-review dismissal and last-push approval remain
false. The API separately reports `require_extra_approval_for_unattributed_changes: true`;
the base count is not a claim about that additional condition. This is
the owner's accepted single-maintainer limitation, not independent review
([decision](https://github.com/CBIIT/nci-sip-mcp/issues/617#issuecomment-7288842494)); reassess
before a production transition or when eligible independent staffing becomes available.

A separate default-branch ruleset, `copilot advisory review` (`29408259`), adds GitHub's Copilot code
review as an advisory layer ([decision](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7656314889)).
Read-only readback on 13 December 2026 (`gh api repos/CBIIT/nci-sip-mcp/rulesets/29408259`
and `gh api repos/CBIIT/nci-sip-mcp/rules/branches/main`) reports one `copilot_code_review` rule
with `review_on_push: true` and `review_draft_pull_requests: false`. Copilot reviews a PR when
it opens ready or first leaves draft, and again on each new push, including pushes that bring
the branch up to date. Each review uses AI credits; its agentic context gathering uses
GitHub-hosted Actions minutes when available. The rule adds no required check, and the main
ruleset still requires zero approving reviews. GitHub counts Copilot reviews toward required
approvals only when Copilot approvals are enabled in repository, organization and enterprise
settings. Neither the ruleset readback nor the documented
[Copilot review settings API](https://docs.github.com/en/rest/copilot/copilot-code-review)
reports approval enablement; a zero required-review count does not establish that setting.
The [owner's decision](https://github.com/CBIIT/nci-sip-mcp/issues/955#issuecomment-7892921256)
is to keep Copilot approvals off. The project keeps
[Copilot advisory only](https://github.com/CBIIT/nci-sip-mcp/issues/956#issuecomment-7779985472):
its approval is never clearance. Resolve each review thread after addressing it. Follow the
[review and HANDOFF rules](docs/process.md#how-work-is-done) for draft and ready PRs.

At the required-check step, thread resolution is a separately approved rule. Only strict
status checks had the one-week trial, applied `2026-11-27T19:36:14Z` with checkpoint
`2026-12-04T19:36:14Z`. The owner decided **keep** on 4 December
([decision](https://github.com/CBIIT/nci-sip-mcp/issues/617#issuecomment-7417917579)). That record
says the five PRs #695, #697, #699, #703 and #704 each had a merge base equal to main and needed
no rebase; it is a dated observation, not a comparative baseline or an automatic rollback.
The 6 December API readback confirms strict checks remain configured. This documentation
changes no setting and authorizes no loosening.

At the security/secret step, the same readback reports CodeQL
`security_alerts_threshold: high_or_higher`, `alerts_threshold: none`, and required resolution
of provider/custom/generic secret patterns. CodeQL's rule does not cover merge-queue groups
or Dependabot PRs analyzed by default setup; secret merge protection does not cover AI-detected
secrets and requires scanning to finish
([settings receipt and limits](https://github.com/CBIIT/nci-sip-mcp/issues/617#issuecomment-7289194889)).
Readback establishes configuration, not an end-to-end blocked-merge experiment. A resolved
thread is not approval or permission to ignore an open Code Quality remark.
[Delivery and clearance](docs/process.md#how-work-is-done) govern merging; strict checks still
require the branch to be current.

### Public documentation site

GitHub Pages serves the documentation that CI's `documentation` job built and validated in the
same run. `pages-package` checks that artifact's `build.json` names the run's commit and that it
holds no symbolic links, then packages it on every event. `pages-deploy` publishes it only for
a push to `main` whose `required` check succeeded and whose same-run `documentation-audit`
output is the literal `none`, and only if a lookup just before deployment
still finds that commit at `main`; a run already superseded at that check skips deployment and
says so in its run summary. The check and the deployment are separate steps, so this is not an
atomic guarantee. A non-publishing job, `pages-deploy-schedule`, has the same dependencies and the
deploy condition with only its push-to-`main` clause replaced by a branch dispatch, so a dispatched
run shows whether that condition schedules without publishing.
The audit producer alone may fail without failing its CI job when its JSON proves a finding;
the reporter records `found`, a warning and a summary. A registry/network or reporting error
fails the job. Missing or unknown output never deploys. Audit's separate npm job also reports
the finding, enforcing it on main or a dependency-changing PR. This is a same-run audit snapshot,
not continuous scanning. At L, Local run skips only the duplicate npm audit on pull requests;
Audit owns their verdict. Main, manual and scheduled Local runs keep the documented hard-failing
command. Local installer and the other repository-owned PR workflows add no advisory audit.
Pages serves static files: the companion container's health route, custom
headers and application logs do not apply there; GitHub's own Pages logging is GitHub's, not this
repository's.

### Verification before merge

Every verification has a pull-request run or a bounded exemption below. The test derives
postmerge-only jobs from workflow events, exact conditions and dependencies; an unknown
condition requires classification. Path-filtered twins run for their complete input families.
Fixture checks never establish live-service assurance.

| Postmerge-only job | Pull-request verifier or exemption |
| --- | --- |
| `ci/coverage-badges` | ci/coverage-badges-render; privileged mutation: publish rendered badge data only on main. |
| `ci/pages-deploy` | ci/pages-package; privileged mutation: deploy the same-run validated site only on fresh main. |
| `ci/pages-deploy-schedule` | ci/pages-deploy configuration test; read-only scheduling twin, run by branch dispatch, publishes nothing. |
| `ci/advisory-policy` | ci/test checks exact conditions, read-only permissions and real CLI report/error contracts; the fixture policy twin runs by branch dispatch before merge, publishes nothing. |
| `release/release` | ci/test and pr-title/conventional; privileged mutation: create real tags and releases only after validated main. |
| `release/image` | ci/image uses the same image action; privileged mutation: registry and release publication; post-publication digest availability requires the published digest. |
| `release/local-installer` | local-installer/prepare and local-installer/local-installer use the same reusable verification; actual release tag identity is checked after tagging. |
| `release/publish` | ci/test covers the `release_notes publish` checks at the CLI boundary and the exact publish-job contract; privileged mutation: publish the assembled draft only after validated main. |
| `acceptance-live/acceptance-live` | Live drift exemption: measures real services; exact offline workflow tests run in PR CI. For a workflow change, hold merges and run one final-head branch dispatch after required CI passes, Copilot review is clear and the applicable Advisor review has passed. The dispatch must pass before merge; allow one re-dispatch on the then-final head only after recording the cause and meeting the same prerequisites. An owner round is required only when the change alters what the run calls (targets, selection, volume), which secrets it receives or where they flow, its permissions, or its triggers. |
| `scorecard/analysis` | ci/test exact offline workflow contract; publication never runs on a PR event. |

Scorecard fails on deterministic publication rejection (4xx other than 408/429); network,
408/429 and 5xx failures remain warnings. A successful scan or SARIF upload alone does not
prove public results were published: inspect the publication status/receipt. The action's
source commit is pinned, but its descriptor selects a version-tagged container, not an
immutable container digest.

## Workflow credentials

The EVS-only live workflow may use an issued EVS licence key. Fixture CI needs no credentials.
The live workflow treats empty values and the legacy `NCI_SIP_CONFIGURE_ME` placeholder as absent
and lists absent names in its summary.
The caDSR credential is issued for staging only and is no
longer a workflow input. On 10 December 2026, the reactivated credential worked over the NIH VPN
for MCP CDE Match (three matches) and a direct v1 context-names GET (54 names)
([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512)). The 2 December
collaborator results do not identify that credential
([dated evidence](docs/upstream/collaborator-2026-12-02.md)).

| Secret | Purpose | Workflow |
| --- | --- | --- |
| `NCI_SIP_EVS_LICENSE_KEY` | Issued EVS licence key for restricted live checks | Acceptance (live) |

To set or intentionally rotate the issued key, authenticate `gh` and run this in your own terminal:

```bash
gh secret set NCI_SIP_EVS_LICENSE_KEY --repo CBIIT/nci-sip-mcp
```

Enter the value at the prompt. Never put a credential in command arguments or shell history.
`GITHUB_TOKEN` is automatic. No repository Actions variables are required.
INT, UAT and Production environments remain deferred to the AWS phases.

## Pull requests and releases

The government sponsor approves changes; the NCI SIP MCP project coordinator relays that approval.

Follow the [project work process](docs/process.md#how-work-is-done) for owner decisions, local
checks, Advisor review on the pushed draft, and exact-head merge clearance. The landing hold
blocks merges only; new draft work and reviews may continue while the preceding landing runs.

Squash merge into `main` with the pull request title as the landing commit subject and a blank
body. The title must be a
[Conventional Commit](https://www.conventionalcommits.org) subject; a check on the pull request
fails otherwise. Changes to `spec/` and `acceptance/` follow the change control in
[acceptance/README.md](acceptance/README.md#change-control): the NCI SIP MCP project coordinator is
their code owner.

Releases take the highest eligible bump from newly reachable non-merge commit messages since
the last tag, including bodies. A blank-body squash commit adds only the PR title to that history.

| Commit type | Release (while the version is below 1.0) |
| --- | --- |
| `feat: …` | Minor: 0.3.1 → 0.4.0 |
| `fix: …`, `perf: …` | Patch: 0.3.1 → 0.3.2 |
| `!` after the type, as in `feat!: …` | Minor |
| `docs`, `style`, `refactor`, `test`, `chore`, `build`, `ci`, `revert`, `security`, `deprecate` | None |

A scope is optional, in lower case: `fix(index): …`. Make the PR title reflect the client
impact and mark a breaking change with `!`. Do not edit the selected title or add a body in
the merge dialog.

### Send a slot status

The Coordinator session runs in the Rex pane labelled **Project Coordinator**. Find it with
`rex block ls --json`. Send the [slot status](docs/process.md#how-work-is-done) directly to that pane,
then submit it. For example, with `coordinator_pane` set to the pane's full block ID:

```bash
rex send -b "$coordinator_pane" 'SLOT A WAITING #123: plan recorded; need owner decision on a caller-visible output change'
sleep 2
rex send-key -b "$coordinator_pane" enter
```

### Release notes

Every pull request that can release (`feat`, `fix`, `perf` or a breaking `!` commit) adds one
fragment, `release-notes/<slug>.md`, in plain prose and with exactly these headings, each
non-empty (no HTML comments; the container-image marker belongs to the image job):

```markdown
# One-line title

## Changes for users
## Upgrade
## Security
```

A fragment may contain only those heading lines: a line that begins with one to six `#` followed
by whitespace or the end of the line counts as a heading, **also inside a fenced code example**,
and the fragment is rejected. A `#` later in a line (`100% # not a heading`) is not a heading. Put
shell comments and Markdown samples in prose, or indent the line.

`## Upgrade` gives the actions a client must take, or "No action required."; `## Security`
says "No security fixes in this release." or names the advisory or CVE identifiers. The release
body is the fragments added since the last release tag, in path order, then semantic-release's
generated change list collapsed in a `<details>` block. A fragment is identified by its
committed path; edit it in place, and rename it freely before release (a rename of an already
released fragment is never pending again). Check that the fragments cover every
client-impacting change of the release range: that review is human, and no check proves it.

`scripts/release_notes.py prepare` runs in the Release workflow before the tool: it checks every
fragment in the tree, asks the tool whether a release is due, and, if one is, fails before any tag
when no valid fragment is pending. The `Release notes preview` workflow shows the body a pull
request would produce, with read-only permissions. It evaluates a local squash with the PR
title and a blank body, and reruns on title edits. For a manual preview, dispatch the workflow
on the candidate branch with the intended squash title. The tool only tags (`--no-vcs-release`);
`recover` is the one creator of GitHub releases, always as a draft, and the Release workflow
calls it for each newly pushed tag. The image job assembles the draft, and the `publish release`
job runs `release_notes publish`: it refuses unless the release is still a draft with all three
image assets, its body names the image digest, the `image-digest.txt` bytes equal that digest and
the remote tag is the image's source commit, then publishes. Its `gh release view` read retries
once after a nonzero exit; if both attempts fail, the error reports both exit statuses and stderr
with GitHub CLI token environment values and GitHub-prefixed tokens redacted. A successful read
with a malformed record still refuses immediately. A failed create or publish request
may still have taken effect: read `gh release view <tag>` and compare it with the tag commit and
digest before any retry. If the tag exists but its draft does not, check the tag out in a clean
clone and run
`pdm run python -m scripts.release_notes recover <tag> --repository <owner/repo>`: it verifies the
tag, the commit, the remote tag of the named repository and its successful main CI run, refuses
when a published or draft release exists (the tag lookup sees only published ones, so the
release list is read too) or a lookup is anything but a clear answer, and creates only the missing
release, as a draft, in that repository, with the original body and the tag's own date (rendered by running semantic-release 10.7.0 with its
clock at that date, a version-specific dependency that the `test_the_original_tag_date_is_kept_in_the_recovered_body`
test guards and that a semantic-release upgrade must re-verify). The image retry still
requires the tag to be main's tip.

Review the exact PDM (including its bootstrap hishel, unearth and virtualenv constraints), Ruff,
basedpyright, Zensical and python-semantic-release tool pins monthly,
using a separate reviewed dependency refresh and the release-age/security gates above.

When CI passes on `main`, the release workflow tags that commit `vX.Y.Z` with semantic-release,
then creates its draft GitHub release; the tool comes from the hash-locked `release` dependency group, not a third-party
action. The release job installs only that group, without the project. No file holds the
version, and the workflow never commits to `main`. If a release is missing although `main`
is green, start the Release workflow by hand
(`gh workflow run release.yml`). Version 1.0.0 is tagged by hand.

### Complete fixture ratchet

For the complete fixture ratchet, supply the furnished secured adapter and index preparation
explicitly, as CI does:

```bash
NCI_SIP_ACCEPTANCE_SECURITY_SERVER='python ../scripts/permissions_fixture.py' NCI_SIP_ACCEPTANCE_PREPARE='nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")' pdm run acceptance -n 4 --dist worksteal --report=fixture.json
```

Successors must supply their own secured adapter; without it the secured cases report NOT RUN,
not a security pass.
