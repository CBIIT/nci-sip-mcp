import json
import unittest
from copy import deepcopy
from datetime import datetime
from importlib import import_module
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app
import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template
from cfnlint.api import lint
from workload import Release, task

NOW = datetime.fromisoformat("2026-12-29T15:00:00Z")
ALERTS = "arn:aws:sns:us-east-1:000000000000:example-alerts"
TLS = "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-gateway-AbCdEf"
POLICY = "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-policy-GhIjKl"
ASSETS = "arn:aws:s3:::example-assets-000000000000/release"
KEY = "arn:aws:kms:us-east-1:000000000000:key/"
TAGS = [
    {"Key": "PRODUCT", "Value": "example"},
    {"Key": "ENVIRONMENT", "Value": "stage"},
    {"Key": "VERSION", "Value": "v1.0.0"},
]


def _containers(mcp_environment):
    release = json.loads(Path("examples/release.json").read_bytes())
    mounts = [
        {"SourceVolume": "data", "ContainerPath": "/data", "ReadOnly": False},
        {"SourceVolume": "tmp", "ContainerPath": "/tmp", "ReadOnly": False},  # noqa: S108
        {"SourceVolume": "model", "ContainerPath": "/model-cache", "ReadOnly": False},
    ]

    def base(name):
        return {
            "Name": name,
            "Image": {
                "Fn::Sub": "000000000000.dkr.ecr.us-east-1.${AWS::URLSuffix}/"
                + release["images"][name]
            },
            "ReadonlyRootFilesystem": True,
            "LogConfiguration": {
                "LogDriver": "awslogs",
                "Options": {
                    "awslogs-group": {"Ref": "Audit"},
                    "awslogs-region": "us-east-1",
                    "awslogs-stream-prefix": "STAGE",
                    "mode": "blocking",
                },
            },
        }

    return [
        {
            **base("initialize"),
            "Essential": False,
            "User": "0",
            "StartTimeout": 120,
            "MountPoints": mounts,
            "Command": [
                "stage",
                "--bucket",
                "example-assets-000000000000",
                "--index",
                "release/index.tar",
                "demo1",
                release["index"]["sha256"],
                "--model",
                "release/model.tar",
                "demo2",
                release["model"]["sha256"],
                "--owner",
                "65532:65532",
            ],
        },
        {
            **base("mcp"),
            "Essential": True,
            "User": "65532:65532",
            "StopTimeout": 90,
            "MountPoints": [*mounts[:2], mounts[2] | {"ReadOnly": True}],
            "Environment": mcp_environment,
            "Secrets": [{"Name": "POLICY_CLIENT_SECRET", "ValueFrom": POLICY}],
            "DependsOn": [{"ContainerName": "initialize", "Condition": "SUCCESS"}],
            "HealthCheck": {
                "Command": [
                    "CMD",
                    "python",
                    "-c",
                    (
                        "import urllib.request; urllib.request.build_opener("
                        "urllib.request.ProxyHandler({}))"
                        ".open('http://127.0.0.1:8000/health',timeout=3).close()"
                    ),
                ],
                "Interval": 30,
                "Timeout": 5,
                "StartPeriod": 180,
                "Retries": 3,
            },
        },
        {
            **base("gateway"),
            "Essential": True,
            "StopTimeout": 90,
            "DependsOn": [{"ContainerName": "mcp", "Condition": "START"}],
            "Secrets": [{"Name": "TLS", "ValueFrom": TLS}],
            "PortMappings": [{"ContainerPort": 8443, "Protocol": "tcp"}],
            "Environment": [
                {"Name": "HOST", "Value": "mcp.stage.example.test"},
                {"Name": "ISSUER", "Value": "https://issuer.stage.example.test"},
                {"Name": "PROFILE", "Value": "example-v3"},
                {"Name": "TARGET", "Value": "http://127.0.0.1:8000"},
                {"Name": "LISTEN_HTTPS", "Value": "8443"},
                {"Name": "DEADLINE_SECONDS", "Value": "60"},
            ],
        },
    ]


class TemplatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as out:
            root = cdk.App(outdir=out, auto_synth=False, analytics_reporting=False)
            stacks = {}
            for build in (app.network, app.aliases, app.budget, app.service):
                name = build.__name__.capitalize()
                stack = cdk.Stack(root, name, synthesizer=cdk.LegacyStackSynthesizer())
                build(stack, Path("examples"), NOW)
                stacks[name] = stack
            root.synth()
            cls.missing = json.loads((Path(out) / "manifest.json").read_text()).get("missing")
            cls.templates = {name: Template.from_stack(s).to_json() for name, s in stacks.items()}
            cls.service = cls.templates["Service"].get("Resources", {})

    def test_offline_assembly_is_inline_and_passes_cloudformation_validation(self):
        self.assertFalse(self.missing)
        for name, template in self.templates.items():
            with self.subTest(name=name):
                body = json.dumps(template)
                self.assertLessEqual(len(body.encode()), 51200)
                self.assertEqual(lint(body, regions=["us-east-1"]), [])

    def test_shared_budget_is_separate_from_the_leased_aliases(self):
        budget = self.templates["Budget"].get("Resources", {})
        self.assertEqual(
            budget,
            {
                "SandboxBudget": {
                    "Type": "AWS::Budgets::Budget",
                    "Properties": {
                        "ResourceTags": [
                            TAGS[0],
                            {"Key": "ENVIRONMENT", "Value": "sandbox"},
                            TAGS[2],
                        ],
                        "Budget": {
                            "BudgetType": "COST",
                            "TimeUnit": "MONTHLY",
                            "BudgetLimit": {"Amount": 250, "Unit": "USD"},
                        },
                        "NotificationsWithSubscribers": [
                            {
                                "Notification": {
                                    "NotificationType": "ACTUAL",
                                    "ComparisonOperator": "GREATER_THAN",
                                    "Threshold": threshold,
                                    "ThresholdType": "PERCENTAGE",
                                },
                                "Subscribers": [
                                    {
                                        "SubscriptionType": "SNS",
                                        "Address": ALERTS,
                                    }
                                ],
                            }
                            for threshold in (80, 100)
                        ],
                    },
                }
            },
        )
        records = {
            "Issuer": {
                "HostedZoneId": {"Ref": "Zone"},
                "Name": "issuer.demo.example.test",
                "Type": "A",
                "TTL": "30",
                "ResourceRecords": [{"Ref": "SupportIp"}],
            },
            "Fixtures": {
                "HostedZoneId": {"Ref": "Zone"},
                "Name": "fixtures.demo.example.test",
                "Type": "A",
                "TTL": "30",
                "ResourceRecords": [{"Ref": "SupportIp"}],
            },
            "Mcp": {
                "HostedZoneId": {"Ref": "Zone"},
                "Name": "mcp.demo.example.test",
                "Type": "A",
                "AliasTarget": {
                    "DNSName": {"Ref": "AlbDns"},
                    "HostedZoneId": {"Ref": "AlbZone"},
                },
            },
        }
        self.assertEqual(
            self.templates["Aliases"]["Resources"],
            {
                name: {"Type": "AWS::Route53::RecordSet", "Properties": props}
                for name, props in records.items()
            },
        )

    def test_service_is_asset_free_and_cannot_install_network_or_custom_writers(self):
        self.assertEqual(set(self.templates["Service"]), {"Resources", "Outputs"})
        self.assertEqual(
            set(self.service),
            {
                "LoadBalancer",
                "Listener",
                "McpRule",
                "DiscoveryRule",
                "Targets",
                "Firewall",
                "Association",
                "Reader",
                "Execution",
                "Audit",
                "Cluster",
                "Task",
                "Workload",
                "LostTargets",
                "Errors",
                "Latency",
                "Memory",
                "MissingAudit",
            },
        )

    def test_service_outputs_supply_the_load_balancer_alias_target(self):
        self.assertEqual(
            self.templates["Service"]["Outputs"],
            {
                "AlbDns": {"Value": {"Fn::GetAtt": ["LoadBalancer", "DNSName"]}},
                "AlbZone": {"Value": {"Fn::GetAtt": ["LoadBalancer", "CanonicalHostedZoneID"]}},
            },
        )

    def assert_resource(self, name, kind, properties):
        self.assertEqual(self.service.get(name), {"Type": "AWS::" + kind, "Properties": properties})

    def test_rolling_service_uses_both_private_subnets_and_only_gateway(self):
        self.assertIn("Workload", self.service)
        self.assertEqual(
            self.service["Workload"],
            {
                "Type": "AWS::ECS::Service",
                "DependsOn": ["Association", "DiscoveryRule", "McpRule"],
                "Properties": {
                    "Tags": TAGS,
                    "Cluster": {"Ref": "Cluster"},
                    "TaskDefinition": {"Ref": "Task"},
                    "LaunchType": "FARGATE",
                    "DesiredCount": 2,
                    "HealthCheckGracePeriodSeconds": 300,
                    "DeploymentConfiguration": {
                        "MinimumHealthyPercent": 100,
                        "MaximumPercent": 150,
                    },
                    "NetworkConfiguration": {
                        "AwsvpcConfiguration": {
                            "AssignPublicIp": "DISABLED",
                            "SecurityGroups": ["sg-bbbbbbbbbbbbbbbbb"],
                            "Subnets": ["subnet-aaaaaaaaaaaaaaaaa", "subnet-bbbbbbbbbbbbbbbbb"],
                        }
                    },
                    "LoadBalancers": [
                        {
                            "ContainerName": "gateway",
                            "ContainerPort": 8443,
                            "TargetGroupArn": {"Ref": "Targets"},
                        }
                    ],
                },
            },
        )

    def test_cluster_and_encrypted_audit_log_survive_as_specified(self):
        self.assertEqual(
            self.service["Cluster"], {"Type": "AWS::ECS::Cluster", "Properties": {"Tags": TAGS}}
        )
        self.assertEqual(
            self.service["Audit"],
            {
                "Type": "AWS::Logs::LogGroup",
                "DeletionPolicy": "Retain",
                "UpdateReplacePolicy": "Retain",
                "Properties": {
                    "Tags": TAGS,
                    "KmsKeyId": KEY + "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                    "RetentionInDays": 30,
                },
            },
        )

    def test_all_five_alarms_notify_operations_with_the_right_threshold_and_missing_data_policy(
        self,
    ):
        targets = [
            {
                "Name": "LoadBalancer",
                "Value": {"Fn::GetAtt": ["LoadBalancer", "LoadBalancerFullName"]},
            },
            {"Name": "TargetGroup", "Value": {"Fn::GetAtt": ["Targets", "TargetGroupFullName"]}},
        ]
        service = [
            {"Name": "ClusterName", "Value": {"Ref": "Cluster"}},
            {"Name": "ServiceName", "Value": {"Fn::GetAtt": ["Workload", "Name"]}},
        ]
        below = {"ComparisonOperator": "LessThanThreshold", "TreatMissingData": "breaching"}
        above = {
            "ComparisonOperator": "GreaterThanOrEqualToThreshold",
            "TreatMissingData": "notBreaching",
        }
        alarms = {
            "LostTargets": ("AWS/ApplicationELB", "HealthyHostCount", targets, "Minimum", 2, below),
            "Errors": ("AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", targets, "Sum", 1, above),
            "Latency": ("AWS/ApplicationELB", "TargetResponseTime", targets, "Average", 5, above),
            "Memory": ("AWS/ECS", "MemoryUtilization", service, "Average", 85, above),
            "MissingAudit": ("SIP/Collector", "DeliveryAcknowledged", service, "Sum", 1, below),
        }
        for name, (namespace, metric, dimensions, statistic, threshold, policy) in alarms.items():
            with self.subTest(alarm=name):
                self.assertEqual(
                    self.service.get(name),
                    {
                        "Type": "AWS::CloudWatch::Alarm",
                        "Properties": {
                            "Tags": TAGS,
                            "Namespace": namespace,
                            "MetricName": metric,
                            "Dimensions": dimensions,
                            "Statistic": statistic,
                            "Threshold": threshold,
                            "Period": 60,
                            "EvaluationPeriods": 5,
                            "AlarmActions": [ALERTS],
                            **policy,
                        },
                    },
                )

    def test_replicas_must_stage_before_private_read_only_model_use(self):
        self.maxDiff = None
        task = deepcopy(self.service["Task"])
        _, mcp, _ = task["Properties"]["ContainerDefinitions"]
        mcp["Environment"].sort(key=itemgetter("Name"))
        self.assertEqual(
            task,
            {
                "Type": "AWS::ECS::TaskDefinition",
                "Properties": {
                    "Tags": TAGS,
                    "Cpu": "2048",
                    "Memory": "12288",
                    "EphemeralStorage": {"SizeInGiB": 40},
                    "NetworkMode": "awsvpc",
                    "RequiresCompatibilities": ["FARGATE"],
                    "RuntimePlatform": {
                        "CpuArchitecture": "X86_64",
                        "OperatingSystemFamily": "LINUX",
                    },
                    "ExecutionRoleArn": {"Fn::GetAtt": ["Execution", "Arn"]},
                    "TaskRoleArn": {"Fn::GetAtt": ["Reader", "Arn"]},
                    "Volumes": [{"Name": name} for name in ("data", "tmp", "model")],
                    "ContainerDefinitions": _containers(
                        sorted(self.mcp_environment(), key=itemgetter("Name"))
                    ),
                },
            },
        )

    def test_optional_profile_limits_are_emitted_in_the_mcp_task_environment(self):
        folder = Path("examples")
        tier, profile, evidence = app.preflight(folder, NOW)
        release = Release.read(folder, "release", evidence.release)
        limits = {
            "apiMaxConcurrentCalls": 3,
            "httpMaxSessionsPerPrincipal": 7,
            "maxConcurrentCalls": 14,
            "toolStartsPerSecond": 350,
            "apiMinPauseSeconds": 5,
            "apiMaxPauseSeconds": 240,
        }
        # Preflight owns JSON validation. Exercise task synthesis independently of it.
        configured = profile.model_copy(update=limits)
        with TemporaryDirectory() as out:
            root = cdk.App(outdir=out, auto_synth=False, analytics_reporting=False)
            stack = cdk.Stack(root, "Configured", synthesizer=cdk.LegacyStackSynthesizer())
            task(stack, tier, configured, evidence, release)
            resources = Template.from_stack(stack).to_json()["Resources"]
        _, mcp, _ = resources["Task"]["Properties"]["ContainerDefinitions"]
        self.assertCountEqual(
            mcp["Environment"],
            [
                *self.mcp_environment(),
                {"Name": "NCI_SIP_API_MAX_CONCURRENT_CALLS", "Value": "3"},
                {"Name": "NCI_SIP_HTTP_MAX_SESSIONS_PER_PRINCIPAL", "Value": "7"},
                {"Name": "NCI_SIP_MAX_CONCURRENT_CALLS", "Value": "14"},
                {"Name": "NCI_SIP_TOOL_STARTS_PER_SECOND", "Value": "350"},
                {"Name": "NCI_SIP_API_MIN_PAUSE_SECONDS", "Value": "5"},
                {"Name": "NCI_SIP_API_MAX_PAUSE_SECONDS", "Value": "240"},
            ],
        )

    def test_synthesized_mcp_environment_passes_required_server_rate_validation(self):
        containers = self.service["Task"]["Properties"]["ContainerDefinitions"]
        mcp = next(container for container in containers if container["Name"] == "mcp")
        environment = {
            # The shipped image supplies these defaults before ECS overlays the task values.
            "NCI_SIP_EMBEDDING_PROVIDER": "sentence-transformers",
            "NCI_SIP_TRANSPORT": "streamable-http",
        } | {entry["Name"]: entry["Value"] for entry in mcp["Environment"]}
        source = Path(__file__).resolve().parents[3] / "src"
        # The independent CDK project has no installed server distribution.
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.syspath_prepend(str(source))
            with patch("importlib.metadata.version", return_value="0.0.0"):
                settings_type = import_module("nci_sip_mcp.config").Settings
            with patch.dict("os.environ", environment, clear=True):
                settings_type.from_env().validate_rates(required=True)

    def assert_role(self, name, policies):
        self.assert_resource(
            name,
            "IAM::Role",
            {
                "Tags": TAGS,
                "RoleName": "example-stg-" + name,
                "PermissionsBoundary": "arn:aws:iam::000000000000:policy/ExampleBoundary",
                "Policies": policies,
                "AssumeRolePolicyDocument": {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                            "Action": "sts:AssumeRole",
                        }
                    ],
                },
            },
        )

    def test_execution_and_task_grants_cannot_escape_their_boundary(self):
        self.assert_role(
            "Reader",
            [
                {
                    "PolicyName": "Reader",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "s3:GetObjectVersion",
                                "Resource": f"{ASSETS}/{asset}.tar",
                                "Condition": {"StringEquals": {"s3:VersionId": version}},
                            }
                            for asset, version in [("index", "demo1"), ("model", "demo2")]
                        ]
                        + [
                            {
                                "Effect": "Allow",
                                "Action": "kms:Decrypt",
                                "Resource": KEY + "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                                "Condition": {
                                    "StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}
                                },
                            }
                        ],
                    },
                }
            ],
        )
        self.assert_role(
            "Execution",
            [
                {
                    "PolicyName": "Execution",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "ecr:GetAuthorizationToken",
                                "Resource": "*",
                            },
                            {
                                "Effect": "Allow",
                                "Action": [
                                    "ecr:BatchGetImage",
                                    "ecr:GetDownloadUrlForLayer",
                                    "ecr:BatchCheckLayerAvailability",
                                ],
                                "Resource": [
                                    f"arn:aws:ecr:us-east-1:000000000000:repository/{repo}"
                                    for repo in ("gateway", "governed", "initialize")
                                ],
                            },
                            {
                                "Effect": "Allow",
                                "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                                "Resource": {"Fn::GetAtt": ["Audit", "Arn"]},
                            },
                            {
                                "Effect": "Allow",
                                "Action": "secretsmanager:GetSecretValue",
                                "Resource": [TLS, POLICY],
                            },
                            {
                                "Effect": "Allow",
                                "Action": "kms:Decrypt",
                                "Resource": KEY + "cccccccc-cccc-cccc-cccc-cccccccccccc",
                                "Condition": {
                                    "StringEquals": {
                                        "kms:ViaService": "secretsmanager.us-east-1.amazonaws.com"
                                    }
                                },
                            },
                        ],
                    },
                }
            ],
        )

    def test_listener_denies_everything_but_exact_mcp_and_discovery(self):
        self.assert_resource(
            "Listener",
            "ElasticLoadBalancingV2::Listener",
            {
                "Tags": TAGS,
                "LoadBalancerArn": {"Ref": "LoadBalancer"},
                "Protocol": "HTTPS",
                "Port": 443,
                "Certificates": [
                    {
                        "CertificateArn": json.loads(Path("examples/tier.json").read_text())[
                            "certificate"
                        ]
                    }
                ],
                "SslPolicy": "ELBSecurityPolicy-TLS13-1-2-2021-06",
                "DefaultActions": [
                    {"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "403"}}
                ],
            },
        )
        method = {"Field": "http-request-method", "HttpRequestMethodConfig": {"Values": ["GET"]}}
        for name, priority, path, extra in [
            ("McpRule", 1, "/mcp", []),
            ("DiscoveryRule", 2, "/.well-known/oauth-protected-resource/mcp", [method]),
        ]:
            self.assert_resource(
                name,
                "ElasticLoadBalancingV2::ListenerRule",
                {
                    "Tags": TAGS,
                    "ListenerArn": {"Ref": "Listener"},
                    "Priority": priority,
                    "Conditions": [
                        {"Field": "host-header", "Values": ["mcp.stage.example.test"]},
                        {"Field": "path-pattern", "Values": [path]},
                        *extra,
                    ],
                    "Actions": [{"Type": "forward", "TargetGroupArn": {"Ref": "Targets"}}],
                },
            )
        self.assert_resource(
            "Targets",
            "ElasticLoadBalancingV2::TargetGroup",
            {
                "Tags": TAGS,
                "VpcId": "vpc-0123456789abcdef0",
                "Protocol": "HTTPS",
                "Port": 8443,
                "TargetType": "ip",
                "HealthCheckProtocol": "HTTPS",
                "HealthCheckPath": "/ready",
                "Matcher": {"HttpCode": "200"},
            },
        )

    def test_private_alb_and_core_have_only_the_body_size_exception(self):
        self.assert_resource(
            "LoadBalancer",
            "ElasticLoadBalancingV2::LoadBalancer",
            {
                "Tags": TAGS,
                "Type": "application",
                "Scheme": "internal",
                "IpAddressType": "ipv4",
                "SecurityGroups": ["sg-aaaaaaaaaaaaaaaaa"],
                "Subnets": ["subnet-aaaaaaaaaaaaaaaaa", "subnet-bbbbbbbbbbbbbbbbb"],
                "LoadBalancerAttributes": [
                    {"Key": "access_logs.s3.enabled", "Value": "true"},
                    {"Key": "access_logs.s3.bucket", "Value": "example-stage-audit-000000000000"},
                    {"Key": "routing.http.preserve_host_header.enabled", "Value": "true"},
                    {"Key": "routing.http.drop_invalid_header_fields.enabled", "Value": "true"},
                ],
            },
        )
        visibility = {"SampledRequestsEnabled": False, "CloudWatchMetricsEnabled": True}
        self.assert_resource(
            "Firewall",
            "WAFv2::WebACL",
            {
                "Tags": TAGS,
                "Scope": "REGIONAL",
                "DefaultAction": {"Allow": {}},
                "VisibilityConfig": visibility | {"MetricName": "SipAcl"},
                "Rules": [
                    {
                        "Name": "Core",
                        "Priority": 0,
                        "OverrideAction": {"None": {}},
                        "VisibilityConfig": visibility | {"MetricName": "SipCore"},
                        "Statement": {
                            "ManagedRuleGroupStatement": {
                                "Name": "AWSManagedRulesCommonRuleSet",
                                "VendorName": "AWS",
                                "RuleActionOverrides": [
                                    {"Name": "SizeRestrictions_BODY", "ActionToUse": {"Count": {}}}
                                ],
                            }
                        },
                    }
                ],
            },
        )
        self.assert_resource(
            "Association",
            "WAFv2::WebACLAssociation",
            {
                "ResourceArn": {"Ref": "LoadBalancer"},
                "WebACLArn": {"Fn::GetAtt": ["Firewall", "Arn"]},
            },
        )

    @staticmethod
    def mcp_environment():
        return [
            {"Name": name, "Value": value}
            for name, value in {
                "NCI_SIP_HTTP_HOST": "127.0.0.1",
                "NCI_SIP_HTTP_PORT": "8000",
                "NCI_SIP_HTTP_ALLOWED_HOSTS": "mcp.stage.example.test,127.0.0.1:8000",
                "NCI_SIP_HTTP_ALLOWED_ORIGINS": "https://mcp.stage.example.test",
                "NCI_SIP_HTTP_AUTH_MODE": "required",
                "NCI_SIP_HTTP_AUTH_FACTORY": "example_auth:integration",
                "NCI_SIP_HTTP_SESSIONS": "stateless",
                "NCI_SIP_HTTP_REQUIRE_INDEX": "1",
                # Distinct example rates, so each variable proves it carries its own field.
                "NCI_SIP_EVS_STARTS_PER_SECOND": "4",
                "NCI_SIP_CADSR_STARTS_PER_SECOND": "2",
                "NCI_SIP_SSIS_STARTS_PER_SECOND": "1",
                "NCI_SIP_EMBEDDING_MODEL": "example/model",
                "NCI_SIP_UPSTREAM_MODE": "fixture",
                "NCI_SIP_EVS_BASE_URL": "https://fixtures.stage.example.test/evs",
                "NCI_SIP_EVS_FHIR_BASE_URL": "https://fixtures.stage.example.test/evs-fhir",
                "NCI_SIP_CADSR_BASE_URL": "https://fixtures.stage.example.test/cadsr",
                "NCI_SIP_CADSR_FTP_URL": "https://fixtures.stage.example.test/cadsr-ftp",
                "NCI_SIP_SSIS_SPARQL_URL": "https://fixtures.stage.example.test/ssis-sparql",
                "ISSUER": "https://issuer.stage.example.test",
                "POLICY_URL": "https://policy.stage.example.test",
                "RESOURCE": "https://mcp.stage.example.test/mcp",
            }.items()
        ]
