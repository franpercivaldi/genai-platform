# Stack, desarrollo local y costos

## Stack elegido

Todo lo que se usa es lo mismo que usaría una empresa en producción sobre AWS. Lo que cambia respecto de una empresa grande es la escala y la organización de cuentas (ver más abajo).

| Capa | Tecnología | Por qué |
|---|---|---|
| Lenguaje backend | **Python 3.13** en Lambda **arm64** (Graviton) | Ecosistema de IA/evals, boto3 al día con Bedrock; arm64 es más barato |
| Librerías | **Powertools for AWS Lambda** (logs, métricas EMF, trazas, validación), `boto3`, `pydantic` | Estándar de facto en serverless Python en producción |
| Gestión de dependencias | **uv** | Rápido, lockfile reproducible |
| API | **API Gateway REST** con autorizador de Cognito (JWT) | Valida el token antes de invocar la Lambda; throttling general del stage |
| Identidad | **Amazon Cognito** (user pool, plan Lite) | Login, JWT firmados, grupos = equipos; 10.000 usuarios activos/mes gratis |
| Cómputo | **AWS Lambda** | Pago por uso, cero costo en reposo |
| Datos | **DynamoDB** on-demand (prompts, usage, approvals) | Serverless, sin costo fijo |
| Documentos | **S3** | Fuente de las políticas para RAG |
| Vectores | **S3 Vectors** | Sin mínimo mensual (a diferencia de OpenSearch Serverless) |
| Modelos | **Amazon Bedrock**: Claude (Anthropic) y Amazon Nova vía **Converse API**; **Titan Text Embeddings V2** | Multi-modelo con una sola interfaz; fallback entre proveedores |
| Seguridad IA | **Bedrock Guardrails** | PII, temas denegados, grounding, gestionado |
| IaC | **AWS SAM** (CloudFormation) | Simple para serverless, `sam deploy` reproducible, `sam local` |
| CI/CD | **GitHub Actions** + rol IAM vía **OIDC** | Sin credenciales largas en el repo |
| Observabilidad | **CloudWatch** (logs, métricas, dashboard, alarmas) + **X-Ray** | Nativo, sin costo fijo relevante |
| Tests | **pytest** + stubs de boto3 / AWS Emulator | Tests unitarios sin tocar la nube |
| Fase 3 | **React + TypeScript** (Vite), login con el mismo Cognito, S3 + CloudFront | Consola de la plataforma |

**IDs de modelos**: no se hardcodean en los docs. En la Fase 0 se listan los disponibles en la región elegida (`aws bedrock list-foundation-models`, `aws bedrock list-inference-profiles`) y se definen en `agent.yaml`. Candidatos: un Claude Sonnet o Haiku vigente como primario, Amazon Nova Pro / Lite como fallback y Nova Micro o Haiku como modelo barato para clasificación.

## Desarrollo local: AWS Emulator, SAM local y mocks

En noviembre de 2026 AWS lanzó **AWS Emulator**, un emulador local oficial y sin costo de servicio: se apuntan la AWS CLI y los SDKs a un endpoint local en vez de la nube, sin necesidad de cuenta ni de desplegar. Está pensado para desarrollo, tests y CI, **no para producción**, y la fidelidad respecto de AWS real varía por servicio (AWS publica una página de fidelidad por release). Llega en un momento en que LocalStack cambió su edición Community por una imagen que pide cuenta y token.

Cómo lo usamos en este proyecto:

| Necesidad | Herramienta local | Nube real |
|---|---|---|
| DynamoDB, S3, Lambda (lógica de gateway, registro, approvals) | **AWS Emulator** (si cubre bien estos servicios; verificar en su página de fidelidad) o stubs de boto3 | Solo para pruebas de integración |
| Invocar una Lambda con su evento | `sam local invoke` / `sam local start-api` | — |
| Llamadas a Bedrock (modelos, guardrails, embeddings) | **Mocks / respuestas grabadas** en tests unitarios. Un emulador no reproduce la calidad de un modelo | **Sí**: evals y demo usan Bedrock real (esto es lo que cuesta) |

Conclusión: el emulador ahorra tiempo y plata en el "plumbing", pero la parte de IA (modelos, guardrails, evals) se valida contra Bedrock real, con presupuesto controlado.

## ¿Y Amplify?

