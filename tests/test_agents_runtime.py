"""Tests del runtime de agentes: RAG, citas, loop de tools y tools sensibles."""

import json
from decimal import Decimal

import pytest

from agents.config import AgentConfig, RetrievalConfig, UnknownAgentError, list_agents, load_agent
from agents.knowledge import Passage
from agents.runtime import AgentRuntime, cited_sources, format_context
from agents.tools import TOOLS, ToolInputError, consultar_saldo
from conftest import make_table
from gateway.router import Attempt, GatewayResult
from gateway.teams import Caller
from gateway.usage import UsageRecorder
from prompts.registry import PromptRegistry

CALLER = Caller(team_id="soporte", user_id="user-123", username="ana-soporte")
PASSAGES = [
    Passage("tarjetas#reposicion", "tarjetas.md", "Tarjetas — Reposición", "5 a 7 días hábiles"),
    Passage("comisiones#tarjetas", "comisiones.md", "Comisiones — Tarjetas", "6.500 pesos"),
]


def result(text="", stop="end_turn", content=None):
    return GatewayResult(
        model_id="us.anthropic.claude-haiku-4-5-20251001-v1:0",
        text=text,
        stop_reason=stop,
        input_tokens=100,
        output_tokens=20,
        cost_usd=Decimal("0.0002"),
        latency_ms=300,
        attempts=[Attempt("us.anthropic.claude-haiku-4-5-20251001-v1:0", True)],
        raw_output={"message": {"role": "assistant", "content": content or [{"text": text}]}},
    )


def tool_use(name, params, tool_id="t1"):
    return result(
        stop="tool_use",
        content=[
            {"text": "Consulto."},
            {"toolUse": {"toolUseId": tool_id, "name": name, "input": params}},
        ],
    )


