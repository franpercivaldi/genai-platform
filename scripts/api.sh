#!/usr/bin/env bash
# Llama a cualquier ruta de la API con el access token guardado por scripts/login.sh.
#   scripts/api.sh <MÉTODO> <ruta> [json|@archivo.json]
# Ejemplos:
#   scripts/api.sh GET /v1/prompts/soporte_base
#   scripts/api.sh POST /v1/prompts/soporte_base/versions @prompt.json
#   scripts/api.sh PUT /v1/prompts/soporte_base/aliases/prod '{"version": 2}'
#   scripts/api.sh POST /v1/prompts/soporte_base/aliases/prod/rollback
# Entorno: ENV=dev por defecto (ENV=prod scripts/api.sh ...).
set -euo pipefail

METHOD="${1:?Uso: scripts/api.sh <MÉTODO> <ruta> [json|@archivo.json]}"
ROUTE="${2:?Falta la ruta, p. ej. /v1/prompts/soporte_base}"
DATA="${3:-}"
ENV="${ENV:-dev}"
STACK="genai-platform-${ENV}"
TOKEN_FILE="${HOME}/.genai-platform/token-${ENV}"
export AWS_PROFILE="${AWS_PROFILE:-genai-personal}" AWS_REGION="${AWS_REGION:-us-east-1}"

if [[ ! -s "$TOKEN_FILE" ]]; then
  echo "No hay sesión. Primero: scripts/login.sh <usuario>" >&2
  exit 1
fi
TOKEN=$(cat "$TOKEN_FILE")
if ! python3 - "$TOKEN" <<'PY'
import base64, json, sys, time
p = sys.argv[1].split(".")[1]
sys.exit(0 if json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))["exp"] > time.time() + 30 else 1)
PY
then
  echo "El token venció. Volvé a hacer login: scripts/login.sh <usuario>" >&2
  exit 1
fi

URL=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
ARGS=(-sS -X "$METHOD" "$URL$ROUTE" -H "Authorization: Bearer $TOKEN" -w '\nHTTP %{http_code}\n')
if [[ -n "$DATA" ]]; then
  ARGS+=(-H "content-type: application/json" --data-binary "$DATA")
fi
# Imprime el JSON indentado (si lo es) y el código HTTP al final.
curl "${ARGS[@]}" | python3 -c '
import json, sys
body, _, status = sys.stdin.read().rpartition("\nHTTP ")
try:
    print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
except ValueError:
    print(body)
print("HTTP", status.strip())
'
