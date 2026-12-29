import json
import unittest
from datetime import datetime
from pathlib import Path

import app
import aws_cdk as cdk
from aws_cdk.assertions import Template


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
            self.resources["Vpc"]["Properties"],
            {
                "CidrBlock": "192.0.2.0/24",
                "EnableDnsHostnames": True,
                "EnableDnsSupport": True,
                "Tags": [
                    {"Key": "Run", "Value": "demo"},
                    {"Key": "Expires", "Value": "2026-12-29T18:00:00+00:00"},
                ],
            },
        )

    def test_every_endpoint_is_private_and_attached_to_both_zones(self):
        expected = {
            name: {
                "Type": "AWS::EC2::VPCEndpoint",
                "Properties": {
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
                "ServiceName": "com.amazonaws.us-east-1.s3",
                "VpcId": {"Ref": "Vpc"},
                "VpcEndpointType": "Gateway",
                "RouteTableIds": [{"Ref": "Routes"}],
            },
        }
        self.assertEqual(self.template.find_resources("AWS::EC2::VPCEndpoint"), expected)

    def test_only_client_to_alb_and_task_to_gateway_and_private_support(self):
        expected = []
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
            expected.append(
                ports | {"GroupId": {"Ref": target}, "SourceSecurityGroupId": {"Ref": source}}
            )
            expected.append(
                ports | {"GroupId": {"Ref": source}, "DestinationSecurityGroupId": {"Ref": target}}
            )
        for group in ("Client", "Support", "Task"):
            expected.append(
                {
                    "GroupId": {"Ref": group},
                    "DestinationPrefixListId": "pl-aaaaaaaa",
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                }
            )
        self.assertCountEqual(
            [
                r["Properties"]
                for r in self.resources.values()
                if r["Type"].endswith(("Ingress", "Egress"))
            ],
            expected,
        )

    def test_pinned_support_and_one_shot_client_only(self):
        tasks = self.template.find_resources("AWS::ECS::TaskDefinition")
        self.assertEqual(set(tasks), {"SupportTask", "ClientTask"})
        images = json.loads(Path("examples/sandbox.json").read_text())["images"]
        for name, containers in [
            ("SupportTask", ["nav", "fixture", "proxy"]),
            ("ClientTask", ["client"]),
        ]:
            task = tasks[name]["Properties"]
            self.assertEqual(
                (task["Cpu"], task["Memory"], task["NetworkMode"]), ("512", "1024", "awsvpc")
            )
            self.assertEqual(
                {c["Name"]: c["Image"] for c in task["ContainerDefinitions"]},
                {
                    key: {
                        "Fn::Sub": "000000000000.dkr.ecr.us-east-1.${AWS::URLSuffix}/" + images[key]
                    }
                    for key in containers
                },
            )
        self.assertEqual(
            tasks["SupportTask"]["Properties"]["ContainerDefinitions"][-1]["Secrets"],
            [
                {
                    "Name": "TLS",
                    "ValueFrom": (
                        "arn:aws:secretsmanager:us-east-1:000000000000:secret:example-support-AbCdEf"
                    ),
                }
            ],
        )
