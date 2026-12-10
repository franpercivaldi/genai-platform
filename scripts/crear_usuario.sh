#!/usr/bin/env bash
# Crea un usuario en el user pool de Cognito y lo asigna a un equipo (grupo team-<equipo>).
# La contraseña se pide por teclado (no se muestra ni queda en el historial de la terminal).
#   scripts/crear_usuario.sh <usuario> <equipo> [env=dev]
# Ejemplo: scripts/crear_usuario.sh ana-soporte soporte
set -euo pipefail

USERNAME="${1:?Uso: scripts/crear_usuario.sh <usuario> <equipo> [env]}"
TEAM="${2:?Falta el equipo (p. ej. soporte o demo)}"
ENV="${3:-dev}"
STACK="genai-platform-${ENV}"
export AWS_PROFILE="${AWS_PROFILE:-genai-personal}" AWS_REGION="${AWS_REGION:-us-east-1}"

POOL=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)

if ! aws cognito-idp get-group --user-pool-id "$POOL" --group-name "team-${TEAM}" >/dev/null 2>&1; then
  echo "No existe el equipo '${TEAM}' (grupo team-${TEAM}) en ${STACK}" >&2
  exit 1
fi

echo "Contraseña para ${USERNAME} (mín. 12 caracteres, con mayúscula, minúscula y número):"
read -rs PASSWORD; echo
echo "Repetila:"
read -rs PASSWORD2; echo
[[ "$PASSWORD" == "$PASSWORD2" ]] || { echo "No coinciden" >&2; exit 1; }

aws cognito-idp admin-create-user --user-pool-id "$POOL" --username "$USERNAME" \
  --message-action SUPPRESS >/dev/null
# La contraseña va por stdin (JSON), no como argumento: así no aparece en la lista de procesos.
PW="$PASSWORD" POOL="$POOL" U="$USERNAME" python3 -c 'import json,os; print(json.dumps({"UserPoolId": os.environ["POOL"], "Username": os.environ["U"], "Password": os.environ["PW"], "Permanent": True}))' \
  | aws cognito-idp admin-set-user-password --cli-input-json file:///dev/stdin
aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL" --username "$USERNAME" \
  --group-name "team-${TEAM}"

echo "Usuario ${USERNAME} creado en el equipo ${TEAM}. Siguiente paso: scripts/login.sh ${USERNAME}"
