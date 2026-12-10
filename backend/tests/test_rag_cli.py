"""DEV-E01 CLI wiring tests: import -> index -> publish -> query/evaluate.

The embedder double below lives only in the test suite. Business code always
builds the real configurable adapter; tests replace that factory with a
context-manager double, so no network call ever happens here.
"""

import contextlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import knowledge_cli
from app.knowledge_service import import_document, publish_document
from app.models import (
    EmbeddingProfile,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeEmbedding,
)
from app.rag_evaluation import evaluate, load_cases
from app.rag_service import index_document

FIXTURE = Path(__file__).parent / "fixtures" / "rag_evaluation.json"
DIMENSIONS = 4
# Explicit orthogonal base vectors keyed by synthetic document/query role.
ALPHA = [1.0, 0.0, 0.0, 0.0]
BETA = [0.0, 1.0, 0.0, 0.0]
DRAFT = [0.0, 0.0, 1.0, 0.0]
UNRELATED = [0.0, 0.0, 0.0, 1.0]
TOPICS = {
    "SYNTHETIC ALPHA": ALPHA,
    "SYNTHETIC BETA": BETA,
    "SYNTHETIC DRAFT": DRAFT,
}

BODIES = {
    "fixture-alpha": "SYNTHETIC ALPHA artificial fixture text for wiring tests.",
    "fixture-beta": "SYNTHETIC BETA artificial fixture text for wiring tests.",
    "fixture-draft": "SYNTHETIC DRAFT artificial fixture text, never published.",
    "fixture-unrelated": "SYNTHETIC UNRELATED artificial fixture text.",
}


class DoubleEmbedder:
    """Deterministic orthogonal-vector test double (tests only)."""

    model = "synthetic-test-model"
    revision = "test-v1"
    dimensions = DIMENSIONS
    calls = 0

    def embed(self, texts):
        DoubleEmbedder.calls += 1
        vectors = []
        for text in texts:
            upper = text.upper()
            for prefix, vector in TOPICS.items():
                if prefix in upper:
                    vectors.append(list(vector))
                    break
            else:
                vectors.append(list(UNRELATED))
        return vectors


@contextlib.contextmanager
def double_adapter(_settings):
    yield DoubleEmbedder()


class IdleEngine:
    def dispose(self):
        pass


class DummySession:
    def begin(self):
        return contextlib.nullcontext()


@pytest.fixture
def cli_env(monkeypatch):
    DoubleEmbedder.calls = 0
    monkeypatch.setattr(knowledge_cli, "OpenAICompatibleEmbedding", double_adapter)
    return monkeypatch


def _settings(engine=None):
    url = "postgresql+psycopg://user:configured@localhost/running_test"
    if engine is not None:
        url = engine.url.render_as_string(hide_password=False)
    return SimpleNamespace(
        database_url=url,
        embedding_provider="openai-compatible",
        embedding_requirements=lambda: SimpleNamespace(),
    )


def _test_engine(engine):
    """Adapter exposing the *real* test engine through the ``database_engine`` seam.

    The genuine ``Engine`` is returned so ``main`` binds a working ``Session``;
    only ``dispose`` is temporarily a no-op because the engine stays owned by
    the pytest fixture and must remain usable by later assertions.
    """
    return mock.patch.object(engine, "dispose", lambda: None)


def _run(engine, args, capsys):
    """Call the real ``main`` so its settings/transaction/commit path is used.

    Only ``Settings``, ``database_engine`` (returning the real fixture engine)
    and the engine's ``dispose`` are temporarily replaced so the command runs
    against the isolated test engine; ``cli_env`` already swaps the embedding
    adapter factory.  The parsed stdout is the JSON printed by ``main`` after
    the transaction committed.
    """
    capsys.readouterr()  # drop output from any earlier command
    with _test_engine(engine):
        with mock.patch.object(knowledge_cli, "Settings", lambda: _settings(engine)):
            with mock.patch.object(
                knowledge_cli, "database_engine", lambda url: engine
            ):
                code = knowledge_cli.main(args)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert captured.err == ""
    result = json.loads(captured.out)
    return result


