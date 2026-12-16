# Plan del proyecto

## Objetivo

Tener, en 2 semanas, un repo público que demuestre una **plataforma GenAI gobernada sobre AWS Bedrock** funcionando de punta a punta, desplegable con `sam deploy`, con evals corriendo en CI y un video/demo de 3 minutos. Después, sumar el agente SDLC y la consola (Fase 3).

## Definición de terminado (MVP)

- [ ] Repo con README en español y diagrama de arquitectura.
- [ ] `sam build && sam deploy` despliega todo desde cero en una cuenta limpia.
- [ ] `sam delete` lo borra todo (sin recursos huérfanos que sigan cobrando).
- [ ] Evals corriendo en GitHub Actions; un PR que empeora el prompt **falla** el pipeline.
- [ ] Guion de demo de 3 minutos (`docs/GUION_DEMO.md`) y, si se puede, video grabado.
- [ ] Costo real del mes documentado (captura de Cost Explorer / Budgets).

## Fases

### Fase 0 — Preparación (día 1)

- [x] Cuenta AWS: la **personal** de Francisco (nunca los perfiles `default`/`fpercivaldi`, que son de otra cuenta).
- [x] Configurar el perfil local `genai-personal` y verificar con `aws sts get-caller-identity --profile genai-personal`.
- [x] Fijar el perfil en `samconfig.toml` (`profile = "genai-personal"`) para que `sam deploy` nunca use el perfil por defecto.
- [ ] Revisar en Billing → Free Tier / Credits qué beneficios quedan en la cuenta personal.
- [x] Confirmar **región** (propuesta: `us-east-1`) y **presupuesto mensual** (propuesta: USD 15).
- [x] Crear AWS Budget con alertas al 50 % / 80 % / 100 % y tags `project=genai-platform`.
- [x] Verificar IDs disponibles con `aws bedrock list-foundation-models` / `list-inference-profiles`.
- [x] Habilitar invocación de modelos en la cuenta (formulario de Anthropic + cuenta autorizada).
- [x] Instalar herramientas locales: SAM CLI, `uv`, Python 3.13 (vía uv), Docker. AWS Emulator queda opcional.
- [ ] `git init`, repo en GitHub, rol IAM para GitHub Actions vía OIDC (sin access keys).

### Fase 1 — Núcleo de plataforma (semana 1)

**1. Gateway de modelos**
- [x] Endpoint `POST /v1/chat` que recibe `{agent_id, team_id, messages, model_policy}` y llama a Bedrock con la **Converse API** (misma interfaz para Claude y Nova).
- [x] Cadena de fallback configurable por agente (p. ej. Claude → Nova Pro → Nova Lite) ante throttling, errores 5xx o timeout; uso de *cross-region inference profiles*.
- [x] Registro por llamada en DynamoDB (`usage`): equipo, agente, modelo, tokens in/out, latencia, costo estimado, si hubo fallback.
- [ ] Métricas en CloudWatch (EMF vía Powertools): costo y tokens por equipo/agente; dashboard.
- [x] Autenticación con JWT de Cognito; equipo = grupo `team-<id>`, usuario (`sub`) en cada registro de uso (ADR-010).
- [ ] Presupuesto en USD por equipo en el gateway (reemplaza las cuotas por API key).
- [x] Tabla de precios por modelo versionada en el repo (fuente: página de precios de Bedrock).

**2. Registro de prompts**
- [x] Tabla `prompts`: PK `prompt_id`, SK `version` (inmutable), con hash, autor, fecha, modelo sugerido y variables.
- [x] Alias (`prod`, `staging`) como puntero a una versión; **rollback = mover el alias** (escritura condicional).
- [x] Endpoints: crear versión, listar, promover alias, rollback. El gateway resuelve `prompt_id@alias` al ejecutar.

**3. Infra base con SAM**
- [ ] `template.yaml` con API, Lambdas, tablas DynamoDB (on-demand), bucket S3, índice S3 Vectors, Guardrail, alarmas.
- [ ] Parámetros por entorno (`dev`, `prod`) en `samconfig.toml`.

