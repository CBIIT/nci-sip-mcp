"""Only prepublished, operator-retained releases. Never upload or build an asset here."""

from typing import Annotated, Literal

from aws_cdk import CfnResource, Stack
from preflight import Digest, Evidence, Image, Name, Profile, Record, Tier, require
from pydantic import Field
from resources import environment, image, logging_config, resource


class Artifact(Record):
    key: Annotated[str, Field(pattern=r"^[\w./-]+$")]
    version: Annotated[str, Field(pattern=r"^[\w.+/=-]+$")]
    sha256: Digest


class Images(Record):
    initialize: Image
    mcp: Image
    gateway: Image


class Release(Record):
    images: Images
    bucket: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")]
    index: Artifact
    model: Artifact
    model_name: Annotated[str, Field(alias="modelName", pattern=r"^[\w.-]+/[\w.-]+$")]
    predecessor: Name
    retained: Literal[True]
    scan_and_attestation: Literal[True] = Field(alias="scanAndAttestation")
    stage_seconds: Annotated[int, Field(alias="stageSeconds", gt=0, lt=120)]
    scratch_gib: Annotated[int, Field(alias="scratchGiB", gt=0, lt=40)]


def _role(stack: Stack, t: Tier, name: str, statements: list[dict]) -> str:
    role = resource(
        stack,
        name,
        "IAM::Role",
        RoleName=t.rolePrefix + name,
        PermissionsBoundary=t.boundary,
        AssumeRolePolicyDocument={
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ],
        },
        Policies=[
            {
                "PolicyName": name,
                "PolicyDocument": {"Version": "2012-10-17", "Statement": statements},
            }
        ],
    )
    return role.get_att("Arn").to_string()


def _decrypt(t: Tier, key: str, via: str) -> dict:
    return {
        "Effect": "Allow",
        "Action": "kms:Decrypt",
        "Resource": key,
        "Condition": {"StringEquals": {"kms:ViaService": f"{via}.{t.region}.amazonaws.com"}},
    }


def _reader(stack: Stack, t: Tier, r: Release, key: str) -> str:
    grants = [
        {
            "Effect": "Allow",
            "Action": "s3:GetObjectVersion",
            "Resource": f"arn:aws:s3:::{r.bucket}/{asset.key}",
            "Condition": {"StringEquals": {"s3:VersionId": asset.version}},
        }
        for asset in (r.index, r.model)
    ]
    return _role(stack, t, "Reader", [*grants, _decrypt(t, key, "s3")])


