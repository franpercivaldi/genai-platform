# Decisiones de arquitectura (ADRs)

Formato corto: contexto → decisión → alternativas → consecuencias. Estado: `propuesta` hasta que se implementa, `aceptada` después.

---

## ADR-001 — Vectores en S3 Vectors (no OpenSearch Serverless)
- **Estado:** propuesta
- **Contexto:** El RAG necesita un vector store. OpenSearch Serverless tiene un mínimo mensual por OCUs que no se justifica en un proyecto personal.
- **Decisión:** S3 Vectors con embeddings de Titan Text Embeddings V2; ingesta propia (chunking + metadata).
- **Alternativas:** pgvector en Aurora Serverless v2 (más flexible en SQL, pero costo base); Bedrock Knowledge Bases sobre S3 Vectors (menos código, menos control sobre chunking y evals de retrieval).
- **Consecuencias:** costo casi nulo en reposo; hay que escribir la ingesta. Bedrock Knowledge Bases queda como mejora posible.

## ADR-002 — Converse API como interfaz única hacia los modelos
- **Estado:** propuesta
- **Contexto:** El gateway tiene que hablar con Claude y Nova y poder cambiar de uno a otro en un fallback.
- **Decisión:** usar `bedrock-runtime` **Converse API** (tool use y guardrails incluidos).
- **Alternativas:** `InvokeModel` con el formato nativo de cada proveedor; SDK de Anthropic para Bedrock (acceso a features específicas de Claude, pero dos caminos de código).
- **Consecuencias:** un solo formato de mensajes y de uso de tokens; si se necesita una feature exclusiva de Claude se agrega un adaptador puntual.

## ADR-003 — Loop de agente propio en Lambda (sin framework en el MVP)
- **Estado:** propuesta
- **Contexto:** Todas las llamadas deben pasar por el gateway (costos, fallback, guardrails). Frameworks y runtimes gestionados (Strands Agents, Bedrock Agents, Bedrock AgentCore) llaman a Bedrock por su cuenta o agregan costo/infra.
- **Decisión:** loop de tool use propio y chico, configurado por `agent.yaml`.
- **Alternativas:** Strands Agents con un *model provider* que apunte al gateway; Bedrock AgentCore Runtime.
- **Consecuencias:** control total y fácil de explicar en entrevista; se reevalúa AgentCore/Strands en la Fase 3.

## ADR-004 — Registro de prompts propio en DynamoDB
- **Estado:** propuesta
- **Contexto:** Se necesita versionado inmutable, alias y rollback, y trazar qué versión produjo cada respuesta.
- **Decisión:** tabla DynamoDB (`prompt_id`, `version`) + alias con escritura condicional.
- **Alternativas:** Bedrock Prompt Management (gestionado, pero menos control sobre alias/rollback y metadata de evals).
- **Consecuencias:** más código, pero portable y demostrable; integración directa con evals y costos.

## ADR-005 — Human-in-the-loop con tabla de aprobaciones
- **Estado:** aceptada; implementada en ADR-013 (2026-12-16)
- **Contexto:** Las tools sensibles (abrir reclamo, bloquear tarjeta) no se pueden ejecutar sin una persona.
- **Decisión:** DynamoDB `approvals` + endpoint de aprobación; ejecución idempotente tras aprobar.
- **Alternativas:** Step Functions con *callback* (`waitForTaskToken`): más robusto para flujos largos, agrega otro servicio.
- **Consecuencias:** simple para el MVP; migrar a Step Functions si los flujos crecen.

## ADR-006 — AWS SAM como IaC
- **Estado:** propuesta
- **Contexto:** El deploy tiene que ser reproducible con un comando y la infra es 100 % serverless.
- **Decisión:** AWS SAM.
- **Alternativas:** AWS CDK (más expresivo, TypeScript/Python), Terraform (multi-cloud).
- **Consecuencias:** `sam deploy` / `sam delete` / `sam local`; si el proyecto crece, CDK es el paso natural.