### Fase 2 — Agente de ejemplo + evals (semana 2)

**4. Template de agente + agente "soporte fintech"**
- [x] Plantilla `src/agents/catalog/_template/` con `agent.yaml` (modelo, prompt, tools, conocimiento) y prompt base; `scripts/new_agent.py` crea un agente desde la plantilla. (Guardrail y umbrales de eval se suman en sus etapas.)
- [x] Agente `soporte_fintech` creado desde el template: responde en español sobre políticas de "Banco Demo" (ficticio): tarjetas, reclamos, costos, horarios.
- [x] RAG: ingesta de políticas (markdown) → chunking → Titan Text Embeddings V2 → S3 Vectors (búsqueda híbrida vectores + BM25). Respuestas con cita de la fuente.
- [x] Tools mock: `consultar_saldo(cliente_id)` (lectura, sin aprobación) y `abrir_reclamo(cliente_id, motivo)` / `bloquear_tarjeta(...)` (**sensibles: requieren aprobación humana**).

**5. Guardrails + human-in-the-loop**
- [x] Bedrock Guardrail: filtro de información sensible (enmascarar DNI, CBU, tarjeta, email, teléfono), temas denegados (asesoramiento de inversión), filtros de contenido y *contextual grounding check*.
- [x] HITL (con cuatro ojos): cuando el agente pide una tool sensible, se guarda la acción en `approvals` con estado `PENDING` y se responde "tu solicitud quedó pendiente de aprobación". `POST /v1/approvals/{id}` aprueba/rechaza y recién ahí se ejecuta la tool. Todo queda auditado.

**6. Evals automáticas**
- [ ] Dataset dorado `evals/datasets/soporte_fintech.jsonl` (~30-40 casos): preguntas de política, casos con PII, pedidos fuera de alcance, intentos de prompt injection, acciones sensibles.
- [ ] Métricas: corrección según rúbrica (LLM-as-judge con un modelo distinto al evaluado), grounding/citas, que no filtre PII, que pida aprobación cuando corresponde (chequeo determinístico), latencia y costo por caso.
- [ ] Umbrales en `agent.yaml`; el runner devuelve exit code ≠ 0 si alguno no se cumple.
- [ ] GitHub Actions: `ci.yml` (lint + tests unitarios en cada PR, sin AWS) y `evals.yml` (evals contra Bedrock cuando cambian prompts/agentes, con OIDC). Reporte como comentario en el PR.

**7. Cierre del MVP**
- [ ] Diagrama final, README con capturas, guion de demo de 3 min, `sam delete` probado.

### Fase 3 — Después del MVP

- **Agente SDLC spec-driven**: PRD → RFC → épicas/historias en Jira → implementación en PR con loop **ejecutor / revisor** y quality gate de SonarQube; las specs viven en el repo y son la fuente de verdad.
- **Consola React + TypeScript**: catálogo de agentes, prompts y versiones (con rollback desde la UI), aprobaciones pendientes, métricas de costo y calidad. Hosting en S3 + CloudFront (o Amplify Hosting, ver `STACK_Y_COSTOS.md`). Auth con Cognito.
- Opcional: observabilidad con OpenTelemetry, evaluación de Bedrock AgentCore / Strands Agents como runtime alternativo.

## Guion de demo (borrador, 3 minutos)

1. (0:00) Problema: equipos que quieren agentes vs. riesgo, costo y calidad sin control.
2. (0:20) Diagrama: gateway, registro de prompts, agente, guardrails, evals.
3. (0:45) Pregunta al agente con un DNI en el texto → respuesta con cita y PII enmascarada.
4. (1:15) "Bloqueá mi tarjeta" → queda pendiente → aprobación → se ejecuta y se audita.
5. (1:45) Dashboard de costo por equipo/agente; forzar fallback de modelo.
6. (2:15) PR que empeora el prompt → evals fallan en GitHub Actions → rollback del alias.
7. (2:45) Cierre: `sam deploy` reproducible y costo mensual real.

## Uso en CV / LinkedIn

Se presenta como **proyecto personal de portfolio**, con link al repo y al video. No se presenta como experiencia laboral.
