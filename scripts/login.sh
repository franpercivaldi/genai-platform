#!/usr/bin/env bash
# Hace login contra Cognito y guarda el ACCESS token (JWT) en ~/.genai-platform/ (solo tu usuario
# puede leerlo). Muestra los claims del token para ver qué contiene. Uso:
#   scripts/login.sh <usuario> [env=dev]
set -euo pipefail

USERNAME="${1:?Uso: scripts/login.sh <usuario> [env]}"
ENV="${2:-dev}"
STACK="genai-platform-${ENV}"
TOKEN_FILE="${HOME}/.genai-platform/token-${ENV}"
export AWS_PROFILE="${AWS_PROFILE:-genai-personal}" AWS_REGION="${AWS_REGION:-us-east-1}"

CLIENT_ID=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='UserPoolClientId'].OutputValue" --output text)

echo "Contraseña de ${USERNAME}:"
read -rs PASSWORD; echo

# Pasos 1-3 del flujo: usuario + contraseña -> Cognito -> tokens firmados.
# El JSON con la contraseña va a un archivo temporal privado (600, se borra al salir): el AWS CLI
# no puede leer --cli-input-json desde un pipe, y como argumento se vería en la lista de procesos.
REQ=$(mktemp); trap 'rm -f "$REQ"' EXIT
PW="$PASSWORD" U="$USERNAME" CID="$CLIENT_ID" python3 -c 'import json,os; print(json.dumps({"AuthFlow": "USER_PASSWORD_AUTH", "ClientId": os.environ["CID"], "AuthParameters": {"USERNAME": os.environ["U"], "PASSWORD": os.environ["PW"]}}))' > "$REQ"
TOKEN=$(aws cognito-idp initiate-auth --cli-input-json "file://$REQ" \
  --query AuthenticationResult.AccessToken --output text)
rm -f "$REQ"

mkdir -p "$(dirname "$TOKEN_FILE")"
( umask 077; printf '%s' "$TOKEN" > "$TOKEN_FILE" )

# El contenido de un JWT no está cifrado: cualquiera puede leerlo (por eso la firma importa).
python3 - "$TOKEN" <<'PY'
import base64, json, sys, datetime
payload = sys.argv[1].split(".")[1]
claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
exp = datetime.datetime.fromtimestamp(claims["exp"]).strftime("%H:%M")
print("Login OK. Claims del access token:")
for key in ("username", "sub", "cognito:groups", "token_use", "scope", "iss"):
    print(f"  {key:15} {claims.get(key)}")
print(f"  {'vence':15} {exp} (hora local)")
PY
echo "Token guardado en ${TOKEN_FILE}. Probá: scripts/chat.sh \"hola\""
