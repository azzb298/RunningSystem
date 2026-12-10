"""DEV-E01-2 pgvector profiles, HNSW indexes and cosine retrieval tests.

Embeddings here are explicit synthetic test doubles living only in the test
suite; business code never fabricates vectors.
"""

import json
import math
import warnings
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from alembic import command
from app import rag_service
from app.knowledge_service import import_document, publish_document
from app.models import (
    EmbeddingProfile,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeEmbedding,
)
from app.rag_service import index_document, retrieve
from app.vector_type import check_vector

CHUNK = 100
URL = "https://example.com/synthetic/notes"
ROOT = Path(__file__).resolve().parents[1]

DOC_A = (
    "SYNTHETIC TEST TEXT A: alpha paragraph. "
    "Filler words keep this chunk long enough for testing only. "
) * 2


class SyntheticEmbedder:
    """Explicit test double: deterministic synthetic text/vector pairs."""

    def __init__(self, model="synthetic-test-model", revision="r1", dimensions=4):
        self.model = model
        self.revision = revision
        self.dimensions = dimensions
        self.calls = 0
        self.overrides = None

    def vector_for(self, text_value):
        seed = sum(ord(char) for char in text_value) % 997
        return [
            float(((seed + index * 37) % 13) + 1) for index in range(self.dimensions)
        ]

    def embed(self, texts):
        self.calls += 1
        if self.overrides is not None:
            return self.overrides(texts)
        return [self.vector_for(item) for item in texts]


def _import(engine, body=DOC_A, **overrides):
    args = dict(
        source_key="synthetic-kb",
        version="1",
        title="Synthetic knowledge",
        source_url=URL,
        body=body,
        chunk_size=CHUNK,
    )
    args.update(overrides)
    with engine.begin() as connection, Session(bind=connection) as db:
        return import_document(db, **args).id


def _publish(engine, doc_id):
    with engine.begin() as connection, Session(bind=connection) as db:
        return publish_document(db, doc_id)


def _index(engine, doc_id, embedder):
    # No manual ensure_hnsw_index here: index_document must create it itself.
    with engine.begin() as connection, Session(bind=connection) as db:
        return index_document(db, doc_id, embedder)


def _retrieve(engine, query, embedder, **kwargs):
    with engine.connect() as connection, Session(bind=connection) as db:
        return retrieve(db, query, embedder, **kwargs)


def _counts(engine):
    with engine.connect() as connection:
        return (
            connection.scalar(select(func.count()).select_from(EmbeddingProfile)),
            connection.scalar(select(func.count()).select_from(KnowledgeEmbedding)),
        )


# --------------------------------------------------------------- offline ----
def test_embedding_model_protocol_is_injectable():
    embedder = SyntheticEmbedder(dimensions=3)
    assert isinstance(embedder, rag_service.EmbeddingModel)
    vectors = embedder.embed(["SYNTHETIC TEST TEXT"])
    assert len(vectors) == 1 and len(vectors[0]) == 3


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_vector_rejects_non_finite(value):
    from app.vector_type import check_vector

    with pytest.raises(ValueError):
        check_vector([1.0, value, 1.0], 3)


def test_vector_rejects_bools_and_zero_norm():
    from app.vector_type import check_vector

    with pytest.raises(ValueError):
        check_vector([1.0, True, 1.0], 3)
    with pytest.raises(ValueError):
        check_vector([0.0, 0.0, 0.0], 3)


@pytest.mark.parametrize("dimensions", [0, 2001, True, "4", 4.0])
def test_vector_rejects_bad_dimensions(dimensions):
    from app.vector_type import validate_dimensions

    with pytest.raises(ValueError):
        validate_dimensions(dimensions)


def test_retrieve_rejects_blank_query_and_bad_bounds():
    with pytest.raises(ValueError):
        rag_service._validate_query("   ")
    with pytest.raises(ValueError):
        rag_service._validate_top_k(0)
    with pytest.raises(ValueError):
        rag_service._validate_top_k(21)
    with pytest.raises(ValueError):
        rag_service._validate_min_score(float("nan"))
    with pytest.raises(ValueError):
        rag_service._validate_min_score(1.5)


# ------------------------------------------------------------ integration ---
def test_draft_documents_are_not_retrieved(engine):
    doc_id = _import(engine)
    embedder = SyntheticEmbedder()
    _index(engine, doc_id, embedder)
    assert _retrieve(engine, DOC_A[:40], embedder, top_k=5, min_score=0.0) == []