def _import(engine, source_key, body, version="test-v1"):
    with engine.begin() as connection, Session(bind=connection) as db:
        return import_document(
            db,
            source_key=source_key,
            version=version,
            title=f"Synthetic {source_key}",
            source_url=f"https://example.invalid/synthetic/{source_key}",
            body=body,
            chunk_size=100,
        ).id


def _publish(engine, doc_id):
    with engine.begin() as connection, Session(bind=connection) as db:
        publish_document(db, doc_id)


def _index_all(engine):
    with engine.begin() as connection, Session(bind=connection) as db:
        for doc in db.scalars(select(KnowledgeDocument)):
            index_document(db, doc.id, DoubleEmbedder())


def _only(engine, source_key):
    with engine.connect() as connection, Session(bind=connection) as db:
        return db.scalar(
            select(KnowledgeDocument.id).where(
                KnowledgeDocument.source_key == source_key
            )
        )


def _write_import(payload, tmp_path, name="doc.json"):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _corpus(engine):
    alpha = _import(engine, "fixture-alpha", BODIES["fixture-alpha"])
    beta = _import(engine, "fixture-beta", BODIES["fixture-beta"])
    draft = _import(engine, "fixture-draft", BODIES["fixture-draft"])
    for doc_id in (alpha, beta):
        _publish(engine, doc_id)
    return alpha, beta, draft


def _snapshot(engine):
    with engine.connect() as connection:
        return {
            "documents": connection.execute(
                select(
                    KnowledgeDocument.id,
                    KnowledgeDocument.source_key,
                    KnowledgeDocument.version,
                    KnowledgeDocument.body,
                    KnowledgeDocument.published_at,
                ).order_by(KnowledgeDocument.id)
            ).all(),
            "chunks": connection.execute(
                select(KnowledgeChunk.id, KnowledgeChunk.body).order_by(
                    KnowledgeChunk.id
                )
            ).all(),
            "profiles": connection.execute(
                select(EmbeddingProfile.id, EmbeddingProfile.model).order_by(
                    EmbeddingProfile.id
                )
            ).all(),
            "vectors": connection.execute(
                select(KnowledgeEmbedding.chunk_id).order_by(
                    KnowledgeEmbedding.chunk_id
                )
            ).all(),
        }


# ------------------------------------------------------------ validation ----
@pytest.mark.parametrize(
    "args",
    [
        [],
        ["drop", "x"],
        ["index", "not-a-uuid"],
        ["index"],
        ["index", "x", "extra"],
        ["query", "hello"],
        ["query", "hello", "--top-k", "3"],
        ["query", "hello", "--min-score", "0.5"],
        ["query", "hello", "--top-k", "0", "--min-score", "0.5"],
        ["query", "hello", "--top-k", "21", "--min-score", "0.5"],
        ["query", "hello", "--top-k", "3", "--min-score", "1.5"],
        ["query", "hello", "--top-k", "3", "--min-score", "-0.1"],
        ["query", "hello", "--top-k", "3", "--min-score", "nan"],
        ["query", "hello", "--top-k", "3", "--min-score", "inf"],
        ["query", "hello", "--top-k", "3", "--min-score", "abc"],
        ["query", "   ", "--top-k", "3", "--min-score", "0.5"],
        ["query", "x" * 2001, "--top-k", "3", "--min-score", "0.5"],
        ["query", "hello", "--top-k", "3", "--min-score", "0.5", "--other", "1"],
        ["evaluate", "missing.json", "--min-score", "0.5"],
        ["evaluate"],
        ["evaluate", "x.json", "--top-k", "3"],
    ],
)
def test_bad_arguments_exit_nonzero_before_settings(monkeypatch, capsys, args):
    def forbidden():
        raise AssertionError("Settings must not be read for bad arguments")

    monkeypatch.setattr(knowledge_cli, "Settings", forbidden)
    assert knowledge_cli.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_disabled_embedding_fails_without_model_or_database(monkeypatch, capsys):
    disabled = _settings()
    disabled.embedding_provider = "disabled"
    monkeypatch.setattr(knowledge_cli, "Settings", lambda: disabled)

    def forbidden_adapter(_settings):
        raise AssertionError("disabled provider must not build the adapter")

    def forbidden_engine(_url):
        raise AssertionError("disabled provider must fail before the database")

    monkeypatch.setattr(knowledge_cli, "OpenAICompatibleEmbedding", forbidden_adapter)
    monkeypatch.setattr(knowledge_cli, "database_engine", forbidden_engine)
    args = ["query", "hello", "--top-k", "3", "--min-score", "0.5"]
    assert knowledge_cli.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "disabled" in captured.err


