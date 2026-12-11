"""Registro de uso y costo por equipo / agente.

Dos destinos con propósitos distintos:
- DynamoDB: un registro por llamada (auditoría, detalle, reportes por equipo).
- CloudWatch (métricas EMF): agregados para dashboards y alarmas, sin consultas.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime

import boto3
from aws_lambda_powertools.metrics import MetricUnit, single_metric

from gateway.router import GatewayResult

RETENTION_DAYS = 90


class UsageRecorder:
    def __init__(self, table=None, namespace: str | None = None):
        self._table = table or boto3.resource("dynamodb").Table(os.environ["USAGE_TABLE"])
        self._namespace = namespace or os.environ.get(
            "POWERTOOLS_METRICS_NAMESPACE", "GenAIPlatform"
        )

    def record(
        self,
        team_id: str,
        agent_id: str,
        result: GatewayResult,
        request_id: str | None = None,
        user_id: str | None = None,
        prompt: dict | None = None,
    ) -> dict:
        now = datetime.now(UTC)
        item = {
            # PK por equipo+agente: "¿cuánto gastó el agente X del equipo Y este mes?"
            # es una Query sobre una sola partición, ordenada por fecha (SK).
            "pk": f"TEAM#{team_id}#AGENT#{agent_id}",
            "sk": f"{now.isoformat()}#{request_id or uuid.uuid4().hex[:8]}",
            "team_id": team_id,
            "agent_id": agent_id,
            # Quién hizo la llamada (claim `sub` del JWT). No va como dimensión de métrica:
            # un valor por usuario dispararía la cantidad de métricas (y su costo).
            "user_id": user_id,
            # Qué versión de prompt se usó (None si se mandó `system` a mano): permite cruzar
            # costo y calidad por versión, y saber qué cambió cuando algo empeora.
            "prompt_id": prompt["id"] if prompt else None,
            "prompt_version": prompt["version"] if prompt else None,
            "model_id": result.model_id,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": result.cost_usd,
            "latency_ms": result.latency_ms,
            "used_fallback": result.used_fallback,
            "attempts": [a.model_id for a in result.attempts],
            "stop_reason": result.stop_reason,
            # TTL: DynamoDB borra el registro solo después de RETENTION_DAYS (gratis).
            "expires_at": int(time.time()) + RETENTION_DAYS * 86400,
        }
        self._table.put_item(Item=item)
        self._emit_metrics(team_id, agent_id, result)
        return item

    def _emit_metrics(self, team_id: str, agent_id: str, result: GatewayResult) -> None:
        dims = {"Team": team_id, "Agent": agent_id, "Model": result.model_id}
        values = [
            ("CostUSD", float(result.cost_usd), MetricUnit.Count),
            ("InputTokens", result.input_tokens, MetricUnit.Count),
            ("OutputTokens", result.output_tokens, MetricUnit.Count),
            ("LatencyMs", result.latency_ms, MetricUnit.Milliseconds),
            ("Fallback", 1 if result.used_fallback else 0, MetricUnit.Count),
        ]
        for name, value, unit in values:
            with single_metric(
                name=name, unit=unit, value=value, namespace=self._namespace
            ) as metric:
                for key, dim_value in dims.items():
                    metric.add_dimension(name=key, value=dim_value)
