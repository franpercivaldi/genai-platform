# Arquitectura

## Diagrama (MVP)

```mermaid
flowchart LR
    subgraph Clientes
        U[App / curl / consola futura]
        CI[GitHub Actions<br/>evals]
    end

    U -->|login| COG[Cognito<br/>user pool · grupos = equipos]
    COG -->|JWT firmado| U
    U -->|Bearer JWT| APIGW[API Gateway REST<br/>autorizador Cognito]
    CI -->|OIDC| APIGW

    subgraph Plataforma["Plataforma (AWS SAM)"]
        APIGW --> AG[Lambda: agent runtime]
        APIGW --> GW[Lambda: model gateway]
        APIGW --> PR[Lambda: prompt registry]
        APIGW --> AP[Lambda: approvals]

        AG -->|todas las llamadas a modelos| GW
        AG -->|resuelve prompt@alias| PR
        AG -->|búsqueda semántica| SV[(S3 Vectors<br/>políticas)]
        AG -->|tools de lectura| TM[Tools mock<br/>saldo]
        AG -->|tool sensible| APPR[(DynamoDB<br/>approvals)]
        AP --> APPR
        AP -->|al aprobar| TS[Tools mock<br/>reclamo / bloqueo]

        PR --> PT[(DynamoDB<br/>prompts)]
        GW --> UT[(DynamoDB<br/>usage)]
        GW --> CW[CloudWatch<br/>métricas + dashboard]
    end

    subgraph Bedrock["Amazon Bedrock"]
        GR[Guardrails<br/>PII · temas · grounding]
        C[Claude]
        N[Amazon Nova]
        E[Titan Embeddings V2]
    end

    GW -->|Converse API + guardrail| GR
    GR --> C
    GR -.fallback.-> N
    AG --> E
    S3[(S3<br/>documentos fuente)] -->|ingesta| E
    E --> SV
```

## Componentes

### 1. Model gateway (`src/gateway`)
- Única puerta hacia Bedrock. Ningún agente llama a Bedrock directo (salvo embeddings).
- **Identidad = JWT de Cognito** (ADR-010): API Gateway valida el access token antes de invocar la Lambda; el gateway toma el equipo del grupo `team-<id>` del usuario y guarda su `sub` en cada registro de uso. Nunca del body.
- Usa la **Converse API**: misma forma de request/response para Claude y Nova, con tool use y guardrails integrados.
- **Política de modelos por agente**: modelo primario + cadena de fallback + `max_tokens` + timeout. Fallback ante `ThrottlingException`, `ServiceUnavailableException`, `ModelNotReadyException` o timeout.
- **Costos**: calcula costo con `usage.inputTokens/outputTokens` × tabla de precios versionada, y lo guarda en `usage` (PK `team#agent`, SK `timestamp`) + métrica EMF `Cost`, dimensiones `Team`, `Agent`, `Model`.
- **Atribución "nativa" opcional**: *application inference profiles* de Bedrock con tags por equipo para ver el costo en Cost Explorer (se evalúa en Fase 1).

### 2. Prompt registry (`src/prompts`) — ADR-011
- Versiones **inmutables** y numeradas (`prompt_id` + `version`) con hash SHA-256 del contenido; publicar lo mismo dos veces no crea otra versión.
- Alias `prod` / `staging` apuntan a una versión; promover o hacer rollback es una **transacción condicional** sobre el alias (409 si alguien lo movió antes) y queda en un historial que solo se agrega (no se reescribe historia).
- Cada prompt es del **equipo** que lo creó (los demás reciben 404).
- El gateway resuelve `prompt: "id@prod"` + `variables` al ejecutar (render en una sola pasada) y registra qué `prompt_id@version` usó → trazabilidad entre calidad, costo y versión de prompt.
- API: `POST /v1/prompts/{id}/versions`, `GET /v1/prompts/{id}`, `GET /v1/prompts/{id}/versions/{n}`, `PUT /v1/prompts/{id}/aliases/{alias}`, `POST /v1/prompts/{id}/aliases/{alias}/rollback`.

