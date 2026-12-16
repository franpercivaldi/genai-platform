"""Tests del endpoint POST /v1/agents/{agent_id}/invoke."""

import json

import pytest

from agents import app as agents_app
from agents.runtime import AgentRuntime
from conftest import make_table
from gateway.usage import UsageRecorder
from prompts.registry import PromptRegistry
from test_agents_runtime import FakeRetriever, ScriptedRouter, result

SOPORTE = {"sub": "user-123", "username": "ana-soporte", "cognito:groups": "team-soporte"}
DEMO = {"sub": "user-456", "username": "beto-demo", "cognito:groups": "team-demo"}
ASK = {"messages": [{"role": "user", "content": "¿Cuánto tarda la reposición?"}]}


def call(agent_id, body, claims, ctx):
    event = {
        "httpMethod": "POST",
        "path": f"/v1/agents/{agent_id}/invoke",
        "resource": "/v1/agents/{agent_id}/invoke",
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "requestId": "r1",
            "stage": "dev",
            "identity": {},
            "authorizer": {"claims": claims} if claims else {},
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }
    response = agents_app.handler(event, ctx)
    return response["statusCode"], json.loads(response["body"])


@pytest.fixture
def setup(monkeypatch, prompts_table, lambda_context):
    usage = make_table("usage-test")
    registry = PromptRegistry(table=prompts_table)

    def _setup(*responses, promote=True):
        if promote:
            registry.create_version(
                "soporte_fintech", "Asistente de {{banco}}", team_id="soporte", author="ana"
            )
            registry.set_alias("soporte_fintech", "prod", 1, team_id="soporte", author="ana")
        router = ScriptedRouter(*responses)
        runtime = AgentRuntime(
            router, UsageRecorder(table=usage), registry, lambda cfg: FakeRetriever()
        )
        monkeypatch.setattr(agents_app, "_runtime", runtime)
        return lambda agent, body=ASK, claims=SOPORTE: call(agent, body, claims, lambda_context)

    return _setup


def test_invoke_returns_answer_sources_and_cost(setup):
    api = setup(result("Llega en 5 a 7 días hábiles [1]."))

    status, body = api("soporte_fintech")

    assert status == 200
    assert body["text"] == "Llega en 5 a 7 días hábiles [1]."
    assert body["sources"] == [{"n": 1, "title": "Tarjetas — Reposición", "source": "tarjetas.md"}]
    assert body["prompt"] == {"id": "soporte_fintech", "version": 1}
    assert body["team_id"] == "soporte"
    assert body["steps"] == 1
    assert body["cost_usd"] == "0.0002"
    assert len(body["retrieved"]) == 2


def test_other_team_is_403(setup):
    api = setup(result("x"))
    assert api("soporte_fintech", claims=DEMO)[0] == 403


def test_unknown_agent_is_404(setup):
    api = setup(result("x"))
    assert api("no_existe")[0] == 404


def test_last_message_must_be_user(setup):
    api = setup(result("x"))
    body = {"messages": [{"role": "assistant", "content": "hola"}]}
    assert api("soporte_fintech", body=body)[0] == 400


def test_prompt_not_promoted_is_503(setup):
    api = setup(result("x"), promote=False)
    status, body = api("soporte_fintech")
    assert status == 503
    assert "Prompt del agente" in body["error"]


def test_retriever_factory_is_cached_per_index():
    """La factory real (no un reemplazo): en el primer deploy falló porque usaba
    functools.cache con un modelo de pydantic, que no es hasheable."""
    from agents.config import RetrievalConfig

    a = agents_app._retriever(RetrievalConfig(index="soporte-fintech", categories=["tarjetas"]))
    b = agents_app._retriever(RetrievalConfig(index="soporte-fintech", top_k=3))
    c = agents_app._retriever(RetrievalConfig(index="soporte-fintech", hybrid=False))
    assert a is b
    assert a is not c
