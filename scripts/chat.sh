#!/usr/bin/env bash
# Llama a POST /v1/chat con el access token guardado por scripts/login.sh.
# El equipo y el usuario salen del token, no de este script. Uso:
#   scripts/chat.sh "¿Qué es un deploy?" [policy=economy] [env=dev]
set -euo pipefail

MESSAGE="${1:?Uso: scripts/chat.sh \"mensaje\" [policy] [env]}"
POLICY="${2:-economy}"
ENV="${3:-dev}"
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
BODY=$(python3 -c 'import json,sys; print(json.dumps({"agent_id": "cli", "policy": sys.argv[2], "messages": [{"role": "user", "content": sys.argv[1]}]}))' "$MESSAGE" "$POLICY")

curl -sS -X POST "$URL/v1/chat" -H "content-type: application/json" \
  -H "Authorization: Bearer $TOKEN" -d "$BODY" | python3 -m json.tool --no-ensure-ascii