### 3. Agent runtime (`src/agents`) — ADR-012
- **Un agente es configuración**: `src/agents/catalog/<id>/agent.yaml` (equipo dueño, prompt del registro, política de modelo, índice de conocimiento, tools habilitadas) + `prompt.md` (se publica en el registro con `scripts/publish_prompt.sh`). Plantilla en `catalog/_template/` (`scripts/new_agent.py`).
- `POST /v1/agents/{id}/invoke`: solo el equipo dueño. Resuelve el prompt (`id@prod`), recupera contexto, corre el loop y devuelve respuesta, **fuentes citadas**, tools usadas, versión de prompt, modelos, tokens y costo.
- **RAG híbrido**: `knowledge/<id>/*.md` → un fragmento por sección → Titan Embeddings V2 → **S3 Vectors** (`scripts/ingest.py`). En cada pedido: vectores + BM25 en español, fusionados con RRF; top-k con filtro opcional por categoría. Los fragmentos van numerados y el modelo cita `[n]`.
- **Loop de tool use propio** (sin framework) sobre el router del gateway: fallback de modelos y registro de costo por vuelta; tope `max_steps`.
- **Tools** (`src/agents/tools.py`, mock con datos sintéticos): `consultar_saldo` (lectura) y `bloquear_tarjeta` / `abrir_reclamo` (**sensibles**: nunca se ejecutan por pedido del modelo; quedan pendientes de aprobación humana).

### 4. Guardrails + HITL — ADR-013
- **Bedrock Guardrail de plataforma** (versión inmutable) en cada llamada de los agentes con `guardrail: true`: anonimiza tarjeta, CVV, PIN, contraseñas y mails, y con regex propias DNI, CBU y CUIL/CUIT (teléfono y DNI solo en la entrada); deniega asesoramiento de inversión; filtra contenido dañino y prompt injection. **Contextual grounding en modo sombra**: mide (puntaje en la respuesta de la API) sin bloquear, hasta calibrar con las evals.
- Bloques marcados con `guardContent`: documentos y resultados de tools = fuente de verdad; la consulta = se filtra. La API devuelve un resumen del trace **sin valores sensibles**.
- **Approvals** (`/v1/approvals`): una tool sensible crea `PENDING`; otra persona del mismo equipo (**cuatro ojos**) aprueba o rechaza; al aprobar, la Lambda de aprobaciones ejecuta la acción y guarda el resultado. Estados `PENDING → APPROVED → EXECUTED/FAILED`, `REJECTED`, `EXPIRED` (24 h), con transiciones condicionales. Nada se borra.

### 5. Evals (`evals/`)
- Runner en Python que llama al agente desplegado (o local) con cada caso del dataset dorado.
- Graders: determinísticos (¿llamó a la tool correcta? ¿pidió aprobación? ¿hay PII en la salida?) + **LLM-as-judge** con rúbrica (modelo juez distinto del evaluado).
- Resultado: JSON + resumen markdown; exit code ≠ 0 si no se cumplen los umbrales del `agent.yaml`.

## Estructura del repo (prevista)

```
genai-platform/
├── template.yaml            # SAM
├── samconfig.toml           # entornos dev / prod
├── pyproject.toml           # uv
├── src/
│   ├── gateway/             # handler, políticas, fallback, pricing
│   ├── prompts/             # registro de prompts
│   ├── agents/              # runtime de agentes, RAG, tools y catalog/ (agent.yaml + prompt.md)
│   ├── approvals/           # human-in-the-loop
│   └── shared/              # logging, config, clientes AWS
├── knowledge/soporte_fintech/   # políticas ficticias de "Banco Demo" (markdown)
├── evals/                   # runner, graders, rúbricas
├── scripts/                 # new_agent.py, ingest.py, publish_prompt.sh, login/chat/api
├── tests/                   # pytest (sin AWS, con stubs)
├── .github/workflows/       # ci.yml, evals.yml, deploy.yml
└── docs/
```

## Seguridad y gobierno (resumen)

- IAM de mínimo privilegio por Lambda (cada función solo accede a su tabla / modelos permitidos).
- GitHub Actions asume un rol vía **OIDC** (sin access keys guardadas).
- Datos sintéticos únicamente; logs sin PII (el guardrail enmascara antes de loguear).
- Tags `project=genai-platform`, `env=dev|prod` en todos los recursos + AWS Budget con alertas.
