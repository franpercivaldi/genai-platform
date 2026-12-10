"""Resuelve a qué equipo pertenece una API key de API Gateway.

Cada equipo tiene su propia API key con el tag `team=<id>`. API Gateway valida la key
y le pasa a la Lambda solo su ID (`requestContext.identity.apiKeyId`); acá se lee el tag
para saber a quién atribuir el costo. Así un equipo no puede declararse otro en el body.
"""

from __future__ import annotations

import time

import boto3
from botocore.exceptions import ClientError

TEAM_TAG = "team"
CACHE_TTL_SECONDS = 300  # un cambio de tag tarda como máximo 5 min en verse


class TeamResolutionError(Exception):
    """La API key no existe o no tiene un equipo asignado."""


class TeamResolver:
    def __init__(self, apigateway_client=None, ttl_seconds: int = CACHE_TTL_SECONDS):
        self._client = apigateway_client or boto3.client("apigateway")
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[str, float]] = {}

    def team_for(self, api_key_id: str | None) -> str:
        if not api_key_id:
            raise TeamResolutionError("El pedido no trae API key")

        cached = self._cache.get(api_key_id)
        if cached and cached[1] > time.monotonic():
            return cached[0]

        try:
            key = self._client.get_api_key(apiKey=api_key_id, includeValue=False)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "NotFoundException":
                raise TeamResolutionError("API key desconocida") from exc
            raise

        team = (key.get("tags") or {}).get(TEAM_TAG)
        if not team or not key.get("enabled", False):
            raise TeamResolutionError("La API key no tiene un equipo asignado o está deshabilitada")

        self._cache[api_key_id] = (team, time.monotonic() + self._ttl)
        return team
