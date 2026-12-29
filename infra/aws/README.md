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
pdm run python app.py shares examples
mkdir -p tmp
for stack in network aliases budget service; do
  pdm run python app.py "$stack" examples --as-of 2026-12-29T15:00:00Z > "tmp/$stack.json" || exit 1
  pdm run cfn-lint "tmp/$stack.json" || exit 1
done
pdm run python app.py service examples --as-of 2026-12-29T15:00:00Z --verify tmp/service.json
```

The test command synthesizes the stacks with fixed inputs, rejects missing context and
checks the inline limit and CloudFormation schema. For CLI parity with the preinstalled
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
`model_dump_json()` strings for Tier and Profile in order, `release` the SHA-256 of the
exact release file. These detect drift, not forgery. A profile version is immutable.
`rules` is the complete effective TCP flow list (source, destination, port), including
both sides of each group pair, with post-translation clients. Give every effective route
target; only an explicit null inherits the main table. Reserve eight ALB, three task,
one spare and all concurrent job addresses per subnet. No CIDR lookup.

Require owner evidence for every invisible control, including actual caller, subnet share,
group VPC, identity, gateway policy, approved HTTPS destinations, collector, SNS, KMS,
bucket delivery, artifacts and service-linked roles. No caDSR credentials in images,
settings, files, secret bindings, overrides or permissions. Deployer may pass only
ServiceCfn to CloudFormation; ServiceCfn only the two named bounded roles to ECS tasks.
Neither may grant itself rights or mutate EC2, rules, DNS or other networking. Only
service-managed interfaces and target registration are expected. Cloud One owns the DNS
alias to AlbDns and AlbZone, both groups, and the private STAGE fixture host and identity.

## Disposable run order (not executed here)

Keep Budget separate: one sandbox-wide monthly USD 250 budget at 80% and 100%, not a
cleanup timer. Also shared: protected-environment repository OIDC with STS audience,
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
   IDs, Client group, Support and Endpoint groups and S3 prefix, the five private fixture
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
and total scratch including layers below 40 GiB. The private gateway image must verify
principal quotas, strip identity assertions, preserve bearer, challenge, Host and Origin,
rewrite probe Host and deny unready traffic even on ALB fail-open. ALB does not verify
backend certificates. Only the Core body-size rule counts; this is not full body inspection.
The platform collector supplies the per-service delivery acknowledgement metric. Alert
thresholds, retention and WAF exception in the examples are not operational approvals.

Keep live egress closed. `shares` checks each API's proposed inventory independently;
rolling includes old, new and draining overlap beyond steady replicas. Count every job
and CLI process. Four starts per second is a target, not a fleet cap. No zero share,
uncapped jobs, scaling, or live access before limiter and overlap qualification.
STAGE uses fixtures, not the sandbox issuer. No live PROD profile is enabled here.

Under separate approval close admission, drain calls (90 seconds to stop does not
extend the 20-second HTTP drain), then switch. Verify each manifest, readiness,
signed-in search and audit before reopening. On failure restore the pinned secured
predecessor and repeat verification or stay closed. Sandbox, traffic, image, teardown
and promotion proofs remain outstanding; synthesis is not security admission.
