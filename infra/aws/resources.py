"""Plain CloudFormation resources; no asset publisher, context lookup or custom provider."""

from aws_cdk import CfnResource, Fn, Stack


def resource(stack: Stack, name: str, kind: str, **properties: object) -> CfnResource:
    return CfnResource(stack, name, type=f"AWS::{kind}", properties=properties)


def tag_resources(stack: Stack, values: dict[str, str]) -> None:
    """Raw CfnResource constructs have no tag manager. Use the template's property names."""
    tags = [{"Key": key, "Value": value} for key, value in values.items()]
    fields = {
        "AWS::Budgets::Budget": "ResourceTags",
        "AWS::Route53::HostedZone": "HostedZoneTags",
        "AWS::EC2::SecurityGroupIngress": None,
        "AWS::EC2::SecurityGroupEgress": None,
        "AWS::EC2::SubnetRouteTableAssociation": None,
        "AWS::WAFv2::WebACLAssociation": None,
    }
    for child in stack.node.children:
        if isinstance(child, CfnResource):
            field = fields.get(child.cfn_resource_type, "Tags")
            if field:
                child.add_property_override(field, tags)


def image(account: str, region: str, pin: str) -> str:
    return Fn.sub(f"{account}.dkr.ecr.{region}.${{AWS::URLSuffix}}/{pin}")


def logging_config(group: str, region: str, prefix: str) -> dict:
    return {
        "LogDriver": "awslogs",
        "Options": {
            "awslogs-group": group,
            "awslogs-region": region,
            "awslogs-stream-prefix": prefix,
            "mode": "blocking",
        },
    }


def environment(values: dict[str, str]) -> list[dict[str, str]]:
    return [{"Name": key, "Value": value} for key, value in values.items()]
