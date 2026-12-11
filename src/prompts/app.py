"""Lambda del registro de prompts: /v1/prompts/... (ADR-011).

Misma autenticación que el gateway (JWT de Cognito, ADR-010): el equipo sale del token y un
prompt solo es visible para el equipo que lo creó.

    POST /v1/prompts/{prompt_id}/versions                    publicar versión (inmutable)
    GET  /v1/prompts/{prompt_id}                             versiones, alias e historial
    GET  /v1/prompts/{prompt_id}/versions/{version}          una versión con su plantilla
    PUT  /v1/prompts/{prompt_id}/aliases/{alias}             promover: mover el alias
    POST /v1/prompts/{prompt_id}/aliases/{alias}/rollback    volver a la versión anterior
"""

from __future__ import annotations

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import ForbiddenError
from pydantic import BaseModel, Field, ValidationError

from gateway.catalog import UnknownPolicyError, get_policy
from gateway.teams import Caller, TeamResolutionError, caller_from_claims
from prompts.registry import (
    MAX_TEMPLATE_CHARS,
    ConflictError,
    InvalidPromptError,
    PromptNotFoundError,
    PromptRegistry,
    RenderError,
)

logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()

_registry: PromptRegistry | None = None


def get_registry() -> PromptRegistry:
    global _registry
    if _registry is None:
        _registry = PromptRegistry()
    return _registry


class CreateVersionRequest(BaseModel):
    template: str = Field(min_length=1, max_length=MAX_TEMPLATE_CHARS)
    description: str | None = Field(default=None, max_length=500)
    model_policy: str | None = None  # política sugerida para este prompt (economy, ...)


class SetAliasRequest(BaseModel):
    version: int = Field(gt=0)
    # Opcional: "movelo solo si todavía apunta a X" (control de concurrencia optimista).
    expected_version: int | None = Field(default=None, gt=0)


def _error(status: int, message: str) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body={"error": message},
    )


@app.exception_handler(ValidationError)
def _on_validation(exc: ValidationError):
    return _error(400, str(exc.errors(include_url=False)))


@app.exception_handler(InvalidPromptError)
@app.exception_handler(RenderError)
def _on_invalid(exc: Exception):
    return _error(400, str(exc))


@app.exception_handler(PromptNotFoundError)
def _on_not_found(exc: PromptNotFoundError):
    return _error(404, str(exc))


@app.exception_handler(ConflictError)
def _on_conflict(exc: ConflictError):
    return _error(409, str(exc))


def _caller() -> Caller:
    try:
        caller = caller_from_claims(app.current_event.request_context.authorizer.claims)
    except TeamResolutionError as exc:
        raise ForbiddenError(str(exc)) from exc
    logger.append_keys(team_id=caller.team_id, user=caller.username)
    return caller


def _version_number(raw: str) -> int:
    if not raw.isdigit() or int(raw) == 0:
        raise InvalidPromptError("La versión tiene que ser un número entero positivo")
    return int(raw)


@app.post("/v1/prompts/<prompt_id>/versions")
@tracer.capture_method
def create_version(prompt_id: str):
    caller = _caller()
    req = CreateVersionRequest.model_validate(app.current_event.json_body or {})
    if req.model_policy:
        try:
            get_policy(req.model_policy)
        except UnknownPolicyError as exc:
            raise InvalidPromptError(f"Política desconocida: {req.model_policy}") from exc

    version, created = get_registry().create_version(
        prompt_id,
        req.template,
        team_id=caller.team_id,
        author=caller.username,
        description=req.description,
        model_policy=req.model_policy,
    )
    logger.info(
        "Versión publicada" if created else "Sin cambios",
        prompt_id=prompt_id,
        version=version["version"],
    )
    return Response(
        status_code=201 if created else 200,
        content_type=content_types.APPLICATION_JSON,
        body={**version, "created": created},
    )


@app.get("/v1/prompts/<prompt_id>")
@tracer.capture_method
def describe(prompt_id: str):
    return get_registry().describe(prompt_id, _caller().team_id)


@app.get("/v1/prompts/<prompt_id>/versions/<version>")
@tracer.capture_method
def get_version(prompt_id: str, version: str):
    return get_registry().get_version(prompt_id, _version_number(version), _caller().team_id)


@app.put("/v1/prompts/<prompt_id>/aliases/<alias>")
@tracer.capture_method
def set_alias(prompt_id: str, alias: str):
    caller = _caller()
    req = SetAliasRequest.model_validate(app.current_event.json_body or {})
    result = get_registry().set_alias(
        prompt_id,
        alias,
        req.version,
        team_id=caller.team_id,
        author=caller.username,
        expected_version=req.expected_version,
    )
    logger.info("Alias movido", prompt_id=prompt_id, alias=alias, version=req.version)
    return result


@app.post("/v1/prompts/<prompt_id>/aliases/<alias>/rollback")
@tracer.capture_method
def rollback(prompt_id: str, alias: str):
    caller = _caller()
    result = get_registry().rollback(
        prompt_id, alias, team_id=caller.team_id, author=caller.username
    )
    logger.info("Rollback", prompt_id=prompt_id, alias=alias, version=result["version"])
    return result


@logger.inject_lambda_context(clear_state=True)
@tracer.capture_lambda_handler
def handler(event: dict, context) -> dict:
    return app.resolve(event, context)
