import os
from dataclasses import dataclass

import boto3
import pytest
from moto import mock_aws

# Entorno falso: los tests nunca deben tocar una cuenta AWS real.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.pop("AWS_PROFILE", None)
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "GenAIPlatformTest")
os.environ.setdefault("USAGE_TABLE", "usage-test")
os.environ.setdefault("PROMPTS_TABLE", "prompts-test")
os.environ.setdefault("VECTOR_BUCKET", "vectors-test")
os.environ.setdefault("APPROVALS_TABLE", "approvals-test")


@dataclass
class FakeContext:
    function_name: str = "test"
    memory_limit_in_mb: int = 128
    invoked_function_arn: str = "arn:aws:lambda:us-east-1:000000000000:function:test"
    aws_request_id: str = "req-123"


@pytest.fixture
def lambda_context():
    return FakeContext()


def make_table(name: str):
    """Tabla pk/sk como las del template (hay que llamarla dentro de un mock de AWS)."""
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
    )


@pytest.fixture
def aws():
    """AWS simulado en memoria (moto): nada sale de la máquina."""
    with mock_aws():
        yield


@pytest.fixture
def prompts_table(aws):
    return make_table("prompts-test")


@pytest.fixture
def approvals_table(aws):
    """Como ApprovalsTable del template: pk + índice by-status (status, created_at)."""
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName="approvals-test",
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "created_at", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "by-status",
                "KeySchema": [
                    {"AttributeName": "status", "KeyType": "HASH"},
                    {"AttributeName": "created_at", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )


@pytest.fixture
def usage_table(aws):
    return make_table("usage-test")


@pytest.fixture
def agent_registry(prompts_table):
    """Registro con el prompt del agente soporte_fintech publicado y promovido a prod."""
    from prompts.registry import PromptRegistry

    reg = PromptRegistry(table=prompts_table)
    reg.create_version(
        "soporte_fintech",
        "Sos el asistente de {{banco}}. Citá con [n].",
        team_id="soporte",
        author="ana",
        model_policy="economy",
    )
    reg.set_alias("soporte_fintech", "prod", 1, team_id="soporte", author="ana")
    return reg
