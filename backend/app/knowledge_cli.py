"""Local knowledge import/publish CLI (DEV-E01-1).

Usage:
    python -m app.knowledge_cli import FILE
    python -m app.knowledge_cli publish DOCUMENT_UUID

The FILE holds one JSON object with source_key, version, title, source_url,
body and optional chunk_size. No HTTP endpoint exists for writing knowledge.
"""

from __future__ import annotations

import json
import sys
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Settings
from .db import database_engine
from .knowledge_service import import_document, publish_document
from .models import KnowledgeChunk, KnowledgeDocument

USAGE = "usage: python -m app.knowledge_cli import FILE | publish DOCUMENT_UUID"
_REQUIRED = ("source_key", "version", "title", "body")


class CliError(Exception):
    pass


def _read_file(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except OSError as exc:
        raise CliError(f"cannot read import file: {exc.strerror or 'error'}") from None
    except json.JSONDecodeError as exc:
        raise CliError(f"import file is not valid JSON (line {exc.lineno})") from None
    if not isinstance(payload, dict):
        raise CliError("import file must contain a JSON object")
    missing = [name for name in _REQUIRED if name not in payload]
    if missing:
        raise CliError("import file is missing: " + ", ".join(missing))
    return payload


def _result(db: Session, doc: KnowledgeDocument) -> dict:
    chunk_count = db.scalar(
        select(func.count())
        .select_from(KnowledgeChunk)
        .where(KnowledgeChunk.document_id == doc.id)
    )
    return {
        "id": str(doc.id),
        "source_key": doc.source_key,
        "version": doc.version,
        "chunk_count": int(chunk_count or 0),
        "published": doc.published_at is not None,
    }


def _import(db: Session, path: str) -> dict:
    payload = _read_file(path)
    extra = set(payload) - set(_REQUIRED) - {"source_url", "chunk_size"}
    if extra:
        raise CliError("import file has unknown fields: " + ", ".join(sorted(extra)))
    doc = import_document(
        db,
        source_key=payload["source_key"],
        version=payload["version"],
        title=payload["title"],
        source_url=payload.get("source_url"),
        body=payload["body"],
        chunk_size=payload.get("chunk_size", 800),
    )
    return _result(db, doc)


def _publish(db: Session, raw_id: str) -> dict:
    try:
        document_id = UUID(raw_id)
    except (ValueError, TypeError):
        raise CliError("DOCUMENT_UUID is not a valid UUID") from None
    doc = publish_document(db, document_id)
    return _result(db, doc)


def run(argv: list[str], db: Session) -> dict:
    if len(argv) != 2 or argv[0] not in ("import", "publish"):
        raise CliError(USAGE)
    if argv[0] == "import":
        return _import(db, argv[1])
    return _publish(db, argv[1])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("import", "publish"):
        print(f"error: {USAGE}", file=sys.stderr)
        return 2
    engine = None
    try:
        try:
            url = Settings().database_url
        except Exception as exc:  # noqa: BLE001 - never echo settings details
            print(
                f"error: database settings are invalid ({type(exc).__name__})",
                file=sys.stderr,
            )
            return 1
        if not url or urlsplit(url).path in ("", "/"):
            print("error: DATABASE_URL is not configured", file=sys.stderr)
            return 2
        try:
            engine = database_engine(url)
        except Exception as exc:  # noqa: BLE001 - never echo connection URLs
            print(
                f"error: cannot create database engine ({type(exc).__name__})",
                file=sys.stderr,
            )
            return 1
        with Session(engine) as db, db.begin():
            result = run(args, db)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - never print connection details
        print(f"error: operation failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
