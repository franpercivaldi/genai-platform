# Bitácora

Estado actual arriba; registro por sesión abajo (más reciente primero). Cada sesión que trabaje en el repo agrega una entrada.

## Estado actual

- **Fase:** 1 — gateway de modelos ✅ **desplegado en dev** (stack `genai-platform-dev`, 2026-12-10) y probado de punta a punta por la URL pública con API key. La URL está en los outputs del stack (no se escribe en el repo); para probar: `scripts/crear_usuario.sh` → `scripts/login.sh` → `scripts/chat.sh`. **Autenticación con JWT de Cognito** (ADR-010); equipos = grupos `team-soporte` y `team-demo`. **Registro de prompts** desplegado (ADR-011, 2026-12-14) y probado de punta a punta (2026-12-15). Recursos: API Gateway + 3 Lambdas + 3 tablas DynamoDB, todo pago por uso (≈ USD 0 sin tráfico).
- **Bedrock:** ✅ desbloqueado (2026-12-10). Causa del bloqueo: "Método de pago no válido"; se resolvió verificando una tarjeta nueva y dejándola como predeterminada. Formulario de Anthropic registrado y oferta de Marketplace aceptada (Haiku/Sonnet/Opus 5.5). **Disponibles hoy:** Nova (Micro/Lite/Pro) y Claude hasta 4.6 (Haiku 4.5, Sonnet 4.6, Opus 4.6) vía Converse con perfiles `us.`. **No disponibles:** Claude 4.7+ (incluidos 5.5) → `not available for this account` tanto en Converse como en el endpoint Mantle (`bedrock-mantle`, Messages API); parece una restricción de cuenta sobre los modelos más nuevos → pedir acceso por caso de soporte. Las políticas del gateway usan por ahora los modelos disponibles.
- **Cuenta AWS:** cuenta **personal** de Francisco (ya existente, probablemente sin free tier de 12 meses). Perfil local: `genai-personal` — ✅ configurado con `aws login` (2026-12-10), región `us-east-1`, verificado con `sts get-caller-identity`. ✅ Entra con el usuario IAM admin que ya existía en la cuenta personal (ya no como root). Pendiente: activarle MFA. Las contraseñas no se guardan en el repo ni en archivos.
  - ⛔ Los perfiles `default` y `fpercivaldi` de esta Mac pertenecen a **otra cuenta**: no usarlos nunca en este proyecto.
- **Región:** `us-east-1` ✅ confirmada.
- **Presupuesto:** USD 15/mes ✅ confirmado. AWS Budget `genai-platform-mensual` creado (alertas por mail al 50 %, 80 % y 100 % real + 100 % pronosticado). Es de toda la cuenta: cuando haya recursos, evaluar activar el tag `project` como cost allocation tag.
- **Herramientas locales:** AWS CLI v2, Docker, `uv`, Python 3.13 (vía uv), SAM CLI (Homebrew).
- **Repo git:** público en GitHub (`franpercivaldi/genai-platform`), rama `main`.

## Próximos pasos

1. ⏳ Caso de soporte abierto (2026-12-10, tipo Cuenta, gravedad "Pregunta general", respuesta en ~24 h) pidiendo habilitar Claude 4.7+/5.5. Cuando lo habiliten: probar `us.anthropic.claude-sonnet-5-5` por Converse y sumarlos a las políticas.
2. Verificar precios reales en la página de Bedrock y completar `src/gateway/config/models.json` (hoy son estimados).
3. ~~Gateway: derivar `team_id` de la API key~~ ✅ (ADR-009), reemplazado por JWT de Cognito (ADR-010). Pendiente: presupuesto en USD por equipo en el gateway (las cuotas por API key se fueron con las keys).
4. ~~Registro de prompts~~ ✅ (ADR-011), desplegado y probado. Siguiente pieza grande: agente `soporte_fintech` con RAG (S3 Vectors).
5. Rol IAM para GitHub Actions vía OIDC (para evals en CI).
6. Gateway: API Gateway REST corta a los **29 s** aunque la Lambda tenga 90 s de timeout → para respuestas largas, bajar `max_tokens` por política o pasar a streaming / Lambda Function URL más adelante.
7. Métricas EMF: cada combinación equipo × agente × modelo es una métrica distinta de CloudWatch (10 gratis, después ~USD 0,30/mes c/u, prorrateado por hora en que se publica). Con muchos agentes, sacar `Model` de las dimensiones o agregar por agente.

