"""Common Service stack: consume IDs only, in either mode."""

from datetime import datetime
from pathlib import Path

from aws_cdk import CfnOutput, CfnResource, Stack
from preflight import Profile, Tier, preflight
from resources import resource
from workload import Release, task

ELB = "ElasticLoadBalancingV2::"


def _edge(stack: Stack, t: Tier) -> tuple[CfnResource, CfnResource]:
    alb = resource(
        stack,
        "LoadBalancer",
        ELB + "LoadBalancer",
        Type="application",
        Scheme="internal",
        IpAddressType="ipv4",
        SecurityGroups=[t.groups.alb],
        Subnets=list(t.privateSubnets),
        LoadBalancerAttributes=[
            {"Key": "access_logs.s3.enabled", "Value": "true"},
            {"Key": "access_logs.s3.bucket", "Value": t.logBucket},
            {"Key": "routing.http.preserve_host_header.enabled", "Value": "true"},
            {"Key": "routing.http.drop_invalid_header_fields.enabled", "Value": "true"},
        ],
    )
    targets = resource(
        stack,
        "Targets",
        ELB + "TargetGroup",
        VpcId=t.vpc,
        Protocol="HTTPS",
        Port=8443,
        TargetType="ip",
        HealthCheckProtocol="HTTPS",
        HealthCheckPath="/ready",
        Matcher={"HttpCode": "200"},
    )
    CfnOutput(stack, "AlbDns", value=alb.get_att("DNSName").to_string())
    CfnOutput(stack, "AlbZone", value=alb.get_att("CanonicalHostedZoneID").to_string())
    return alb, targets


def _routes(stack: Stack, t: Tier, alb: str, targets: str) -> list[CfnResource]:
    listener = resource(
        stack,
        "Listener",
        ELB + "Listener",
        LoadBalancerArn=alb,
        Protocol="HTTPS",
        Port=443,
        Certificates=[{"CertificateArn": t.certificate}],
        SslPolicy="ELBSecurityPolicy-TLS13-1-2-2021-06",
        DefaultActions=[{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "403"}}],
    )
    rules = []
    for priority, name, path in [
        (1, "McpRule", "/mcp"),
        (2, "DiscoveryRule", "/.well-known/oauth-protected-resource/mcp"),
    ]:
        conditions = [
            {"Field": "host-header", "Values": [t.host]},
            {"Field": "path-pattern", "Values": [path]},
        ]
        if name == "DiscoveryRule":
            conditions.append(
                {"Field": "http-request-method", "HttpRequestMethodConfig": {"Values": ["GET"]}}
            )
        rules.append(
            resource(
                stack,
                name,
                ELB + "ListenerRule",
                ListenerArn=listener.ref,
                Priority=priority,
                Conditions=conditions,
                Actions=[{"Type": "forward", "TargetGroupArn": targets}],
            )
        )
    return rules


def _firewall(stack: Stack, alb: str) -> CfnResource:
    visibility = {"CloudWatchMetricsEnabled": True, "SampledRequestsEnabled": False}
    acl = resource(
        stack,
        "Firewall",
        "WAFv2::WebACL",
        Scope="REGIONAL",
        DefaultAction={"Allow": {}},
        VisibilityConfig=visibility | {"MetricName": "SipAcl"},
        Rules=[
            {
                "Name": "Core",
                "Priority": 0,
                "OverrideAction": {"None": {}},
                "VisibilityConfig": visibility | {"MetricName": "SipCore"},
                "Statement": {
                    "ManagedRuleGroupStatement": {
                        "VendorName": "AWS",
                        "Name": "AWSManagedRulesCommonRuleSet",
                        "RuleActionOverrides": [
                            {"Name": "SizeRestrictions_BODY", "ActionToUse": {"Count": {}}}
                        ],
                    }
                },
            }
        ],
    )
    return resource(
        stack,
        "Association",
        "WAFv2::WebACLAssociation",
        ResourceArn=alb,
        WebACLArn=acl.get_att("Arn").to_string(),
    )


def _alarms(
    stack: Stack,
    p: Profile,
    alb: CfnResource,
    targets: CfnResource,
    cluster: CfnResource,
    workload: CfnResource,
    count: int,
) -> None:
    lb = {"Name": "LoadBalancer", "Value": alb.get_att("LoadBalancerFullName").to_string()}
    tg = {"Name": "TargetGroup", "Value": targets.get_att("TargetGroupFullName").to_string()}
    ecs = [
        {"Name": "ClusterName", "Value": cluster.ref},
        {"Name": "ServiceName", "Value": workload.get_att("Name").to_string()},
    ]
    for name, namespace, metric, dims, stat, threshold, missing in [
        ("LostTargets", "AWS/ApplicationELB", "HealthyHostCount", [lb, tg], "Minimum", count, True),
        ("Errors", "AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", [lb, tg], "Sum", 1, False),
        (
            "Latency",
            "AWS/ApplicationELB",
            "TargetResponseTime",
            [lb, tg],
            "Average",
            p.latencySeconds,
            False,
        ),
        ("Memory", "AWS/ECS", "MemoryUtilization", ecs, "Average", p.memoryPercent, False),
        ("MissingAudit", "SIP/Collector", "DeliveryAcknowledged", ecs, "Sum", 1, True),
    ]:
        resource(
            stack,
            name,
            "CloudWatch::Alarm",
            Namespace=namespace,
            MetricName=metric,
            Dimensions=dims,
            Statistic=stat,
            Threshold=threshold,
            Period=60,
            EvaluationPeriods=5,
            TreatMissingData="breaching" if missing else "notBreaching",
            ComparisonOperator="LessThanThreshold" if missing else "GreaterThanOrEqualToThreshold",
            AlarmActions=[p.alerts],
        )


def service(stack: Stack, folder: Path, now: datetime) -> None:
    t, p, e = preflight(folder, now)
    release = Release.read(folder, "release", e.release)
    definition = task(stack, t, p, e, release)
    alb, targets = _edge(stack, t)
    rules = _routes(stack, t, alb.ref, targets.ref)
    association = _firewall(stack, alb.ref)
    cluster = resource(
        stack,
        "Cluster",
        "ECS::Cluster",
        Tags=[{"Key": key, "Value": value} for key, value in t.tags.items()],
    )
    count = 1 if t.sandbox else 2
    workload = resource(
        stack,
        "Workload",
        "ECS::Service",
        Cluster=cluster.ref,
        TaskDefinition=definition.ref,
        LaunchType="FARGATE",
        DesiredCount=count,
        HealthCheckGracePeriodSeconds=300,
        DeploymentConfiguration={
            "MinimumHealthyPercent": 100,
            "MaximumPercent": 200 if t.sandbox else 150,
        },
        NetworkConfiguration={
            "AwsvpcConfiguration": {
                "AssignPublicIp": "DISABLED",
                "SecurityGroups": [t.groups.task],
                "Subnets": list(t.privateSubnets),
            }
        },
        LoadBalancers=[
            {"ContainerName": "gateway", "ContainerPort": 8443, "TargetGroupArn": targets.ref}
        ],
    )
    for dependency in [*rules, association]:
        workload.add_resource_dependency(dependency)
    _alarms(stack, p, alb, targets, cluster, workload, count)
