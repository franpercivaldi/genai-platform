"""Lambda de aprobaciones: /v1/approvals (human-in-the-loop, ADR-013).

    GET  /v1/approvals?status=PENDING          las del equipo del token (por defecto: pendientes)
    GET  /v1/approvals/{approval_id}           detalle (qué pidió el agente, para quién, por qué)
    POST /v1/approvals/{approval_id}/decision  {"decision": "approve"|"reject", "comment": "..."}

Al aprobar, se ejecuta la acción (la tool) y queda registrado el resultado. La ejecución la hace
esta Lambda, no el agente: el modelo nunca tiene en sus manos la acción sensible.
"""

from __future__ import annotations

from typing import Literal

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import ForbiddenError
from pydantic import BaseModel, Field, ValidationError

from agents.tools import TOOLS, ToolInputError
from approvals.store import (
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalStore,
    SelfApprovalError,
)
from gateway.teams import Caller, TeamResolutionError, caller_from_claims

logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()

STATUSES = {"PENDING", "APPROVED", "REJECTED", "EXECUTED", "FAILED", "EXPIRED"}
_store: ApprovalStore | None = None


def get_store() -> ApprovalStore:
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=500)


def _error(status: int, message: str) -> Response:
    return Response(
        status_code=status, content_type=content_types.APPLICATION_JSON, body={"error": message}
    )


@app.exception_handler(ValidationError)
def _on_validation(exc: ValidationError):
    return _error(400, str(exc.errors(include_url=False)))


@app.exception_handler(ApprovalNotFoundError)
def _on_not_found(exc: ApprovalNotFoundError):
    return _error(404, str(exc))


@app.exception_handler(ApprovalConflictError)
def _on_conflict(exc: ApprovalConflictError):
    return _error(409, str(exc))


@app.exception_handler(SelfApprovalError)
def _on_self(exc: SelfApprovalError):
    return _error(403, str(exc))


def _caller() -> Caller:
    try:
        caller = caller_from_claims(app.current_event.request_context.authorizer.claims)
    except TeamResolutionError as exc:
        raise ForbiddenError(str(exc)) from exc
    logger.append_keys(team_id=caller.team_id, user=caller.username)
    return caller


@app.get("/v1/approvals")
@tracer.capture_method
def list_approvals():
    status = (app.current_event.get_query_string_value("status") or "PENDING").upper()
    if status not in STATUSES:
        return _error(400, f"status inválido: {status}")
    return {"approvals": get_store().list(_caller().team_id, status)}


@app.get("/v1/approvals/<approval_id>")
@tracer.capture_method
def get_approval(approval_id: str):
    return get_store().get(approval_id, _caller().team_id)


@app.post("/v1/approvals/<approval_id>/decision")
@tracer.capture_method
def decide(approval_id: str):
    caller = _caller()
    req = DecisionRequest.model_validate(app.current_event.json_body or {})
    store = get_store()
    decided = store.decide(
        approval_id,
        team_id=caller.team_id,
        approve=req.decision == "approve",
        decided_by=caller.username,
        decided_by_sub=caller.user_id,
        comment=req.comment,
    )
    logger.info("Aprobación decidida", approval_id=approval_id, status=decided["status"])
    if decided["status"] != "APPROVED":
        return decided

    # Recién ahora, con la aprobación registrada, se ejecuta la acción.
    tool = TOOLS[decided["tool"]]
    try:
        result = tool.handler(decided["params"])
    except ToolInputError as exc:
        return store.record_execution(approval_id, error=str(exc))
    executed = store.record_execution(approval_id, result=result)
    logger.info("Acción ejecutada", approval_id=approval_id, tool=tool.name)
    return executed


@logger.inject_lambda_context(clear_state=True)
@tracer.capture_lambda_handler
def handler(event: dict, context) -> dict:
    return app.resolve(event, context)
