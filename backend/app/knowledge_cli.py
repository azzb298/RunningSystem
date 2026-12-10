"""Local knowledge import/publish/index/query/evaluate CLI (DEV-E01).

Usage:
    python -m app.knowledge_cli import FILE
    python -m app.knowledge_cli publish DOCUMENT_UUID
    python -m app.knowledge_cli index DOCUMENT_UUID
    python -m app.knowledge_cli query QUERY --top-k N --min-score NUMBER
    python -m app.knowledge_cli evaluate FILE --top-k N --min-score NUMBER

The import FILE holds one JSON object with source_key, version, title,
source_url, body and optional chunk_size. The evaluate FILE holds a fixed query
set (see app.rag_evaluation). No HTTP endpoint exists for writing knowledge and
the CLI never fetches remote URLs.

``index``/``query``/``evaluate`` use the real configurable embedding adapter
(``OpenAICompatibleEmbedding``); when ``EMBEDDING_PROVIDER`` is ``disabled`` they
fail clearly without touching the network. Failing commands print nothing on
stdout and exit non-zero; success output is written only after the transaction
commits.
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
from .embedding_service import OpenAICompatibleEmbedding
from .knowledge_service import import_document, publish_document
from .models import KnowledgeChunk, KnowledgeDocument
from .rag_evaluation import EvaluationError, evaluate, load_cases
from .rag_service import index_document, retrieve

USAGE = (
    "usage: python -m app.knowledge_cli "
    "import FILE | publish DOCUMENT_UUID | index DOCUMENT_UUID | "
    "query QUERY --top-k N --min-score NUMBER | "
    "evaluate FILE --top-k N --min-score NUMBER"
)
_REQUIRED = ("source_key", "version", "title", "body")
_EMBEDDING_COMMANDS = ("index", "query", "evaluate")
_FLAGS = ("--top-k", "--min-score")
DEFAULT_TOP_K = 5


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


def _uuid(raw: str) -> UUID:
    try:
        return UUID(raw)
    except (ValueError, TypeError):
        raise CliError("DOCUMENT_UUID is not a valid UUID") from None


def _publish(db: Session, raw_id: str) -> dict:
    doc = publish_document(db, _uuid(raw_id))
    return _result(db, doc)


# ------------------------------------------------------- argument parsing ----
def _parse_top_k(raw: str) -> int:
    text = raw.strip()
    try:
        value = int(text, 10)
    except ValueError:
        raise CliError("--top-k must be an integer between 1 and 20") from None
    if not 1 <= value <= 20:
        raise CliError("--top-k must be an integer between 1 and 20")
    return value


def _parse_min_score(raw: str) -> float:
    text = raw.strip()
    lowered = text.lower()
    if lowered in ("nan", "inf", "infinity", "-inf", "-infinity", "+inf"):
        raise CliError("--min-score must be a finite number between 0 and 1")
    try:
        value = float(text)
    except ValueError:
        raise CliError("--min-score must be a finite number between 0 and 1") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise CliError("--min-score must be a finite number between 0 and 1")
    if not 0.0 <= value <= 1.0:
        raise CliError("--min-score must be a finite number between 0 and 1")
    return value


def _split_options(argv: list[str]) -> tuple[list[str], dict]:
    positional: list[str] = []
    options: dict[str, str] = {}
    index = 0
    while index < len(argv):
        item = argv[index]
        if item in _FLAGS:
            if index + 1 >= len(argv):
                raise CliError(f"{item} needs a value")
            if item in options:
                raise CliError(f"{item} was given more than once")
            options[item] = argv[index + 1]
            index += 2
        elif item.startswith("--"):
            raise CliError(f"unknown option: {item}")
        else:
            positional.append(item)
            index += 1
    return positional, options


def _query_args(argv: list[str]) -> tuple[str, int, float]:
    positional, options = _split_options(argv)
    if len(positional) != 1:
        raise CliError(USAGE)
    if "--min-score" not in options:
        raise CliError("--min-score is required (explicit relevance threshold)")
    if "--top-k" not in options:
        raise CliError("--top-k is required (explicit result limit)")
    query = positional[0]
    if not query.strip():
        raise CliError("QUERY must not be empty")
    if len(query) > 2000:
        raise CliError("QUERY must be at most 2000 characters")
    return query, _parse_top_k(options["--top-k"]), _parse_min_score(
        options["--min-score"]
    )


def _evaluate_args(argv: list[str]) -> tuple[str, int, float]:
    positional, options = _split_options(argv)
    if len(positional) != 1:
        raise CliError(USAGE)
    if "--min-score" not in options:
        raise CliError("--min-score is required (explicit relevance threshold)")
    top_k = _parse_top_k(options.get("--top-k", str(DEFAULT_TOP_K)))
    min_score = _parse_min_score(options["--min-score"])
    return positional[0], top_k, min_score


# --------------------------------------------------------- command bodies ----
def _embedder(settings: Settings):
    """Build the real configurable adapter; disabled config fails before work."""
    provider = getattr(settings, "embedding_provider", "disabled")
    if provider == "disabled" or not provider:
        raise CliError(
            "embedding provider is disabled; configure the embedding service "
            "to use index/query/evaluate"
        )
    try:
        settings = settings.embedding_requirements()
    except Exception as exc:  # noqa: BLE001 - never echo configuration values
        raise CliError(
            f"embedding configuration is invalid ({type(exc).__name__})"
        ) from None
    return OpenAICompatibleEmbedding(settings)


def _index(db: Session, raw_id: str, embedder) -> dict:
    document_id = _uuid(raw_id)
    with embedder as model:
        result = index_document(db, document_id, model)
    return {
        "document_id": str(document_id),
        "profile_id": str(result.profile_id),
        "model": result.model,
        "revision": result.revision,
        "dimensions": result.dimensions,
        "chunk_count": result.chunk_count,
        "inserted": result.inserted,
    }


def _query(db: Session, query: str, top_k: int, min_score: float, embedder) -> dict:
    with embedder as model:
        results = retrieve(db, query, model, top_k=top_k, min_score=min_score)
    return {
        "query": query,
        "top_k": top_k,
        "min_score": min_score,
        "count": len(results),
        "citations": [dict(item) for item in results],
    }


def _evaluate(db: Session, path: str, top_k: int, min_score: float, embedder) -> dict:
    cases = load_cases(path)
    with embedder as model:
        return evaluate(db, cases, model, top_k=top_k, min_score=min_score)


def _needs_embedder(argv: list[str]) -> bool:
    return bool(argv) and argv[0] in _EMBEDDING_COMMANDS


def run(
    argv: list[str],
    db: Session,
    *,
    settings: Settings | None = None,
    embedder=None,
) -> dict:
    """Execute one CLI command against ``db``.

    The caller owns the transaction. Commands needing an embedding adapter use
    the supplied ``embedder`` or build the real one from ``settings`` (or a fresh
    ``Settings()``) only after all argument/input validation has passed.
    """
    if not argv:
        raise CliError(USAGE)
    command, rest = argv[0], list(argv[1:])
    if command in ("import", "publish"):
        if len(rest) != 1:
            raise CliError(USAGE)
        return _import(db, rest[0]) if command == "import" else _publish(db, rest[0])

    def adapter():
        if embedder is not None:
            return embedder
        return _embedder(settings if settings is not None else Settings())

    if command == "index":
        if len(rest) != 1:
            raise CliError(USAGE)
        document_id = _uuid(rest[0])
        return _index(db, str(document_id), adapter())

    if command == "query":
        query, top_k, min_score = _query_args(rest)
        return _query(db, query, top_k, min_score, adapter())

    if command == "evaluate":
        path, top_k, min_score = _evaluate_args(rest)
        try:
            load_cases(path)  # validate input before any DB or model access
        except EvaluationError as exc:
            raise CliError(f"invalid evaluation file: {exc}") from None
        try:
            return _evaluate(db, path, top_k, min_score, adapter())
        except EvaluationError as exc:
            raise CliError(f"invalid evaluation input: {exc}") from None

    raise CliError(USAGE)


_SYNTAX = ("import", "publish", "index", "query", "evaluate")


def _preflight(args: list[str]) -> int | None:
    """Cheap usage checks performed before settings or engine construction."""
    if not args or args[0] not in _SYNTAX:
        print(f"error: {USAGE}", file=sys.stderr)
        return 2
    try:
        if args[0] in ("import", "publish", "index"):
            if len(args) != 2:
                raise CliError(USAGE)
            if args[0] in ("publish", "index"):
                _uuid(args[1])
        elif args[0] == "query":
            _query_args(args[1:])
        else:
            path, _, _ = _evaluate_args(args[1:])
            load_cases(path)  # input JSON is validated before any DB/model work
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except EvaluationError as exc:
        print(f"error: invalid evaluation file: {exc}", file=sys.stderr)
        return 2
    return None


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    rejected = _preflight(args)
    if rejected is not None:
        return rejected
    engine = None
    result: dict | None = None
    try:
        try:
            settings = Settings()
        except Exception as exc:  # noqa: BLE001 - never echo settings details
            print(
                f"error: database settings are invalid ({type(exc).__name__})",
                file=sys.stderr,
            )
            return 1
        needs_embedder = _needs_embedder(args)
        embedder = None
        if needs_embedder:
            # Disabled/incomplete embedding config fails before any DB access.
            embedder = _embedder(settings)
        try:
            url = settings.database_url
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
            if needs_embedder:
                result = run(args, db, settings=settings, embedder=embedder)
            else:
                # import/publish keep the original exact run(args, db) call shape.
                result = run(args, db)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except EvaluationError as exc:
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
