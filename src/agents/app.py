"""Lambda de agentes: POST /v1/agents/{agent_id}/invoke (ADR-012).

Body: {"messages": [{"role": "user", "content": "..."}]} (historial opcional; el último mensaje
tiene que ser del usuario). El equipo y el usuario salen del JWT (ADR-010); solo el equipo dueño
del agente puede invocarlo.
"""

from __future__ import annotations

import time
from typing import Literal

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import ForbiddenError
from pydantic import BaseModel, Field, ValidationError, field_validator

from agents.config import RetrievalConfig, UnknownAgentError, load_agent
from agents.guardrails import guardrail_config_from_env
from agents.knowledge import Embedder, Retriever, VectorIndex
from agents.runtime import AgentRuntime
from approvals.store import ApprovalStore
from gateway.router import GatewayError, ModelRouter
from gateway.teams import TeamResolutionError, caller_from_claims
from gateway.usage import UsageRecorder
from prompts.registry import PromptError, PromptNotFoundError, PromptRegistry

logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()

_runtime: AgentRuntime | None = None
_retrievers: dict[tuple[str, bool], Retriever] = {}


def _retriever(retrieval: RetrievalConfig) -> Retriever:
    """Un Retriever por índice, reutilizado entre pedidos del mismo contenedor.

    (No sirve `functools.cache` acá: la config es un modelo de pydantic, que no es hasheable.)
    """
    key = (retrieval.index, retrieval.hybrid)
    if key not in _retrievers:
        _retrievers[key] = Retriever(
            VectorIndex(retrieval.index), Embedder(), hybrid=retrieval.hybrid
        )
    return _retrievers[key]


def get_runtime() -> AgentRuntime:
    global _runtime
    if _runtime is None:  # una vez por contenedor: reutiliza clientes y conexiones
        _runtime = AgentRuntime(
            ModelRouter(),
            UsageRecorder(),
            PromptRegistry(),
            _retriever,
            approvals=ApprovalStore(),
            guardrail=guardrail_config_from_env(),
        )
    return _runtime


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class InvokeRequest(BaseModel):
    messages: list[Message] = Field(min_length=1, max_length=20)

    @field_validator("messages")
    @classmethod
    def _last_is_user(cls, messages: list[Message]) -> list[Message]:
        if messages[-1].role != "user":
            raise ValueError("El último mensaje tiene que ser del usuario")
        return messages


def _error(status: int, message: str, **extra) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body={"error": message, **extra},
    )


@app.exception_handler(ValidationError)
def _on_validation(exc: ValidationError):
    return _error(400, str(exc.errors(include_url=False)))


@app.exception_handler(UnknownAgentError)
def _on_unknown(exc: UnknownAgentError):
    return _error(404, f"No existe el agente {exc}")


@app.exception_handler(PromptError)
def _on_prompt(exc: PromptError):
    # El prompt del agente no está publicado/promovido: es un problema de configuración.
    status = 503 if isinstance(exc, PromptNotFoundError) else 500
    return _error(status, f"Prompt del agente no disponible: {exc}")


@app.exception_handler(GatewayError)
def _on_gateway(exc: GatewayError):
    logger.warning("Gateway sin respuesta", attempts=[a.__dict__ for a in exc.attempts])
    return _error(503, str(exc), attempts=[a.__dict__ for a in exc.attempts])


@app.post("/v1/agents/<agent_id>/invoke")
@tracer.capture_method
def invoke(agent_id: str):
    config = load_agent(agent_id)
    try:
        caller = caller_from_claims(app.current_event.request_context.authorizer.claims)
    except TeamResolutionError as exc:
        raise ForbiddenError(str(exc)) from exc
    if caller.team_id != config.team:
        raise ForbiddenError(f"El agente {agent_id} es del equipo {config.team}")
    req = InvokeRequest.model_validate(app.current_event.json_body or {})
    logger.append_keys(team_id=caller.team_id, user=caller.username, agent_id=agent_id)

    started = time.perf_counter()
    run = get_runtime().run(
        config,
        caller,
        [m.model_dump() for m in req.messages],
        request_id=app.lambda_context.aws_request_id,
    )
    latency_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "Agente respondió",
        steps=len(run.calls),
        tools=[t.name for t in run.tool_calls],
        sources=len(run.sources),
        cost_usd=str(run.cost_usd),
        stop_reason=run.stop_reason,
        guardrail=run.guardrail,  # resumen sin valores sensibles
    )
    return {
        "agent_id": agent_id,
        "team_id": caller.team_id,
        "user": caller.username,
        "text": run.text,
        "sources": run.sources,
        "tool_calls": [t.__dict__ for t in run.tool_calls],
        "prompt": run.prompt,
        "retrieved": [{"title": p.title, "distance": p.distance} for p in run.passages],
        "models": [c.model_id for c in run.calls],
        "steps": len(run.calls),
        "stop_reason": run.stop_reason,
        "guardrail": {"intervened": run.guardrail_intervened, "calls": run.guardrail},
        "usage": run.usage,
        "cost_usd": str(run.cost_usd),
        "latency_ms": latency_ms,
    }


@logger.inject_lambda_context(clear_state=True)
@tracer.capture_lambda_handler
def handler(event: dict, context) -> dict:
    return app.resolve(event, context)
