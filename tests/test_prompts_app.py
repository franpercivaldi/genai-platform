"""Tests de la API HTTP del registro de prompts."""

import json

import pytest

from prompts import app as prompts_app
from prompts.registry import PromptRegistry

SOPORTE = {"sub": "user-123", "username": "ana-soporte", "cognito:groups": "team-soporte"}
DEMO = {"sub": "user-456", "username": "beto-demo", "cognito:groups": "team-demo"}


def call(method, path, body=None, claims=SOPORTE, ctx=None):
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "requestId": "r1",
            "stage": "dev",
            "identity": {},
            "authorizer": {"claims": claims} if claims else {},
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }
    response = prompts_app.handler(event, ctx)
    return response["statusCode"], json.loads(response["body"])


@pytest.fixture
def api(monkeypatch, prompts_table, lambda_context):
    monkeypatch.setattr(prompts_app, "_registry", PromptRegistry(table=prompts_table))
    return lambda *args, **kwargs: call(*args, ctx=lambda_context, **kwargs)


def test_full_lifecycle(api):
    status, v1 = api("POST", "/v1/prompts/saludo/versions", {"template": "Hola {{nombre}}"})
    assert (status, v1["version"], v1["created"]) == (201, 1, True)
    assert v1["created_by"] == "ana-soporte"
    assert v1["team_id"] == "soporte"

    status, v1_again = api("POST", "/v1/prompts/saludo/versions", {"template": "Hola {{nombre}}"})
    assert (status, v1_again["created"]) == (200, False)

    api("POST", "/v1/prompts/saludo/versions", {"template": "Buenas, {{nombre}}"})
    status, alias = api("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 1})
    assert (status, alias["version"]) == (200, 1)
    api("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 2, "expected_version": 1})

    status, back = api("POST", "/v1/prompts/saludo/aliases/prod/rollback")
    assert (status, back["version"]) == (200, 1)

    status, info = api("GET", "/v1/prompts/saludo")
    assert status == 200
    assert info["latest_version"] == 2
    assert info["aliases"]["prod"]["version"] == 1
    assert "template" not in info["versions"][0]  # el resumen no trae el texto completo
    assert len(info["history"]) == 3

    status, v2 = api("GET", "/v1/prompts/saludo/versions/2")
    assert (status, v2["template"]) == (200, "Buenas, {{nombre}}")


def test_other_team_gets_404(api):
    api("POST", "/v1/prompts/saludo/versions", {"template": "Hola"})
    assert api("GET", "/v1/prompts/saludo", claims=DEMO)[0] == 404
    assert api("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 1}, claims=DEMO)[0] == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/v1/prompts/saludo/versions", {}),  # sin plantilla
        ("POST", "/v1/prompts/saludo/versions", {"template": "x", "model_policy": "gold"}),
        ("POST", "/v1/prompts/Saludo!/versions", {"template": "x"}),  # id inválido
        ("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 0}),
        ("GET", "/v1/prompts/saludo/versions/abc", None),
    ],
)
def test_bad_requests_are_400(api, method, path, body):
    api("POST", "/v1/prompts/saludo/versions", {"template": "Hola"})
    assert api(method, path, body)[0] == 400


def test_conflicts_are_409(api):
    api("POST", "/v1/prompts/saludo/versions", {"template": "Hola"})
    api("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 1})
    assert api("POST", "/v1/prompts/saludo/aliases/prod/rollback")[0] == 409
    stale = api("PUT", "/v1/prompts/saludo/aliases/prod", {"version": 1, "expected_version": 5})
    assert stale[0] == 409


def test_missing_prompt_is_404(api):
    assert api("GET", "/v1/prompts/no_existe")[0] == 404


def test_without_team_is_403(api):
    status, _ = api("POST", "/v1/prompts/saludo/versions", {"template": "Hola"}, claims=None)
    assert status == 403
