"""Definición de un agente: `src/agents/catalog/<agent_id>/agent.yaml`.

Un agente es configuración, no código: qué prompt usa (del registro), qué política de modelo,
qué conocimiento consulta (índice de S3 Vectors) y qué tools puede pedir. Crear un agente nuevo
= copiar `_template/` (scripts/new_agent.py), no escribir un loop nuevo.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from agents.tools import TOOLS

CATALOG_DIR = Path(__file__).parent / "catalog"
AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


class UnknownAgentError(KeyError):
    pass


class RetrievalConfig(BaseModel):
    index: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{2,62}$")  # índice de S3 Vectors
    top_k: int = Field(default=5, ge=1, le=10)
    hybrid: bool = True  # vectores + BM25 (palabras exactas: "CBU", "48 horas", ...)
    categories: list[str] | None = None  # filtrar por documento (metadata `category`)


class AgentConfig(BaseModel):
    id: str
    description: str
    team: str  # equipo dueño: solo sus miembros pueden invocarlo (y es dueño del prompt)
    prompt: str  # referencia al registro: "id@alias"
    prompt_variables: dict[str, str] = Field(default_factory=dict)
    # Política de modelo. Si no se define, la sugerida por el prompt; si tampoco, "economy".
    policy: str | None = None
    max_steps: int = Field(default=4, ge=1, le=8)  # tope de vueltas modelo ↔ tools
    retrieval: RetrievalConfig | None = None
    tools: list[str] = Field(default_factory=list)
    guardrail: bool = False  # aplicar el guardrail de la plataforma (ADR-013)

    @field_validator("tools")
    @classmethod
    def _known_tools(cls, tools: list[str]) -> list[str]:
        unknown = [t for t in tools if t not in TOOLS]
        if unknown:
            raise ValueError(f"Tools inexistentes: {unknown}")
        return tools


@lru_cache
def load_agent(agent_id: str) -> AgentConfig:
    # El id se valida antes de armar la ruta: nada de "../" para leer otros archivos.
    if not AGENT_ID_RE.match(agent_id or "") or agent_id.startswith("_"):
        raise UnknownAgentError(agent_id)
    path = CATALOG_DIR / agent_id / "agent.yaml"
    if not path.is_file():
        raise UnknownAgentError(agent_id)
    config = AgentConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if config.id != agent_id:
        raise ValueError(f"{path}: el id '{config.id}' no coincide con la carpeta")
    return config


def list_agents() -> list[str]:
    return sorted(
        p.parent.name for p in CATALOG_DIR.glob("*/agent.yaml") if not p.parent.name.startswith("_")
    )
