"""Disposable isolated sandbox; the monthly budget is a different stack."""

from datetime import datetime, timedelta
from ipaddress import IPv4Network
from pathlib import Path
from typing import Annotated, Literal

from aws_cdk import CfnOutput, CfnParameter, Stack
from preflight import Account, Host, Image, Record, Tags, ZoneId, require, require_tags
from pydantic import AwareDatetime, Field
from resources import environment, image, logging_config, resource, tag_resources

VPC_PREFIX = 24
type Component = Literal["nav", "fixture", "proxy", "client"]


class Budget(Record):
    account: Account
    region: Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-\d$")]
    alerts: str
    tags: Tags


class Sandbox(Record):
    tier: Literal["DEV", "CI"]
    run: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,30}$")]
    account: Account
    region: Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-\d$")]
    zones: tuple[ZoneId, ZoneId]
    cidr: IPv4Network
    domain: Host
    started: AwareDatetime
    s3_prefix: Annotated[str, Field(alias="s3Prefix", pattern=r"^pl-[a-f0-9]{8,17}$")]
    tags: Tags
    execution_role: str = Field(alias="executionRole")
    support_tls: str = Field(alias="supportTls")
    log_key: str = Field(alias="logKey")
    images: dict[Component, Image]

    @property
    def expires(self) -> datetime:
        return self.started + timedelta(hours=4)

    def validate_run(self, now: datetime) -> None:
        require_tags(self.tags, self.tier.lower())
        require(now.utcoffset() is not None and self.started <= now < self.expires, "inactive run")
        require(self.zones[0] != self.zones[1], "distinct zones required")
        require(self.cidr.prefixlen == VPC_PREFIX, "provide a /24 for two isolated /25s")
        require(set(self.images) == {"nav", "fixture", "proxy", "client"}, "missing sandbox images")
        for service, arn in [
            ("iam", self.execution_role),
            ("secretsmanager", self.support_tls),
            ("kms", self.log_key),
        ]:
            region = "" if service == "iam" else self.region
            require(
                arn.startswith(f"arn:aws:{service}:{region}:{self.account}:"), "wrong ARN scope"
            )


def _groups(stack: Stack, vpc: str, prefix: str) -> dict[str, str]:
    # A group without any egress entries would acquire allow-all egress.
    none = [{"CidrIp": "127.0.0.1/32", "IpProtocol": "icmp", "FromPort": 252, "ToPort": 86}]
    groups = {
        key: resource(
            stack,
            key,
            "EC2::SecurityGroup",
            VpcId=vpc,
            GroupDescription=key,
            SecurityGroupEgress=none,
        ).ref
        for key in ["Alb", "Task", "Endpoint", "Support", "Client"]
    }
    for src, dst, port in [
        ("Client", "Alb", 443),
        ("Alb", "Task", 8443),
        ("Client", "Support", 443),
        ("Task", "Support", 443),
        ("Client", "Endpoint", 443),
        ("Support", "Endpoint", 443),
        ("Task", "Endpoint", 443),
    ]:
        ports = {"IpProtocol": "tcp", "FromPort": port, "ToPort": port}
        resource(
            stack,
            src + dst + "In",
            "EC2::SecurityGroupIngress",
            GroupId=groups[dst],
            SourceSecurityGroupId=groups[src],
            **ports,
        )
        resource(
            stack,
            src + dst + "Out",
            "EC2::SecurityGroupEgress",
            GroupId=groups[src],
            DestinationSecurityGroupId=groups[dst],
            **ports,
        )
    for src in ["Client", "Task", "Support"]:
        resource(
            stack,
            src + "S3",
            "EC2::SecurityGroupEgress",
            GroupId=groups[src],
            DestinationPrefixListId=prefix,
            IpProtocol="tcp",
            FromPort=443,
            ToPort=443,
        )
    return groups


def _subnets(stack: Stack, s: Sandbox, vpc: str, endpoint: str) -> dict[str, str]:
    routes = resource(stack, "Routes", "EC2::RouteTable", VpcId=vpc)
    subnets = {}
    for i, net in enumerate(s.cidr.subnets()):
        name = f"Subnet{i}"
        subnets[name] = resource(
            stack,
            name,
            "EC2::Subnet",
            VpcId=vpc,
            AvailabilityZoneId=s.zones[i],
            CidrBlock=str(net),
            MapPublicIpOnLaunch=False,
        ).ref
        resource(
            stack,
            f"Private{i}",
            "EC2::SubnetRouteTableAssociation",
            SubnetId=subnets[name],
            RouteTableId=routes.ref,
        )
    base = f"com.amazonaws.{s.region}."
    resource(
        stack,
        "S3",
        "EC2::VPCEndpoint",
        VpcId=vpc,
        ServiceName=base + "s3",
        VpcEndpointType="Gateway",
        RouteTableIds=[routes.ref],
    )
    for name, service in {
        "Ecr": "ecr.api",
        "Registry": "ecr.dkr",
        "Logs": "logs",
        "Secrets": "secretsmanager",
    }.items():
        resource(
            stack,
            name,
            "EC2::VPCEndpoint",
            VpcId=vpc,
            ServiceName=base + service,
            VpcEndpointType="Interface",
            PrivateDnsEnabled=True,
            SecurityGroupIds=[endpoint],
            SubnetIds=list(subnets.values()),
        )
    return subnets


