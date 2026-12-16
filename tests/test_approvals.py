"""Tests de aprobaciones humanas: store (estados, cuatro ojos) y API (decidir → ejecutar)."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from approvals import app as approvals_app
from approvals import store as store_module
from approvals.store import (
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalStore,
    SelfApprovalError,
)

REQUEST = {
    "team_id": "soporte",
    "agent_id": "soporte_fintech",
    "tool": "bloquear_tarjeta",
    "params": {"cliente_id": "C482913", "ultimos_4": "4321"},
    "requested_by": "ana-soporte",
    "requested_by_sub": "sub-ana",
    "context": "Bloqueá la tarjeta, la robaron",
    "request_id": "req-1",
}
SUPERVISOR = {"decided_by": "sol-supervisora", "decided_by_sub": "sub-sol"}


@pytest.fixture
def store(approvals_table):
    return ApprovalStore(table=approvals_table)


def test_create_is_pending_and_hides_requester_sub(store):
    item = store.create(**REQUEST)

    assert item["id"].startswith("apr_")
    assert item["status"] == "PENDING"
    assert "requested_by_sub" not in item  # el ID interno del usuario no se expone
    assert item["decide_before"] > item["created_at"]


def test_list_only_shows_own_team(store):
    store.create(**REQUEST)
    store.create(**{**REQUEST, "team_id": "demo"})

    assert len(store.list("soporte")) == 1
    assert store.list("soporte", "APPROVED") == []


def test_other_team_cannot_see_or_decide(store):
    item = store.create(**REQUEST)
    with pytest.raises(ApprovalNotFoundError):
        store.get(item["id"], "demo")
    with pytest.raises(ApprovalNotFoundError):
        store.decide(item["id"], team_id="demo", approve=True, **SUPERVISOR)


def test_four_eyes_requester_cannot_approve(store):
    item = store.create(**REQUEST)
    with pytest.raises(SelfApprovalError):
        store.decide(
            item["id"],
            team_id="soporte",
            approve=True,
            decided_by="ana-soporte",
            decided_by_sub="sub-ana",
        )
    assert store.get(item["id"], "soporte")["status"] == "PENDING"


def test_approve_then_execute(store):
    item = store.create(**REQUEST)

    approved = store.decide(item["id"], team_id="soporte", approve=True, comment="ok", **SUPERVISOR)
    executed = store.record_execution(item["id"], result={"estado": "BLOQUEADA"})

    assert approved["status"] == "APPROVED"
    assert approved["decided_by"] == "sol-supervisora"
    assert executed["status"] == "EXECUTED"
    assert executed["result"] == {"estado": "BLOQUEADA"}


def test_cannot_decide_twice(store):
    item = store.create(**REQUEST)
    store.decide(item["id"], team_id="soporte", approve=False, **SUPERVISOR)
    with pytest.raises(ApprovalConflictError):
        store.decide(item["id"], team_id="soporte", approve=True, **SUPERVISOR)


def test_cannot_execute_twice(store):
    item = store.create(**REQUEST)
    store.decide(item["id"], team_id="soporte", approve=True, **SUPERVISOR)
    store.record_execution(item["id"], result={})
    with pytest.raises(ApprovalConflictError):
        store.record_execution(item["id"], result={})


def test_concurrent_decision_loses_with_conflict(store, monkeypatch):
    """Dos supervisores deciden a la vez: el que llega segundo choca con la condición."""
    item = store.create(**REQUEST)
    original_get = store._get_raw

    def stale_get(approval_id, team_id):
        snapshot = original_get(approval_id, team_id)  # lee PENDING...
        store._transition(approval_id, "PENDING", "REJECTED", {})  # ...otro decide antes
        return snapshot

    monkeypatch.setattr(store, "_get_raw", stale_get)
    with pytest.raises(ApprovalConflictError):
        store.decide(item["id"], team_id="soporte", approve=True, **SUPERVISOR)


def test_expired_approval_cannot_be_approved(store, monkeypatch):
    item = store.create(**REQUEST)
    later = datetime.now(UTC) + timedelta(hours=25)
    monkeypatch.setattr(store_module, "_now", lambda: later)

    with pytest.raises(ApprovalConflictError, match="venció"):
        store.decide(item["id"], team_id="soporte", approve=True, **SUPERVISOR)
    assert store.get(item["id"], "soporte")["status"] == "EXPIRED"


def test_float_params_are_stored(store):
    item = store.create(**{**REQUEST, "params": {"monto": 10.5}})
    assert store.get(item["id"], "soporte")["params"]["monto"] == pytest.approx(10.5)


# ---------- API ----------

ANA = {"sub": "sub-ana", "username": "ana-soporte", "cognito:groups": "team-soporte"}
SOL = {"sub": "sub-sol", "username": "sol-supervisora", "cognito:groups": "team-soporte"}
BETO = {"sub": "sub-beto", "username": "beto-demo", "cognito:groups": "team-demo"}


@pytest.fixture
def api(monkeypatch, store, lambda_context):
    monkeypatch.setattr(approvals_app, "_store", store)

    def call(method, path, body=None, claims=SOL, query=None):
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "headers": {"Content-Type": "application/json"},
            "queryStringParameters": query,
            "requestContext": {
                "requestId": "r1",
                "stage": "dev",
                "identity": {},
                "authorizer": {"claims": claims},
            },
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        }
        response = approvals_app.handler(event, lambda_context)
        return response["statusCode"], json.loads(response["body"])

    return call


def test_api_approve_executes_the_tool(api, store):
    item = store.create(**REQUEST)

    status, pending = api("GET", "/v1/approvals")
    assert status == 200
    assert [a["id"] for a in pending["approvals"]] == [item["id"]]

    status, body = api("POST", f"/v1/approvals/{item['id']}/decision", {"decision": "approve"})
    assert status == 200
    assert body["status"] == "EXECUTED"
    assert body["result"] == {"cliente_id": "C482913", "tarjeta": "****4321", "estado": "BLOQUEADA"}
    assert api("GET", "/v1/approvals")[1]["approvals"] == []


def test_api_reject_does_not_execute(api, store):
    item = store.create(**REQUEST)
    status, body = api(
        "POST", f"/v1/approvals/{item['id']}/decision", {"decision": "reject", "comment": "no"}
    )
    assert (status, body["status"], body.get("result")) == (200, "REJECTED", None)


def test_api_status_codes(api, store):
    item = store.create(**REQUEST)
    path = f"/v1/approvals/{item['id']}/decision"
    assert api("POST", path, {"decision": "approve"}, claims=ANA)[0] == 403  # cuatro ojos
    assert api("POST", path, {"decision": "approve"}, claims=BETO)[0] == 404  # otro equipo
    assert api("POST", path, {"decision": "maybe"})[0] == 400
    assert api("POST", path, {"decision": "reject"})[0] == 200
    assert api("POST", path, {"decision": "approve"})[0] == 409  # ya decidida
    assert api("GET", "/v1/approvals", query={"status": "nada"})[0] == 400
    assert api("GET", "/v1/approvals", query={"status": "rejected"})[1]["approvals"][0]["id"]


def test_api_failed_execution_is_recorded(api, store):
    item = store.create(**{**REQUEST, "params": {"cliente_id": "C482913", "ultimos_4": "12"}})
    status, body = api("POST", f"/v1/approvals/{item['id']}/decision", {"decision": "approve"})
    assert (status, body["status"]) == (200, "FAILED")
    assert "ultimos_4" in body["error"]
