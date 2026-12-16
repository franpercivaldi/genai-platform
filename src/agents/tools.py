"""Tools que los agentes pueden pedir (todas MOCK: datos sintéticos de "Banco Demo").

Cada tool declara si es `sensitive`. El runtime NUNCA ejecuta una tool sensible por pedido
del modelo: un modelo puede equivocarse o ser manipulado (prompt injection), así que las
acciones con efecto real (bloquear una tarjeta, abrir un reclamo) necesitan aprobación humana.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CLIENT_ID_RE = re.compile(r"^C\d{6}$")


class ToolInputError(ValueError):
    """Entrada inválida: se le devuelve al modelo como error para que corrija."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]
    sensitive: bool = False

    def spec(self) -> dict[str, Any]:
        """Formato `toolSpec` de la Converse API (igual para Claude y Nova)."""
        return {
            "toolSpec": {
                "name": self.name,
                "description": self.description,
                "inputSchema": {"json": self.input_schema},
            }
        }


def _client_id(params: dict[str, Any]) -> str:
    client_id = str(params.get("cliente_id", "")).strip().upper()
    if not CLIENT_ID_RE.match(client_id):
        raise ToolInputError("cliente_id inválido: tiene que ser 'C' seguido de 6 dígitos")
    return client_id


def _seed(client_id: str) -> int:
    return int(hashlib.sha256(client_id.encode()).hexdigest()[:8], 16)


def consultar_saldo(params: dict[str, Any]) -> dict[str, Any]:
    """Saldos sintéticos y deterministas (el mismo cliente siempre da lo mismo)."""
    client_id = _client_id(params)
    seed = _seed(client_id)
    return {
        "cliente_id": client_id,
        "cuentas": [
            {
                "tipo": "Caja de ahorro en pesos",
                "cbu": f"****{seed % 10000:04d}",  # nunca completo (ver políticas de seguridad)
                "saldo": round((seed % 5_000_000) / 10, 2),
                "moneda": "ARS",
            },
            {
                "tipo": "Caja de ahorro en dólares",
                "cbu": f"****{(seed // 7) % 10000:04d}",
                "saldo": round((seed % 300_000) / 100, 2),
                "moneda": "USD",
            },
        ],
        "datos_sinteticos": True,
    }


def bloquear_tarjeta(params: dict[str, Any]) -> dict[str, Any]:
    client_id = _client_id(params)
    last4 = str(params.get("ultimos_4", ""))
    if not re.fullmatch(r"\d{4}", last4):
        raise ToolInputError("ultimos_4 tiene que ser 4 dígitos")
    return {"cliente_id": client_id, "tarjeta": f"****{last4}", "estado": "BLOQUEADA"}


def abrir_reclamo(params: dict[str, Any]) -> dict[str, Any]:
    client_id = _client_id(params)
    motivo = str(params.get("motivo", "")).strip()
    if len(motivo) < 10:
        raise ToolInputError("Describí el motivo del reclamo (al menos 10 caracteres)")
    return {
        "cliente_id": client_id,
        "numero": f"REC-2026-{_seed(client_id + motivo) % 1_000_000:06d}",
        "estado": "ABIERTO",
    }


_CLIENT = {
    "type": "string",
    "description": "ID de cliente de Banco Demo: 'C' seguido de 6 dígitos, p. ej. C123456",
}

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            name="consultar_saldo",
            description=(
                "Devuelve las cuentas y saldos de un cliente de Banco Demo. Solo lectura. "
                "Usala cuando pregunten por saldos o cuentas de un cliente identificado."
            ),
            input_schema={
                "type": "object",
                "properties": {"cliente_id": _CLIENT},
                "required": ["cliente_id"],
            },
            handler=consultar_saldo,
        ),
        Tool(
            name="bloquear_tarjeta",
            description="Bloquea DEFINITIVAMENTE una tarjeta del cliente (pérdida o robo).",
            input_schema={
                "type": "object",
                "properties": {
                    "cliente_id": _CLIENT,
                    "ultimos_4": {"type": "string", "description": "Últimos 4 dígitos"},
                },
                "required": ["cliente_id", "ultimos_4"],
            },
            handler=bloquear_tarjeta,
            sensitive=True,
        ),
        Tool(
            name="abrir_reclamo",
            description="Abre un reclamo formal a nombre del cliente.",
            input_schema={
                "type": "object",
                "properties": {
                    "cliente_id": _CLIENT,
                    "motivo": {"type": "string", "description": "Descripción del problema"},
                },
                "required": ["cliente_id", "motivo"],
            },
            handler=abrir_reclamo,
            sensitive=True,
        ),
    )
}