def test_published_document_returns_exact_offset_reference(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder()
    _index(engine, doc_id, embedder)

    results = _retrieve(engine, DOC_A[:CHUNK], embedder, top_k=5, min_score=0.0)
    assert results
    with engine.connect() as connection:
        doc = connection.execute(
            select(
                KnowledgeDocument.title,
                KnowledgeDocument.source_key,
                KnowledgeDocument.version,
                KnowledgeDocument.source_url,
                KnowledgeDocument.published_at,
            ).where(KnowledgeDocument.id == doc_id)
        ).one()
        chunks = connection.execute(
            select(
                KnowledgeChunk.id,
                KnowledgeChunk.ordinal,
                KnowledgeChunk.start_offset,
                KnowledgeChunk.end_offset,
                KnowledgeChunk.body,
            )
            .where(KnowledgeChunk.document_id == doc_id)
            .order_by(KnowledgeChunk.ordinal)
        ).all()

    first = results[0]
    assert first["document_id"] == str(doc_id)
    assert first["source_key"] == doc.source_key
    assert first["version"] == doc.version
    assert first["title"] == doc.title
    assert first["source_url"] == URL
    assert first["embedding_model"] == embedder.model
    assert first["embedding_revision"] == embedder.revision
    assert doc.published_at is not None
    match = [chunk for chunk in chunks if str(chunk.id) == first["chunk_id"]]
    assert len(match) == 1
    chunk = match[0]
    assert first["start_offset"] == chunk.start_offset
    assert first["end_offset"] == chunk.end_offset
    assert first["body"] == chunk.body == DOC_A[chunk.start_offset:chunk.end_offset]
    assert 0.0 <= first["score"] <= 1.0
    json.dumps(results)
    # The whole chunk set is retrievable and stably ordered by score/chunk id.
    assert len(results) == len(chunks)
    keys = [(-item["score"], item["chunk_id"]) for item in results]
    assert keys == sorted(keys)


def test_unrelated_query_and_high_threshold_return_empty(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder()

    class Opposite(SyntheticEmbedder):
        def vector_for(self, text_value):
            return [-1.0 * value for value in super().vector_for(text_value)]

    _index(engine, doc_id, embedder)
    # Same profile identity, negated vectors -> cosine similarity < 0.
    opposite = Opposite()
    assert _retrieve(engine, DOC_A[:CHUNK], opposite, top_k=5, min_score=0.0) == []
    assert _retrieve(engine, DOC_A[:CHUNK], embedder, top_k=5, min_score=1.0) != []
    assert _retrieve(engine, "完全无关的查询", embedder, top_k=5, min_score=1.0) == []


def test_model_and_revision_are_isolated(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    first = SyntheticEmbedder(model="synthetic-test-model", revision="r1")
    _index(engine, doc_id, first)

    other_model = SyntheticEmbedder(model="other-synthetic-model", revision="r1")
    other_revision = SyntheticEmbedder(model="synthetic-test-model", revision="r2")
    assert _retrieve(engine, DOC_A[:40], other_model, top_k=5, min_score=0.0) == []
    assert _retrieve(engine, DOC_A[:40], other_revision, top_k=5, min_score=0.0) == []

    _index(engine, doc_id, other_revision)
    with engine.connect() as connection:
        revisions = set(
            connection.scalars(select(EmbeddingProfile.revision))
        )
    assert revisions == {"r1", "r2"}
    results = _retrieve(engine, DOC_A[:40], other_revision, top_k=5, min_score=0.0)
    assert results
    assert all(item["embedding_revision"] == "r2" for item in results)


def test_dimension_change_is_rejected_without_new_index_rows(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    _index(engine, doc_id, SyntheticEmbedder(dimensions=4))
    profiles, rows = _counts(engine)
    conflicting = SyntheticEmbedder(dimensions=8)
    with pytest.raises(ValueError):
        _index(engine, doc_id, conflicting)
    # The conflict is detected before the model is ever called.
    assert conflicting.calls == 0
    assert _counts(engine) == (profiles, rows)
    with engine.connect() as connection:
        dims = connection.scalar(
            select(EmbeddingProfile.dimensions).where(
                EmbeddingProfile.model == "synthetic-test-model"
            )
        )
    assert dims == 4


def test_partial_batch_errors_are_rejected_atomically(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=4)

    def short(texts):
        return [embedder.vector_for(item) for item in texts][:-1]

    def wrong_dims(texts):
        return [embedder.vector_for(item) + [1.0] for item in texts]

    for override in (short, wrong_dims):
        embedder.overrides = override
        with pytest.raises(ValueError):
            _index(engine, doc_id, embedder)
        assert _counts(engine)[1] == 0
    embedder.overrides = None
    # Nothing was written, so a clean run still indexes everything.
    result = _index(engine, doc_id, embedder)
    assert result.inserted == result.chunk_count


@pytest.mark.parametrize(
    "bad_value",
    [float("nan"), float("inf"), True, "1.0"],
)
def test_bad_vector_values_are_rejected_atomically(engine, bad_value):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=4)

    def poison(texts):
        vectors = [embedder.vector_for(item) for item in texts]
        vectors[-1][2] = bad_value
        return vectors

    embedder.overrides = poison
    with pytest.raises(ValueError):
        _index(engine, doc_id, embedder)
    assert _counts(engine)[1] == 0


@pytest.mark.parametrize("bad_value", [1e100, -1e100, 1e-100, -1e-100])
def test_float32_unrepresentable_values_are_rejected_atomically(engine, bad_value):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=4)

    def poison(texts):
        vectors = [embedder.vector_for(item) for item in texts]
        # Every component of the last vector is unrepresentable in float32, so
        # normalising it either overflows to zero or produces a non-finite
        # value; the remaining vectors stay valid to prove the batch is
        # rejected without partial writes.
        vectors[-1] = [bad_value] * embedder.dimensions
        return vectors

    embedder.overrides = poison
    with pytest.raises(ValueError):
        _index(engine, doc_id, embedder)
    assert _counts(engine) == (0, 0)


def test_zero_vector_is_rejected_atomically(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=3)

    def zeros(texts):
        return [[0.0, 0.0, 0.0] for _ in texts]

    embedder.overrides = zeros
    with pytest.raises(ValueError):
        _index(engine, doc_id, embedder)
    assert _counts(engine) == (0, 0)


def test_reindexing_is_idempotent_and_keeps_old_vectors(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder()
    first = _index(engine, doc_id, embedder)
    profiles, rows = _counts(engine)
    assert first.inserted == first.chunk_count
    assert rows == first.chunk_count

    class Drifted(SyntheticEmbedder):
        def vector_for(self, text_value):
            return [value + 1.0 for value in super().vector_for(text_value)]

        def embed(self, texts):
            raise AssertionError("re-indexing must not call the model")

    second = _index(engine, doc_id, Drifted())
    assert second.profile_id == first.profile_id
    assert second.inserted == 0
    assert _counts(engine) == (profiles, rows)

    with engine.connect() as connection:
        stored = connection.execute(
            select(KnowledgeEmbedding.chunk_id, KnowledgeEmbedding.embedding)
        ).all()
        doc = connection.execute(
            select(
                KnowledgeDocument.published_at,
                KnowledgeDocument.body,
                KnowledgeDocument.body_sha256,
            ).where(KnowledgeDocument.id == doc_id)
        ).one()
    assert doc.published_at is not None and doc.body == DOC_A
    # Stored vectors are compared after the same float32 normalisation that
    # check_vector applies before writing.
    expected = {
        str(chunk_id): check_vector(embedder.vector_for(body), embedder.dimensions)
        for chunk_id, body in _chunk_bodies(engine, doc_id)
    }
    assert len(stored) == len(expected)
    for chunk_id, vector in stored:
        assert list(vector) == pytest.approx(expected[str(chunk_id)], abs=1e-6)


def _chunk_bodies(engine, doc_id):
    with engine.connect() as connection:
        return [
            (row.id, row.body)
            for row in connection.execute(
                select(KnowledgeChunk.id, KnowledgeChunk.body)
                .where(KnowledgeChunk.document_id == doc_id)
                .order_by(KnowledgeChunk.ordinal)
            )
        ]


def test_real_hnsw_cosine_index_exists(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    result = _index(engine, doc_id, SyntheticEmbedder(dimensions=4))
    name = "ix_knowledge_embeddings_hnsw_" + result.profile_id.hex
    with engine.connect() as connection:
        definition = connection.execute(
            text(
                """
                SELECT indexdef FROM pg_indexes
                WHERE schemaname = current_schema() AND indexname = :name
                """
            ),
            {"name": name},
        ).scalar()
    assert definition is not None
    assert "USING hnsw" in definition
    assert "vector_cosine_ops" in definition
    assert "vector(4)" in definition


def test_top_k_orders_by_cosine_similarity(engine):
    doc_id = _import(engine, DOC_A * 3)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=4)
    _index(engine, doc_id, embedder)

    all_rows = _retrieve(engine, DOC_A[:CHUNK], embedder, top_k=20, min_score=0.0)
    assert len(all_rows) > 2
    one = _retrieve(engine, DOC_A[:CHUNK], embedder, top_k=1, min_score=0.0)
    assert len(one) == 1
    assert one[0]["chunk_id"] == all_rows[0]["chunk_id"]
    assert one[0]["score"] == pytest.approx(all_rows[0]["score"])
    scores = [item["score"] for item in all_rows]
    assert scores == sorted(scores, reverse=True)
    for item in all_rows:
        assert math.isfinite(item["score"])


def test_retrieve_uses_real_cosine_similarity(engine):
    doc_id = _import(engine)
    _publish(engine, doc_id)
    embedder = SyntheticEmbedder(dimensions=4)
    _index(engine, doc_id, embedder)

    chunk_rows = _chunk_bodies(engine, doc_id)
    query_vector = embedder.vector_for("SYNTHETIC QUERY")
    expected = {}
    for chunk_id, body in chunk_rows:
        vector = embedder.vector_for(body)
        dot = sum(a * b for a, b in zip(vector, query_vector, strict=True))
        norm_a = math.sqrt(sum(a * a for a in vector))
        norm_b = math.sqrt(sum(b * b for b in query_vector))
        expected[str(chunk_id)] = dot / (norm_a * norm_b)

    results = _retrieve(engine, "SYNTHETIC QUERY", embedder, top_k=20, min_score=0.0)
    assert len(results) == len(chunk_rows)
    for item in results:
        assert item["score"] == pytest.approx(expected[item["chunk_id"]], abs=1e-6)


# -------------------------------------------------------- migration check ----
def _alembic_check(engine):
    """Run ``alembic.command.check`` against ``engine`` (never the dev URL)."""
    config = Config(str(ROOT / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.check(config)


def _vector_reflection_warnings(records):
    """Return captured warnings that concern reflecting the vector type."""
    hits = []
    for record in records:
        message = str(record.message)
        if "vector" in message.lower() and "reflect" in message.lower():
            hits.append(message)
        elif "did not recognize type" in message and "vector" in message.lower():
            hits.append(message)
    return hits


def test_migration_check_ignores_dynamic_hnsw_indexes(engine):
    """Real-DB regression: import/index then ``alembic check`` is clean.

    The runtime HNSW index created by indexing a document is not part of the
    migration metadata; ``alembic check`` must still pass and reflection must
    not warn about the ``vector`` type.
    """
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        doc_id = _import(engine)
        _publish(engine, doc_id)
        result = _index(engine, doc_id, SyntheticEmbedder(dimensions=4))
        hnsw_name = "ix_knowledge_embeddings_hnsw_" + result.profile_id.hex
        with engine.connect() as connection:
            access_method = connection.execute(
                text(
                    "SELECT am.amname FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_am am ON am.oid = c.relam "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = current_schema() AND c.relname = :name"
                ),
                {"name": hnsw_name},
            ).scalar()
        assert access_method == "hnsw"
        # Passing here means autogenerate reported no diffs at all.
        _alembic_check(engine)

    assert _vector_reflection_warnings(captured) == []


def test_migration_check_reports_unexpected_index(engine):
    """An ordinary index outside the runtime rule must still be reported."""
    doc_id = _import(engine)
    _publish(engine, doc_id)
    result = _index(engine, doc_id, SyntheticEmbedder(dimensions=4))
    with engine.begin() as connection:
        # A plain B-tree index the runtime never creates, even though its name
        # shares the runtime table; autogenerate must not filter it out.
        connection.execute(
            text(
                'CREATE INDEX "ix_knowledge_embeddings_plugin_'
                + result.profile_id.hex
                + '" ON knowledge_embeddings (chunk_id)'
            )
        )
    with pytest.raises(Exception) as error:
        _alembic_check(engine)
    assert type(error.value).__name__ == "AutogenerateDiffsDetected"
