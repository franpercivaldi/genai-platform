"""Identidad del que llama: usuario y equipo, a partir de los claims del JWT.

La firma, el vencimiento, el emisor y el scope del token ya los validó el autorizador de
Cognito en API Gateway (si fallan, la Lambda ni se invoca). Acá solo se aplica la regla de
negocio: el usuario tiene que pertenecer a exactamente UN grupo de equipo (`team-<id>`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

TEAM_GROUP_PREFIX = "team-"


class TeamResolutionError(Exception):
    """El token es válido pero no permite atribuir el pedido a un único equipo."""


@dataclass(frozen=True)
class Caller:
    team_id: str
    user_id: str  # claim `sub`: ID estable del usuario en Cognito
    username: str


def parse_groups(raw) -> list[str]:
    """`cognito:groups` llega como lista en el JWT, pero API Gateway (REST) lo aplana a texto.

    Formatos posibles según cómo pase por API Gateway: ["a", "b"], "a,b", "[a b]", '["a","b"]'.
    """
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(g).strip() for g in raw if str(g).strip()]
    text = str(raw).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(g).strip() for g in parsed if str(g).strip()]
        except json.JSONDecodeError:
            text = text[1:-1]
    return [g for g in text.replace(",", " ").split() if g]


def caller_from_claims(claims: dict | None) -> Caller:
    if not claims or not claims.get("sub"):
        raise TeamResolutionError("El pedido no trae una identidad válida")

    teams = [
        g.removeprefix(TEAM_GROUP_PREFIX)
        for g in parse_groups(claims.get("cognito:groups"))
        if g.startswith(TEAM_GROUP_PREFIX) and len(g) > len(TEAM_GROUP_PREFIX)
    ]
    if len(teams) != 1:
        raise TeamResolutionError(
            "El usuario tiene que pertenecer a exactamente un equipo "
            f"(grupos team-*); tiene {len(teams)}"
        )

    return Caller(
        team_id=teams[0],
        user_id=claims["sub"],
        username=claims.get("username") or claims.get("cognito:username") or claims["sub"],
    )