En re:Invent 2026 AWS relanzó **Amplify ("Gen 3")** como competidor directo de Vercel: un comando para hosting + Postgres gestionado + auth + API de datos generada, con planes de precio fijo (Basic gratis, Pro USD 20/mes, Pro Plus USD 45/mes según la cobertura de prensa) y pensado para que lo usen agentes de código. Hosting con adaptadores SSR para Next.js, Nuxt, Astro y SvelteKit.

Para este proyecto:
- **El backend de Amplify no encaja**: nuestra plataforma ya es serverless (Lambda + DynamoDB + Bedrock) y el valor del portfolio está justamente en diseñar esa infraestructura con IaC estándar. La comunidad también criticó el lock-in (SDK y config propios de Amplify) y que al agotar el plan el backend se pausa.
- **Para la consola React (Fase 3)** hay dos opciones válidas: S3 + CloudFront declarado en el mismo `template.yaml` (todo en una sola IaC, más "enterprise"), o **Amplify Hosting** en el plan gratis (deploy por branch y previews sin esfuerzo). Se decide en la Fase 3; la preferencia inicial es S3 + CloudFront.

## Qué haría distinto una empresa grande (y cómo lo mostramos)

| En una empresa | En este proyecto |
|---|---|
| Multi-cuenta con AWS Organizations / Control Tower (dev, staging, prod separadas) | Una cuenta, entornos `dev` y `prod` como stacks separados; se documenta cómo se separaría |
| SSO (IAM Identity Center) | Usuario personal + rol OIDC para CI |
| Revisión de seguridad / compliance | Guardrails, IAM mínimo privilegio, logs sin PII, auditoría de aprobaciones |
| FinOps | Costo por equipo/agente + AWS Budgets + tags |

## Costos estimados (a confirmar en la Fase 0)

Estimación para un mes de desarrollo + demo con poco tráfico. Son órdenes de magnitud, no precios cerrados: se revisan contra la página de precios de Bedrock y el Pricing Calculator antes de desplegar.

| Ítem | Estimado mensual |
|---|---|
| Lambda, API Gateway, DynamoDB on-demand, S3, CloudWatch básico | ≈ USD 0-2 (gran parte dentro del free tier) |
| S3 Vectors (unos cientos de vectores) | centavos |
| Titan Embeddings V2 (ingesta de políticas) | centavos |
| Bedrock Guardrails (por unidades de texto procesadas) | < USD 1 |
| Modelos (desarrollo + demo + evals en CI: ~40 casos × 2 llamadas por corrida) | ≈ USD 3-10 según modelo y cantidad de corridas |
| **Total objetivo** | **< USD 15/mes**, con AWS Budget y alertas |

Controles de gasto: AWS Budget con alertas, `max_tokens` por agente, evals solo cuando cambian prompts/agentes, modelos baratos como juez cuando alcance la calidad, `sam delete` cuando no se use.

**Free tier**: desde julio de 2025 las cuentas **nuevas** reciben hasta USD 200 en créditos (USD 100 al registrarse + hasta USD 100 por usar servicios como Bedrock). La cuenta personal de este proyecto ya existía, así que no aplica. Lo que sí sigue vigente en cuentas viejas son las ofertas **"always free"** (por ejemplo, el millón de requests mensuales de Lambda y la capa gratuita de DynamoDB): con eso la infraestructura queda prácticamente en cero y el gasto real son los modelos de Bedrock. Se verifica en Billing → Free Tier.

## Fuentes

- AWS Emulator: [AWS News Blog](https://aws.amazon.com/blogs/aws/test-your-applications-against-aws-locally-with-aws-emulator/), [InfoWorld](https://www.infoworld.com/article/4247383/aws-unveils-local-emulator-service-to-help-enterprises-accelerate-app-development-and-testing.html), [Techzine](https://www.techzine.eu/news/devops/145809/aws-emulator-lets-developers-test-apps-locally/), [documentación](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.md), [InfoQ sobre LocalStack](https://www.infoq.com/news/2026/02/localstack-aws-community)
- Amplify: [InfoQ — relanzamiento de Amplify](https://infoq.com/news/2026/12/aws-amplify-relaunch-postgres), [Encore — Vercel vs Amplify](https://encore.dev/articles/vercel-vs-aws-amplify)
- Free tier: [AWS What's New (jul 2025)](https://aws.amazon.com/about-aws/whats-new/2025/07/aws-free-tier-credits-month-free-plan), [AWS Free Tier FAQs](https://aws.amazon.com/free/faqs/)
