"""Conocimiento de los agentes (RAG): chunking, embeddings y búsqueda en S3 Vectors (ADR-012).

Flujo:
  ingesta (scripts/ingest.py):  markdown → fragmentos por sección → embedding (Titan V2)
                                → S3 Vectors (vector + metadata: texto, fuente, sección)
  consulta (en cada pedido):    pregunta → embedding → búsqueda HÍBRIDA en S3 Vectors
                                (similitud de vectores + BM25 por palabras, fusionados con RRF)
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import boto3

EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
EMBEDDING_DIMENSIONS = 1024  # Titan V2 admite 256, 512 o 1024; tiene que coincidir con el índice
MAX_CHUNK_CHARS = 1500
TEXT_KEY = "text"  # metadata con el texto del fragmento: no filtrable, sí buscable por BM25


@dataclass(frozen=True)
class Chunk:
    key: str  # estable (fuente + sección): re-ingestar reemplaza en vez de duplicar
    source: str  # archivo de origen, p. ej. "tarjetas.md"
    category: str  # nombre del archivo sin extensión: sirve para filtrar
    title: str  # "Documento — Sección", lo que se muestra al citar
    text: str


@dataclass(frozen=True)
class Passage:
    """Un fragmento recuperado para una pregunta."""

    key: str
    source: str
    title: str
    text: str
    distance: float | None = None


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def chunk_markdown(markdown: str, source: str) -> list[Chunk]:
    """Un fragmento por sección `##`, con el título del documento y de la sección adelante.

    Por qué por sección y no cada N caracteres: las políticas ya vienen escritas en unidades
    con sentido completo ("Pérdida o robo de tarjeta"). Cortar a mitad de una regla mezcla
    temas y empeora tanto la búsqueda como la cita. Solo si una sección es muy larga se parte
    por párrafos.
    """
    lines = markdown.strip().splitlines()
    doc_title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), source)
    category = Path(source).stem
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections and not line.startswith("# "):
            sections[-1][1].append(line)

    chunks: list[Chunk] = []
    for heading, body_lines in sections:
        body = "\n".join(body_lines).strip()
        if not body:
            continue
        title = f"{doc_title} — {heading}"
        parts = _split_long(body)
        for i, part in enumerate(parts):
            suffix = f"-{i + 1}" if len(parts) > 1 else ""
            chunks.append(
                Chunk(
                    key=f"{category}#{slugify(heading)}{suffix}",
                    source=source,
                    category=category,
                    title=title,
                    # El título va dentro del texto: aporta contexto al embedding y a BM25.
                    text=f"{title}\n\n{part}",
                )
            )
    return chunks


def _split_long(body: str) -> list[str]:
    if len(body) <= MAX_CHUNK_CHARS:
        return [body]
    parts, current = [], ""
    for paragraph in body.split("\n\n"):
        if current and len(current) + len(paragraph) > MAX_CHUNK_CHARS:
            parts.append(current.strip())
            current = ""
        current += paragraph + "\n\n"
    if current.strip():
        parts.append(current.strip())
    return parts


def load_chunks(folder: Path) -> list[Chunk]:
    chunks = []
    for path in sorted(folder.glob("*.md")):
        if path.name.lower() != "readme.md":
            chunks += chunk_markdown(path.read_text(encoding="utf-8"), path.name)
    keys = [c.key for c in chunks]
    if len(keys) != len(set(keys)):
        raise ValueError("Hay secciones con el mismo título en un documento: las claves chocan")
    return chunks


class Embedder:
    """Texto → vector con Amazon Titan Text Embeddings V2 (~USD 0,02 por millón de tokens)."""

    def __init__(self, client=None):
        self._client = client or boto3.client("bedrock-runtime")

    def embed(self, text: str) -> list[float]:
        response = self._client.invoke_model(
            modelId=EMBEDDING_MODEL_ID,
            body=json.dumps(
                {"inputText": text, "dimensions": EMBEDDING_DIMENSIONS, "normalize": True}
            ),
        )
        return json.loads(response["body"].read())["embedding"]


class VectorIndex:
    """Un índice de S3 Vectors (un índice por agente)."""

    def __init__(self, index_name: str, bucket_name: str | None = None, client=None):
        self.index_name = index_name
        self.bucket_name = bucket_name or os.environ["VECTOR_BUCKET"]
        self._client = client or boto3.client("s3vectors")

    def _target(self) -> dict:
        return {"vectorBucketName": self.bucket_name, "indexName": self.index_name}

    def put(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        items = [
            {
                "key": c.key,
                "data": {"float32": v},
                "metadata": {
                    "source": c.source,
                    "category": c.category,
                    "title": c.title,
                    TEXT_KEY: c.text,
                },
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(items), 100):  # en tandas (la API acepta hasta 500)
            self._client.put_vectors(**self._target(), vectors=items[start : start + 100])

    def keys(self) -> set[str]:
        keys, token = set(), None
        while True:
            page = self._client.list_vectors(
                **self._target(), maxResults=500, **({"nextToken": token} if token else {})
            )
            keys |= {v["key"] for v in page.get("vectors", [])}
            token = page.get("nextToken")
            if not token:
                return keys

    def delete(self, keys: list[str]) -> None:
        for start in range(0, len(keys), 100):
            self._client.delete_vectors(**self._target(), keys=keys[start : start + 100])

    def query(
        self,
        vector: list[float],
        text: str | None,
        top_k: int,
        filter: dict | None = None,
    ) -> list[Passage]:
        request = {
            **self._target(),
            "topK": top_k,
            "queryVector": {"float32": vector},
            "returnMetadata": True,
            "returnDistance": True,
        }
        if text:  # híbrida: además de similitud semántica, coincidencia de palabras (BM25)
            request["queryTexts"] = [{"text": text[:1024], "metadataKey": TEXT_KEY}]
        if filter:
            request["filter"] = filter
        response = self._client.query_vectors(**request)
        return [
            Passage(
                key=v["key"],
                source=v.get("metadata", {}).get("source", ""),
                title=v.get("metadata", {}).get("title", v["key"]),
                text=v.get("metadata", {}).get(TEXT_KEY, ""),
                distance=v.get("distance"),
            )
            for v in response.get("vectors", [])
        ]


class Retriever:
    def __init__(self, index: VectorIndex, embedder: Embedder, hybrid: bool = True):
        self._index, self._embedder, self._hybrid = index, embedder, hybrid

    def retrieve(self, question: str, top_k: int = 5, filter: dict | None = None) -> list[Passage]:
        vector = self._embedder.embed(question)
        return self._index.query(vector, question if self._hybrid else None, top_k, filter)


def sync_index(chunks: list[Chunk], index: VectorIndex, embedder: Embedder) -> dict:
    """Deja el índice igual a los documentos: agrega/actualiza todo y borra lo que ya no existe.

    Las claves son estables, así que re-ingestar después de editar un documento reemplaza sus
    fragmentos; una sección eliminada del markdown también desaparece del índice.
    """
    vectors = [embedder.embed(c.text) for c in chunks]
    index.put(chunks, vectors)
    stale = sorted(index.keys() - {c.key for c in chunks})
    if stale:
        index.delete(stale)
    return {"upserted": len(chunks), "deleted": len(stale)}
