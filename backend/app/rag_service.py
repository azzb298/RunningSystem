"""pgvector embedding indexing and cosine retrieval (DEV-E01-2).

The embedder is injected by the caller (``EmbeddingModel`` protocol); this
module never talks to a model API, never publishes documents, never calls an
LLM and never commits or rolls back: the caller owns the transaction.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .knowledge_service import _chunk_fingerprint
from .models import (
    EmbeddingProfile,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeEmbedding,
)
from .vector_type import MAX_DIMENSIONS, MIN_DIMENSIONS, check_vector

MODEL_MAX = 100
REVISION_MAX = 100
MAX_TOP_K = 20
QUERY_MAX = 2000

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@runtime_checkable
class EmbeddingModel(Protocol):
    """Injected embedding model contract."""

    model: str
    revision: str
    dimensions: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class IndexResult:
    """Summary of one ``index_document`` call."""

    profile_id: UUID
    model: str
    revision: str
    dimensions: int
    chunk_count: int
    inserted: int


# --------------------------------------------------------------- validation --
def _bounded_text(value: object, field: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"embedder.{field} must be a string")
    text_value = value.strip()
    if not text_value:
        raise ValueError(f"embedder.{field} must not be blank")
    if len(value) > max_length:
        raise ValueError(f"embedder.{field} must be at most {max_length} characters")
    return value


def _embedder_meta(embedder: object) -> tuple[str, str, int]:
    model = _bounded_text(getattr(embedder, "model", None), "model", MODEL_MAX)
    revision = _bounded_text(
        getattr(embedder, "revision", None), "revision", REVISION_MAX
    )
    dimensions = getattr(embedder, "dimensions", None)
    if not isinstance(dimensions, int) or isinstance(dimensions, bool):
        raise ValueError("embedder.dimensions must be an integer")
    if not MIN_DIMENSIONS <= dimensions <= MAX_DIMENSIONS:
        raise ValueError(
            f"embedder.dimensions must be between {MIN_DIMENSIONS} and "
            f"{MAX_DIMENSIONS}"
        )
    if not callable(getattr(embedder, "embed", None)):
        raise ValueError("embedder must provide embed(texts)")
    return model, revision, dimensions


def _embed_all(
    embedder: EmbeddingModel, texts: list[str], dimensions: int
) -> list[list[float]]:
    """Embed ``texts`` and validate count, order and every vector strictly."""
    if not texts:
        raise ValueError("no texts to embed")
    outputs = embedder.embed(list(texts))
    if not isinstance(outputs, (list, tuple)):
        raise ValueError("embedder.embed must return a list of vectors")
    if len(outputs) != len(texts):
        raise ValueError(
            f"embedder returned {len(outputs)} vectors for {len(texts)} texts"
        )
    return [check_vector(vector, dimensions) for vector in outputs]


def _safe_uuid(value: object, field: str) -> str:
    if isinstance(value, UUID):
        candidate = str(value)
    elif isinstance(value, str):
        candidate = value.lower()
    else:
        raise ValueError(f"{field} must be a UUID")
    if not _UUID.match(candidate):
        raise ValueError(f"{field} must be a UUID")
    return candidate


def _safe_dimensions(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("dimensions must be an integer")
    if not MIN_DIMENSIONS <= value <= MAX_DIMENSIONS:
        raise ValueError("dimensions out of range")
    return value


# ------------------------------------------------------------------- index --
def _load_locked_document(db: Session, document_id: UUID) -> KnowledgeDocument:
    return db.scalar(
        select(KnowledgeDocument)
        .where(KnowledgeDocument.id == document_id)
        .with_for_update()
    )


def _verified_chunks(
    db: Session, doc: KnowledgeDocument
) -> list[KnowledgeChunk]:
    """Read-only re-check that the stored chunks still match the source body."""
    chunks = list(
        db.scalars(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.document_id == doc.id)
            .order_by(KnowledgeChunk.ordinal)
        )
    )
    if not chunks:
        raise ValueError("document has no chunks; cannot index")
    if not isinstance(doc.chunk_count, int) or doc.chunk_count <= 0:
        raise ValueError("document chunk_count is invalid; cannot index")
    if len(chunks) != doc.chunk_count:
        raise ValueError(
            f"document has {len(chunks)} chunks but chunk_count={doc.chunk_count}; "
            "cannot index an incomplete document"
        )
    body = doc.body
    if not isinstance(body, str) or not body.strip():
        raise ValueError("document body is empty; cannot index")
    if (
        not isinstance(doc.body_sha256, str)
        or doc.body_sha256 != hashlib.sha256(body.encode("utf-8")).hexdigest()
    ):
        raise ValueError("document body differs from import hash; cannot index")
    if _chunk_fingerprint(
        [(c.start_offset, c.end_offset, c.body) for c in chunks]
    ) != doc.chunk_fingerprint:
        raise ValueError("document chunks differ from import; cannot index")
    for ordinal, chunk in enumerate(chunks):
        if chunk.ordinal != ordinal:
            raise ValueError("document chunk ordinals are not contiguous")
        if not (0 <= chunk.start_offset < chunk.end_offset <= len(body)) or (
            chunk.body != body[chunk.start_offset:chunk.end_offset]
        ):
            raise ValueError("document chunk does not match the source body")
    if "".join(chunk.body for chunk in chunks) != body:
        raise ValueError("document chunks do not cover the original body")
    return chunks


def _profile_for(
    db: Session,
    model: str,
    revision: str,
    dimensions: int,
) -> EmbeddingProfile:
    existing = db.scalar(
        select(EmbeddingProfile).where(
            EmbeddingProfile.model == model,
            EmbeddingProfile.revision == revision,
        )
    )
    if existing is None:
        profile = EmbeddingProfile(
            model=model,
            revision=revision,
            dimensions=dimensions,
        )
        db.add(profile)
        db.flush()
        return profile
    if existing.dimensions != dimensions:
        raise ValueError(
            f"embedding profile {model}@{revision} is registered with "
            f"dimensions={existing.dimensions}, not {dimensions}"
        )
    return existing


def index_document(
    db: Session, document_id: object, embedder: EmbeddingModel
) -> IndexResult:
    """Index every chunk of a document under ``embedder``'s profile.

    All vectors are validated before any embedding row is written, so a bad
    batch leaves no partial index. Re-indexing an already indexed chunk/profile
    is idempotent and never overwrites stored vectors. Publication state,
    documents and chunks are never modified.
    """
    doc_uuid = UUID(_safe_uuid(document_id, "document_id"))
    model, revision, dimensions = _embedder_meta(embedder)
    doc = _load_locked_document(db, doc_uuid)
    if doc is None:
        raise ValueError("document not found")
    chunks = _verified_chunks(db, doc)

    # Resolve/validate the profile *before* touching the model, so a dimension
    # conflict fails without calling the model at all.
    profile = _profile_for(db, model, revision, dimensions)

    chunk_ids = [chunk.id for chunk in chunks]
    already = set(
        db.scalars(
            select(KnowledgeEmbedding.chunk_id).where(
                KnowledgeEmbedding.profile_id == profile.id,
                KnowledgeEmbedding.chunk_id.in_(chunk_ids),
            )
        )
    )
    missing = [chunk for chunk in chunks if chunk.id not in already]
    # Everything is indexed already: never call the model on a re-index.
    if not missing:
        ensure_hnsw_index(db, profile)
        return IndexResult(
            profile_id=profile.id,
            model=model,
            revision=revision,
            dimensions=dimensions,
            chunk_count=len(chunks),
            inserted=0,
        )

    vectors = _embed_all(embedder, [chunk.body for chunk in missing], dimensions)

    for chunk, vector in zip(missing, vectors, strict=True):
        db.add(
            KnowledgeEmbedding(
                chunk_id=chunk.id,
                profile_id=profile.id,
                dimensions=dimensions,
                embedding=vector,
            )
        )
    db.flush()
    # Business path owns index creation; retrieval relies on the HNSW index.
    ensure_hnsw_index(db, profile)
    return IndexResult(
        profile_id=profile.id,
        model=model,
        revision=revision,
        dimensions=dimensions,
        chunk_count=len(chunks),
        inserted=len(missing),
    )


# ---------------------------------------------------------------- retrieve --
def _validate_min_score(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("min_score must be a number")
    score = float(value)
    if not math.isfinite(score):
        raise ValueError("min_score must be finite")
    if not 0.0 <= score <= 1.0:
        raise ValueError("min_score must be between 0 and 1")
    return score


def _validate_query(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("query must be a string")
    if not value.strip():
        raise ValueError("query must not be blank")
    if len(value) > QUERY_MAX:
        raise ValueError(f"query must be at most {QUERY_MAX} characters")
    return value


def _validate_top_k(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("top_k must be an integer")
    if not 1 <= value <= MAX_TOP_K:
        raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
    return value


def _cosine_sql(profile: EmbeddingProfile) -> tuple[str, dict[str, object]]:
    """Build the retrieval statement with only validated UUID/int interpolation.

    ``:query_vector`` is bound as text and cast with ``CAST`` (never
    ``::type``, which SQLAlchemy ``text`` parses as a bind parameter), every
    cosine operator is schema-qualified via ``OPERATOR(public.<=>)`` because
    the test ``search_path`` excludes ``public``, and rows are ordered by
    ``distance ASC`` so the per-profile HNSW index can serve the scan.
    """
    profile_id = _safe_uuid(profile.id, "profile_id")
    dims = _safe_dimensions(profile.dimensions)
    vector_sql = f"public.vector({dims})"
    # Parenthesised so the infix operator is the whole right operand of the
    # outer ``1 - (...)``; otherwise ``1 - left`` binds first and PostgreSQL
    # reports an undefined function.
    distance = (
        f"(CAST(e.embedding AS {vector_sql}) "
        f"OPERATOR(public.<=>) CAST(:query_vector AS {vector_sql}))"
    )
    statement = f"""
        SELECT
            e.chunk_id AS chunk_id,
            c.document_id AS document_id,
            d.source_key AS source_key,
            d.version AS version,
            d.title AS title,
            d.source_url AS source_url,
            c.start_offset AS start_offset,
            c.end_offset AS end_offset,
            c.body AS body,
            p.model AS embedding_model,
            p.revision AS embedding_revision,
            1 - {distance} AS score
        FROM knowledge_embeddings AS e
        JOIN embedding_profiles AS p
          ON p.id = e.profile_id AND p.dimensions = e.dimensions
        JOIN knowledge_chunks AS c ON c.id = e.chunk_id
        JOIN knowledge_documents AS d ON d.id = c.document_id
        WHERE e.profile_id = CAST(:profile_id AS uuid)
          AND e.dimensions = :dims
          AND p.model = :model
          AND p.revision = :revision
          AND d.published_at IS NOT NULL
          AND 1 - {distance} >= :min_score
        ORDER BY {distance} ASC, e.chunk_id ASC
        LIMIT :top_k
    """
    params: dict[str, object] = {
        "profile_id": profile_id,
        "dims": dims,
        "model": profile.model,
        "revision": profile.revision,
        "min_score": 0.0,
        "top_k": MAX_TOP_K,
    }
    return statement, params


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(item)) for item in values) + "]"


def retrieve(
    db: Session,
    query: str,
    embedder: EmbeddingModel,
    *,
    top_k: int = 5,
    min_score: float,
) -> list[dict]:
    """Return published chunks ranked by real pgvector cosine similarity."""
    query_text = _validate_query(query)
    limit = _validate_top_k(top_k)
    threshold = _validate_min_score(min_score)
    model, revision, dimensions = _embedder_meta(embedder)

    profile = db.scalar(
        select(EmbeddingProfile).where(
            EmbeddingProfile.model == model,
            EmbeddingProfile.revision == revision,
            EmbeddingProfile.dimensions == dimensions,
        )
    )
    if profile is None:
        return []
    already = db.scalar(
        select(KnowledgeEmbedding.id)
        .where(
            KnowledgeEmbedding.profile_id == profile.id,
            KnowledgeEmbedding.dimensions == dimensions,
        )
        .limit(1)
    )
    if already is None:
        return []
    vectors = _embed_all(embedder, [query_text], dimensions)
    statement, params = _cosine_sql(profile)
    params["min_score"] = threshold
    params["top_k"] = limit
    params["query_vector"] = _vector_literal(vectors[0])

    rows = db.execute(text(statement), params).mappings().all()
    results: list[dict] = []
    for row in rows:
        score = float(row["score"])
        results.append(
            {
                "chunk_id": str(row["chunk_id"]),
                "document_id": str(row["document_id"]),
                "source_key": str(row["source_key"]),
                "version": str(row["version"]),
                "title": str(row["title"]),
                "source_url": None
                if row["source_url"] is None
                else str(row["source_url"]),
                "start_offset": int(row["start_offset"]),
                "end_offset": int(row["end_offset"]),
                "body": str(row["body"]),
                "score": score,
                "embedding_model": str(row["embedding_model"]),
                "embedding_revision": str(row["embedding_revision"]),
            }
        )
    return results


def ensure_hnsw_index(db: Session, profile: EmbeddingProfile) -> str:
    """Create the per-profile HNSW cosine index, returning its name."""
    profile_id = _safe_uuid(profile.id, "profile_id")
    dims = _safe_dimensions(profile.dimensions)
    name = "ix_knowledge_embeddings_hnsw_" + uuid.UUID(profile_id).hex
    db.execute(
        text(
            f"""
            CREATE INDEX IF NOT EXISTS {name}
            ON knowledge_embeddings USING hnsw
            ((CAST(embedding AS public.vector({dims}))) public.vector_cosine_ops)
            WHERE profile_id = CAST('{profile_id}' AS uuid)
            """
        )
    )
    return name


__all__ = [
    "EmbeddingModel",
    "IndexResult",
    "ensure_hnsw_index",
    "index_document",
    "retrieve",
    "MAX_DIMENSIONS",
    "MIN_DIMENSIONS",
    "MAX_TOP_K",
]