def _tasks(stack: Stack, s: Sandbox) -> dict[str, str]:
    group = resource(stack, "RunLogs", "Logs::LogGroup", KmsKeyId=s.log_key, RetentionInDays=1)
    cluster = resource(stack, "TestCluster", "ECS::Cluster")
    issuer = f"https://issuer.{s.domain}/default"
    containers = {
        "nav": {"Environment": environment({"SERVER_PORT": "8080"})},
        "fixture": {"Environment": environment({"LISTEN": "127.0.0.1:8081"})},
        "proxy": {
            "Environment": environment(
                {
                    "ISSUER_HOST": f"issuer.{s.domain}",
                    "ISSUER_TARGET": "http://127.0.0.1:8080",
                    "FIXTURE_HOST": f"fixtures.{s.domain}",
                    "FIXTURE_TARGET": "http://127.0.0.1:8081",
                }
            ),
            "PortMappings": [{"ContainerPort": 443}],
            "Secrets": [{"Name": "TLS", "ValueFrom": s.support_tls}],
        },
        "client": {"Environment": environment({"MCP_URL": f"https://mcp.{s.domain}/mcp"})},
    }
    outputs = {"Cluster": cluster.ref, "IssuerUrl": issuer}
    tasks: dict[str, list[Component]] = {
        "SupportTask": ["nav", "fixture", "proxy"],
        "ClientTask": ["client"],
    }
    for name, keys in tasks.items():
        outputs[name] = resource(
            stack,
            name,
            "ECS::TaskDefinition",
            Cpu="512",
            Memory="1024",
            NetworkMode="awsvpc",
            RequiresCompatibilities=["FARGATE"],
            ExecutionRoleArn=s.execution_role,
            ContainerDefinitions=[
                {
                    "Name": key,
                    "Image": image(s.account, s.region, s.images[key]),
                    "Essential": True,
                    "LogConfiguration": logging_config(group.ref, s.region, s.run),
                    **containers[key],
                }
                for key in keys
            ],
        ).ref
    return outputs


def network(stack: Stack, folder: Path, now: datetime) -> None:
    s = Sandbox.read(folder, "sandbox")
    s.validate_run(now)
    vpc = resource(
        stack,
        "Vpc",
        "EC2::VPC",
        CidrBlock=str(s.cidr),
        EnableDnsSupport=True,
        EnableDnsHostnames=True,
    )
    groups = _groups(stack, vpc.ref, s.s3_prefix)
    subnets = _subnets(stack, s, vpc.ref, groups["Endpoint"])
    zone = resource(
        stack,
        "Zone",
        "Route53::HostedZone",
        Name=s.domain,
        VPCs=[{"VPCId": vpc.ref, "VPCRegion": s.region}],
    )
    values = {
        "Vpc": vpc.ref,
        "Zone": zone.ref,
        "Expires": s.expires.isoformat(),
        **groups,
        **subnets,
        **_tasks(stack, s),
    }
    for key, value in values.items():
        CfnOutput(stack, key + "Output", value=value)
    tag_resources(stack, {**s.tags, "Run": s.run, "Expires": s.expires.isoformat()})


def aliases(stack: Stack, folder: Path, now: datetime) -> None:
    s = Sandbox.read(folder, "sandbox")
    s.validate_run(now)
    zone = CfnParameter(stack, "Zone").value_as_string
    ip = CfnParameter(stack, "SupportIp").value_as_string
    for name in ("Issuer", "Fixtures"):
        resource(
            stack,
            name,
            "Route53::RecordSet",
            HostedZoneId=zone,
            Name=f"{name.lower()}.{s.domain}",
            Type="A",
            TTL="30",
            ResourceRecords=[ip],
        )
    resource(
        stack,
        "Mcp",
        "Route53::RecordSet",
        HostedZoneId=zone,
        Name=f"mcp.{s.domain}",
        Type="A",
        AliasTarget={
            "DNSName": CfnParameter(stack, "AlbDns").value_as_string,
            "HostedZoneId": CfnParameter(stack, "AlbZone").value_as_string,
        },
    )


def budget(stack: Stack, folder: Path, _now: datetime) -> None:
    s = Budget.read(folder, "budget")
    require_tags(s.tags, "sandbox")
    require(s.alerts.startswith(f"arn:aws:sns:{s.region}:{s.account}:"), "wrong ARN scope")
    resource(
        stack,
        "SandboxBudget",
        "Budgets::Budget",
        Budget={
            "BudgetType": "COST",
            "TimeUnit": "MONTHLY",
            "BudgetLimit": {"Amount": 250, "Unit": "USD"},
        },
        NotificationsWithSubscribers=[
            {
                "Notification": {
                    "NotificationType": "ACTUAL",
                    "ComparisonOperator": "GREATER_THAN",
                    "ThresholdType": "PERCENTAGE",
                    "Threshold": threshold,
                },
                "Subscribers": [{"SubscriptionType": "SNS", "Address": s.alerts}],
            }
            for threshold in (80, 100)
        ],
    )
    tag_resources(stack, s.tags)