## ADR-007 — Desarrollo local con AWS Emulator + mocks de Bedrock
- **Estado:** propuesta
- **Contexto:** Desde nov-2026 existe AWS Emulator (oficial, sin costo de servicio). LocalStack Community dejó de ser libre sin cuenta.
- **Decisión:** tests unitarios con stubs/mocks; AWS Emulator para DynamoDB/S3/Lambda si su fidelidad alcanza; Bedrock siempre real en evals.
- **Consecuencias:** CI barata y rápida; las evals son el único paso que gasta en modelos.

## ADR-008 — Consola (Fase 3): S3 + CloudFront antes que Amplify Gen 3
- **Estado:** propuesta
- **Contexto:** Amplify se relanzó (nov-2026) con backend propio en Postgres y planes fijos; el backend de esta plataforma ya existe.
- **Decisión:** preferir S3 + CloudFront en la misma IaC; Amplify Hosting (plan gratis) como alternativa si se quieren previews por branch sin esfuerzo.
- **Consecuencias:** se decide al arrancar la Fase 3.

## ADR-009 — El equipo se deduce de la API key (tag `team`), no del body
- **Estado:** reemplazada por ADR-010 (2026-12-10)
- **Contexto:** El costo se atribuye por equipo. Si el equipo viaja en el body, cualquiera con una key válida puede cargarle su gasto a otro equipo, y los reportes de costo dejan de ser confiables.
- **Decisión:** una API key de API Gateway por equipo, con el tag `team=<id>`, definida en `template.yaml`. API Gateway valida la key y pasa su ID a la Lambda (`requestContext.identity.apiKeyId`); el gateway lee el tag con `apigateway:GetApiKey` (permiso de solo lectura sobre `/apikeys/*`) y lo cachea 5 min por contenedor. Sin key, key desconocida, deshabilitada o sin tag → 403 antes de llamar a un modelo. Si el body trae `team_id`, se ignora.
- **Alternativas:** tabla DynamoDB `api_key_id → team` (otra fuente de verdad que sincronizar); variable de entorno con el mapeo (requiere redeploy de la Lambda al sumar un equipo); autorizador Lambda o Cognito/JWT con claim de equipo (lo correcto con usuarios finales y SSO, demasiado para el MVP).
- **Consecuencias:** alta de equipo = agregar key + asociación al usage plan en el template. Los límites del usage plan (rate y cuota mensual) aplican por key, o sea por equipo. Cambiar el tag de una key tarda hasta 5 min en verse. Las API keys de API Gateway sirven para identificar y limitar, no como autenticación fuerte: para usuarios reales, pasar a JWT.

## ADR-010 — Autenticación con JWT de Cognito; equipo = grupo `team-<id>`
- **Estado:** aceptada (2026-12-10). Reemplaza a ADR-009.
- **Contexto:** Las API keys identifican a una app, no a una persona, no vencen y no son autenticación fuerte. La plataforma necesita saber **quién** hizo cada llamada (auditoría) y a qué equipo cobrarla, y la consola de la Fase 3 va a tener login de usuarios.
- **Decisión:** Amazon Cognito user pool (plan Lite, 10.000 usuarios activos/mes gratis) emite JWT firmados (RS256). API Gateway REST valida el **access token** con un autorizador de Cognito (firma con las claves públicas JWKS, `exp`, emisor y scope `aws.cognito.signin.user.admin`) antes de invocar la Lambda: un token inválido es 401 y no genera costo. El equipo sale del claim `cognito:groups`: el usuario debe pertenecer a exactamente un grupo `team-<id>` (si no, 403). El `sub` del usuario se guarda en cada registro de uso. Sin alta pública de usuarios (solo admin). Tokens de 1 h, refresh de 1 día. Se retiran las API keys; el freno de tráfico pasa a ser un límite general del stage.
- **Alternativas:** mantener API keys (descartado por lo anterior); OAuth *client credentials* (máquina a máquina) en Cognito: correcto para servicios, pero los tokens M2M no tienen capa gratuita; autorizador Lambda propio que valide el JWT (más código y latencia, sin ventaja acá); IdP externo (Auth0, Entra ID) federado a Cognito: el paso natural en una empresa real.
- **Consecuencias:** alta de equipo = agregar un grupo `team-<id>` al template; mover a alguien de equipo = cambiarlo de grupo, sin tocar código. Se pierden las cuotas por equipo del usage plan → reemplazarlas por presupuesto en USD por equipo dentro del gateway (pendiente). API Gateway REST aplana `cognito:groups` a texto: el parser acepta todos los formatos. Para clientes máquina (CI, otros servicios) habrá que sumar client credentials o firmar con IAM (SigV4).

