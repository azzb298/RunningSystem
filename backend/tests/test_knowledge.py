"""DEV-E01-1 knowledge import, chunking and publishing tests."""

import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import knowledge_cli
from app.knowledge_service import chunk_text, import_document, publish_document
from app.models import KnowledgeChunk, KnowledgeDocument

CHUNK = 100
URL = "https://example.com/kb/sample"

SAMPLE_BODY = (
    "热身：慢跑五分钟，保持轻松呼吸。\n"
    "  \n"
    "       "  # whitespace inside the body must never be trimmed
    + "第一段训练说明，节奏跑二十分钟。"
    + "中文段落😀" * 20
    + "\n\n"
    + "结束：拉伸与放松。"
)


def _import_args(**overrides):
    args = dict(
        source_key="kb-sample",
        version="1",
        title="示例知识",
        source_url=URL,
        body=SAMPLE_BODY,
        chunk_size=CHUNK,
    )
    args.update(overrides)
    return args


# ---------------------------------------------------------------- offline ----
@pytest.mark.parametrize("size", [1, 2, 3, 7, 100])
def test_chunk_text_covers_body_exactly(size):
    pieces = chunk_text(SAMPLE_BODY, size)
    assert pieces
    assert pieces[0][0] == 0
    assert pieces[-1][1] == len(SAMPLE_BODY)
    assert "".join(piece for _, _, piece in pieces) == SAMPLE_BODY
    for index, (start, end, piece) in enumerate(pieces):
        assert piece == SAMPLE_BODY[start:end]
        assert 0 < end - start <= size
        if index:
            assert start == pieces[index - 1][1]


def test_chunk_text_keeps_whitespace_and_does_not_trim():
    pieces = chunk_text("  a\n\n b  ", 3)
    assert [piece for _, _, piece in pieces] == ["  a", "\n\n ", "b  "]


def test_chunk_text_multibyte_offsets():
    body = "跑步" * 5
    assert len(body) == 10
    pieces = chunk_text(body, 3)
    assert pieces == [
        (0, 3, "跑步跑"),
        (3, 6, "步跑步"),
        (6, 9, "跑步跑"),
        (9, 10, "步"),
    ]
    for start, end, piece in pieces:
        assert piece == body[start:end]


@pytest.mark.parametrize("size", [0, -1, True, 2.5, "10"])
def test_chunk_text_rejects_bad_size(size):
    with pytest.raises(ValueError):
        chunk_text("abc", size)


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_key": ""},
        {"source_key": "x" * 101},
        {"source_key": 1},
        {"version": "   "},
        {"version": "v" * 51},
        {"title": "t" * 201},
        {"title": None},
        {"source_url": "ftp://example.com/a"},
        {"source_url": "example.com/a"},
        {"source_url": "https://"},
        {"source_url": 5},
        {"body": ""},
        {"body": "   \n\t "},
        {"body": None},
        {"chunk_size": 99},
        {"chunk_size": 4001},
        {"chunk_size": 0},
        {"chunk_size": True},
    ],
)
def test_import_validation_offline(overrides):
    # Validation runs before any database access, so a bare object is enough.
    with pytest.raises(ValueError):
        import_document(object(), **_import_args(**overrides))


def test_publish_validation_offline():
    with pytest.raises(ValueError):
        publish_document(object(), "not-a-uuid")


# ------------------------------------------------------------------- CLI -----
class _FakeSettings:
    database_url = "postgresql+psycopg://user:secret@localhost/running_test"


class _IdleEngine:
    def dispose(self):
        pass


class _FakeSession:
    """Records the order of transaction/session events."""

    events: list = []

    def __init__(self, engine):
        self.engine = engine
        self._transaction = _FakeTransaction()

    def __enter__(self):
        _FakeSession.events.append(("enter",))
        return self

    def __exit__(self, exc_type, *exc):
        _FakeSession.events.append(("exit", exc_type))
        return False

    def begin(self):
        _FakeSession.events.append(("begin",))
        return self._transaction


class _FakeTransaction:
    def __enter__(self):
        _FakeSession.events.append(("tx-enter",))
        return self

    def __exit__(self, exc_type, *exc):
        _FakeSession.events.append(("tx-exit", exc_type))
        return False


def test_cli_main_runs_inside_transaction(monkeypatch, tmp_path, capsys):
    payload = tmp_path / "doc.json"
    payload.write_text(json.dumps(_import_args()), encoding="utf-8")
    _FakeSession.events = []
    expected = {
        "id": str(uuid4()),
        "source_key": "kb-sample",
        "version": "1",
        "chunk_count": 3,
        "published": False,
    }
    seen = {}

    def fake_engine(url):
        _FakeSession.events.append(("engine", url))
        return _IdleEngine()

    def fake_run(argv, db):
        _FakeSession.events.append(("run", list(argv)))
        seen["db"] = db
        return expected

    monkeypatch.setattr(knowledge_cli, "Settings", _FakeSettings)
    monkeypatch.setattr(knowledge_cli, "database_engine", fake_engine)
    monkeypatch.setattr(knowledge_cli, "Session", _FakeSession)
    monkeypatch.setattr(knowledge_cli, "run", fake_run)

    assert knowledge_cli.main(["import", str(payload)]) == 0
    kinds = [event[0] for event in _FakeSession.events]
    assert kinds == [
        "engine",
        "enter",
        "begin",
        "tx-enter",
        "run",
        "tx-exit",
        "exit",
    ]
    assert _FakeSession.events[5] == ("tx-exit", None)
    assert _FakeSession.events[6] == ("exit", None)
    assert isinstance(seen["db"], _FakeSession)
    assert json.loads(capsys.readouterr().out) == expected


