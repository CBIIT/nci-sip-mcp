"""Validate a trusted, read-only Preflight snapshot. Never discover or repair a network."""

# ruff: noqa: N815 - the fields are the tier handoff's JSON keys.
import hashlib
import json
import re
from datetime import datetime
from ipaddress import IPv4Network
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

MAX_PREFIX = 27
type Account = Annotated[str, Field(pattern=r"^\d{12}$")]
type Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]
type Host = Annotated[str, Field(pattern=r"^([a-z0-9][a-z0-9-]*\.)+[a-z]{2,}$")]
type Origin = Annotated[
    str, Field(pattern=r"^https://([a-z0-9][a-z0-9-]*\.)+[a-z]{2,}(/[a-zA-Z0-9._/-]+)?$")
]
type Group = Annotated[str, Field(pattern=r"^sg-([a-f0-9]{8}|[a-f0-9]{17})$")]
type SubnetId = Annotated[str, Field(pattern=r"^subnet-([a-f0-9]{8}|[a-f0-9]{17})$")]
type Alias = Annotated[str, Field(pattern=r"^alias/[a-zA-Z0-9/_-]+$")]
type Destination = Annotated[str, Field(pattern=r"^(sg|pl)-([a-f0-9]{8}|[a-f0-9]{17})$")]
type Transit = Annotated[str, Field(pattern=r"^tgw-[0-9a-f]{17}$")]
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type Image = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}$")]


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
    tags: dict[Literal["PRODUCT", "ENVIRONMENT", "VERSION"], Name]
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
    factory: Annotated[str, Field(pattern=r"^\w+(\.\w+)*:\w+$")]
    fixtures: Fixtures
    egress: Annotated[list[Destination], Field(min_length=1)]
    transit: list[Transit]
    concurrentJobs: Annotated[int, Field(ge=0)]
    alerts: str
    retention: Literal[1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 730]
    latencySeconds: Annotated[int, Field(gt=0)]
    memoryPercent: Annotated[int, Field(gt=0, le=100)]
    tlsSecret: str
    policySecret: str


class Subnet(Record):
    id: SubnetId
    vpc: str
    zone: Annotated[str, Field(pattern=r"^[a-z0-9]+-az[0-9]+$")]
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


class Senders(Record):
    target: Annotated[int, Field(ge=1, le=4)]
    stage: Literal[0, 2]
    prod: Literal[2]
    rolling: Annotated[int, Field(ge=1)]
    jobs: Annotated[int, Field(ge=0)]
    cli: Annotated[int, Field(ge=0)]
    allCapped: bool

    def share(self, name: str) -> int:
        peak = self.stage + self.prod + self.rolling + self.jobs + self.cli
        require(self.allCapped and peak <= self.target, f"{name}: no safe share")
        return self.target // peak


class Inventory(Record):
    evs: Senders
    cadsr: Senders
    ssis: Senders

    def shares(self) -> dict[str, int]:
        return {name: group.share(name) for name, group in self}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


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
    for client in t.clients:
        if isinstance(client, str):
            require(t.sandbox, "client group requires sandbox")
        else:
            require(bool(client.prefixlen), "unrestricted client range")
    require(t.mode == "existing" or t.sandbox, "automatic mode requires DEV or CI")


def _identity(t: Tier, e: Evidence, now: datetime) -> None:
    require(now.utcoffset() is not None, "time zone required")
    require(e.observed <= now < e.expires, f"{t.tier} evidence: not current")
    prefix = f"arn:aws:sts::{t.account}:assumed-role/{t.rolePrefix}Preflight/"
    require(
        bool(re.fullmatch(prefix + r"[\w+=,.@-]+", e.caller)),
        f"{t.tier} caller: expected tier Preflight",
    )
    same = t.account == t.networkOwner
    require(same == (t.placement == "same"), f"{t.tier} placement: wrong owner")
    require(e.sharedWith == (None if same else t.account), f"{t.tier} share: not confirmed")
    require(set(t.tags) == {"PRODUCT", "ENVIRONMENT", "VERSION"}, "missing tags")
    require(t.tags["ENVIRONMENT"] == t.tier.lower(), "wrong environment tag")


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


def _outputs(folder: Path, t: Tier) -> None:
    try:
        outputs = json.loads((folder / "outputs.json").read_bytes())
    except OSError as exc:
        raise ValueError("network outputs required") from exc
    require(isinstance(outputs, dict), "expected network output map")
    for key, value in {
        "VpcOutput": t.vpc,
        "Subnet0Output": t.privateSubnets[0],
        "Subnet1Output": t.privateSubnets[1],
        "AlbOutput": t.groups.alb,
        "TaskOutput": t.groups.task,
    }.items():
        require(outputs.get(key) == value, f"{t.tier} {key}: network mismatch")


def preflight(folder: Path, now: datetime) -> tuple[Tier, Profile, Evidence]:
    t = Tier.read(folder, "tier")
    p = Profile.read(folder, "profile")
    e = Evidence.read(folder, "evidence")
    _references(t, p)
    _identity(t, e, now)
    _match(t, p, e)
    if t.mode == "automatic":
        _outputs(folder, t)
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
    inputs = (t.model_dump_json() + p.model_dump_json()).encode()
    require(hashlib.sha256(inputs).hexdigest() == e.inputs, "unapproved tier or profile")
    return t, p, e
