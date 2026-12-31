"""Validate a trusted, read-only Preflight snapshot. Never discover or repair a network."""

# ruff: noqa: N815 - the fields are the tier handoff's JSON keys.
import hashlib
import json
import re
from datetime import datetime, timedelta
from ipaddress import IPv4Network, collapse_addresses
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

MAX_PREFIX = 27
SANDBOX_EGRESS_COUNT = 3  # Support group, endpoint group and regional S3 prefix list.
SANDBOX_GROUP_COUNT = 5  # Client, ALB, task, support and endpoint must all be distinct.
# At most one private class-A-sized block per client entry. Narrow further if the
# network owner supplies smaller translated ranges. Reject aggregates wider than /8 too.
MIN_CLIENT_PREFIX = 8
# A snapshot cannot extend its own trust indefinitely. Use at most one sandbox lease;
# shorten this if route changes or observed address churn demand fresher evidence.
MAX_EVIDENCE_AGE = timedelta(hours=4)
type Account = Annotated[str, Field(pattern=r"^\d{12}$")]
type Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]
type Tags = dict[Literal["PRODUCT", "ENVIRONMENT", "VERSION"], Name]
type Host = Annotated[str, Field(pattern=r"^([a-z0-9][a-z0-9-]*\.)+[a-z]{2,}$")]
type Origin = Annotated[
    str, Field(pattern=r"^https://([a-z0-9][a-z0-9-]*\.)+[a-z]{2,}(/[a-zA-Z0-9._/-]+)?$")
]
type Group = Annotated[str, Field(pattern=r"^sg-([a-f0-9]{8}|[a-f0-9]{17})$")]
type SubnetId = Annotated[str, Field(pattern=r"^subnet-([a-f0-9]{8}|[a-f0-9]{17})$")]
type ZoneId = Annotated[str, Field(pattern=r"^[a-z0-9]+-az[0-9]+$")]
type Alias = Annotated[str, Field(pattern=r"^alias/[a-zA-Z0-9/_-]+$")]
type Destination = Annotated[str, Field(pattern=r"^(sg|pl)-([a-f0-9]{8}|[a-f0-9]{17})$")]
type Transit = Annotated[str, Field(pattern=r"^tgw-[0-9a-f]{17}$")]
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type Image = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}$")]


class _LimitConflictError(ValueError):
    """A fixed description of conflicting fields, safe to show without profile values."""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    @classmethod
    def read(cls, folder: Path, name: str, digest: str | None = None):
        try:
            raw = (folder / f"{name}.json").read_bytes()
            record = cls.model_validate_json(raw)
        except OSError as exc:
            raise ValueError(f"{name}: missing or unreadable") from exc
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            cause = error.get("ctx", {}).get("error")
            if isinstance(cause, _LimitConflictError):
                raise ValueError(f"{name}: {cause}") from exc
            path = ".".join([name, *map(str, error["loc"])])
            reason = "missing" if error["type"] == "missing" else "invalid"
            raise ValueError(f"{path}: {reason}") from exc
        if digest is not None:
            require(hashlib.sha256(raw).hexdigest() == digest, f"unapproved {name}")
        return record


class Groups(Record):
    alb: Group
    task: Group


class Keys(Record):
    assets: Alias
    logs: Alias
    secrets: Alias


class Tier(Record):
    tier: Literal["DEV", "CI", "STAGE", "PROD"]
    mode: Literal["existing", "automatic"]
    account: Account
    region: Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-\d$")]
    vpc: Annotated[str, Field(pattern=r"^vpc-([0-9a-f]{8}|[0-9a-f]{17})$")]
    networkOwner: Account
    placement: Literal["same", "shared"]
    privateSubnets: tuple[SubnetId, SubnetId]
    groups: Groups
    clients: Annotated[list[IPv4Network | Group], Field(min_length=1)]
    host: Host
    certificate: str
    boundary: str
    rolePrefix: Annotated[str, Field(pattern=r"^[a-zA-Z0-9-]{1,40}-$")]
    tags: Tags
    kms: Keys
    logBucket: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")]
    securityProfile: Name

    @property
    def sandbox(self) -> bool:
        return self.tier in {"DEV", "CI"}

    def arn(self, service: str) -> str:
        region = "" if service == "iam" else self.region
        return f"arn:aws:{service}:{region}:{self.account}:"


class Fixtures(Record):
    evs: Origin
    fhir: Origin
    cadsr: Origin
    export: Origin
    ssis: Origin


