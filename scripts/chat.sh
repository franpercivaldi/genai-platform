#!/usr/bin/env bash
# Llama a POST /v1/chat del stack desplegado. Lee la URL y la API key de CloudFormation
# (la key nunca se guarda en archivos). Uso:
#   scripts/chat.sh "¿Qué es un deploy?" [policy=economy] [env=dev]
set -euo pipefail

MESSAGE="${1:?Uso: scripts/chat.sh \"mensaje\" [policy] [env]}"
POLICY="${2:-economy}"
ENV="${3:-dev}"
STACK="genai-platform-${ENV}"
export AWS_PROFILE="${AWS_PROFILE:-genai-personal}" AWS_REGION="${AWS_REGION:-us-east-1}"

URL=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
KEY_ID=$(aws cloudformation describe-stack-resource --stack-name "$STACK" \
  --logical-resource-id PlatformApiApiKey --query StackResourceDetail.PhysicalResourceId --output text)
KEY=$(aws apigateway get-api-key --api-key "$KEY_ID" --include-value --query value --output text)

BODY=$(python3 -c 'import json,sys; print(json.dumps({"team_id": "equipo-demo", "agent_id": "cli", "policy": sys.argv[2], "messages": [{"role": "user", "content": sys.argv[1]}]}))' "$MESSAGE" "$POLICY")

curl -sS -X POST "$URL/v1/chat" -H "content-type: application/json" -H "x-api-key: $KEY" -d "$BODY" \
  | python3 -m json.tool --no-ensure-ascii
