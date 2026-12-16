"""Tests del guardrail en el runtime: marcado de bloques, resumen del trace y aprobaciones."""

import json

from agents.guardrails import guarded_question, guarded_tool_source, summarize_trace
from approvals.store import ApprovalStore
from test_agents_runtime import (
    CALLER,
    QUESTION,
    FakeRetriever,
    ScriptedRouter,
    config,
    result,
    tool_use,
)

GUARDRAIL = {"guardrailIdentifier": "gr-1", "guardrailVersion": "1", "trace": "enabled"}


def test_question_and_documents_are_tagged():
    docs, question = guarded_question("<documentos>...</documentos>", "¿Plazo?")
    assert docs["guardContent"]["text"]["qualifiers"] == ["grounding_source"]
    assert question["guardContent"]["text"]["qualifiers"] == ["query", "guard_content"]
    assert "<consulta>\n¿Plazo?" in question["guardContent"]["text"]["text"]


def test_long_question_is_still_filtered_but_not_as_query():
    _, question = guarded_question("docs", "x" * 2000)
    assert question["guardContent"]["text"]["qualifiers"] == ["guard_content"]


def test_tool_output_is_grounding_source():
    block = guarded_tool_source([{"tool": "consultar_saldo", "resultado": {"saldo": 10}}])
    assert block["guardContent"]["text"]["qualifiers"] == ["grounding_source"]
    assert '"saldo": 10' in block["guardContent"]["text"]["text"]


TRACE = {
    "inputAssessment": {
        "gr-1": {
            "sensitiveInformationPolicy": {
                "piiEntities": [
                    {"type": "EMAIL", "match": "ana@example.com", "action": "ANONYMIZED"}
                ],
                "regexes": [{"name": "DNI_AR", "match": "30.123.456", "action": "ANONYMIZED"}],
            },
            "topicPolicy": {
                "topics": [{"name": "Asesoramiento de inversion", "action": "BLOCKED"}]
            },
            "contentPolicy": {"filters": [{"type": "PROMPT_ATTACK", "action": "BLOCKED"}]},
        }
    },
    "outputAssessments": {
        "gr-1": [
            {
                "contextualGroundingPolicy": {
                    "filters": [
                        {"type": "GROUNDING", "threshold": 0.6, "score": 0.93, "action": "NONE"},
                        {"type": "RELEVANCE", "threshold": 0.5, "score": 0.88, "action": "NONE"},
                    ]
                }
            }
        ]
    },
}


def test_trace_summary_never_includes_sensitive_values():
    summary = summarize_trace(TRACE)

    assert summary["input"]["pii"] == ["DNI_AR", "EMAIL"]
    assert summary["input"]["topics"] == ["Asesoramiento de inversion"]
    assert summary["input"]["content"] == ["PROMPT_ATTACK"]
    assert summary["output"]["grounding"]["GROUNDING"]["score"] == 0.93
    serialized = json.dumps(summary)
    assert "ana@example.com" not in serialized
    assert "30.123.456" not in serialized


def test_summary_of_empty_trace():
    assert summarize_trace(None) is None
    assert summarize_trace({}) is None


def test_runtime_sends_guardrail_and_tagged_blocks(agent_registry, usage_table):
    router = ScriptedRouter(result("ok [1]"))
    retriever = FakeRetriever()
    from agents.runtime import AgentRuntime
    from gateway.usage import UsageRecorder

    rt = AgentRuntime(
        router,
        UsageRecorder(table=usage_table),
        agent_registry,
        lambda c: retriever,
        guardrail=GUARDRAIL,
    )
    run = rt.run(config(guardrail=True), CALLER, QUESTION, "req")

    call = router.calls[0]
    assert call["guardrail_config"] == GUARDRAIL
    blocks = call["messages"][-1]["content"]
    assert [b["guardContent"]["text"]["qualifiers"][0] for b in blocks] == [
        "grounding_source",
        "query",
    ]
    assert run.guardrail == [{}]  # el router falso no devuelve trace


def test_agent_without_guardrail_flag_does_not_use_it(agent_registry, usage_table):
    router = ScriptedRouter(result("ok"))
    from agents.runtime import AgentRuntime
    from gateway.usage import UsageRecorder

    rt = AgentRuntime(
        router,
        UsageRecorder(table=usage_table),
        agent_registry,
        lambda c: FakeRetriever(),
        guardrail=GUARDRAIL,
    )
    rt.run(config(), CALLER, QUESTION, "req")
    assert router.calls[0]["guardrail_config"] is None


def test_sensitive_tool_creates_pending_approval(agent_registry, usage_table, approvals_table):
    router = ScriptedRouter(
        tool_use("bloquear_tarjeta", {"cliente_id": "C482913", "ultimos_4": "4321"}),
        result("Quedó pendiente de aprobación."),
    )
    from agents.runtime import AgentRuntime
    from gateway.usage import UsageRecorder

    store = ApprovalStore(table=approvals_table)
    rt = AgentRuntime(
        router,
        UsageRecorder(table=usage_table),
        agent_registry,
        lambda c: FakeRetriever(),
        approvals=store,
        guardrail=GUARDRAIL,
    )
    run = rt.run(config(tools=["bloquear_tarjeta"], guardrail=True), CALLER, QUESTION, "req-9")

    call = run.tool_calls[0]
    assert call.status == "pending_approval"
    pending = store.list("soporte")
    assert len(pending) == 1
    assert pending[0]["id"] == call.output["aprobacion_id"]
    assert pending[0]["requested_by"] == "ana-soporte"
    assert pending[0]["context"] == QUESTION[0]["content"]
    second = router.calls[1]["messages"][-1]["content"]
    assert second[0]["toolResult"]["status"] == "success"
    assert second[-1]["guardContent"]["text"]["qualifiers"] == ["grounding_source"]