class Profile(Record):
    name: Name
    issuer: Origin
    policy: Origin
    factory: Annotated[
        str, Field(pattern=re.compile(r"\A[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*\Z"))
    ]
    fixtures: Fixtures
    evsStartsPerSecond: Annotated[int, Field(gt=0)]
    cadsrStartsPerSecond: Annotated[int, Field(gt=0)]
    ssisStartsPerSecond: Annotated[int, Field(gt=0)]
    # Validate relations against server defaults, but bind and emit only explicit settings.
    apiMaxConcurrentCalls: int = Field(default=8, ge=1)
    httpMaxSessionsPerPrincipal: int = Field(default=4, ge=1, le=100)
    maxConcurrentCalls: int = Field(default=12, ge=1, le=32)
    toolStartsPerSecond: int = Field(default=290, ge=1, le=10_000)
    apiMinPauseSeconds: int = Field(default=2, ge=1, le=10)
    apiMaxPauseSeconds: int = Field(default=180, ge=1, le=3600)
    egress: Annotated[list[Destination], Field(min_length=1)]
    transit: list[Transit]
    concurrentJobs: Annotated[int, Field(ge=0)]
    alerts: str
    retention: Literal[1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 730]
    latencySeconds: Annotated[int, Field(gt=0)]
    memoryPercent: Annotated[int, Field(gt=0, le=100)]
    tlsSecret: str
    policySecret: str

    @model_validator(mode="after")
    def check_limits(self) -> Self:
        if self.apiMaxConcurrentCalls > self.maxConcurrentCalls:
            raise _LimitConflictError("apiMaxConcurrentCalls must not exceed maxConcurrentCalls")
        if self.apiMinPauseSeconds > self.apiMaxPauseSeconds:
            raise _LimitConflictError("apiMinPauseSeconds must not exceed apiMaxPauseSeconds")
        return self


class Subnet(Record):
    id: SubnetId
    vpc: str
    zone: ZoneId
    prefix: Annotated[int, Field(ge=16, le=28)]
    free: Annotated[int, Field(ge=0)]
    public: bool
    routes: list[str] | None


class Approvals(Record):
    privateRouting: Literal[True]
    groupVpc: Literal[True]
    postTranslation: Literal[True]
    restrictedPassRole: Literal[True]
    noNetworkWrites: Literal[True]
    noSelfGrants: Literal[True]
    noCadsrAccess: Literal[True]
    logDelivery: Literal[True]
    activeKeys: Literal[True]
    approvedArtifacts: Literal[True]
    liveEgressClosed: Literal[True]
    identityAndFixtures: Literal[True]
    alertDelivery: Literal[True]


class Evidence(Record):
    issuedBy: Account
    observed: AwareDatetime
    expires: AwareDatetime
    caller: str
    region: str
    vpc: str
    sharedWith: Account | None
    subnets: tuple[Subnet, Subnet]
    mainRoutes: list[str]
    groupOwner: Account
    groups: Groups
    rules: list[tuple[str, str, int]]
    certificate: str
    coveredHost: Host
    boundary: str
    deliveryBucket: str
    keyIds: dict[Alias, UUID]
    profile: Name
    roles: list[str]
    approved: Approvals
    inputs: Digest
    release: Digest
    passRoles: dict[str, dict[str, list[str]]]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def require_tags(tags: Tags, environment: str) -> None:
    require(set(tags) == {"PRODUCT", "ENVIRONMENT", "VERSION"}, "missing tags")
    require(tags["ENVIRONMENT"] == environment, "wrong environment tag")


def _references(t: Tier, p: Profile) -> None:
    for value, service, suffix in [
        (t.certificate, "acm", r"certificate/[a-f0-9-]{36}"),
        (t.boundary, "iam", r"policy/[\w/+=,.@-]+"),
        (p.alerts, "sns", r"[\w-]+"),
        (p.tlsSecret, "secretsmanager", r"secret:[\w/+=.@-]+-[a-zA-Z0-9]{6}"),
        (p.policySecret, "secretsmanager", r"secret:[\w/+=.@-]+-[a-zA-Z0-9]{6}"),
    ]:
        require(bool(re.fullmatch(t.arn(service) + suffix, value)), f"{t.tier} {service}: bad ARN")
    secrets = p.tlsSecret + p.policySecret
    require("cadsr" not in secrets.lower() and p.tlsSecret != p.policySecret, "forbidden secret")
    require(t.groups.alb != t.groups.task, "separate groups required")
    require(t.privateSubnets[0] != t.privateSubnets[1], "distinct subnet IDs required")
    _clients(t)
    require(t.mode == "existing" or t.sandbox, "automatic mode requires DEV or CI")


def _clients(t: Tier) -> None:
    ranges = []
    for client in t.clients:
        if isinstance(client, str):
            require(t.sandbox, "client group requires sandbox")
        else:
            ranges.append(client)
    for client in collapse_addresses(ranges):
        require(client.prefixlen >= MIN_CLIENT_PREFIX, "unrestricted client range")


def _identity(t: Tier, e: Evidence, now: datetime) -> None:
    require(now.utcoffset() is not None, "time zone required")
    require(e.observed <= now < e.expires, f"{t.tier} evidence: not current")
    require(now - e.observed < MAX_EVIDENCE_AGE, f"{t.tier} evidence: not current")
    prefix = f"arn:aws:sts::{t.account}:assumed-role/{t.rolePrefix}Preflight/"
    require(
        bool(re.fullmatch(prefix + r"[\w+=,.@-]+", e.caller)),
        f"{t.tier} caller: expected tier Preflight",
    )
    same = t.account == t.networkOwner
    require(same == (t.placement == "same"), f"{t.tier} placement: wrong owner")
    require(e.sharedWith == (None if same else t.account), f"{t.tier} share: not confirmed")
    require_tags(t.tags, t.tier.lower())


