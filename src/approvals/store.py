"""Aprobaciones humanas de acciones sensibles (human-in-the-loop, ADR-005 / ADR-013).

Ciclo de vida (cada transición es una escritura CONDICIONAL: si dos personas deciden a la vez,
una gana y la otra recibe un conflicto; nada se aprueba ni se ejecuta dos veces):

    PENDING ──aprobar──▶ APPROVED ──ejecutar──▶ EXECUTED
       │                      └─────falla─────▶ FAILED
       ├──rechazar──▶ REJECTED
       └──vence (24 h)──▶ EXPIRED

Reglas:
- Solo el equipo dueño ve y decide sus aprobaciones (otros equipos: 404).
- **Cuatro ojos**: quien pidió la acción (a través del agente) no puede aprobarla.
- Nada se borra: el registro completo (quién pidió, qué, quién decidió, cuándo, resultado)
  es la auditoría.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

DECISION_WINDOW = timedelta(hours=24)


class ApprovalError(Exception):
    pass


class ApprovalNotFoundError(ApprovalError):
    pass


class ApprovalConflictError(ApprovalError):
    """La aprobación ya no está en el estado esperado (otro la decidió, venció, etc.)."""


class SelfApprovalError(ApprovalError):
    """Cuatro ojos: no se puede aprobar una acción pedida por uno mismo."""


def _now() -> datetime:
    return datetime.now(UTC)


class ApprovalStore:
    def __init__(self, table=None):
        self._table = table or boto3.resource("dynamodb").Table(os.environ["APPROVALS_TABLE"])

    def create(
        self,
        *,
        team_id: str,
        agent_id: str,
        tool: str,
        params: dict[str, Any],
        requested_by: str,
        requested_by_sub: str,
        context: str,
        request_id: str,
    ) -> dict[str, Any]:
        now = _now()
        item = {
            "pk": f"apr_{uuid.uuid4().hex[:12]}",
            "status": "PENDING",
            "created_at": now.isoformat(),
            "decide_before": (now + DECISION_WINDOW).isoformat(),
            "team_id": team_id,
            "agent_id": agent_id,
            "tool": tool,
            # DynamoDB no acepta float: lo que venga del modelo se normaliza a Decimal.
            "params": json.loads(json.dumps(params), parse_float=Decimal),
            "requested_by": requested_by,
            "requested_by_sub": requested_by_sub,
            "context": context[:1000],  # la consulta que originó el pedido, para quien decide
            "request_id": request_id,
        }
        self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        return _public(item)

    def _get_raw(self, approval_id: str, team_id: str) -> dict[str, Any]:
        """Item completo (incluye `requested_by_sub`, que se necesita para los cuatro ojos)."""
        item = self._table.get_item(Key={"pk": approval_id}, ConsistentRead=True).get("Item")
        if not item or item["team_id"] != team_id:
            raise ApprovalNotFoundError(f"No existe la aprobación {approval_id}")
        return item

    def get(self, approval_id: str, team_id: str) -> dict[str, Any]:
        return _public(self._get_raw(approval_id, team_id))

    def list(self, team_id: str, status: str = "PENDING", limit: int = 50) -> list[dict[str, Any]]:
        response = self._table.query(
            IndexName="by-status",
            KeyConditionExpression=Key("status").eq(status),
            FilterExpression=Attr("team_id").eq(team_id),
            ScanIndexForward=False,  # las más nuevas primero
            Limit=limit,
        )
        return [_public(i) for i in response["Items"]]

    def decide(
        self,
        approval_id: str,
        *,
        team_id: str,
        approve: bool,
        decided_by: str,
        decided_by_sub: str,
        comment: str | None = None,
    ) -> dict[str, Any]:
        item = self._get_raw(approval_id, team_id)
        if item["status"] != "PENDING":
            raise ApprovalConflictError(f"La aprobación ya está en estado {item['status']}")
        if item["requested_by_sub"] == decided_by_sub:
            raise SelfApprovalError("No podés decidir una acción que pediste vos (cuatro ojos)")
        now = _now()
        if now.isoformat() > item["decide_before"]:
            self._transition(approval_id, "PENDING", "EXPIRED", {"expired_at": now.isoformat()})
            raise ApprovalConflictError("La aprobación venció sin decisión")
        return self._transition(
            approval_id,
            "PENDING",
            "APPROVED" if approve else "REJECTED",
            {"decided_by": decided_by, "decided_at": now.isoformat(), "comment": comment},
        )

    def record_execution(
        self, approval_id: str, *, result: dict | None = None, error: str | None = None
    ) -> dict[str, Any]:
        status = "FAILED" if error else "EXECUTED"
        fields = {"executed_at": _now().isoformat(), "result": result, "error": error}
        return self._transition(approval_id, "APPROVED", status, fields)

    def _transition(
        self, approval_id: str, expected: str, new: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        names = {"#status": "status"}
        values: dict[str, Any] = {":expected": expected, ":new": new}
        sets = ["#status = :new"]
        for i, (key, value) in enumerate(fields.items()):
            names[f"#f{i}"] = key
            values[f":v{i}"] = value
            sets.append(f"#f{i} = :v{i}")
        try:
            response = self._table.update_item(
                Key={"pk": approval_id},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="#status = :expected",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise ApprovalConflictError(
                f"La aprobación ya no está en estado {expected} (¿otra persona la decidió?)"
            ) from exc
        return _public(response["Attributes"])


def _public(item: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k not in ("pk", "requested_by_sub")}
    return {"id": item["pk"], **out}
