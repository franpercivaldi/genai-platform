"""Lambda del model gateway: POST /v1/chat.

Autenticación: JWT de Cognito validado por API Gateway (ADR-010). El equipo y el usuario
salen de los claims del token (ver `gateway.teams`), nunca del body: así nadie puede
cargarle costos a otro equipo y cada llamada queda atribuida a una persona.

Prompts versionados (ADR-011): en lugar de mandar `system` a mano, el cliente puede pedir
`prompt: "id@prod"` + `variables`; el gateway resuelve el alias a una versión concreta, arma
el system prompt y registra qué versión se usó en cada llamada.
"""

from __future__ import annotations

from typing import Literal

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
)
from pydantic import BaseModel, Field, ValidationError

from gateway.catalog import UnknownPolicyError, get_policy
from gateway.router import GatewayError, ModelRouter
from gateway.teams import TeamResolutionError, caller_from_claims
from gateway.usage import UsageRecorder
from prompts.registry import PromptError, PromptNotFoundError, PromptRegistry, render

logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()

_router: ModelRouter | None = None
_recorder: UsageRecorder | None = None
_prompts: PromptRegistry | None = None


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


def get_prompts() -> PromptRegistry:
    global _prompts
    if _prompts is None:
        _prompts = PromptRegistry()
    return _prompts


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    # Campos desconocidos (p. ej. un `team_id` viejo en el body) se ignoran.
    agent_id: str = Field(min_length=1, max_length=64)
    # Sin política explícita: la sugerida por el prompt, y si no hay, "standard".
    policy: str | None = None
    messages: list[ChatMessage] = Field(min_length=1)
    system: str | None = None
    prompt: str | None = Field(default=None, max_length=100)  # "id", "id@alias" o "id@3"
    variables: dict[str, str] = Field(default_factory=dict)
    max_tokens: int | None = Field(default=None, gt=0, le=32000)
    temperature: float | None = Field(default=None, ge=0, le=1)


@app.post("/v1/chat")
@tracer.capture_method
def chat():
    claims = app.current_event.request_context.authorizer.claims
    try:
        caller = caller_from_claims(claims)
    except TeamResolutionError as exc:
        logger.warning("Pedido rechazado: sin equipo", reason=str(exc))
        raise ForbiddenError(str(exc)) from exc

    try:
        req = ChatRequest.model_validate(app.current_event.json_body or {})
    except ValidationError as exc:
        raise BadRequestError(exc.errors(include_url=False).__repr__()) from exc

    system, prompt_version = req.system, None
    if req.prompt:
        if req.system:
            raise BadRequestError("Usá `prompt` o `system`, no los dos")
        try:
            prompt_version = get_prompts().resolve(req.prompt, caller.team_id)
            system = render(prompt_version["template"], req.variables)
        except PromptNotFoundError as exc:
            raise NotFoundError(str(exc)) from exc
        except PromptError as exc:
            raise BadRequestError(str(exc)) from exc
    elif req.variables:
        raise BadRequestError("`variables` solo se usa junto con `prompt`")

    policy_name = req.policy or (prompt_version or {}).get("model_policy") or "standard"
    try:
        policy = get_policy(policy_name)
    except UnknownPolicyError as exc:
        raise BadRequestError(f"Política desconocida: {policy_name}") from exc
    prompt_info = (
        {"id": prompt_version["prompt_id"], "version": prompt_version["version"]}
        if prompt_version
        else None
    )

    logger.append_keys(
        team_id=caller.team_id,
        user=caller.username,
        agent_id=req.agent_id,
        policy=policy.name,
        prompt=prompt_info,
    )
    messages = [{"role": m.role, "content": [{"text": m.content}]} for m in req.messages]

    try:
        result = get_router().converse(
            policy,
            messages,
            system=system,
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
        caller.team_id,
        req.agent_id,
        result,
        request_id=app.lambda_context.aws_request_id,
        user_id=caller.user_id,
        prompt=prompt_info,
    )
    logger.info(
        "Llamada completada",
        model_id=result.model_id,
        cost_usd=str(result.cost_usd),
        used_fallback=result.used_fallback,
    )

    return {
        "team_id": caller.team_id,
        "user": caller.username,
        "agent_id": req.agent_id,
        "prompt": prompt_info,
        "policy": policy.name,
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
