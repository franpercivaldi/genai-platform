"""Tests de chunking, índice vectorial (cliente falso) y sincronización."""

import io
import json
from pathlib import Path

from agents.knowledge import (
    MAX_CHUNK_CHARS,
    Embedder,
    Retriever,
    VectorIndex,
    chunk_markdown,
    load_chunks,
    slugify,
    sync_index,
)

DOC = """# Tarjetas

## Pérdida o robo
Bloqueala desde la app.

Las compras posteriores no son responsabilidad del cliente.

## Sección vacía

## Reposición
Llega en 5 a 7 días hábiles.
"""


def test_slugify():
    assert slugify("Pérdida o robo de tarjeta") == "perdida-o-robo-de-tarjeta"


def test_chunks_by_section_with_titles():
    chunks = chunk_markdown(DOC, "tarjetas.md")

    assert [c.key for c in chunks] == ["tarjetas#perdida-o-robo", "tarjetas#reposicion"]
    first = chunks[0]
    assert first.title == "Tarjetas — Pérdida o robo"
    assert first.category == "tarjetas"
    assert first.text.startswith("Tarjetas — Pérdida o robo\n\nBloqueala")
    assert "no son responsabilidad" in first.text  # los párrafos de la sección van juntos


def test_long_section_is_split_by_paragraph():
    body = "\n\n".join(f"Párrafo {i} " + "x" * 400 for i in range(8))
    chunks = chunk_markdown(f"# Doc\n\n## Larga\n{body}", "doc.md")

    assert len(chunks) > 1
    assert [c.key for c in chunks][:2] == ["doc#larga-1", "doc#larga-2"]
    assert all(len(c.text) <= MAX_CHUNK_CHARS + 100 for c in chunks)


def test_real_knowledge_base_loads_with_unique_keys():
    root = Path(__file__).resolve().parent.parent
    chunks = load_chunks(root / "knowledge" / "soporte_fintech")

    assert len(chunks) >= 20
    assert len({c.key for c in chunks}) == len(chunks)
    assert all("Banco Demo" not in c.key for c in chunks)


class FakeS3Vectors:
    def __init__(self, existing=(), results=()):
        self.stored = {k: {} for k in existing}
        self.results = list(results)
        self.calls = []

    def put_vectors(self, **kw):
        self.calls.append(("put", kw))
        for v in kw["vectors"]:
            self.stored[v["key"]] = v

    def list_vectors(self, **kw):
        return {"vectors": [{"key": k} for k in self.stored]}

    def delete_vectors(self, **kw):
        self.calls.append(("delete", kw))
        for k in kw["keys"]:
            self.stored.pop(k)

    def query_vectors(self, **kw):
        self.calls.append(("query", kw))
        return {"vectors": self.results}


class FakeEmbedder:
    def __init__(self):
        self.texts = []

    def embed(self, text):
        self.texts.append(text)
        return [0.1] * 4


def test_sync_upserts_and_deletes_stale_keys():
    chunks = chunk_markdown(DOC, "tarjetas.md")
    client = FakeS3Vectors(existing=["tarjetas#seccion-borrada", "tarjetas#reposicion"])

    result = sync_index(chunks, VectorIndex("idx", "bucket", client), FakeEmbedder())

    assert result == {"upserted": 2, "deleted": 1}
    assert set(client.stored) == {"tarjetas#perdida-o-robo", "tarjetas#reposicion"}
    stored = client.stored["tarjetas#reposicion"]
    assert stored["metadata"]["source"] == "tarjetas.md"
    assert stored["metadata"]["text"].startswith("Tarjetas — Reposición")


def test_hybrid_query_sends_text_and_parses_metadata():
    hit = {
        "key": "tarjetas#reposicion",
        "distance": 0.21,
        "metadata": {"source": "tarjetas.md", "title": "Tarjetas — Reposición", "text": "..."},
    }
    client = FakeS3Vectors(results=[hit])
    retriever = Retriever(VectorIndex("idx", "bucket", client), FakeEmbedder(), hybrid=True)

    passages = retriever.retrieve("¿cuánto tarda la reposición?", top_k=3)

    _, request = client.calls[-1]
    assert request["topK"] == 3
    assert request["queryTexts"] == [
        {"text": "¿cuánto tarda la reposición?", "metadataKey": "text"}
    ]
    assert request["returnMetadata"] is True
    assert passages[0].title == "Tarjetas — Reposición"
    assert passages[0].distance == 0.21


def test_vector_only_query_has_no_text():
    client = FakeS3Vectors()
    Retriever(VectorIndex("idx", "bucket", client), FakeEmbedder(), hybrid=False).retrieve("x")
    assert "queryTexts" not in client.calls[-1][1]


def test_embedder_calls_titan_v2():
    class FakeBedrock:
        def invoke_model(self, modelId, body):
            self.model_id, self.body = modelId, json.loads(body)
            return {"body": io.BytesIO(json.dumps({"embedding": [0.5, 0.5]}).encode())}

    bedrock = FakeBedrock()
    assert Embedder(bedrock).embed("hola") == [0.5, 0.5]
    assert bedrock.model_id == "amazon.titan-embed-text-v2:0"
    assert bedrock.body == {"inputText": "hola", "dimensions": 1024, "normalize": True}
