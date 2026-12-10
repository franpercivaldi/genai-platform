# genai-platform — Plataforma de agentes gobernada sobre AWS Bedrock

> Proyecto personal de portfolio. Estado: **en construcción** — gateway de modelos (Claude + Nova con fallback y costo por equipo/agente) desplegado en AWS; registro de prompts, agente, guardrails y evals en camino. Ver [`docs/BITACORA.md`](docs/BITACORA.md).

Una plataforma interna, del estilo de las que arman los equipos de plataforma de IA en bancos y fintechs, para que distintos equipos creen agentes de IA **sin perder control**: cada llamada a un modelo pasa por un gateway que aplica fallback y registra costo por equipo y por agente; los prompts están versionados y se pueden revertir; los agentes salen de un template con guardrails y aprobación humana para acciones sensibles; y ningún cambio llega a producción si las evals automáticas bajan la calidad.

## Qué incluye el MVP

| Componente | Qué hace | Servicios AWS |
|---|---|---|
| **Gateway de modelos** | Un solo endpoint para Claude y Amazon Nova, con cadena de fallback, límites por equipo y registro de tokens y costo por equipo / agente | API Gateway, Lambda, Bedrock (Converse API), DynamoDB, CloudWatch |
| **Registro de prompts** | Prompts versionados e inmutables, alias `prod`/`staging`, rollback en un paso | DynamoDB, Lambda |
| **Agente de ejemplo: soporte fintech** | Agente RAG en español sobre políticas de un banco ficticio, con tools mock (consultar saldo, abrir reclamo) | Bedrock, S3 Vectors, Titan Embeddings V2, Lambda |
| **Guardrails + human-in-the-loop** | Enmascarado de datos personales (PII), temas prohibidos, chequeo de grounding; las acciones sensibles quedan pendientes hasta que una persona las aprueba | Bedrock Guardrails, DynamoDB, API Gateway |
| **Evals en CI** | Dataset dorado + LLM-as-judge; el pipeline falla si la calidad baja del umbral | GitHub Actions (OIDC), Bedrock |
| **Infra como código** | Todo se despliega con `sam deploy` | AWS SAM / CloudFormation |

Fase 3 (después del MVP): **agente SDLC spec-driven** (PRD → RFC → épicas en Jira → PR con loop ejecutor/revisor y quality gate de SonarQube) y **consola React** con catálogo de agentes, prompts y métricas.

## Documentación

- [Plan y fases](docs/PLAN.md)
- [Arquitectura](docs/ARQUITECTURA.md)
- [Stack, desarrollo local y costos](docs/STACK_Y_COSTOS.md)
- [Decisiones de arquitectura (ADRs)](docs/DECISIONES.md)
- [Bitácora / estado](docs/BITACORA.md)

## Por qué existe

Para practicar y mostrar, de punta a punta, lo que pide un rol de AI Engineer en una empresa que usa IA generativa en producción: gobierno de modelos y costos, seguridad (PII, guardrails, aprobación humana), calidad medible (evals en CI) e infraestructura reproducible en AWS.
