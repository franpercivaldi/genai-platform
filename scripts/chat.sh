#!/usr/bin/env bash
# Llama a POST /v1/chat del stack desplegado como un equipo dado. Lee la URL y la API key
# del equipo desde AWS (la key nunca se guarda en archivos). Uso:
#   scripts/chat.sh "¿Qué es un deploy?" [policy=economy] [team=demo] [env=dev]
# El equipo al que se le cobra lo decide la API key, no el body.
set -euo pipefail

MESSAGE="${1:?Uso: scripts/chat.sh \"mensaje\" [policy] [team] [env]}"
POLICY="${2:-economy}"
TEAM="${3:-demo}"
ENV="${4:-dev}"
STACK="genai-platform-${ENV}"
export AWS_PROFILE="${AWS_PROFILE:-genai-personal}" AWS_REGION="${AWS_REGION:-us-east-1}"

URL=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
KEY=$(aws apigateway get-api-keys --name-query "${STACK}-${TEAM}" --include-values \
  --query "items[?name=='${STACK}-${TEAM}'].value | [0]" --output text)
if [[ -z "$KEY" || "$KEY" == "None" ]]; then
  echo "No existe la API key del equipo '${TEAM}' en ${STACK}" >&2
  exit 1
fi

BODY=$(python3 -c 'import json,sys; print(json.dumps({"agent_id": "cli", "policy": sys.argv[2], "messages": [{"role": "user", "content": sys.argv[1]}]}))' "$MESSAGE" "$POLICY")

curl -sS -X POST "$URL/v1/chat" -H "content-type: application/json" -H "x-api-key: $KEY" -d "$BODY" \
  | python3 -m json.tool --no-ensure-ascii
