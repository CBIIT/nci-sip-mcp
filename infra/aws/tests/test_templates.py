import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import app
import aws_cdk as cdk
from aws_cdk.assertions import Template
from cfnlint.api import lint

NOW = datetime.fromisoformat("2026-12-29T15:00:00Z")
ALERTS = "arn:aws:sns:us-east-1:000000000000:example-alerts"
TLS = "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-gateway-AbCdEf"
POLICY = "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-policy-GhIjKl"
ASSETS = "arn:aws:s3:::example-assets-000000000000/release"
KEY = "arn:aws:kms:us-east-1:000000000000:key/"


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
        aliases = self.templates["Aliases"]["Resources"]
        self.assertEqual(
            {k: v["Properties"] for k, v in aliases.items()},
            {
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
            },
        )

    def test_service_is_asset_free_and_cannot_install_network_or_custom_writers(self):
        self.assertEqual(set(self.templates["Service"]), {"Resources", "Outputs"})
        self.assertEqual(
            {r["Type"] for r in self.service.values()},
            {
                "AWS::ElasticLoadBalancingV2::LoadBalancer",
                "AWS::ElasticLoadBalancingV2::Listener",
                "AWS::ElasticLoadBalancingV2::ListenerRule",
                "AWS::ElasticLoadBalancingV2::TargetGroup",
                "AWS::WAFv2::WebACL",
                "AWS::WAFv2::WebACLAssociation",
                "AWS::IAM::Role",
                "AWS::Logs::LogGroup",
                "AWS::CloudWatch::Alarm",
                "AWS::ECS::Cluster",
                "AWS::ECS::TaskDefinition",
                "AWS::ECS::Service",
            },
        )

    def test_rolling_service_uses_both_private_subnets_and_only_gateway(self):
        self.assertIn("Workload", self.service)
        self.assertEqual(
            self.service["Workload"],
            {
                "Type": "AWS::ECS::Service",
                "DependsOn": ["Association", "DiscoveryRule", "McpRule"],
                "Properties": {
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

    def test_replicas_must_stage_before_private_read_only_model_use(self):
        self.assertIn("Task", self.service)
        task = self.service["Task"]["Properties"]
        self.assertEqual(
            (task["Cpu"], task["Memory"], task["EphemeralStorage"]),
            ("2048", "12288", {"SizeInGiB": 40}),
        )
        init, mcp, gateway = task["ContainerDefinitions"]
        self.assertEqual((init["Essential"], init["User"], init["StartTimeout"]), (False, "0", 120))
        self.assertEqual(
            mcp["DependsOn"], [{"ContainerName": "initialize", "Condition": "SUCCESS"}]
        )
        self.assertEqual(
            (mcp["User"], mcp["ReadonlyRootFilesystem"], mcp["StopTimeout"]),
            ("65532:65532", True, 90),
        )
        self.assertEqual(
            mcp["MountPoints"],
            [
                {"SourceVolume": "data", "ContainerPath": "/data", "ReadOnly": False},
                {"SourceVolume": "tmp", "ContainerPath": "/tmp", "ReadOnly": False},  # noqa: S108
                {"SourceVolume": "model", "ContainerPath": "/model-cache", "ReadOnly": True},
            ],
        )
        self.assertEqual(gateway["PortMappings"], [{"ContainerPort": 8443, "Protocol": "tcp"}])
        self.assertEqual(
            {c["Name"]: c.get("Secrets", []) for c in task["ContainerDefinitions"]},
            {
                "initialize": [],
                "gateway": [
                    {
                        "Name": "TLS",
                        "ValueFrom": TLS,
                    }
                ],
                "mcp": [
                    {
                        "Name": "POLICY_CLIENT_SECRET",
                        "ValueFrom": POLICY,
                    }
                ],
            },
        )

    def test_execution_and_task_grants_cannot_escape_their_boundary(self):
        roles = {
            key: value["Properties"]
            for key, value in self.service.items()
            if value["Type"] == "AWS::IAM::Role"
        }
        self.assertEqual(set(roles), {"Execution", "Reader"})
        for name, role in roles.items():
            self.assertEqual(
                role["PermissionsBoundary"], "arn:aws:iam::000000000000:policy/ExampleBoundary"
            )
            self.assertEqual(role["RoleName"], "example-stg-" + name)
            self.assertEqual(
                role["AssumeRolePolicyDocument"],
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                            "Action": "sts:AssumeRole",
                        }
                    ],
                },
            )
        self.assertEqual(
            roles["Reader"]["Policies"],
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
        self.assertEqual(
            roles["Execution"]["Policies"],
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
        resources = self.service
        self.assertEqual(
            resources["Listener"]["Properties"],
            {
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
            self.assertEqual(
                resources[name]["Properties"],
                {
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
        self.assertEqual(
            resources["Targets"]["Properties"],
            {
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
        self.assertEqual(
            self.service["LoadBalancer"]["Properties"],
            {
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
        self.assertEqual(
            self.service["Firewall"]["Properties"],
            {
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
        self.assertEqual(
            self.service["Association"]["Properties"],
            {
                "ResourceArn": {"Ref": "LoadBalancer"},
                "WebACLArn": {"Fn::GetAtt": ["Firewall", "Arn"]},
            },
        )

    def test_mcp_is_governed_loopback_only_with_all_five_fixture_urls(self):
        containers = self.service["Task"]["Properties"]["ContainerDefinitions"]
        self.assertEqual(
            containers[1]["Environment"],
            [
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
            ],
        )
