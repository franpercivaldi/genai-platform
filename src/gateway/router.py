"""Router de modelos: llama a Bedrock con la Converse API y aplica fallback.

Converse API = una sola forma de request/response para todos los proveedores
(Claude, Nova, etc.), así el fallback entre proveedores no necesita adaptadores.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

from gateway.catalog import ModelPolicy, estimate_cost, load_models

# Errores transitorios o de capacidad: tiene sentido probar con el siguiente modelo.
FALLBACK_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelNotReadyException",
        "ModelTimeoutException",
        "InternalServerException",
        "ModelErrorException",
    }
)

# Reintentos de botocore acotados: el fallback ya es nuestra estrategia de resiliencia,
# y reintentos largos * N modelos dispararían la latencia.
BEDROCK_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=60,
    retries={"max_attempts": 2, "mode": "standard"},
)


@dataclass
class Attempt:
    model_id: str
    ok: bool
    error_code: str | None = None
    latency_ms: int = 0


@dataclass
class GatewayResult:
    model_id: str
    text: str
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    latency_ms: int
    attempts: list[Attempt] = field(default_factory=list)
    raw_output: dict[str, Any] = field(default_factory=dict)
    # Evaluación del guardrail (solo si se pidió con trace). OJO: contiene los valores
    # originales de PII detectados: no loguearlo ni devolverlo tal cual.
    guardrail_trace: dict[str, Any] | None = None

    @property
    def used_fallback(self) -> bool:
        return len(self.attempts) > 1


class GatewayError(Exception):
    """Ningún modelo de la política pudo responder (o el error no admite fallback)."""

    def __init__(self, message: str, attempts: list[Attempt], error_code: str | None = None):
        super().__init__(message)
        self.attempts = attempts
        self.error_code = error_code


class ModelRouter:
    def __init__(self, bedrock_client=None):
        self._client = bedrock_client or boto3.client(
            "bedrock-runtime", config=BEDROCK_CLIENT_CONFIG
        )
        self._models = load_models()

    def converse(
        self,
        policy: ModelPolicy,
        messages: list[dict[str, Any]],
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_config: dict[str, Any] | None = None,
        guardrail_config: dict[str, Any] | None = None,
    ) -> GatewayResult:
        attempts: list[Attempt] = []
        for model_id in policy.models:
            request = self._build_request(
                model_id,
                messages,
                system,
                max_tokens or policy.max_tokens,
                temperature,
                tool_config,
                guardrail_config,
            )
            started = time.perf_counter()
            try:
                response = self._client.converse(**request)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "Unknown")
                attempts.append(
                    Attempt(model_id, ok=False, error_code=code, latency_ms=_elapsed_ms(started))
                )
                if code in FALLBACK_ERROR_CODES:
                    continue
                raise GatewayError(
                    f"Error no recuperable en {model_id}: {code}", attempts, code
                ) from exc
            except (ConnectTimeoutError, ReadTimeoutError):
                attempts.append(
                    Attempt(
                        model_id, ok=False, error_code="Timeout", latency_ms=_elapsed_ms(started)
                    )
                )
                continue

            latency_ms = _elapsed_ms(started)
            attempts.append(Attempt(model_id, ok=True, latency_ms=latency_ms))
            usage = response.get("usage", {})
            input_tokens = usage.get("inputTokens", 0)
            output_tokens = usage.get("outputTokens", 0)
            return GatewayResult(
                model_id=model_id,
                text=_extract_text(response),
                stop_reason=response.get("stopReason", "unknown"),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=estimate_cost(model_id, input_tokens, output_tokens),
                latency_ms=latency_ms,
                attempts=attempts,
                raw_output=response.get("output", {}),
                guardrail_trace=response.get("trace", {}).get("guardrail"),
            )

        raise GatewayError(f"Todos los modelos de la política '{policy.name}' fallaron", attempts)

    def _build_request(
        self, model_id, messages, system, max_tokens, temperature, tool_config, guardrail_config
    ) -> dict[str, Any]:
        inference_config: dict[str, Any] = {"maxTokens": max_tokens}
        # Los Claude de generación 5 rechazan parámetros de muestreo (400):
        # solo se envía temperature a los modelos que la aceptan.
        if temperature is not None and self._models[model_id].supports_temperature:
            inference_config["temperature"] = temperature

        request: dict[str, Any] = {
            "modelId": model_id,
            "messages": messages,
            "inferenceConfig": inference_config,
        }
        if system:
            request["system"] = [{"text": system}]
        if tool_config:
            request["toolConfig"] = tool_config
        if guardrail_config:
            request["guardrailConfig"] = guardrail_config
        return request


def _extract_text(response: dict[str, Any]) -> str:
    """Concatena solo los bloques de texto (ignora razonamiento y tool use)."""
    content = response.get("output", {}).get("message", {}).get("content", [])
    return "".join(block["text"] for block in content if "text" in block)


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