## ADR-011 — Registro de prompts: versiones inmutables + alias en DynamoDB, dueño = equipo
- **Estado:** aceptada (2026-12-10).
- **Contexto:** Los prompts cambian el comportamiento (y el costo) de un agente tanto como el código, pero suelen vivir pegados en el código o en una consola sin historia. Hace falta saber qué versión respondió cada pedido, poder volver atrás en segundos sin redeploy, y que el CI (evals) pueda validar una versión antes de que llegue a producción.
- **Decisión:** una tabla DynamoDB (`PromptsTable`, ya existente) con una partición por prompt (`PROMPT#<id>`): `META` (equipo dueño + contador de versiones), `V#000001…` (versiones **inmutables**: plantilla con `{{variables}}`, hash SHA-256, autor, fecha, política de modelo sugerida), `ALIAS#<nombre>` (puntero a una versión + la anterior) y `LOG#<fecha>#<alias>` (historial de movimientos, solo se agrega). Publicar y mover un alias son **transacciones condicionales** (`TransactWriteItems`): dos publicaciones simultáneas no pueden quedarse con el mismo número y un alias no se mueve si cambió desde que se leyó (409). Rollback = mover el alias a su versión anterior; nunca se borra ni edita una versión. Publicar el mismo contenido dos veces no crea otra versión. El prompt es del equipo que lo creó: los demás reciben 404 (no se revela que existe). El gateway acepta `prompt: "id@alias"` (o `id@N`) + `variables`, renderiza en **una sola pasada** (el texto de una variable nunca se interpreta como plantilla), usa la política sugerida si el pedido no trae una, y guarda `prompt_id` y `prompt_version` en cada registro de uso. Lambda propia (`PromptsFunction`, CRUD sobre la tabla); el gateway solo tiene **lectura**.
- **Alternativas:** Bedrock Prompt Management (versiones y variables nativas, pero sin alias movibles con historial propio ni atribución por equipo, y ata los prompts a la consola de Bedrock); prompts como archivos en el repo (versionado gratis con git, pero cambiar un prompt en producción exige deploy y no hay rollback instantáneo; se usará igual como **origen** de las versiones que publique el CI); S3 con versionado (sin escrituras condicionales entre objetos).
- **Consecuencias:** promover a `prod` hoy lo puede hacer cualquier miembro del equipo dueño; más adelante, un grupo de rol (`role-prompt-admin`) o que solo el CI promueva tras pasar las evals. No hay listado de prompts por equipo (requeriría un índice secundario por `team_id`): se agrega con la consola de la Fase 3. Las versiones no tienen TTL: se guardan para siempre (son pocas y chicas).

