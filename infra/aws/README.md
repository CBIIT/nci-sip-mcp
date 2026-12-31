# Private AWS templates, offline only

This is a separate, non-distributed PDM project. It adopts Python CDK v2, CDK assertions,
Pydantic and cfn-lint rather than a custom template engine or policy scanner. No account,
credentials, context lookup, asset publication, bootstrap or deployment. The examples are
invented. Keep real files, assemblies, outputs and evidence outside the checkout.

Use Python 3.14 (not 3.14.1) or 3.15 and Node 24. From `infra/aws`, outside any active venv:

```sh
pdm lock --check
pdm sync -G test
pdm run test
pdm run python app.py check examples --as-of 2026-12-29T15:00:00Z
mkdir -p tmp
for stack in network aliases budget service; do
  pdm run python app.py "$stack" examples --as-of 2026-12-29T15:00:00Z > "tmp/$stack.json" || exit 1
  pdm run cfn-lint "tmp/$stack.json" || exit 1
done
pdm run python app.py service examples --as-of 2026-12-29T15:00:00Z --verify tmp/service.json
```

The test command synthesizes the stacks with fixed inputs, rejects missing context and
checks the inline limit and CloudFormation schema. At exactly 51,200 bytes the CLI omits
the trailing line break so `--verify` accepts the file as written. Verification synthesizes into a temporary
directory, so it never rewrites the submitted template, even inside `CDK_OUTDIR`.
The root Ruff checks cover this project; root basedpyright, vulture and coverage thresholds do not.
For CLI parity with the preinstalled
CDK CLI 2.1152.0 in an offline, credential-free shell, use:

```sh
AWS_EC2_METADATA_DISABLED=true CDK_DISABLE_VERSION_CHECK=1 cdk synth \
  --app '.venv/bin/python app.py service examples --as-of 2026-12-29T15:00:00Z' \
  --lookups=false --no-notices --no-version-reporting --no-asset-metadata \
  --no-path-metadata --output tmp/assembly --quiet
```

## Existing network and trust

The JSON schemas are the closed models in `preflight.py`, `workload.py` and `sandbox.py`.
Use `--as-of` **only** to replay evidence. Before any future execution repeat preflight and
template verification at the current time. Never deploy on the strength of an offline result.
`check` validates the tier, profile and evidence; `service` also requires the bound release.
The verifier compares the entire submitted JSON to fresh synthesis, not just resource names.

Accept snapshots only via authenticated custody from the tier's read-only Preflight role
and network owner. Local validation cannot authenticate an issuer, inspect an image or
confirm actual permissions. `inputs` is the SHA-256 of the concatenated UTF-8 Pydantic
`model_dump_json()` strings for Tier and Profile in order, with the profile's unset optional
fields left out (`exclude_unset=True`), `release` the SHA-256 of the exact release file. These
detect drift, not forgery.
A profile version is immutable.
`rules` is the complete effective TCP flow list (source, destination, port), including
both sides of each group pair, with post-translation clients. Give every effective route
target; only an explicit null inherits the main table. Client ranges must be /8 or narrower
even after merging adjacent ranges. Use the smallest approved ranges. Evidence expires at
its declared expiry or four hours after observation, whichever comes first. Reserve eight ALB, three task,
one spare and all concurrent job addresses per subnet. No CIDR lookup.

Require owner evidence for every invisible control, including actual caller, subnet share,
group VPC, identity, gateway policy, approved HTTPS destinations, collector, SNS, KMS,
bucket delivery, artifacts and service-linked roles. No caDSR credentials in images,
settings, files, secret bindings, overrides or permissions. Deployer may pass only
ServiceCfn to CloudFormation; ServiceCfn only the two named bounded roles to ECS tasks.
Neither may grant itself rights or mutate EC2, rules, DNS or other networking. Only
service-managed interfaces and target registration are expected. Cloud One owns the DNS
alias to AlbDns and AlbZone, both groups, and the private STAGE fixture host and identity.

Every taggable resource carries PRODUCT, ENVIRONMENT and VERSION in the template, not
just on the stack. Network resources also carry Run and Expires. The firewall association,
individual network rules, subnet associations and DNS records have no tag property.
Service role names are fixed by prefix and require `CAPABILITY_NAMED_IAM`. Use one active
Service per account and role prefix. Check for leftover roles before another sandbox run.

## Disposable run order (not executed here)

