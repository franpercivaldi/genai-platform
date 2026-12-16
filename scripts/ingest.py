"""Carga (o actualiza) la base de conocimiento de un agente en S3 Vectors.

    AWS_PROFILE=genai-personal uv run python scripts/ingest.py soporte_fintech \
        [--env dev] [--dry-run]

Lee knowledge/<agent_id>/*.md, los parte por sección, calcula los embeddings con Titan V2 y
deja el índice igual a los documentos (agrega, reemplaza y borra lo que ya no está).
Cuesta fracciones de centavo (Titan V2: ~USD 0,02 por millón de tokens). --dry-run solo
muestra los fragmentos, sin llamar a AWS.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import boto3  # noqa: E402

from agents.config import load_agent  # noqa: E402
from agents.knowledge import Embedder, VectorIndex, load_chunks, sync_index  # noqa: E402


def stack_output(env: str, key: str) -> str:
    stack = boto3.client("cloudformation").describe_stacks(StackName=f"genai-platform-{env}")
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack["Stacks"][0]["Outputs"]}
    return outputs[key]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("agent_id")
    parser.add_argument("--env", default="dev")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    config = load_agent(args.agent_id)
    if not config.retrieval:
        sys.exit(f"El agente {args.agent_id} no tiene `retrieval` en su agent.yaml")
    chunks = load_chunks(ROOT / "knowledge" / args.agent_id)
    print(f"{len(chunks)} fragmentos en knowledge/{args.agent_id}/")
    for c in chunks:
        print(f"  {c.key:<45} {len(c.text):>5} caracteres")
    if args.dry_run:
        return

    index = VectorIndex(config.retrieval.index, stack_output(args.env, "VectorBucketName"))
    result = sync_index(chunks, index, Embedder())
    print(
        f"Índice {config.retrieval.index}: {result['upserted']} cargados, "
        f"{result['deleted']} borrados"
    )


if __name__ == "__main__":
    main()