## ADR-012 — Agentes: RAG híbrido en S3 Vectors + loop de tools propio sobre el router del gateway
- **Estado:** aceptada (2026-12-15).
- **Contexto:** El agente `soporte_fintech` tiene que responder con las políticas de Banco Demo (y decir "no sé" cuando no están), citar de dónde sale cada dato, consultar datos de clientes con tools y nunca ejecutar por su cuenta acciones con efecto real. En la prueba del registro de prompts, sin contexto, el modelo **inventó** un horario de atención con total seguridad.
- **Decisión:**
  - **Conocimiento:** markdown versionado en `knowledge/<agente>/`, un fragmento por sección `##` (las políticas ya vienen en unidades con sentido; solo se parte por párrafos si una sección supera 1.500 caracteres), con el título del documento y la sección dentro del texto. Embeddings con **Titan Text Embeddings V2** (1024 dimensiones, normalizado, coseno). Un índice de **S3 Vectors** por agente; claves estables (`archivo#seccion`), así que `scripts/ingest.py` deja el índice igual a los documentos (reemplaza y borra lo que ya no está).
  - **Búsqueda híbrida** nativa de S3 Vectors (nov-2026): similitud de vectores + **BM25** sobre el texto con analizador en **español**, fusionados con RRF. En soporte bancario importan términos exactos ("CBU", "48 horas", "Demo Platino") que la búsqueda puramente semántica a veces diluye. El texto va como metadata **no filtrable** (sin el límite de 2 KB) pero buscable.
  - **RAG siempre antes de responder** (no como tool que el modelo decide usar): una sola llamada al modelo en el caso común, comportamiento predecible y más fácil de evaluar. Los fragmentos van numerados en el mensaje del usuario, separados de la consulta (`<documentos>` / `<consulta>`); el modelo cita `[n]` y la API devuelve solo las fuentes efectivamente citadas.
  - **Loop de tool use propio** (sin framework) sobre `ModelRouter` del gateway, en proceso: mismo fallback entre modelos y cada vuelta se registra en el uso con equipo, usuario, agente y versión de prompt. Tope de `max_steps`. Las tools **sensibles** nunca se ejecutan por pedido del modelo (devuelven "requiere aprobación"); la aprobación humana es la próxima etapa (ADR-005). Las tools solo pueden usarse si el `agent.yaml` las habilita.
  - **Un agente es configuración:** `src/agents/catalog/<id>/agent.yaml` (equipo dueño, prompt del registro, política, índice, tools) + `prompt.md` (fuente que `scripts/publish_prompt.sh` publica en el registro). `scripts/new_agent.py` crea uno desde `_template/`. Solo el equipo dueño puede invocarlo.
- **Alternativas:** Bedrock Knowledge Bases (ingesta y retrieval administrados, también sobre S3 Vectors: menos código, pero menos control del chunking y de la búsqueda híbrida, y el objetivo del proyecto es mostrar cómo funciona); OpenSearch Serverless (descartado por el mínimo mensual); RAG como tool (el modelo decide cuándo buscar: más flexible, pero más llamadas y respuestas sin buscar); frameworks de agentes (Strands, LangGraph, Bedrock Agents/AgentCore: se evalúan en la Fase 3; un loop propio de ~100 líneas deja ver cada decisión); el agente llamando al gateway por HTTP (necesitaría su propia credencial y suma latencia: se reutiliza el router como librería, con la misma atribución de costo).
- **Consecuencias:** cambiar el embedder o su dimensión obliga a recrear el índice y re-ingestar. La búsqueda híbrida requiere índice ENHANCED (default de los buckets nuevos). Las citas dependen de que el modelo respete el formato `[n]`: lo van a medir las evals. El agente responde en una sola llamada sincrónica: API Gateway corta a los 29 s, así que `max_steps` se mantiene bajo.

