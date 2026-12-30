import json
import unittest
from datetime import datetime
from pathlib import Path

import app
import aws_cdk as cdk
from aws_cdk.assertions import Template
from pydantic import ValidationError
from sandbox import Sandbox

EXPIRES = "2026-12-29T18:00:00+00:00"
GROUPS = ("Alb", "Task", "Endpoint", "Support", "Client")
TAGS = [
    {"Key": "PRODUCT", "Value": "example"},
    {"Key": "ENVIRONMENT", "Value": "ci"},
    {"Key": "VERSION", "Value": "v1.0.0"},
    {"Key": "Run", "Value": "demo"},
    {"Key": "Expires", "Value": EXPIRES},
]


class NetworkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = cdk.App(auto_synth=False)
        stack = cdk.Stack(root, "Network", synthesizer=cdk.LegacyStackSynthesizer())
        app.network(stack, Path("examples"), datetime.fromisoformat("2026-12-29T15:00:00Z"))
        cls.template = Template.from_stack(stack)
        cls.resources = cls.template.to_json().get("Resources", {})

    def test_only_disposable_private_network_and_test_workload(self):
        self.assertEqual(
            {r["Type"] for r in self.resources.values()},
            {
                "AWS::EC2::VPC",
                "AWS::EC2::Subnet",
                "AWS::EC2::RouteTable",
                "AWS::EC2::SubnetRouteTableAssociation",
                "AWS::EC2::VPCEndpoint",
                "AWS::EC2::SecurityGroup",
                "AWS::EC2::SecurityGroupIngress",
                "AWS::EC2::SecurityGroupEgress",
                "AWS::Route53::HostedZone",
                "AWS::ECS::Cluster",
                "AWS::ECS::TaskDefinition",
                "AWS::Logs::LogGroup",
            },
        )
        self.assertEqual(
            self.template.find_resources("AWS::EC2::Subnet"),
            {
                f"Subnet{i}": {
                    "Type": "AWS::EC2::Subnet",
                    "Properties": {
                        "Tags": TAGS,
                        "VpcId": {"Ref": "Vpc"},
                        "AvailabilityZoneId": f"use1-az{i + 1}",
                        "CidrBlock": f"192.0.2.{128 * i}/25",
                        "MapPublicIpOnLaunch": False,
                    },
                }
                for i in range(2)
            },
        )
        self.assertEqual(
            self.resources["Vpc"],
            {
                "Type": "AWS::EC2::VPC",
                "Properties": {
                    "CidrBlock": "192.0.2.0/24",
                    "EnableDnsHostnames": True,
                    "EnableDnsSupport": True,
                    "Tags": TAGS,
                },
            },
        )
        self.assertEqual(
            self.resources["Routes"],
            {"Type": "AWS::EC2::RouteTable", "Properties": {"Tags": TAGS, "VpcId": {"Ref": "Vpc"}}},
        )
        self.assertEqual(
            self.resources["TestCluster"],
            {"Type": "AWS::ECS::Cluster", "Properties": {"Tags": TAGS}},
        )
        self.assertEqual(
            self.resources["Zone"],
            {
                "Type": "AWS::Route53::HostedZone",
                "Properties": {
                    "HostedZoneTags": TAGS,
                    "Name": "demo.example.test",
                    "VPCs": [{"VPCId": {"Ref": "Vpc"}, "VPCRegion": "us-east-1"}],
                },
            },
        )

    def test_every_endpoint_is_private_and_attached_to_both_zones(self):
        expected = {
            name: {
                "Type": "AWS::EC2::VPCEndpoint",
                "Properties": {
                    "Tags": TAGS,
                    "ServiceName": f"com.amazonaws.us-east-1.{suffix}",
                    "VpcId": {"Ref": "Vpc"},
                    "VpcEndpointType": "Interface",
                    "PrivateDnsEnabled": True,
                    "SecurityGroupIds": [{"Ref": "Endpoint"}],
                    "SubnetIds": [{"Ref": "Subnet0"}, {"Ref": "Subnet1"}],
                },
            }
            for name, suffix in [
                ("Ecr", "ecr.api"),
                ("Registry", "ecr.dkr"),
                ("Logs", "logs"),
                ("Secrets", "secretsmanager"),
            ]
        }
        expected["S3"] = {
            "Type": "AWS::EC2::VPCEndpoint",
            "Properties": {
                "Tags": TAGS,
                "ServiceName": "com.amazonaws.us-east-1.s3",
                "VpcId": {"Ref": "Vpc"},
                "VpcEndpointType": "Gateway",
                "RouteTableIds": [{"Ref": "Routes"}],
            },
        }
        self.assertEqual(self.template.find_resources("AWS::EC2::VPCEndpoint"), expected)

    def test_network_outputs_name_every_private_dependency_and_expiry(self):
        refs = ("Vpc", "Zone", *GROUPS, "Subnet0", "Subnet1", "SupportTask", "ClientTask")
        expected = {name + "Output": {"Value": {"Ref": name}} for name in refs}
        expected.update(
            ClusterOutput={"Value": {"Ref": "TestCluster"}},
            IssuerUrlOutput={"Value": "https://issuer.demo.example.test/default"},
            ExpiresOutput={"Value": EXPIRES},
        )
        self.assertEqual(self.template.to_json()["Outputs"], expected)

    def test_every_subnet_uses_the_private_route_table(self):
        self.assertEqual(
            self.template.find_resources("AWS::EC2::SubnetRouteTableAssociation"),
            {
                f"Private{i}": {
                    "Type": "AWS::EC2::SubnetRouteTableAssociation",
                    "Properties": {
                        "RouteTableId": {"Ref": "Routes"},
                        "SubnetId": {"Ref": f"Subnet{i}"},
                    },
                }
                for i in range(2)
            },
        )

    def test_no_group_inherits_default_allow_all_egress(self):
        self.assertEqual(
            self.template.find_resources("AWS::EC2::SecurityGroup"),
            {
                name: {
                    "Type": "AWS::EC2::SecurityGroup",
                    "Properties": {
                        "Tags": TAGS,
                        "GroupDescription": name,
                        "VpcId": {"Ref": "Vpc"},
                        "SecurityGroupEgress": [
                            {
                                "CidrIp": "127.0.0.1/32",
                                "IpProtocol": "icmp",
                                "FromPort": 252,
                                "ToPort": 86,
                            }
                        ],
                    },
                }
                for name in GROUPS
            },
        )

    def test_only_client_to_alb_and_task_to_gateway_and_private_support(self):
        expected = {}
        for source, target, port in [
            ("Client", "Alb", 443),
            ("Alb", "Task", 8443),
            ("Client", "Support", 443),
            ("Task", "Support", 443),
            ("Client", "Endpoint", 443),
            ("Support", "Endpoint", 443),
            ("Task", "Endpoint", 443),
        ]:
            ports = {"FromPort": port, "ToPort": port, "IpProtocol": "tcp"}
            expected[source + target + "In"] = {
                "Type": "AWS::EC2::SecurityGroupIngress",
                "Properties": ports
                | {"GroupId": {"Ref": target}, "SourceSecurityGroupId": {"Ref": source}},
            }
            expected[source + target + "Out"] = {
                "Type": "AWS::EC2::SecurityGroupEgress",
                "Properties": ports
                | {"GroupId": {"Ref": source}, "DestinationSecurityGroupId": {"Ref": target}},
            }
        for group in ("Client", "Support", "Task"):
            expected[group + "S3"] = {
                "Type": "AWS::EC2::SecurityGroupEgress",
                "Properties": {
                    "GroupId": {"Ref": group},
                    "DestinationPrefixListId": "pl-aaaaaaaa",
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                },
            }
        self.assertEqual(
            {
                name: r
                for name, r in self.resources.items()
                if r["Type"].endswith(("Ingress", "Egress"))
            },
            expected,
        )

    def test_pinned_support_and_one_shot_client_only(self):
        self.assertEqual(
            self.resources["RunLogs"],
            {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {
                    "Tags": TAGS,
                    "RetentionInDays": 1,
                    "KmsKeyId": (
                        "arn:aws:kms:us-east-1:000000000000:key/"
                        "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
                    ),
                },
            },
        )
        images = json.loads(Path("examples/sandbox.json").read_text())["images"]

        def container(name, **env):
            return {
                "Name": name,
                "Essential": True,
                "Image": {
                    "Fn::Sub": "000000000000.dkr.ecr.us-east-1.${AWS::URLSuffix}/" + images[name]
                },
                "Environment": [{"Name": k, "Value": v} for k, v in env.items()],
                "LogConfiguration": {
                    "LogDriver": "awslogs",
                    "Options": {
                        "awslogs-group": {"Ref": "RunLogs"},
                        "awslogs-region": "us-east-1",
                        "awslogs-stream-prefix": "demo",
                        "mode": "blocking",
                    },
                },
            }

        support = [
            container("nav", SERVER_PORT="8080"),
            container("fixture", LISTEN="127.0.0.1:8081"),
            container(
                "proxy",
                ISSUER_HOST="issuer.demo.example.test",
                ISSUER_TARGET="http://127.0.0.1:8080",
                FIXTURE_HOST="fixtures.demo.example.test",
                FIXTURE_TARGET="http://127.0.0.1:8081",
            )
            | {
                "PortMappings": [{"ContainerPort": 443}],
                "Secrets": [
                    {
                        "Name": "TLS",
                        "ValueFrom": (
                            "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-support-AbCdEf"
                        ),
                    }
                ],
            },
        ]
        client = [container("client", MCP_URL="https://mcp.demo.example.test/mcp")]
        self.assertEqual(
            self.template.find_resources("AWS::ECS::TaskDefinition"),
            {
                name: {
                    "Type": "AWS::ECS::TaskDefinition",
                    "Properties": {
                        "Tags": TAGS,
                        "Cpu": "512",
                        "Memory": "1024",
                        "NetworkMode": "awsvpc",
                        "RequiresCompatibilities": ["FARGATE"],
                        "ContainerDefinitions": containers,
                        "ExecutionRoleArn": (
                            "arn:aws:iam::000000000000:role/example-synthetic-execution"
                        ),
                    },
                }
                for name, containers in [("ClientTask", client), ("SupportTask", support)]
            },
        )


