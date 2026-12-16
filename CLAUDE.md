# CLAUDE.md — genai-platform

Contexto para cualquier sesión de Claude Code que trabaje en este repo. Leer esto primero, después `docs/BITACORA.md` (estado actual) y `docs/PLAN.md` (qué sigue).

## Qué es

Proyecto **personal de portfolio** de Francisco Percivaldi: una **plataforma de agentes de IA gobernada sobre AWS Bedrock** (gateway de modelos con costos por equipo, registro de prompts versionado, agente RAG con guardrails y human-in-the-loop, evals automáticas en CI, infra como código con SAM).

Objetivo: mostrar en CV / LinkedIn / entrevistas experiencia concreta en plataformas GenAI gobernadas sobre Bedrock y en SDLC con agentes, para postular a puestos de **AI Engineer en LATAM (en español)**.

## Reglas para trabajar acá

1. **Responder siempre en español.** Código, nombres de archivos e identificadores en inglés; docs, README, commits y comentarios de negocio en español.
2. **No gastar plata en AWS sin OK explícito de Francisco.** Antes de cualquier `sam deploy`, creación de recursos o corrida de evals contra Bedrock: confirmar cuenta, región y presupuesto. La cuenta/región/presupuesto aprobados se registran en `docs/BITACORA.md`.
   - **Nunca usar los perfiles AWS `default` ni `fpercivaldi`**: pertenecen a otra cuenta AWS que no es la de este proyecto. Este proyecto usa **solo** el perfil `genai-personal` (cuenta personal). Todo comando AWS/SAM lleva `--profile genai-personal` (o `AWS_PROFILE=genai-personal`), y antes de crear recursos se verifica con `aws sts get-caller-identity --profile genai-personal`.
   - No escribir IDs de cuenta, emails ni datos personales en el repo (es público).
   - **GitHub:** el repo es de la cuenta personal `franpercivaldi`, que en la máquina **no** es la cuenta activa de `gh`. No cambiar la cuenta activa (`gh auth switch`): para comandos `gh` usar `GH_TOKEN=$(gh auth token --user franpercivaldi) gh ...`. `git push` ya funciona: el repo tiene un credential helper local que usa esa cuenta.
3. **No inventar experiencia.** Es un proyecto personal; en README y textos de CV se presenta como tal ("proyecto de portfolio"), nunca como trabajo en una empresa.
4. **No usar marcas ni datos reales.** El caso fintech es de un banco ficticio ("Banco Demo"); datos de clientes son sintéticos.
5. **No tocar otros proyectos** de `PersonalProyects/` (en especial `cv-automation`).
6. **Mantener la bitácora:** al terminar una sesión de trabajo, agregar una entrada en `docs/BITACORA.md` (qué se hizo, qué quedó pendiente, decisiones nuevas). Las decisiones de arquitectura van en `docs/DECISIONES.md` como ADR.
7. **Sin OpenSearch Serverless** (mínimo mensual caro). Vectores en **S3 Vectors**.

## Mapa de documentos

| Archivo | Para qué |
|---|---|
| `README.md` | Presentación pública del proyecto (lo que ve un reclutador) |
| `docs/PLAN.md` | Fases, entregables, checklist y definición de terminado |
| `docs/ARQUITECTURA.md` | Diagrama y descripción de cada componente |
| `docs/STACK_Y_COSTOS.md` | Tecnologías elegidas, desarrollo local, costos estimados, AWS Emulator / Amplify |
| `docs/DECISIONES.md` | ADRs: qué se decidió y por qué |
| `docs/BITACORA.md` | Estado actual y registro por sesión |

## Stack (resumen)

Python 3.13 en Lambda (arm64) · API Gateway REST · DynamoDB · S3 + S3 Vectors · Bedrock (Converse API, Claude + Amazon Nova, Titan Embeddings V2, Guardrails) · AWS SAM · GitHub Actions con OIDC · Powertools for AWS Lambda · pytest · `uv`. Fase 3: React + TypeScript (consola) y agente SDLC.

## Comandos

```bash
uv sync                      # dependencias (Python 3.13 gestionado por uv)
uv run ruff check . && uv run ruff format .   # lint + formato
uv run pytest                # tests unitarios (sin AWS)
uv export --no-dev --no-hashes --no-emit-project -o src/requirements.txt   # tras cambiar dependencias (lo usa sam build)
AWS_PROFILE=genai-personal PYTHONPATH=src uv run python <script>   # llamar a Bedrock real desde local (cuesta; requiere botocore[crt], ya en dev)
sam validate --lint          # validar template (samconfig ya fija perfil genai-personal y región)
sam build && sam local invoke HealthFunction   # prueba local de una Lambda (requiere Docker)
uv run python -m evals.run --agent soporte_fintech   # evals (usa Bedrock real: cuesta)
sam deploy                   # dev (entorno "default" de samconfig). SOLO con OK de Francisco
scripts/crear_usuario.sh <usuario> <equipo>   # alta de usuario en Cognito (pide la contraseña; la corre Francisco)
scripts/login.sh <usuario>   # login: guarda el access token en ~/.genai-platform/ y muestra sus claims
scripts/chat.sh "mensaje" [economy|standard|premium]   # probar el gateway desplegado con el token (cuesta centavos)
scripts/api.sh GET /v1/prompts/<id>   # cualquier ruta de la API con el token (ej.: publicar/promover prompts)
AWS_PROFILE=genai-personal uv run python scripts/ingest.py soporte_fintech   # cargar/actualizar el conocimiento en S3 Vectors (--dry-run: sin AWS)
scripts/publish_prompt.sh soporte_fintech prod   # publicar prompt.md del agente en el registro y promover el alias
scripts/api.sh POST /v1/agents/soporte_fintech/invoke '{"messages":[{"role":"user","content":"..."}]}'   # invocar el agente
uv run python scripts/new_agent.py <agent_id> <equipo>   # agente nuevo desde la plantilla
scripts/api.sh GET /v1/approvals            # aprobaciones pendientes del equipo del token
scripts/api.sh POST /v1/approvals/<id>/decision '{"decision":"approve"}'   # aprobar (otra persona, no quien pidió)
```