def test_settings_failure_does_not_leak_values(monkeypatch, capsys):
    marker = "secret-value-marker-for-tests"

    def boom():
        raise RuntimeError(f"key={marker} url=postgresql://u:p@h/db")

    monkeypatch.setattr(knowledge_cli, "Settings", boom)
    assert knowledge_cli.main(["index", "00000000-0000-0000-0000-000000000001"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert marker not in captured.err and "postgresql" not in captured.err


class _FailingAdapter:
    def __init__(self, _settings):
        raise RuntimeError("provider rejected request: secret-value-marker-for-tests")


def test_provider_error_is_masked_and_stdout_stays_empty(monkeypatch, capsys):
    monkeypatch.setattr(knowledge_cli, "Settings", lambda: _settings())
    monkeypatch.setattr(knowledge_cli, "database_engine", lambda url: IdleEngine())
    monkeypatch.setattr(
        knowledge_cli,
        "Session",
        lambda engine: contextlib.nullcontext(DummySession()),
    )
    monkeypatch.setattr(knowledge_cli, "OpenAICompatibleEmbedding", _FailingAdapter)
    document_id = "00000000-0000-0000-0000-000000000001"
    assert knowledge_cli.main(["index", document_id]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "secret-value-marker-for-tests" not in captured.err


def test_failed_transaction_does_not_print_success(engine, cli_env, capsys):
    document_id = _import(engine, "fixture-alpha", BODIES["fixture-alpha"])
    with pytest.raises(RuntimeError):
        with Session(engine) as db, db.begin():
            knowledge_cli.run(
                ["index", str(document_id)], db, settings=_settings(engine)
            )
            raise RuntimeError("caller aborts after indexing")
    assert capsys.readouterr().out == ""
    with engine.connect() as connection:
        vectors = connection.scalar(
            select(func.count()).select_from(KnowledgeEmbedding)
        )
    assert vectors == 0


def test_evaluate_rejects_bad_json_without_calling_model(
    engine, cli_env, tmp_path, capsys
):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(knowledge_cli.CliError):
        with Session(engine) as db:
            knowledge_cli.run(
                ["evaluate", str(bad), "--min-score", "0.5"],
                db,
                settings=_settings(engine),
            )
    assert DoubleEmbedder.calls == 0
    assert capsys.readouterr().out == ""


# ------------------------------------------------------------- pipeline ----
def test_cli_import_index_publish_query_evaluate(engine, cli_env, tmp_path, capsys):
    import_file = _write_import(
        {
            "source_key": "fixture-alpha",
            "version": "test-v1",
            "title": "Synthetic alpha",
            "source_url": "https://example.invalid/synthetic/alpha",
            "body": BODIES["fixture-alpha"],
            "chunk_size": 100,
        },
        tmp_path,
        "alpha.json",
    )
    # Only beta is published; draft is indexed but unpublished.  No document
    # related to the "unrelated" query ever exists, so that case must stay empty.
    for key in ("fixture-beta", "fixture-draft"):
        _import(engine, key, BODIES[key])
    _publish(engine, _only(engine, "fixture-beta"))
    _index_all(engine)

    imported = _run(engine, ["import", str(import_file)], capsys)
    assert imported["published"] is False and imported["chunk_count"] == 1
    alpha_id = imported["id"]

    out = _run(engine, ["index", alpha_id], capsys)
    assert out == {
        "document_id": alpha_id,
        "profile_id": out["profile_id"],
        "model": "synthetic-test-model",
        "revision": "test-v1",
        "dimensions": DIMENSIONS,
        "chunk_count": 1,
        "inserted": 1,
    }

    # Drafts can be indexed but are never retrieved.
    out = _run(
        engine,
        [
            "query",
            "SYNTHETIC ALPHA topic",
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    assert out["count"] == 0 and out["citations"] == []

    out = _run(engine, ["publish", alpha_id], capsys)
    assert out["published"] is True

    # Re-indexing must not call the embedding model again.
    calls_before = DoubleEmbedder.calls
    again = _run(engine, ["index", alpha_id], capsys)
    assert again["inserted"] == 0
    assert DoubleEmbedder.calls == calls_before

    out = _run(
        engine,
        [
            "query",
            "SYNTHETIC ALPHA topic",
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    assert out["count"] == 1
    citation = out["citations"][0]
    assert citation["source_key"] == "fixture-alpha"
    assert citation["version"] == "test-v1"
    assert citation["start_offset"] == 0
    assert citation["end_offset"] == len(BODIES["fixture-alpha"])
    assert citation["source_url"] == "https://example.invalid/synthetic/alpha"
    assert citation["embedding_revision"] == "test-v1"

    out = _run(
        engine,
        [
            "query",
            "SYNTHETIC DRAFT topic",
            "--top-k",
            "5",
            "--min-score",
            "0.3",
        ],
        capsys,
    )
    assert out["count"] == 0

    # No published document is related to the unrelated query, so the only
    # truthful expectation is an empty result set.
    out = _run(
        engine,
        [
            "query",
            "SYNTHETIC UNRELATED query",
            "--top-k",
            "5",
            "--min-score",
            "0.3",
        ],
        capsys,
    )
    assert out["count"] == 0

    fixture = tmp_path / "rag_evaluation.json"
    shutil.copy(FIXTURE, fixture)
    out = _run(
        engine,
        [
            "evaluate",
            str(fixture),
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    assert out["purpose"] == "synthetic_pipeline_test_only"
    assert out["total_cases"] == 4
    assert out["passed_cases"] == 4
    assert out["recall_at_k"] == 1.0
    assert out["empty_cases"] == 2 and out["correct_empty_cases"] == 2


def test_source_and_version_are_traceable(engine, cli_env, capsys):
    _corpus(engine)
    _index_all(engine)
    out = _run(
        engine,
        [
            "query",
            "SYNTHETIC BETA",
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    citation = out["citations"][0]
    with engine.connect() as connection:
        chunk = connection.execute(
            select(
                KnowledgeChunk.body,
                KnowledgeChunk.start_offset,
                KnowledgeChunk.end_offset,
                KnowledgeDocument.version,
            )
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.id == citation["chunk_id"])
        ).one()
    assert citation["version"] == chunk.version == "test-v1"
    assert citation["body"] == chunk.body == BODIES["fixture-beta"]
    assert citation["start_offset"] == chunk.start_offset
    assert citation["end_offset"] == chunk.end_offset


def test_query_and_evaluate_have_no_write_side_effects(
    engine, cli_env, tmp_path, capsys
):
    _corpus(engine)
    _index_all(engine)
    fixture = tmp_path / "cases.json"
    shutil.copy(FIXTURE, fixture)
    before = _snapshot(engine)
    cases = load_cases(fixture)
    with Session(engine) as db, db.begin():
        direct = evaluate(db, cases, DoubleEmbedder(), top_k=5, min_score=0.5)
    assert direct["passed_cases"] == 4
    _run(
        engine,
        [
            "query",
            "SYNTHETIC ALPHA",
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    _run(
        engine,
        [
            "evaluate",
            str(fixture),
            "--top-k",
            "5",
            "--min-score",
            "0.5",
        ],
        capsys,
    )
    assert _snapshot(engine) == before