## Registro

### 2026-12-14/15 — Registro de prompts (ADR-011)
- Versiones inmutables numeradas con hash SHA-256 (publicar lo mismo no duplica), alias `prod`/`staging` movidos con `TransactWriteItems` condicionales (409 si cambió), rollback = mover el alias, historial que solo se agrega, dueño = equipo del JWT (otros equipos: 404). Lambda `PromptsFunction` (CRUD); el gateway solo lee, resuelve `prompt: "id@alias"` + `variables` (render en una pasada) y guarda `prompt_id`/`prompt_version` en cada registro de uso. `scripts/api.sh` para cualquier ruta con el token. 78 tests.
- Deploy a dev con change set revisado (14 cambios, sin reemplazos, tablas intactas). Las rutas nuevas tardaron ~1 min en propagarse (403 → 401).
- **Prueba real (13 pasos, OK):** publicar v1/v2 (201), repetir v2 (200, `created: false`), `prod`→v1 → la respuesta empieza con "HOLA"; `prod`→v2 → "BUENAS"; rollback → "HOLA" otra vez, sin deploy; `expected_version` viejo → 409; versión inexistente → 404; falta una variable → 400 sin llamar al modelo. DynamoDB: 3 registros de uso con `prompt_version` 1, 2, 1 (USD 0,00036 c/u). Historial: promote ∅→1, promote 1→2, rollback 2→1, todos con el usuario.
- Observaciones: (1) sin RAG, Haiku **inventó** un horario de atención con total seguridad → justamente lo que resuelve el agente con RAG y citas. (2) Los errores tienen dos formatos (`{"error": ...}` en prompts y `{"statusCode", "message"}` de Powertools en el gateway): unificar. (3) `aws login` y el token de Cognito vencen: cada sesión de pruebas empieza con los dos logins. Si se olvida la contraseña, `crear_usuario.sh` la resetea (es idempotente).