def _match(t: Tier, p: Profile, e: Evidence) -> None:
    roles = ["AWSServiceRoleForECS", "AWSServiceRoleForElasticLoadBalancing"]
    roles.extend(t.rolePrefix + role for role in ["ServiceCfn", "Preflight", "Deployer"])
    rules = [(str(net), t.groups.alb, 443) for net in t.clients]
    rules.append((t.groups.alb, t.groups.task, 8443))
    rules.extend((t.groups.task, dest, 443) for dest in p.egress)
    expected = {
        "passRoles": {
            "Deployer": {"cloudformation.amazonaws.com": [t.rolePrefix + "ServiceCfn"]},
            "ServiceCfn": {
                "ecs-tasks.amazonaws.com": [t.rolePrefix + "Execution", t.rolePrefix + "Reader"]
            },
        },
        "issuedBy": t.networkOwner,
        "region": t.region,
        "vpc": t.vpc,
        "groupOwner": t.account,
        "groups": t.groups,
        "coveredHost": t.host,
        "certificate": t.certificate,
        "boundary": t.boundary,
        "deliveryBucket": t.logBucket,
        "profile": t.securityProfile,
        "rules": sorted(rules),
        "roles": sorted(roles),
    }
    for name, value in expected.items():
        observed = getattr(e, name)
        if isinstance(observed, list):
            observed = sorted(observed)
        require(observed == value, f"{t.tier} {name}: evidence mismatch")
    require(p.name == t.securityProfile, "wrong security profile")
    require(set(e.keyIds) == set(t.kms.model_dump().values()), "key alias mismatch")


def _routes(s: Subnet, p: Profile, e: Evidence, label: str) -> None:
    routes = e.mainRoutes if s.routes is None else s.routes
    source = "main" if s.routes is None else "explicit"
    require("local" in routes, f"{label}: missing {source} route evidence")
    for route in routes:
        if route.startswith(("igw-", "eigw-")):
            raise ValueError(f"{label}: {source} route to internet gateway")
        if route not in ["local", *p.transit] and not re.fullmatch("vpce-[0-9a-f]{8,17}", route):
            raise ValueError(f"{label}: {source} route to unapproved transit")


def _expected_outputs(t: Tier, p: Profile) -> dict[str, str]:
    require(len(t.clients) == 1 and isinstance(t.clients[0], str), "expected Client group")
    require(
        len(p.egress) == SANDBOX_EGRESS_COUNT and p.egress[2].startswith("pl-"),
        "expected sandbox egress",
    )
    support, endpoint, _ = p.egress
    groups = {t.groups.task, t.groups.alb, t.clients[0], support, endpoint}
    require(
        len(groups) == SANDBOX_GROUP_COUNT and all(g.startswith("sg-") for g in groups),
        "expected five groups",
    )
    return {
        "VpcOutput": t.vpc,
        "Subnet0Output": t.privateSubnets[0],
        "Subnet1Output": t.privateSubnets[1],
        "AlbOutput": t.groups.alb,
        "TaskOutput": t.groups.task,
        "ClientOutput": t.clients[0],
        "SupportOutput": support,
        "EndpointOutput": endpoint,
    }


def _outputs(folder: Path, t: Tier, p: Profile) -> None:
    try:
        outputs = json.loads((folder / "outputs.json").read_bytes())
    except OSError as exc:
        raise ValueError("network outputs required") from exc
    require(isinstance(outputs, dict), "expected network output map")
    for key, value in _expected_outputs(t, p).items():
        require(outputs.get(key) == value, f"{t.tier} {key}: network mismatch")


def preflight(folder: Path, now: datetime) -> tuple[Tier, Profile, Evidence]:
    t = Tier.read(folder, "tier")
    p = Profile.read(folder, "profile")
    e = Evidence.read(folder, "evidence")
    _references(t, p)
    _identity(t, e, now)
    _match(t, p, e)
    if t.mode == "automatic":
        _outputs(folder, t, p)
    free = 8 + 3 + 1 + p.concurrentJobs
    zones: set[str] = set()
    for i, subnet in enumerate(e.subnets):
        label = f"{t.tier} privateSubnets[{i}]"
        require(subnet.id == t.privateSubnets[i], f"{label}: wrong subnet")
        require(subnet.vpc == t.vpc, f"{label}: wrong VPC")
        require(subnet.zone not in zones, f"{label}: distinct zone IDs required")
        require(subnet.prefix <= MAX_PREFIX, f"{label}: need /27 or larger")
        require(subnet.free >= free, f"{label}: need {free} free addresses")
        require(not subnet.public, f"{label}: public addressing")
        _routes(subnet, p, e, label)
        zones.add(subnet.zone)
    inputs = (t.model_dump_json() + p.model_dump_json(exclude_unset=True)).encode()
    require(hashlib.sha256(inputs).hexdigest() == e.inputs, "unapproved tier or profile")
    return t, p, e
