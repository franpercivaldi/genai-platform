"""Bedrock Guardrails en el runtime de agentes (ADR-013).

Con la Converse API, si un mensaje trae bloques `guardContent`, el guardrail evalúa SOLO esos
bloques (el modelo igual ve todo). Así se le dice qué es qué:

    documentos (RAG) + resultados de tools → qualifier `grounding_source`: la verdad contra la
        que se mide si la respuesta está fundamentada (no se filtran por PII/temas: son internos)
    consulta del usuario → `query` (para medir relevancia) + `guard_content` (se filtra:
        PII, temas denegados, contenido dañino, prompt injection)
    respuesta del modelo → se evalúa siempre (PII, temas, contenido y grounding)
"""

from __future__ import annotations

import json
import os
from typing import Any

QUERY_LIMIT = 1000  # límite del guardrail para el texto con qualifier `query`


def guardrail_config_from_env() -> dict[str, Any] | None:
    guardrail_id = os.environ.get("GUARDRAIL_ID")
    if not guardrail_id:
        return None
    return {
        "guardrailIdentifier": guardrail_id,
        "guardrailVersion": os.environ.get("GUARDRAIL_VERSION", "DRAFT"),
        "trace": "enabled",
    }


def _guard(text: str, *qualifiers: str) -> dict[str, Any]:
    return {"guardContent": {"text": {"text": text, "qualifiers": list(qualifiers)}}}


def guarded_question(documents: str, question: str) -> list[dict[str, Any]]:
    consulta = f"<consulta>\n{question}\n</consulta>"
    # Una consulta muy larga no entra como `query`: se sigue filtrando, sin medir relevancia.
    qualifiers = ("query", "guard_content") if len(consulta) <= QUERY_LIMIT else ("guard_content",)
    return [_guard(documents, "grounding_source"), _guard(consulta, *qualifiers)]


def guarded_tool_source(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Los toolResult no los evalúa el guardrail: sin esto, una respuesta correcta sobre un
    saldo (dato que no está en las políticas) parecería "inventada" para el grounding check."""
    payload = json.dumps(results, ensure_ascii=False)
    return _guard(
        f"<resultado_herramientas>\n{payload}\n</resultado_herramientas>", "grounding_source"
    )


def _assessment(assessment: dict[str, Any]) -> dict[str, Any]:
    """Resumen de UNA evaluación. Nunca copia `match`: trae el valor original del dato sensible."""
    out: dict[str, Any] = {}
    sensitive = assessment.get("sensitiveInformationPolicy", {})
    pii = [e.get("type") for e in sensitive.get("piiEntities", []) if e.get("action") != "NONE"]
    pii += [r.get("name") for r in sensitive.get("regexes", []) if r.get("action") != "NONE"]
    if pii:
        out["pii"] = sorted(set(filter(None, pii)))
    topics = [
        t.get("name")
        for t in assessment.get("topicPolicy", {}).get("topics", [])
        if t.get("action") == "BLOCKED"
    ]
    if topics:
        out["topics"] = topics
    content = [
        f.get("type")
        for f in assessment.get("contentPolicy", {}).get("filters", [])
        if f.get("action") == "BLOCKED"
    ]
    if content:
        out["content"] = content
    grounding = {
        f.get("type"): {
            "score": f.get("score"),
            "threshold": f.get("threshold"),
            "action": f.get("action"),
        }
        for f in assessment.get("contextualGroundingPolicy", {}).get("filters", [])
    }
    if grounding:
        out["grounding"] = grounding
    return out


def summarize_trace(trace: dict[str, Any] | None) -> dict[str, Any] | None:
    """Trace de Converse → qué hizo el guardrail, sin datos sensibles."""
    if not trace:
        return None
    summary: dict[str, Any] = {"input": {}, "output": {}}
    for assessment in (trace.get("inputAssessment") or {}).values():
        _merge(summary["input"], _assessment(assessment))
    for assessments in (trace.get("outputAssessments") or {}).values():
        for assessment in assessments:
            _merge(summary["output"], _assessment(assessment))
    return summary


def _merge(target: dict[str, Any], new: dict[str, Any]) -> None:
    for key, value in new.items():
        if isinstance(value, list):
            target[key] = sorted(set(target.get(key, [])) | set(value))
        else:
            target[key] = value
