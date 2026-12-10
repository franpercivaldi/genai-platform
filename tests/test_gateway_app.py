"""Tests del handler HTTP + registro de uso (DynamoDB simulado con moto)."""

import json
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from gateway import app as gateway_app
from gateway.router import Attempt, GatewayError, GatewayResult
from gateway.usage import UsageRecorder


class FakeRouter:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def converse(self, policy, messages, **kwargs):
        self.calls.append((policy, messages, kwargs))
        if self.error:
            raise self.error
        return self.result


RESULT = GatewayResult(
    model_id="us.amazon.nova-micro-v1:0",
    text="hola",
    stop_reason="end_turn",
    input_tokens=12,
    output_tokens=3,
    cost_usd=Decimal("0.00000084"),
    latency_ms=250,
    attempts=[
        Attempt("us.anthropic.claude-haiku-5-5", False, "ThrottlingException"),
        Attempt("us.amazon.nova-micro-v1:0", True),
    ],
)


# Claims tal como los entrega el autorizador de Cognito (API Gateway ya validó el token).
SOPORTE = {"sub": "user-123", "username": "ana-soporte", "cognito:groups": "team-soporte"}


def api_event(body: dict, claims: dict | None = SOPORTE) -> dict:
    authorizer = {"claims": claims} if claims else {}
    return {
        "httpMethod": "POST",
        "path": "/v1/chat",
        "resource": "/v1/chat",
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "requestId": "r1",
            "stage": "dev",
            "identity": {},
            "authorizer": authorizer,
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


@pytest.fixture
def usage_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="usage-test",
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
        yield table


@pytest.fixture
def wire(monkeypatch, usage_table):
    def _wire(router):
        monkeypatch.setattr(gateway_app, "_router", router)
        monkeypatch.setattr(gateway_app, "_recorder", UsageRecorder(table=usage_table))

    return _wire


BODY = {
    "agent_id": "soporte_fintech",
    "policy": "economy",
    "messages": [{"role": "user", "content": "hola"}],
}


def test_chat_returns_answer_and_records_usage(wire, usage_table, lambda_context):
    router = FakeRouter(result=RESULT)
    wire(router)

    response = gateway_app.handler(api_event(BODY), lambda_context)

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["text"] == "hola"
    assert body["team_id"] == "soporte"
    assert body["user"] == "ana-soporte"
    assert body["used_fallback"] is True
    assert router.calls[0][0].name == "economy"

    items = usage_table.scan()["Items"]
    assert len(items) == 1
    assert items[0]["pk"] == "TEAM#soporte#AGENT#soporte_fintech"
    assert items[0]["cost_usd"] == Decimal("0.00000084")
    assert items[0]["used_fallback"] is True
    assert items[0]["user_id"] == "user-123"


def test_unknown_policy_is_400(wire, lambda_context):
    wire(FakeRouter(result=RESULT))

    response = gateway_app.handler(api_event({**BODY, "policy": "gold"}), lambda_context)

    assert response["statusCode"] == 400


def test_invalid_body_is_400(wire, lambda_context):
    wire(FakeRouter(result=RESULT))

    response = gateway_app.handler(api_event({"agent_id": "x"}), lambda_context)

    assert response["statusCode"] == 400


def test_all_models_down_is_503(wire, usage_table, lambda_context):
    error = GatewayError(
        "caído", [Attempt("us.anthropic.claude-haiku-5-5", False, "ServiceUnavailableException")]
    )
    wire(FakeRouter(error=error))

    response = gateway_app.handler(api_event(BODY), lambda_context)

    assert response["statusCode"] == 503
    assert usage_table.scan()["Items"] == []


def test_team_in_body_is_ignored(wire, usage_table, lambda_context):
    """Un equipo no puede cargarle el costo a otro declarándolo en el body."""
    wire(FakeRouter(result=RESULT))

    response = gateway_app.handler(api_event({**BODY, "team_id": "otro-equipo"}), lambda_context)

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["team_id"] == "soporte"
    assert usage_table.scan()["Items"][0]["pk"] == "TEAM#soporte#AGENT#soporte_fintech"


@pytest.mark.parametrize(
    "claims",
    [
        None,  # sin identidad (no debería pasar con el autorizador, pero se defiende igual)
        {**SOPORTE, "cognito:groups": "admins"},  # usuario sin equipo
        {**SOPORTE, "cognito:groups": "team-soporte,team-demo"},  # equipo ambiguo
    ],
)
def test_request_without_single_team_is_403(wire, usage_table, lambda_context, claims):
    router = FakeRouter(result=RESULT)
    wire(router)

    response = gateway_app.handler(api_event(BODY, claims=claims), lambda_context)

    assert response["statusCode"] == 403
    assert router.calls == []  # no se llamó a ningún modelo
    assert usage_table.scan()["Items"] == []
