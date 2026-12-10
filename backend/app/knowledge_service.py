"""Knowledge import, chunking and publishing (DEV-E01-1).

No embedding/vector or retrieval logic lives here (separate task). The service
functions never commit or roll back: the caller owns the transaction.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import KnowledgeChunk, KnowledgeDocument

MIN_CHUNK_SIZE = 100
MAX_CHUNK_SIZE = 4000
SOURCE_KEY_MAX = 100
VERSION_MAX = 50
TITLE_MAX = 200
SOURCE_URL_MAX = 500

_DEFAULT_TITLE = "(untitled)"


@dataclass(frozen=True)
class _Validated:
    source_key: str
    version: str
    title: str
    source_url: str | None
    body: str
    chunk_size: int


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: object, field: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not value.strip():
        raise ValueError(f"{field} must not be blank")
    if len(value) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return value


def _validate(
    *,
    source_key: object,
    version: object,
    title: object,
    source_url: object,
    body: object,
    chunk_size: object,
) -> _Validated:
    key = _text(source_key, "source_key", max_length=SOURCE_KEY_MAX)
    ver = _text(version, "version", max_length=VERSION_MAX)
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    if len(title) > TITLE_MAX:
        raise ValueError(f"title must be at most {TITLE_MAX} characters")
    title_value = title.strip() or _DEFAULT_TITLE
    if source_url is not None and not isinstance(source_url, str):
        raise ValueError("source_url must be a string or null")
    url_value: str | None = None
    if source_url is not None:
        url_value = source_url.strip()
        if url_value:
            if len(url_value) > SOURCE_URL_MAX:
                raise ValueError(
                    f"source_url must be at most {SOURCE_URL_MAX} characters"
                )
            parts = urlsplit(url_value)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError("source_url must be an absolute http(s) URL")
        else:
            url_value = None
    if not isinstance(body, str):
        raise ValueError("body must be a string")
    if not body.strip():
        raise ValueError("body must not be blank")
    if not isinstance(chunk_size, int) or isinstance(chunk_size, bool):
        raise ValueError("chunk_size must be an integer")
    if not MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE:
        raise ValueError(
            f"chunk_size must be between {MIN_CHUNK_SIZE} and {MAX_CHUNK_SIZE}"
        )
    return _Validated(key, ver, title_value, url_value, body, chunk_size)


def chunk_text(body: str, chunk_size: int) -> list[tuple[int, int, str]]:
    """Split ``body`` into consecutive, non-overlapping pieces.

    Pieces are plain Python string slices of at most ``chunk_size`` characters,
    so offsets are Python character indices into the untrimmed body. The pieces
    cover the whole body in order, whitespace included, and never trim.
    """
    if not isinstance(chunk_size, int) or isinstance(chunk_size, bool):
        raise ValueError("chunk_size must be an integer")
    if chunk_size < 1:
        raise ValueError("chunk_size must be positive")
    return [
        (start, min(start + chunk_size, len(body)), body[start:start + chunk_size])
        for start in range(0, len(body), chunk_size)
    ]


def _chunk_fingerprint(pieces: list[tuple[int, int, str]]) -> str:
    digest = hashlib.sha256()
    for start, end, piece in pieces:
        digest.update(f"{start}:{end}:".encode("utf-8"))
        digest.update(piece.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _existing(db: Session, source_key: str, version: str) -> KnowledgeDocument | None:
    return db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.source_key == source_key,
            KnowledgeDocument.version == version,
        )
    )


def _document_chunks(db: Session, document_id: UUID) -> list[KnowledgeChunk]:
    return list(
        db.scalars(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.document_id == document_id)
            .order_by(KnowledgeChunk.ordinal)
        )
    )


def _ensure_importable(db: Session, doc: KnowledgeDocument, data: _Validated,
                       body_sha256: str) -> None:
    """Reject any re-import that would differ from the stored document."""
    if doc.body_sha256 != body_sha256:
        raise ValueError(
            f"document {doc.source_key}/{doc.version} already exists with a "
            "different body; import a new version instead"
        )
    if doc.source_key != data.source_key or doc.version != data.version:
        raise ValueError("document identity mismatch")
    if doc.title != data.title:
        raise ValueError(
            f"document {doc.source_key}/{doc.version} already exists with a "
            "different title"
        )
    if doc.source_url != data.source_url:
        raise ValueError(
            f"document {doc.source_key}/{doc.version} already exists with a "
            "different source_url"
        )
    if doc.chunk_size != data.chunk_size:
        raise ValueError(
            f"document {doc.source_key}/{doc.version} already exists with "
            f"chunk_size={doc.chunk_size}, not {data.chunk_size}"
        )
    chunks = _document_chunks(db, doc.id)
    if len(chunks) != doc.chunk_count or _chunk_fingerprint(
        [(c.start_offset, c.end_offset, c.body) for c in chunks]
    ) != doc.chunk_fingerprint:
        raise ValueError(
            f"document {doc.source_key}/{doc.version} chunks were modified"
        )


def import_document(
    db: Session,
    *,
    source_key: object,
    version: object,
    title: object,
    source_url: object,
    body: object,
    chunk_size: object = 800,
) -> KnowledgeDocument:
    """Import one immutable knowledge document version.

    Identical re-imports (same identity, body, metadata and chunking) return the
    stored row. Any conflict raises ValueError and leaves stored history intact.
    Validation happens before the first write, so a failure leaves no partial
    document behind within the caller's transaction.
    """
    data = _validate(
        source_key=source_key,
        version=version,
        title=title,
        source_url=source_url,
        body=body,
        chunk_size=chunk_size,
    )
    pieces = chunk_text(data.body, data.chunk_size)
    if not pieces:
        raise ValueError("body produced no chunks")
    body_sha256 = hashlib.sha256(data.body.encode("utf-8")).hexdigest()
    fingerprint = _chunk_fingerprint(pieces)

    existing = _existing(db, data.source_key, data.version)
    if existing is not None:
        _ensure_importable(db, existing, data, body_sha256)
        return existing

    now = utcnow()
    doc = KnowledgeDocument(
        source_key=data.source_key,
        version=data.version,
        title=data.title,
        source_url=data.source_url,
        body=data.body,
        body_sha256=body_sha256,
        chunk_size=data.chunk_size,
        chunk_count=len(pieces),
        chunk_fingerprint=fingerprint,
        published_at=None,
        created_at=now,
    )
    db.add(doc)
    db.flush()
    for ordinal, (start, end, piece) in enumerate(pieces):
        db.add(
            KnowledgeChunk(
                document_id=doc.id,
                ordinal=ordinal,
                start_offset=start,
                end_offset=end,
                body=piece,
                created_at=now,
            )
        )
    db.flush()
    return doc


def publish_document(db: Session, document_id: object) -> KnowledgeDocument:
    """Publish a document. Idempotent; locks the row; refuses empty chunks."""
    if not isinstance(document_id, UUID):
        raise ValueError("document_id must be a UUID")
    doc = db.scalar(
        select(KnowledgeDocument)
        .where(KnowledgeDocument.id == document_id)
        .with_for_update()
    )
    if doc is None:
        raise ValueError("document not found")
    if doc.published_at is not None:
        return doc
    if not isinstance(doc.body, str) or not doc.body.strip():
        raise ValueError("document body is empty; cannot publish")
    if (
        not isinstance(doc.body_sha256, str)
        or doc.body_sha256
        != hashlib.sha256(doc.body.encode("utf-8")).hexdigest()
    ):
        raise ValueError("document body differs from import hash; cannot publish")
    chunks = _document_chunks(db, doc.id)
    if not chunks:
        raise ValueError("document has no chunks and cannot be published")
    if not isinstance(doc.chunk_count, int) or doc.chunk_count <= 0:
        raise ValueError("document chunk_count is invalid; cannot publish")
    if len(chunks) != doc.chunk_count:
        raise ValueError(
            f"document has {len(chunks)} chunks but chunk_count="
            f"{doc.chunk_count}; cannot publish an incomplete document"
        )
    if _chunk_fingerprint(
        [(c.start_offset, c.end_offset, c.body) for c in chunks]
    ) != doc.chunk_fingerprint:
        raise ValueError("document chunks differ from import; cannot publish")
    for ordinal, chunk in enumerate(chunks):
        if chunk.ordinal != ordinal:
            raise ValueError("document chunk ordinals are not contiguous")
        if not (
            0 <= chunk.start_offset < chunk.end_offset <= len(doc.body)
        ) or chunk.body != doc.body[chunk.start_offset:chunk.end_offset]:
            raise ValueError("document chunk does not match the source body")
    if "".join(chunk.body for chunk in chunks) != doc.body:
        raise ValueError("document chunks do not cover the original body")
    doc.published_at = utcnow()
    db.flush()
    return doc