def test_cli_main_masks_settings_failure(monkeypatch, capsys):
    def boom():
        raise RuntimeError("secret=postgresql://user:secret@host/db")

    monkeypatch.setattr(knowledge_cli, "Settings", boom)
    assert knowledge_cli.main(["import", "x.json"]) == 1
    err = capsys.readouterr().err
    assert "secret" not in err and "postgresql" not in err
    assert "RuntimeError" in err


def test_cli_main_masks_real_settings_validation_error(monkeypatch, capsys):
    """A genuine pydantic settings failure must not echo input values."""
    from app.config import Settings

    for name in (
        "APP_ENV",
        "AUTH_MODE",
        "RELEASE_STAGE",
        "DATABASE_URL",
        "TOKEN_SIGNING_KEY",
        "LLM_API_KEY",
        "WECHAT_APP_ID",
        "WECHAT_APP_SECRET",
        "ALLOWED_ORIGINS",
        "PET_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "mock")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:supersecret@host/db")
    monkeypatch.setenv("TOKEN_SIGNING_KEY", "supersecret-token-key-value")

    def boom():
        return Settings()

    monkeypatch.setattr(knowledge_cli, "Settings", boom)
    assert knowledge_cli.main(["import", "x.json"]) == 1
    err = capsys.readouterr().err
    assert "supersecret" not in err
    assert "postgresql" not in err
    assert err.startswith("error: ")
    assert len(err.strip().splitlines()) == 1


def test_cli_main_masks_database_errors(monkeypatch, tmp_path, capsys):
    payload = tmp_path / "doc.json"
    payload.write_text(json.dumps(_import_args()), encoding="utf-8")

    def fake_run(argv, db):
        raise RuntimeError('password authentication failed "secret"')

    monkeypatch.setattr(knowledge_cli, "Settings", _FakeSettings)
    monkeypatch.setattr(knowledge_cli, "database_engine", lambda url: _IdleEngine())
    monkeypatch.setattr(knowledge_cli, "Session", _FakeSession)
    monkeypatch.setattr(knowledge_cli, "run", fake_run)
    assert knowledge_cli.main(["import", str(payload)]) == 1
    err = capsys.readouterr().err
    assert "password" not in err and "secret" not in err


def test_cli_main_rolls_back_on_value_error(monkeypatch, tmp_path, capsys):
    payload = tmp_path / "doc.json"
    payload.write_text(json.dumps(_import_args()), encoding="utf-8")
    _FakeSession.events = []

    def fake_run(argv, db):
        raise ValueError("chunk_size must be between 100 and 4000")

    monkeypatch.setattr(knowledge_cli, "Settings", _FakeSettings)
    monkeypatch.setattr(knowledge_cli, "database_engine", lambda url: _IdleEngine())
    monkeypatch.setattr(knowledge_cli, "Session", _FakeSession)
    monkeypatch.setattr(knowledge_cli, "run", fake_run)
    assert knowledge_cli.main(["import", str(payload)]) == 1
    # The transactions/session see the ValueError; the rollback happens inside
    # the implicit ``with ... as db, db.begin()`` context managers.
    assert ("tx-exit", ValueError) in _FakeSession.events
    assert ("exit", ValueError) in _FakeSession.events
    tx_exit = _FakeSession.events.index(("tx-exit", ValueError))
    session_exit = _FakeSession.events.index(("exit", ValueError))
    assert tx_exit < session_exit
    assert "chunk_size" in capsys.readouterr().err


def test_cli_main_rejects_bad_usage(capsys):
    assert knowledge_cli.main(["drop", "x"]) == 2
    assert "usage" in capsys.readouterr().err


def test_cli_rejects_invalid_uuid(tmp_path):
    with Session(object()) as db:  # never used: validation fails first
        with pytest.raises(knowledge_cli.CliError):
            knowledge_cli.run(["publish", "not-a-uuid"], db)


# ------------------------------------------------------------- PostgreSQL ----
def _import(engine, **overrides):
    with engine.begin() as connection, Session(bind=connection) as db:
        return import_document(db, **_import_args(**overrides)).id


def _publish(engine, doc_id):
    with engine.begin() as connection, Session(bind=connection) as db:
        return publish_document(db, doc_id).published_at


def _read(engine, doc_id):
    with engine.connect() as connection, Session(bind=connection) as db:
        doc = db.get(KnowledgeDocument, doc_id)
        chunks = list(
            db.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.document_id == doc_id)
                .order_by(KnowledgeChunk.ordinal)
            )
        )
        return doc, chunks


