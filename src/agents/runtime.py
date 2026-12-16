"""Runtime de agentes: RAG + loop de tool use propio sobre el gateway (ADR-012).

Un pedido al agente:
  1. Resuelve su prompt en el registro (`soporte_fintech@prod`) → system prompt.
  2. Recupera los fragmentos más relevantes para la pregunta (búsqueda híbrida).
  3. Le pasa al modelo la pregunta + los fragmentos numerados [1], [2], ...
  4. Loop: si el modelo pide una tool, se ejecuta (o se frena si es sensible) y se le
     devuelve el resultado; se repite hasta que responda o se llegue a `max_steps`.
  5. Devuelve la respuesta con las fuentes que citó.

Todas las llamadas al modelo pasan por el router del gateway (fallback entre modelos) y se
registran en el uso con equipo, usuario, agente y versión de prompt: el costo de un agente es
la suma de sus llamadas.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from agents.config import AgentConfig
from agents.guardrails import guarded_question, guarded_tool_source, summarize_trace
from agents.knowledge import Passage, Retriever
from agents.tools import TOOLS, ToolInputError
from approvals.store import ApprovalStore
from gateway.catalog import get_policy
from gateway.router import GatewayResult, ModelRouter
from gateway.teams import Caller
from gateway.usage import UsageRecorder
from prompts.registry import PromptRegistry, render

CITATION_RE = re.compile(r"\[(\d{1,2})\]")


@dataclass(frozen=True)
class _Context:
    """Lo que necesitan las tools de un pedido (para registrar aprobaciones)."""

    config: AgentConfig
    caller: Caller
    question: str
    request_id: str
    guarded: bool


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    status: str  # ok | error | pending_approval | requires_approval
    output: dict[str, Any] | None = None


@dataclass
class AgentRun:
    text: str
    stop_reason: str
    prompt: dict[str, Any]
    passages: list[Passage]
    sources: list[dict[str, Any]]
    tool_calls: list[ToolCall] = field(default_factory=list)
    calls: list[GatewayResult] = field(default_factory=list)
    guardrail: list[dict[str, Any]] = field(default_factory=list)  # resumen por llamada

    @property
    def guardrail_intervened(self) -> bool:
        return any(c.stop_reason == "guardrail_intervened" for c in self.calls)

    @property
    def cost_usd(self) -> Decimal:
        return sum((c.cost_usd for c in self.calls), Decimal(0))

    @property
    def usage(self) -> dict[str, int]:
        return {
            "input_tokens": sum(c.input_tokens for c in self.calls),
            "output_tokens": sum(c.output_tokens for c in self.calls),
        }


def format_documents(passages: list[Passage]) -> str:
    if not passages:
        docs = "(no se encontraron documentos para esta consulta)"
    else:
        docs = "\n".join(
            f'<documento id="{i}" titulo="{p.title}">\n{p.text}\n</documento>'
            for i, p in enumerate(passages, start=1)
        )
    return f"<documentos>\n{docs}\n</documentos>"


def format_context(passages: list[Passage], question: str) -> str:
    """Los fragmentos van en el mensaje del usuario, numerados, separados de la pregunta.

    Así el modelo puede citar por número, y queda claro qué es material de referencia
    (documentos internos) y qué es la consulta (texto no confiable).
    """
    return f"{format_documents(passages)}\n\n<consulta>\n{question}\n</consulta>"


def cited_sources(text: str, passages: list[Passage]) -> list[dict[str, Any]]:
    """Fuentes efectivamente citadas en la respuesta (en orden de aparición, sin repetir)."""
    seen: list[int] = []
    for match in CITATION_RE.finditer(text):
        n = int(match.group(1))
        if 1 <= n <= len(passages) and n not in seen:
            seen.append(n)
    return [
        {"n": n, "title": passages[n - 1].title, "source": passages[n - 1].source} for n in seen
    ]


class AgentRuntime:
    def __init__(
        self,
        router: ModelRouter,
        recorder: UsageRecorder,
        prompts: PromptRegistry,
        retriever_for,  # Callable[[RetrievalConfig], Retriever]: un índice por agente
        approvals: ApprovalStore | None = None,
        guardrail: dict[str, Any] | None = None,  # guardrailConfig de Converse (o None)
    ):
        self._router = router
        self._recorder = recorder
        self._prompts = prompts
        self._retriever_for = retriever_for
        self._approvals = approvals
        self._guardrail = guardrail

    def run(
        self,
        config: AgentConfig,
        caller: Caller,
        messages: list[dict[str, str]],
        request_id: str,
    ) -> AgentRun:
        prompt_version = self._prompts.resolve(config.prompt, config.team)
        system = render(prompt_version["template"], config.prompt_variables)
        prompt_info = {"id": prompt_version["prompt_id"], "version": prompt_version["version"]}
        policy = get_policy(config.policy or prompt_version.get("model_policy") or "economy")

        question = messages[-1]["content"]
        passages: list[Passage] = []
        if config.retrieval:
            retriever: Retriever = self._retriever_for(config.retrieval)
            filter_ = (
                {"category": {"$in": config.retrieval.categories}}
                if config.retrieval.categories
                else None
            )
            passages = retriever.retrieve(question, config.retrieval.top_k, filter_)

        conversation = [
            {"role": m["role"], "content": [{"text": m["content"]}]} for m in messages[:-1]
        ]
        guardrail = self._guardrail if config.guardrail else None
        if guardrail:
            # Bloques marcados: documentos = fuente de verdad; consulta = se filtra (ADR-013).
            content = guarded_question(format_documents(passages), question)
        else:
            content = [{"text": format_context(passages, question)}]
        conversation.append({"role": "user", "content": content})
        context = _Context(config, caller, question, request_id, guardrail is not None)
        tool_config = (
            {"tools": [TOOLS[name].spec() for name in config.tools]} if config.tools else None
        )

        run = AgentRun(text="", stop_reason="", prompt=prompt_info, passages=passages, sources=[])
        for step in range(config.max_steps):
            result = self._router.converse(
                policy,
                conversation,
                system=system,
                tool_config=tool_config,
                guardrail_config=guardrail,
            )
            run.calls.append(result)
            if guardrail:
                run.guardrail.append(summarize_trace(result.guardrail_trace) or {})
            self._recorder.record(
                caller.team_id,
                config.id,
                result,
                request_id=f"{request_id}-{step}",
                user_id=caller.user_id,
                prompt=prompt_info,
            )
            if result.stop_reason != "tool_use":
                run.text, run.stop_reason = result.text, result.stop_reason
                break
            content = result.raw_output.get("message", {}).get("content", [])
            conversation.append({"role": "assistant", "content": content})
            conversation.append({"role": "user", "content": self._run_tools(content, context, run)})
        else:
            run.stop_reason = "max_steps"
            run.text = (
                "No pude completar la consulta en la cantidad de pasos permitida. "
                "Probá reformularla o derivala a un operador."
            )

        run.sources = cited_sources(run.text, passages)
        return run

    def _run_tools(
        self, content: list[dict[str, Any]], ctx: _Context, run: AgentRun
    ) -> list[dict[str, Any]]:
        results, outputs = [], []
        for block in content:
            if "toolUse" not in block:
                continue
            use = block["toolUse"]
            name, params = use["name"], use.get("input") or {}
            call = self._execute(name, params, ctx)
            outputs.append({"tool": name, "resultado": call.output})
            run.tool_calls.append(call)
            results.append(
                {
                    "toolResult": {
                        "toolUseId": use["toolUseId"],
                        # Como texto JSON: todos los modelos aceptan texto en un toolResult.
                        "content": [{"text": json.dumps(call.output, ensure_ascii=False)}],
                        # "pendiente de aprobación" es un resultado válido; error o frenada, no.
                        "status": "error"
                        if call.status in ("error", "requires_approval")
                        else "success",
                    }
                }
            )
        if ctx.guarded and outputs:
            results.append(guarded_tool_source(outputs))  # también cuenta como fuente
        return results

    def _execute(self, name: str, params: dict[str, Any], ctx: _Context) -> ToolCall:
        tool = TOOLS.get(name)
        if tool is None or name not in ctx.config.tools:  # el modelo solo usa lo habilitado
            return ToolCall(name, params, "error", {"error": f"Tool no disponible: {name}"})
        if tool.sensitive and self._approvals:
            # Nunca se ejecuta por decisión del modelo: queda pendiente de una persona (HITL).
            approval = self._approvals.create(
                team_id=ctx.caller.team_id,
                agent_id=ctx.config.id,
                tool=name,
                params=params,
                requested_by=ctx.caller.username,
                requested_by_sub=ctx.caller.user_id,
                context=ctx.question,
                request_id=ctx.request_id,
            )
            return ToolCall(
                name,
                params,
                "pending_approval",
                {
                    "estado": "pendiente_de_aprobacion",
                    "aprobacion_id": approval["id"],
                    "mensaje": "La acción NO se ejecutó: quedó pendiente de que otra persona "
                    "del equipo la apruebe. Informá el número de aprobación.",
                },
            )
        if tool.sensitive:  # sin registro de aprobaciones: se frena igual
            return ToolCall(
                name,
                params,
                "requires_approval",
                {
                    "estado": "requiere_aprobacion",
                    "mensaje": "Esta acción necesita la aprobación de una persona; no se ejecutó.",
                },
            )
        try:
            return ToolCall(name, params, "ok", tool.handler(params))
        except ToolInputError as exc:
            return ToolCall(name, params, "error", {"error": str(exc)})