class ScriptedRouter:
    """Devuelve las respuestas en orden y guarda qué recibió en cada llamada."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def converse(self, policy, messages, **kwargs):
        self.calls.append(
            {"policy": policy, "messages": json.loads(json.dumps(messages)), **kwargs}
        )
        return self.responses.pop(0)


class FakeRetriever:
    def __init__(self, passages=PASSAGES):
        self.passages, self.queries = passages, []

    def retrieve(self, question, top_k=5, filter=None):
        self.queries.append((question, top_k, filter))
        return self.passages


@pytest.fixture
def usage_table(aws):
    return make_table("usage-test")


@pytest.fixture
def registry(prompts_table):
    reg = PromptRegistry(table=prompts_table)
    reg.create_version(
        "soporte_fintech",
        "Sos el asistente de {{banco}}. Citá con [n].",
        team_id="soporte",
        author="ana",
        model_policy="economy",
    )
    reg.set_alias("soporte_fintech", "prod", 1, team_id="soporte", author="ana")
    return reg


def config(**overrides):
    base = {
        "id": "soporte_fintech",
        "description": "test",
        "team": "soporte",
        "prompt": "soporte_fintech@prod",
        "prompt_variables": {"banco": "Banco Demo"},
        "retrieval": {"index": "soporte-fintech", "top_k": 2},
        "tools": ["consultar_saldo"],
    }
    return AgentConfig.model_validate({**base, **overrides})


def make_runtime(router, registry, usage_table, retriever=None):
    retriever = retriever or FakeRetriever()
    rt = AgentRuntime(router, UsageRecorder(table=usage_table), registry, lambda cfg: retriever)
    return rt, retriever


QUESTION = [{"role": "user", "content": "¿Cuánto tarda la reposición y cuánto sale?"}]


def test_answer_with_rag_and_citations(registry, usage_table):
    router = ScriptedRouter(result("Llega en 5 a 7 días hábiles [1] y cuesta 6.500 pesos [2]."))
    rt, retriever = make_runtime(router, registry, usage_table)

    run = rt.run(config(), CALLER, QUESTION, request_id="req")

    assert retriever.queries == [(QUESTION[0]["content"], 2, None)]
    call = router.calls[0]
    assert call["system"] == "Sos el asistente de Banco Demo. Citá con [n]."
    assert call["policy"].name == "economy"
    user_text = call["messages"][-1]["content"][0]["text"]
    assert '<documento id="1" titulo="Tarjetas — Reposición">' in user_text
    assert "<consulta>\n¿Cuánto tarda" in user_text
    assert call["tool_config"]["tools"][0]["toolSpec"]["name"] == "consultar_saldo"
    assert [s["source"] for s in run.sources] == ["tarjetas.md", "comisiones.md"]
    assert run.prompt == {"id": "soporte_fintech", "version": 1}
    item = usage_table.scan()["Items"][0]
    assert (item["agent_id"], item["prompt_version"], item["user_id"]) == (
        "soporte_fintech",
        1,
        "user-123",
    )


def test_tool_loop_executes_read_only_tool(registry, usage_table):
    router = ScriptedRouter(
        tool_use("consultar_saldo", {"cliente_id": "C123456"}),
        result("El cliente tiene dos cajas de ahorro."),
    )
    rt, _ = make_runtime(router, registry, usage_table)

    run = rt.run(config(), CALLER, [{"role": "user", "content": "Saldo de C123456"}], "req")

    assert [t.name for t in run.tool_calls] == ["consultar_saldo"]
    assert run.tool_calls[0].status == "ok"
    second = router.calls[1]["messages"]
    assert second[-2]["role"] == "assistant"  # el pedido de tool vuelve al historial
    tool_result = second[-1]["content"][0]["toolResult"]
    assert tool_result["toolUseId"] == "t1"
    assert tool_result["status"] == "success"
    assert json.loads(tool_result["content"][0]["text"])["cliente_id"] == "C123456"
    assert run.cost_usd == Decimal("0.0004")  # suma de las 2 llamadas
    assert len(usage_table.scan()["Items"]) == 2


def test_sensitive_tool_is_never_executed(registry, usage_table, monkeypatch):
    executed = []
    tool = TOOLS["bloquear_tarjeta"]
    monkeypatch.setitem(
        TOOLS,
        "bloquear_tarjeta",
        type(tool)(**{**tool.__dict__, "handler": lambda p: executed.append(p) or {}}),
    )
    router = ScriptedRouter(
        tool_use("bloquear_tarjeta", {"cliente_id": "C123456", "ultimos_4": "1234"}),
        result("Necesita aprobación."),
    )
    rt, _ = make_runtime(router, registry, usage_table)

    run = rt.run(config(tools=["bloquear_tarjeta"]), CALLER, QUESTION, "req")

    assert executed == []
    assert run.tool_calls[0].status == "requires_approval"
    tool_result = router.calls[1]["messages"][-1]["content"][0]["toolResult"]
    assert tool_result["status"] == "error"


def test_tool_not_enabled_for_agent_is_rejected(registry, usage_table):
    router = ScriptedRouter(
        tool_use("abrir_reclamo", {"cliente_id": "C123456", "motivo": "x" * 20}),
        result("No puedo."),
    )
    rt, _ = make_runtime(router, registry, usage_table)

    run = rt.run(config(), CALLER, QUESTION, "req")

    assert run.tool_calls[0].status == "error"
    assert "no disponible" in run.tool_calls[0].output["error"]


def test_bad_tool_input_goes_back_to_model(registry, usage_table):
    router = ScriptedRouter(
        tool_use("consultar_saldo", {"cliente_id": "123"}),
        result("Pedí el ID correcto."),
    )
    rt, _ = make_runtime(router, registry, usage_table)

    run = rt.run(config(), CALLER, QUESTION, "req")

    assert run.tool_calls[0].status == "error"
    assert run.text == "Pedí el ID correcto."


def test_max_steps_stops_the_loop(registry, usage_table):
    router = ScriptedRouter(*(tool_use("consultar_saldo", {"cliente_id": "C123456"}),) * 2)
    rt, _ = make_runtime(router, registry, usage_table)

    run = rt.run(config(max_steps=2), CALLER, QUESTION, "req")

    assert run.stop_reason == "max_steps"
    assert len(router.calls) == 2


def test_history_is_kept_and_categories_filter(registry, usage_table):
    router = ScriptedRouter(result("ok"))
    rt, retriever = make_runtime(router, registry, usage_table)
    history = [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": "¿en qué te ayudo?"},
        *QUESTION,
    ]
    cfg = config(retrieval={"index": "soporte-fintech", "categories": ["tarjetas"]})

    rt.run(cfg, CALLER, history, "req")

    assert retriever.queries[0][2] == {"category": {"$in": ["tarjetas"]}}
    messages = router.calls[0]["messages"]
    assert [m["content"][0]["text"] for m in messages[:2]] == ["hola", "¿en qué te ayudo?"]


def test_format_context_without_passages():
    assert "no se encontraron documentos" in format_context([], "x")


def test_cited_sources_ignores_invalid_numbers():
    sources = cited_sources("Dato [2], otro [2], inventado [7] y [1].", PASSAGES)
    assert [s["n"] for s in sources] == [2, 1]


# ---------- tools y configuración ----------


def test_consultar_saldo_is_deterministic_and_masks_cbu():
    a, b = consultar_saldo({"cliente_id": "c123456"}), consultar_saldo({"cliente_id": "C123456"})
    assert a == b
    assert all(c["cbu"].startswith("****") and len(c["cbu"]) == 8 for c in a["cuentas"])


def test_consultar_saldo_rejects_bad_id():
    with pytest.raises(ToolInputError):
        consultar_saldo({"cliente_id": "123"})


def test_catalog_agent_loads():
    cfg = load_agent("soporte_fintech")
    assert cfg.team == "soporte"
    assert cfg.retrieval == RetrievalConfig(index="soporte-fintech", top_k=5, hybrid=True)
    assert "soporte_fintech" in list_agents()
    assert "_template" not in list_agents()


@pytest.mark.parametrize("agent_id", ["../gateway", "_template", "no_existe", "", "A"])
def test_unknown_or_unsafe_agent_ids(agent_id):
    with pytest.raises(UnknownAgentError):
        load_agent(agent_id)


def test_unknown_tool_in_config_is_rejected():
    with pytest.raises(ValueError, match="inexistentes"):
        config(tools=["borrar_todo"])