### 2026-12-10 — Sesión 1: diseño y documentación
- Se creó la carpeta del proyecto con README, CLAUDE.md, plan, arquitectura, stack/costos, ADRs y esta bitácora.
- Se investigaron **AWS Emulator** (lanzado nov-2026, emulador local oficial) y el relanzamiento de **Amplify** (re:Invent 2026). Conclusión: el emulador sirve para desarrollo/CI de DynamoDB, S3 y Lambda, pero Bedrock se prueba contra la nube real; Amplify no encaja para el backend y queda como opción de hosting de la consola en la Fase 3.
- Decisiones propuestas: ADR-001 a ADR-008 en `docs/DECISIONES.md`.
- Cuenta: se confirmó que los perfiles por defecto de la Mac son de otra cuenta; se creó el perfil `genai-personal` (cuenta personal, usuario IAM admin existente, no root).
- Región `us-east-1` y presupuesto USD 15/mes confirmados; AWS Budget creado.
- Esqueleto: `pyproject.toml` (uv, Python 3.13, Powertools, boto3, pydantic; dev: pytest, ruff, moto), `template.yaml` (API con API key + usage plan, Lambda de health, tablas `prompts`/`usage`/`approvals` on-demand), `samconfig.toml` (perfil fijado, entornos dev/prod), test de health y workflow `ci.yml` (lint, tests, `sam validate`). Nada desplegado.
- CI: falló `sam validate` en GitHub porque el perfil estaba en `[default.global]` de `samconfig.toml`; se movió solo a deploy/delete/sync/logs.
- Bedrock: modelos disponibles en `us-east-1` (Claude Haiku/Sonnet/Opus 5.5 solo vía inference profile `us.`/`global.`; Nova Micro/Lite/Pro; Titan Embeddings V2). Prueba de invocación bloqueada por la cuenta (ver estado).
- Gateway (`src/gateway/`): catálogo de modelos y políticas en JSON (`premium`/`standard`/`economy`), router con Converse API y fallback solo ante errores transitorios, costo con `Decimal`, registro en DynamoDB + métricas EMF por equipo/agente/modelo, endpoint `POST /v1/chat`. 13 tests (botocore Stubber + moto). Agregado al template con IAM de mínimo privilegio para perfiles cross-region.
- Bedrock desbloqueado (ver estado). Prueba real del `ModelRouter` sin deploy: `economy` → Haiku 4.5 (32/58 tokens, ~1,4 s), `standard` → Sonnet 4.6 (32/70 tokens, ~1,5 s); costo total < USD 0,002.
- Para usar las credenciales de `aws login` desde Python hace falta `botocore[crt]` (agregado como dependencia de desarrollo; en Lambda no se usa).
- Caso de soporte abierto en AWS para habilitar Claude 4.7+/5.5 en la cuenta (el número está en el Centro de soporte, no en el repo).
- **Primer deploy a dev** (con OK de Francisco): `sam build` (dependencias compiladas para Linux ARM64) → change set revisado (15 recursos, todos nuevos) → stack `genai-platform-dev` creado en 62 s.
- Pruebas por la URL pública: `/v1/health` sin key → 200; `/v1/chat` sin key o con key falsa → 403; con key → 200 (`economy` → Haiku 4.5, 622 ms; `standard` → Sonnet 4.6, ~1 s); política inexistente → 400. Registros en la tabla de uso y métricas `CostUSD`/tokens/latencia/fallback en CloudWatch (namespace `GenAIPlatform`). Cold start de la Lambda: ~1,5 s.
- Aprendizaje: una **API key nueva tarda ~1-2 min en propagarse**; mientras tanto API Gateway responde 403 de forma intermitente (algunos nodos ya la conocen y otros no). Confirmado en los logs: el 403 no llegó a la Lambda.
- `scripts/chat.sh`: llama al endpoint leyendo URL y API key del stack (la key no se guarda en archivos).
- Costo de todas las pruebas reales del día: < USD 0,01.
- **Equipo desde la API key** (ADR-009): una key por equipo (`soporte`, `demo`) con tag `team`; el gateway lee el tag (`apigateway:GetApiKey`, caché de 5 min) y atribuye el costo a ese equipo. Sin key / sin equipo → 403 sin llamar al modelo; `team_id` en el body se ignora. Se reemplazó el usage plan automático de SAM por uno explícito (límites por key). 24 tests.
- **JWT con Cognito** (ADR-010, reemplaza ADR-009): user pool (plan Lite, gratis hasta 10.000 usuarios activos), app client público, grupos `team-soporte`/`team-demo`, autorizador de Cognito en API Gateway que exige access token (scope `aws.cognito.signin.user.admin`). El gateway toma equipo y usuario de los claims; `user_id` (`sub`) en cada registro de uso. Se retiraron las API keys. Scripts: `crear_usuario.sh`, `login.sh` (guarda el token en `~/.genai-platform/`, muestra los claims), `chat.sh` (usa el token). 33 tests.
- Pruebas desplegadas sin usuario: sin token, token basura, token falsificado (formato y emisor correctos, firma inventada) y header `x-api-key` viejo → **401**, con **0 invocaciones** de la Lambda. **Prueba positiva OK:** usuario real en `team-soporte` → login → chat con Haiku 4.5 (`economy`, USD 0.00028, 790 ms); la respuesta y el registro de uso traen `team_id: soporte` y el `sub` como `user_id`, sin que el cliente los mande.
- Aprendizajes: `sam validate --lint` no detecta todo: el transform de SAM rechazó del lado de AWS `AuthorizationScopes` sin `Authorizer` explícito en el evento. Un cambio de autorización tarda ~1 min en propagarse en el stage (respuestas mezcladas 401/403 mientras tanto). El AWS CLI v2 en macOS no lee `--cli-input-json` desde un pipe (`file:///dev/stdin` → *Invalid JSON*): los scripts pasan la contraseña en un archivo temporal privado (`mktemp`, 600, se borra al salir); `crear_usuario.sh` valida la política de contraseña antes de llamar a Cognito y es idempotente si un intento quedó a medias.