def _execution(stack: Stack, t: Tier, p: Profile, r: Release, key: str, logs: CfnResource) -> str:
    repositories = sorted({pin.partition("@")[0] for pin in r.images.model_dump().values()})
    return _role(
        stack,
        t,
        "Execution",
        [
            {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
            {
                "Effect": "Allow",
                "Action": [
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchCheckLayerAvailability",
                ],
                "Resource": [t.arn("ecr") + "repository/" + repo for repo in repositories],
            },
            {
                "Effect": "Allow",
                "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": logs.get_att("Arn").to_string(),
            },
            {
                "Effect": "Allow",
                "Action": "secretsmanager:GetSecretValue",
                "Resource": [p.tlsSecret, p.policySecret],
            },
            _decrypt(t, key, "secretsmanager"),
        ],
    )


def _mounts(read_only: bool) -> list[dict]:
    return [
        {"SourceVolume": name, "ContainerPath": path, "ReadOnly": read_only and name == "model"}
        for name, path in [("data", "/data"), ("tmp", "/tmp"), ("model", "/model-cache")]  # noqa: S108
    ]


def _initialize(r: Release) -> dict:
    return {
        "Name": "initialize",
        "User": "0",
        "Essential": False,
        "StartTimeout": 120,
        "MountPoints": _mounts(False),
        "Command": [
            "stage",
            "--bucket",
            r.bucket,
            "--index",
            r.index.key,
            r.index.version,
            r.index.sha256,
            "--model",
            r.model.key,
            r.model.version,
            r.model.sha256,
            "--owner",
            "65532:65532",
        ],
    }


def _mcp(t: Tier, p: Profile, r: Release) -> dict:
    settings = {
        "NCI_SIP_HTTP_HOST": "127.0.0.1",
        "NCI_SIP_HTTP_PORT": "8000",
        "NCI_SIP_HTTP_ALLOWED_HOSTS": f"{t.host},127.0.0.1:8000",
        "NCI_SIP_HTTP_ALLOWED_ORIGINS": "https://" + t.host,
        "NCI_SIP_HTTP_AUTH_MODE": "required",
        "NCI_SIP_HTTP_AUTH_FACTORY": p.factory,
        "NCI_SIP_HTTP_SESSIONS": "stateless",
        "NCI_SIP_HTTP_REQUIRE_INDEX": "1",
        "NCI_SIP_EVS_STARTS_PER_SECOND": str(p.evsStartsPerSecond),
        "NCI_SIP_CADSR_STARTS_PER_SECOND": str(p.cadsrStartsPerSecond),
        "NCI_SIP_SSIS_STARTS_PER_SECOND": str(p.ssisStartsPerSecond),
        "NCI_SIP_EMBEDDING_MODEL": r.model_name,
        "NCI_SIP_UPSTREAM_MODE": "fixture",
        "NCI_SIP_EVS_BASE_URL": p.fixtures.evs,
        "NCI_SIP_EVS_FHIR_BASE_URL": p.fixtures.fhir,
        "NCI_SIP_CADSR_BASE_URL": p.fixtures.cadsr,
        "NCI_SIP_CADSR_FTP_URL": p.fixtures.export,
        "NCI_SIP_SSIS_SPARQL_URL": p.fixtures.ssis,
        "ISSUER": p.issuer,
        "POLICY_URL": p.policy,
        "RESOURCE": f"https://{t.host}/mcp",
    }
    for field, variable in (
        ("apiMaxConcurrentCalls", "NCI_SIP_API_MAX_CONCURRENT_CALLS"),
        ("httpMaxSessionsPerPrincipal", "NCI_SIP_HTTP_MAX_SESSIONS_PER_PRINCIPAL"),
        ("maxConcurrentCalls", "NCI_SIP_MAX_CONCURRENT_CALLS"),
        ("toolStartsPerSecond", "NCI_SIP_TOOL_STARTS_PER_SECOND"),
        ("apiMinPauseSeconds", "NCI_SIP_API_MIN_PAUSE_SECONDS"),
        ("apiMaxPauseSeconds", "NCI_SIP_API_MAX_PAUSE_SECONDS"),
    ):
        if field in p.model_fields_set:
            settings[variable] = str(getattr(p, field))
    probe = (
        "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({}))"
        ".open('http://127.0.0.1:8000/health',timeout=3).close()"
    )
    return {
        "Name": "mcp",
        "Essential": True,
        "User": "65532:65532",
        "StopTimeout": 90,
        "MountPoints": _mounts(True),
        "Environment": environment(settings),
        "Secrets": [{"Name": "POLICY_CLIENT_SECRET", "ValueFrom": p.policySecret}],
        "DependsOn": [{"ContainerName": "initialize", "Condition": "SUCCESS"}],
        "HealthCheck": {
            "Command": ["CMD", "python", "-c", probe],
            "Interval": 30,
            "Timeout": 5,
            "StartPeriod": 180,
            "Retries": 3,
        },
    }


def _gateway(t: Tier, p: Profile) -> dict:
    return {
        "Name": "gateway",
        "Essential": True,
        "StopTimeout": 90,
        "DependsOn": [{"ContainerName": "mcp", "Condition": "START"}],
        "Secrets": [{"Name": "TLS", "ValueFrom": p.tlsSecret}],
        "Environment": environment(
            {
                "HOST": t.host,
                "ISSUER": p.issuer,
                "PROFILE": p.name,
                "TARGET": "http://127.0.0.1:8000",
                "LISTEN_HTTPS": "8443",
                "DEADLINE_SECONDS": "60",
            }
        ),
        "PortMappings": [{"ContainerPort": 8443, "Protocol": "tcp"}],
    }


def task(stack: Stack, t: Tier, p: Profile, e: Evidence, r: Release) -> CfnResource:
    require(r.index.key != r.model.key, "separate model and index required")
    keys = {alias: t.arn("kms") + "key/" + str(key) for alias, key in e.keyIds.items()}
    logs = resource(
        stack, "Audit", "Logs::LogGroup", KmsKeyId=keys[t.kms.logs], RetentionInDays=p.retention
    )
    if not t.sandbox:
        logs.apply_removal_policy()
    containers = [_initialize(r), _mcp(t, p, r), _gateway(t, p)]
    for container in containers:
        container.update(
            Image=image(t.account, t.region, getattr(r.images, container["Name"])),
            ReadonlyRootFilesystem=True,
            LogConfiguration=logging_config(logs.ref, t.region, t.tier),
        )
    return resource(
        stack,
        "Task",
        "ECS::TaskDefinition",
        Cpu="2048",
        Memory="12288",
        NetworkMode="awsvpc",
        RequiresCompatibilities=["FARGATE"],
        RuntimePlatform={"CpuArchitecture": "X86_64", "OperatingSystemFamily": "LINUX"},
        EphemeralStorage={"SizeInGiB": 40},
        ExecutionRoleArn=_execution(stack, t, p, r, keys[t.kms.secrets], logs),
        TaskRoleArn=_reader(stack, t, r, keys[t.kms.assets]),
        Volumes=[{"Name": name} for name in ["data", "tmp", "model"]],
        ContainerDefinitions=containers,
    )