Budget reads only `budget.json` (account, region, alert topic and tags with environment
`sandbox`). It needs no active run. Use one sandbox-wide monthly USD 250 budget at 80%
and 100%, not a cleanup timer. Also shared: protected-environment repository OIDC with STS audience,
NetworkCfn, synthetic execution role, test trust and secrets, keys, logs destination,
images and retained releases. No stored keys. A separate runner must reclaim cancelled
or expired runs from the four-hour lease, including interrupted starts.

1. **Up:** supply unique run and private domain, two zone IDs and the regional S3 prefix
   list. Use NetworkCfn only in the sandbox. From Network outputs launch one SupportTask
   on the private subnets with Support group and public IP disabled. Its pinned NAV
   mock-oauth2-server and FixtureServer images listen on 8080 and 8081; the TLS proxy
   selects by issuer/fixtures host on 443. Test images supply trusted certificates and
   synthetic policy. No live fallback.
2. Copy the output key/value map to `outputs.json` for automatic mode. Supply matching tier
   IDs, just the Client group in `clients`, and Support group, Endpoint group and S3 prefix
   list in `egress` in that order. Supply the five private fixture
   URLs, fresh evidence and release. Use the same Service as existing mode. Feed the
   private zone, support task IP and ALB outputs to Aliases. Run ClientTask once in the
   Client group with no public IP. Repeat in existing mode against the same outputs.
3. **Down, including failure:** stop clients, delete Aliases then Service, stop support,
   purge run data and log groups, delete Network. Deregister and delete every task
   revision. Reconcile inventories including untagged interfaces and object versions;
   report residues until gone (revision deletion may take 24 hours). Preserve only
   approved audit evidence and shared prerequisites.

## Release and rollback

Prepublish scanned, attested ECR digests including the installed governed factory.
Protect current and secured predecessor against expiry/deletion. The pinned initializer's
`stage` interface downloads the two named S3 object versions, verifies SHA-256 before
unpacking the activated SQLite backup and matching offline model into task-local mounts,
and sets ownership on all three mounts before success. Measure staging below 120 seconds
and total scratch including layers below 40 GiB. The gateway starts after MCP starts,
without waiting for its ECS container health check. The private gateway image must verify
principal quotas, strip identity assertions, preserve bearer, challenge, Host and Origin,
rewrite probe Host and deny unready traffic even on ALB fail-open. ALB does not verify
backend certificates. Only the Core body-size rule counts; this is not full body inspection.
The platform collector supplies the per-service delivery acknowledgement metric. Alert
thresholds, retention and WAF exception in the examples are not operational approvals.

Every profile, including fixture profiles, must set `evsStartsPerSecond`,
`cadsrStartsPerSecond` and `ssisStartsPerSecond` to positive integers. The MCP task
uses these per-sender shares for the three API groups below. There are no defaults.

Optional profile fields `apiMaxConcurrentCalls`, `httpMaxSessionsPerPrincipal`,
`maxConcurrentCalls`, `toolStartsPerSecond`, `apiMinPauseSeconds` and `apiMaxPauseSeconds`
follow the "Administrator limits" table in the QUICKSTART guide. Preflight
checks combinations against the defaults for omitted fields. A conflict names both fields:
`apiMaxConcurrentCalls` must not exceed `maxConcurrentCalls`, and `apiMinPauseSeconds`
must not exceed `apiMaxPauseSeconds`. Only explicit fields enter
the evidence digest and the task environment. This task is stateless, so the per-principal
session limit has no effect here.

Keep live egress closed. STAGE uses fixtures, not the sandbox issuer. No live PROD profile
is enabled here. Before any live pilot, divide each approved target by peak simultaneous
senders, including old, new and draining copies, jobs and CLI processes. Round down. A
zero share means stop. The table gives planning targets, not enforced fleet caps.
The example profile uses deliberately distinct rates (EVS 4, caDSR 2, SSIS 1) so tests
can detect swapped settings.

| API group | Target starts/s | Serving + rollout + jobs | Starts/s per sender |
|---|---:|---|---:|
| EVS REST and FHIR | 4 | 2 + 1 + 1 | 1 |
| caDSR API, Match and export | 4 | 2 + 1 + 0 | 1 |
| Shared SI SPARQL | 4 | 2 + 1 + 0 | 1 |

Under separate approval close admission, drain calls (90 seconds to stop does not
extend the 20-second HTTP drain), then switch. Verify each manifest, readiness,
signed-in search and audit before reopening. On failure restore the pinned secured
predecessor and repeat verification or stay closed. Sandbox, traffic, image, teardown
and promotion proofs remain outstanding; synthesis is not security admission.
