#!/usr/bin/env bash
# Publica el prompt de un agente (src/agents/catalog/<agent>/prompt.md) en el registro y,
# opcionalmente, mueve un alias a esa versión. Usa el token de scripts/login.sh.
#   scripts/publish_prompt.sh <agent_id> [alias]
# Ejemplos:
#   scripts/publish_prompt.sh soporte_fintech           # solo publica (queda una versión nueva)
#   scripts/publish_prompt.sh soporte_fintech prod      # publica y promueve prod a esa versión
# Si el contenido no cambió, el registro devuelve la versión existente (no duplica).
set -euo pipefail
cd "$(dirname "$0")/.."

AGENT="${1:?Uso: scripts/publish_prompt.sh <agent_id> [alias]}"
ALIAS="${2:-}"
BODY=$(uv run --quiet python - "$AGENT" <<'PY'
import json, subprocess, sys
sys.path.insert(0, "src")
from agents.config import load_agent
cfg = load_agent(sys.argv[1])
prompt_id = cfg.prompt.partition("@")[0]
sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
template = open(f"src/agents/catalog/{cfg.id}/prompt.md", encoding="utf-8").read()
print(json.dumps({"prompt_id": prompt_id, "body": {
    "template": template,
    "description": f"{cfg.id}/prompt.md @ {sha or 'sin commit'}",
    **({"model_policy": cfg.policy} if cfg.policy else {}),
}}))
PY
)
PROMPT_ID=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["prompt_id"])' "$BODY")
PAYLOAD=$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["body"]))' "$BODY")

OUT=$(scripts/api.sh POST "/v1/prompts/${PROMPT_ID}/versions" "$PAYLOAD")
echo "$OUT" | grep -E '"version"|"created"|"error"|^HTTP' || true
VERSION=$(echo "$OUT" | python3 -c 'import json,sys; t=sys.stdin.read().rpartition("\nHTTP ")[0]; print(json.loads(t).get("version",""))')
[[ -n "$VERSION" ]] || { echo "No se pudo publicar" >&2; exit 1; }

if [[ -n "$ALIAS" ]]; then
  scripts/api.sh PUT "/v1/prompts/${PROMPT_ID}/aliases/${ALIAS}" "{\"version\": ${VERSION}}" \
    | grep -E '"version"|"previous_version"|"error"|^HTTP' || true
fi