def _counts(engine):
    with engine.connect() as connection:
        return (
            connection.scalar(select(func.count()).select_from(KnowledgeDocument)),
            connection.scalar(select(func.count()).select_from(KnowledgeChunk)),
        )


def test_import_persists_traceable_chunks(engine):
    doc_id = _import(engine)
    doc, chunks = _read(engine, doc_id)
    assert doc.body == SAMPLE_BODY
    assert doc.source_key == "kb-sample" and doc.version == "1"
    assert doc.source_url == URL
    assert doc.published_at is None
    assert doc.created_at is not None
    assert chunks
    assert "".join(chunk.body for chunk in chunks) == doc.body
    for index, chunk in enumerate(chunks):
        assert chunk.ordinal == index
        assert chunk.body == doc.body[chunk.start_offset:chunk.end_offset]
        if index:
            assert chunk.start_offset == chunks[index - 1].end_offset
    assert chunks[-1].end_offset == len(doc.body)


def test_import_survives_fresh_session(engine):
    doc_id = _import(engine)
    again = _import(engine)
    assert again == doc_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"body": SAMPLE_BODY + "补充"},
        {"title": "另一个标题"},
        {"source_url": "https://example.com/other"},
        {"chunk_size": 200},
        {"source_url": None},
    ],
)
def test_conflicting_import_keeps_history(engine, overrides):
    doc_id = _import(engine)
    documents, chunks = _counts(engine)
    with pytest.raises(ValueError):
        _import(engine, **overrides)
    doc, stored = _read(engine, doc_id)
    assert doc.body == SAMPLE_BODY
    assert doc.title == "示例知识"
    assert doc.chunk_size == CHUNK
    assert "".join(chunk.body for chunk in stored) == SAMPLE_BODY
    assert _counts(engine) == (documents, chunks)


def test_new_version_keeps_old_version(engine):
    v1 = _import(engine)
    v2 = _import(engine, version="2", body=SAMPLE_BODY + "更新内容")
    assert v1 != v2
    old, old_chunks = _read(engine, v1)
    new, _ = _read(engine, v2)
    assert old.body == SAMPLE_BODY and old.published_at is None
    assert "".join(chunk.body for chunk in old_chunks) == SAMPLE_BODY
    assert new.version == "2" and new.source_key == "kb-sample"
    assert new.body == SAMPLE_BODY + "更新内容"


def test_publish_is_idempotent(engine):
    doc_id = _import(engine)
    first = _publish(engine, doc_id)
    second = _publish(engine, doc_id)
    assert first is not None
    assert second == first
    doc, _ = _read(engine, doc_id)
    assert doc.published_at == first


def test_publish_rejects_missing_document(engine):
    with pytest.raises(ValueError):
        _publish(engine, uuid4())


def test_publish_rejects_empty_chunks(engine):
    doc_id = _import(engine)
    with engine.begin() as connection, Session(bind=connection) as db:
        db.execute(
            KnowledgeChunk.__table__.delete().where(
                KnowledgeChunk.document_id == doc_id
            )
        )
    with pytest.raises(ValueError):
        _publish(engine, doc_id)
    doc, _ = _read(engine, doc_id)
    assert doc.published_at is None


def test_publish_rejects_partial_chunks(engine):
    """Dropping only the last chunk must be detected by count and fingerprint."""
    doc_id = _import(engine)
    _, before = _read(engine, doc_id)
    assert len(before) > 1
    with engine.begin() as connection, Session(bind=connection) as db:
        db.execute(
            KnowledgeChunk.__table__.delete().where(
                KnowledgeChunk.document_id == doc_id,
                KnowledgeChunk.ordinal == len(before) - 1,
            )
        )
    _, remaining = _read(engine, doc_id)
    assert len(remaining) == len(before) - 1
    with pytest.raises(ValueError):
        _publish(engine, doc_id)
    doc, _ = _read(engine, doc_id)
    assert doc.published_at is None


def test_publish_rejects_chunk_body_that_misses_body(engine):
    """A chunk whose body was altered no longer matches the source body."""
    doc_id = _import(engine)
    _, before = _read(engine, doc_id)
    target = before[0]
    with engine.begin() as connection, Session(bind=connection) as db:
        db.execute(
            KnowledgeChunk.__table__.update()
            .where(KnowledgeChunk.id == target.id)
            .values(body=target.body[:-1] + "#")
        )
    with pytest.raises(ValueError):
        _publish(engine, doc_id)
    doc, _ = _read(engine, doc_id)
    assert doc.published_at is None


@pytest.mark.parametrize("overrides", [{"body": "   "}, {"chunk_size": 99}])
def test_invalid_import_leaves_no_partial_document(engine, overrides):
    with pytest.raises(ValueError):
        _import(engine, **overrides)
    assert _counts(engine) == (0, 0)


def test_caller_transaction_rollback_discards_document(engine):
    with pytest.raises(RuntimeError):
        with engine.begin() as connection, Session(bind=connection) as db:
            import_document(db, **_import_args())
            db.flush()
            raise RuntimeError("caller aborts")
    assert _counts(engine) == (0, 0)
