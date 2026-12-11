"""Tests del handler HTTP + registro de uso (DynamoDB simulado con moto)."""

import json
from decimal import Decimal

import pytest

from conftest import make_table
from gateway import app as gateway_app
from gateway.router import Attempt, GatewayError, GatewayResult
from gateway.usage import UsageRecorder
from prompts.registry import PromptRegistry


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
def usage_table(aws):
    return make_table("usage-test")


@pytest.fixture
def registry(prompts_table):
    return PromptRegistry(table=prompts_table)


@pytest.fixture
def wire(monkeypatch, usage_table, registry):
    def _wire(router):
        monkeypatch.setattr(gateway_app, "_router", router)
        monkeypatch.setattr(gateway_app, "_recorder", UsageRecorder(table=usage_table))
        monkeypatch.setattr(gateway_app, "_prompts", registry)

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


# ---------- prompts versionados ----------

TEMPLATE = "Sos el asistente de {{banco}}. Respondé en {{idioma}}."
VARS = {"banco": "Banco Demo", "idioma": "español"}


def publish_and_promote(registry, template=TEMPLATE, team="soporte", **kwargs):
    version, _ = registry.create_version(
        "soporte_base", template, team_id=team, author="ana", **kwargs
    )
    registry.set_alias("soporte_base", "prod", version["version"], team_id=team, author="ana")
    return version


def test_chat_with_prompt_renders_system_and_records_version(
    wire, usage_table, registry, lambda_context
):
    publish_and_promote(registry, model_policy="economy")
    router = FakeRouter(result=RESULT)
    wire(router)
    body = {k: v for k, v in BODY.items() if k != "policy"}

    response = gateway_app.handler(
        api_event({**body, "prompt": "soporte_base@prod", "variables": VARS}), lambda_context
    )

    assert response["statusCode"] == 200
    payload = json.loads(response["body"])
    assert payload["prompt"] == {"id": "soporte_base", "version": 1}
    assert payload["policy"] == "economy"  # la sugerida por el prompt
    policy, _, kwargs = router.calls[0]
    assert policy.name == "economy"
    assert kwargs["system"] == "Sos el asistente de Banco Demo. Respondé en español."
    item = usage_table.scan()["Items"][0]
    assert (item["prompt_id"], item["prompt_version"]) == ("soporte_base", 1)


def test_explicit_policy_wins_over_prompt_suggestion(wire, registry, lambda_context):
    publish_and_promote(registry, model_policy="economy")
    router = FakeRouter(result=RESULT)
    wire(router)

    gateway_app.handler(
        api_event({**BODY, "policy": "standard", "prompt": "soporte_base", "variables": VARS}),
        lambda_context,
    )

    assert router.calls[0][0].name == "standard"


def test_chat_without_prompt_records_none(wire, usage_table, lambda_context):
    wire(FakeRouter(result=RESULT))
    gateway_app.handler(api_event(BODY), lambda_context)
    assert usage_table.scan()["Items"][0]["prompt_id"] is None


@pytest.mark.parametrize(
    ("extra", "status"),
    [
        ({"prompt": "soporte_base", "variables": {"banco": "x"}}, 400),  # falta una variable
        ({"prompt": "soporte_base", "variables": VARS, "system": "otro"}, 400),  # ambos
        ({"variables": VARS}, 400),  # variables sin prompt
        ({"prompt": "no_existe", "variables": VARS}, 404),
        ({"prompt": "soporte_base@staging", "variables": VARS}, 404),  # alias inexistente
        ({"prompt": "Mal Id", "variables": VARS}, 400),
    ],
)
def test_prompt_errors_do_not_call_model(wire, registry, lambda_context, extra, status):
    publish_and_promote(registry)
    router = FakeRouter(result=RESULT)
    wire(router)

    response = gateway_app.handler(api_event({**BODY, **extra}), lambda_context)

    assert response["statusCode"] == status
    assert router.calls == []


def test_cannot_use_other_teams_prompt(wire, registry, lambda_context):
    publish_and_promote(registry, team="demo")
    router = FakeRouter(result=RESULT)
    wire(router)

    response = gateway_app.handler(
        api_event({**BODY, "prompt": "soporte_base", "variables": VARS}), lambda_context
    )

    assert response["statusCode"] == 404
    assert router.calls == []
