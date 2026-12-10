# Bitácora

Estado actual arriba; registro por sesión abajo (más reciente primero). Cada sesión que trabaje en el repo agrega una entrada.

## Estado actual

- **Fase:** 0 → 1. Esqueleto del repo listo (sin deploy). Único recurso en AWS: el presupuesto de Budgets (gratis).
- **Cuenta AWS:** cuenta **personal** de Francisco (ya existente, probablemente sin free tier de 12 meses). Perfil local: `genai-personal` — ✅ configurado con `aws login` (2026-12-10), región `us-east-1`, verificado con `sts get-caller-identity`. ✅ Entra con el usuario IAM admin que ya existía en la cuenta personal (ya no como root). Pendiente: activarle MFA. Las contraseñas no se guardan en el repo ni en archivos.
  - ⛔ Los perfiles `default` y `fpercivaldi` de esta Mac pertenecen a **otra cuenta**: no usarlos nunca en este proyecto.
- **Región:** `us-east-1` ✅ confirmada.
- **Presupuesto:** USD 15/mes ✅ confirmado. AWS Budget `genai-platform-mensual` creado (alertas por mail al 50 %, 80 % y 100 % real + 100 % pronosticado). Es de toda la cuenta: cuando haya recursos, evaluar activar el tag `project` como cost allocation tag.
- **Herramientas locales:** AWS CLI v2, Docker, `uv`, Python 3.13 (vía uv), SAM CLI (Homebrew).
- **Repo git:** público en GitHub (`franpercivaldi/genai-platform`), rama `main`.

## Próximos pasos

1. Rol IAM para GitHub Actions vía OIDC (cuando haga falta correr evals en CI).
2. Habilitar acceso a modelos en Bedrock y listar IDs disponibles en `us-east-1`.
3. Fase 1: gateway de modelos (con tests unitarios y mocks, sin deploy).

## Registro

### 2026-12-10 — Sesión 1: diseño y documentación
- Se creó la carpeta del proyecto con README, CLAUDE.md, plan, arquitectura, stack/costos, ADRs y esta bitácora.
- Se investigaron **AWS Emulator** (lanzado nov-2026, emulador local oficial) y el relanzamiento de **Amplify** (re:Invent 2026). Conclusión: el emulador sirve para desarrollo/CI de DynamoDB, S3 y Lambda, pero Bedrock se prueba contra la nube real; Amplify no encaja para el backend y queda como opción de hosting de la consola en la Fase 3.
- Decisiones propuestas: ADR-001 a ADR-008 en `docs/DECISIONES.md`.
- Cuenta: se confirmó que los perfiles por defecto de la Mac son de otra cuenta; se creó el perfil `genai-personal` (cuenta personal, usuario IAM admin existente, no root).
- Región `us-east-1` y presupuesto USD 15/mes confirmados; AWS Budget creado.
- Esqueleto: `pyproject.toml` (uv, Python 3.13, Powertools, boto3, pydantic; dev: pytest, ruff, moto), `template.yaml` (API con API key + usage plan, Lambda de health, tablas `prompts`/`usage`/`approvals` on-demand), `samconfig.toml` (perfil fijado, entornos dev/prod), test de health y workflow `ci.yml` (lint, tests, `sam validate`). Nada desplegado.