## ADR-013 — Guardrail de plataforma (con grounding en sombra) y aprobaciones con cuatro ojos
- **Estado:** aceptada (2026-12-16). Implementa ADR-005.
- **Contexto:** El agente de soporte recibe texto libre de operadores que puede traer datos personales (DNI, CBU, tarjeta, mails), pedidos fuera de alcance (inversiones) o intentos de prompt injection, y puede pedir acciones con efecto real (bloquear una tarjeta, abrir un reclamo). Ninguna de esas protecciones puede depender solo de que el modelo "se porte bien".
- **Decisión — Guardrail** (`AWS::Bedrock::Guardrail` + versión inmutable, aplicado por la Converse API en cada llamada del agente con `guardrail: true`):
  - **Datos sensibles (ANONYMIZE → `{TIPO}`):** tarjeta, CVV, vencimiento, contraseña, PIN, mail; **regex propias** para DNI, CBU (22 dígitos) y CUIL/CUIT. Decisiones finas: **teléfono y DNI solo en la entrada**. En la salida, el teléfono rompería las respuestas (el 0800 del banco está en las políticas) y la regex del DNI confundiría montos como "12.345.678".
  - **Tema denegado:** asesoramiento de inversión. **Filtros de contenido** (odio, insultos, sexual, violencia, mala conducta) y **PROMPT_ATTACK** sobre la consulta.
  - **Bloques marcados (`guardContent`):** documentos del RAG y resultados de tools = `grounding_source` (fuente de verdad, no se filtran: son internos); la consulta = `query` + `guard_content` (se filtra y se usa para medir relevancia). Los `toolResult` no los evalúa el guardrail, por eso su contenido se agrega también como fuente; si no, una respuesta correcta sobre un saldo parecería "inventada".
  - **Contextual grounding en MODO SOMBRA** (`Action: NONE`, umbrales 0,6 / 0,5): mide y devuelve el puntaje sin bloquear. Se pasa a BLOCK cuando las evals calibren los umbrales; bloquear con umbrales a ojo convierte respuestas correctas en "no puedo responder".
  - **Trace sin datos sensibles:** el trace de Bedrock trae el valor original de cada PII detectado (`match`); la API y los logs solo exponen tipos, acciones y puntajes.
  - **Versión inmutable:** el agente usa `PlatformGuardrailVersion`; cambiar la configuración no afecta a producción hasta cortar una versión nueva.
- **Decisión — Aprobaciones** (tabla `approvals`, Lambda `ApprovalsFunction`):
  - Una tool sensible pedida por el modelo **no se ejecuta**: crea una aprobación `PENDING` (qué, para quién, quién la pidió, la consulta que la originó) y el modelo recibe el número para informarlo.
  - `PENDING → APPROVED → EXECUTED | FAILED`, `PENDING → REJECTED | EXPIRED (24 h)`. Cada transición es una escritura **condicional** (nada se decide ni se ejecuta dos veces; dos supervisores a la vez → 409).
  - **Cuatro ojos:** quien pidió la acción no puede aprobarla (403). Solo el equipo dueño ve y decide (otros: 404).
  - La acción la ejecuta la Lambda de aprobaciones **después** de registrar la aprobación; el agente solo tiene permiso de crear aprobaciones, no de decidirlas. Nada se borra: el ítem es la auditoría.
- **Alternativas:** guardrail solo en el prompt ("no repitas DNI"): no es un control, el modelo puede fallar o ser manipulado; Amazon Comprehend para PII (otro servicio y otra llamada; Guardrails ya lo integra en Converse); grounding en BLOCK desde el día uno (descartado, ver arriba); Step Functions con `waitForTaskToken` para el HITL (más robusto para flujos largos y multi-paso; para una acción puntual, una tabla con transiciones condicionales alcanza); rol "aprobador" (grupo de Cognito) en lugar de cuatro ojos: complementario, se puede sumar.
- **Consecuencias:** costo por llamada del agente ≈ USD 0,001–0,002 extra (filtros por cada 1.000 caracteres). El guardrail no cubre el `/v1/chat` del gateway todavía (pendiente). Probar el flujo completo requiere **dos usuarios** del mismo equipo. Las regex tienen falsos positivos/negativos conocidos (una cuenta de 22 dígitos que no sea CBU se enmascara igual).
