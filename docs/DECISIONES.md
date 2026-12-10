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
- **Estado:** propuesta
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