class SandboxContractTest(unittest.TestCase):
    def test_sandbox_rejects_malformed_availability_zone_ids(self):
        original = json.loads(Path("examples/sandbox.json").read_bytes())
        with self.assertRaises(ValidationError) as caught:
            Sandbox.model_validate_json(json.dumps(original | {"zones": ["zone1", "zone2"]}))
        self.assertEqual(
            [error["loc"] for error in caught.exception.errors()], [("zones", 0), ("zones", 1)]
        )

    def test_only_active_two_zone_runs_with_scoped_arns_are_accepted(self):
        original = json.loads(Path("examples/sandbox.json").read_bytes())
        cases = [
            ({}, "2026-12-29T13:59:59Z", "inactive run"),
            ({}, EXPIRES, "inactive run"),
            ({"zones": ["use1-az1"] * 2}, "2026-12-29T14:00:00Z", "distinct zones required"),
            (
                {"cidr": "192.0.2.0/25"},
                "2026-12-29T14:00:00Z",
                "provide a /24 for two isolated /25s",
            ),
        ]
        images = {name: pin for name, pin in original["images"].items() if name != "client"}
        cases.append(({"images": images}, "2026-12-29T14:00:00Z", "missing sandbox images"))
        for field in ("executionRole", "supportTls", "logKey"):
            wrong = original[field].replace("000000000000", "111111111111")
            cases.append(({field: wrong}, "2026-12-29T14:00:00Z", "wrong ARN scope"))
        for change, instant, message in cases:
            with self.subTest(change=change, instant=instant):
                config = Sandbox.model_validate_json(json.dumps(original | change))
                with self.assertRaises(ValueError) as caught:
                    config.validate_run(datetime.fromisoformat(instant))
                self.assertEqual(str(caught.exception), message)
