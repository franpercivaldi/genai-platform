"""Lambda del model gateway: POST /v1/chat.

El equipo NO viaja en el body: se deduce de la API key con la que API Gateway autenticó
el pedido (ver `gateway.teams`). Así un equipo no puede cargarle costos a otro.
"""

from __future__ import annotations

from typing import Literal

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, ForbiddenError
from pydantic import BaseModel, Field, ValidationError

from gateway.catalog import UnknownPolicyError, get_policy
from gateway.router import GatewayError, ModelRouter
from gateway.teams import TeamResolutionError, TeamResolver
from gateway.usage import UsageRecorder

logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()

_router: ModelRouter | None = None
_recorder: UsageRecorder | None = None
_teams: TeamResolver | None = None


def get_router() -> ModelRouter:
    global _router
    if _router is None:  # se crea una vez por contenedor Lambda (reutiliza conexiones)
        _router = ModelRouter()
    return _router


def get_recorder() -> UsageRecorder:
    global _recorder
    if _recorder is None:
        _recorder = UsageRecorder()
    return _recorder


def get_teams() -> TeamResolver:
    global _teams
    if _teams is None:  # el caché de key -> equipo vive mientras viva el contenedor
        _teams = TeamResolver()
    return _teams


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    # Campos desconocidos (p. ej. un `team_id` viejo en el body) se ignoran.
    agent_id: str = Field(min_length=1, max_length=64)
    policy: str = "standard"
    messages: list[ChatMessage] = Field(min_length=1)
    system: str | None = None
    max_tokens: int | None = Field(default=None, gt=0, le=32000)
    temperature: float | None = Field(default=None, ge=0, le=1)


@app.post("/v1/chat")
@tracer.capture_method
def chat():
    api_key_id = app.current_event.request_context.identity.api_key_id
    try:
        team_id = get_teams().team_for(api_key_id)
    except TeamResolutionError as exc:
        logger.warning("Pedido rechazado: sin equipo", reason=str(exc))
        raise ForbiddenError(str(exc)) from exc

    try:
        req = ChatRequest.model_validate(app.current_event.json_body or {})
    except ValidationError as exc:
        raise BadRequestError(exc.errors(include_url=False).__repr__()) from exc

    try:
        policy = get_policy(req.policy)
    except UnknownPolicyError as exc:
        raise BadRequestError(f"Política desconocida: {req.policy}") from exc

    logger.append_keys(team_id=team_id, agent_id=req.agent_id, policy=policy.name)
    messages = [{"role": m.role, "content": [{"text": m.content}]} for m in req.messages]

    try:
        result = get_router().converse(
            policy,
            messages,
            system=req.system,
            max_tokens=req.max_tokens,
            temperature=req.temperature,
        )
    except GatewayError as exc:
        logger.warning("Gateway sin respuesta", attempts=[a.__dict__ for a in exc.attempts])
        status = 400 if exc.error_code == "ValidationException" else 503
        return Response(
            status_code=status,
            content_type=content_types.APPLICATION_JSON,
            body={"error": str(exc), "attempts": [a.__dict__ for a in exc.attempts]},
        )

    get_recorder().record(
        team_id, req.agent_id, result, request_id=app.lambda_context.aws_request_id
    )
    logger.info(
        "Llamada completada",
        model_id=result.model_id,
        cost_usd=str(result.cost_usd),
        used_fallback=result.used_fallback,
    )

    return {
        "team_id": team_id,
        "agent_id": req.agent_id,
        "text": result.text,
        "model_id": result.model_id,
        "stop_reason": result.stop_reason,
        "usage": {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens},
        "cost_usd": str(result.cost_usd),
        "latency_ms": result.latency_ms,
        "used_fallback": result.used_fallback,
        "attempts": [a.__dict__ for a in result.attempts],
    }


@logger.inject_lambda_context(clear_state=True)
@tracer.capture_lambda_handler
def handler(event: dict, context) -> dict:
    return app.resolve(event, context)
