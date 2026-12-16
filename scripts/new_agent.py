"""Crea un agente nuevo desde la plantilla.

    uv run python scripts/new_agent.py <agent_id> <equipo>

Copia src/agents/catalog/_template/ a src/agents/catalog/<agent_id>/ y crea
knowledge/<agent_id>/. Después: editar agent.yaml y prompt.md, publicar el prompt
(scripts/publish_prompt.sh) y, si usa RAG, agregar su índice en template.yaml.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "src" / "agents" / "catalog"


def main(agent_id: str, team: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,63}", agent_id):
        sys.exit("agent_id: minúsculas, números o '_', de 3 a 64 caracteres")
    if not re.fullmatch(r"[a-z0-9-]{1,32}", team):
        sys.exit("equipo inválido")
    target = CATALOG / agent_id
    if target.exists():
        sys.exit(f"Ya existe {target.relative_to(ROOT)}")
    target.mkdir()
    index = agent_id.replace("_", "-")
    for src in (CATALOG / "_template").iterdir():
        text = src.read_text(encoding="utf-8")
        text = text.replace("__AGENT_ID__", agent_id).replace("__TEAM__", team)
        (target / src.name).write_text(text.replace("__INDEX__", index), encoding="utf-8")
    (ROOT / "knowledge" / agent_id).mkdir(parents=True, exist_ok=True)
    print(
        f"Creado {target.relative_to(ROOT)}/ y knowledge/{agent_id}/. Siguiente: editar "
        "agent.yaml y prompt.md."
    )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
