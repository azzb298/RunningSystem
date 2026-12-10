"""DEV-E01 fixed-query-set evaluation tests (offline validation + read-only run)."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.knowledge_service import import_document, publish_document
from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag_evaluation import (
    MAX_CASES,
    MAX_EXPECTED_PER_CASE,
    MAX_FILE_BYTES,
    EvaluationError,
    evaluate,
    load_cases,
    validate_cases,
)
from app.rag_service import index_document

FIXTURE = Path(__file__).parent / "fixtures" / "rag_evaluation.json"
ALPHA = [1.0, 0.0, 0.0, 0.0]
BETA = [0.0, 1.0, 0.0, 0.0]
DRAFT = [0.0, 0.0, 1.0, 0.0]
UNRELATED = [0.0, 0.0, 0.0, 1.0]
TOPICS = {"SYNTHETIC ALPHA": ALPHA, "SYNTHETIC BETA": BETA, "SYNTHETIC DRAFT": DRAFT}


class DoubleEmbedder:
    model = "synthetic-test-model"
    revision = "test-v1"
    dimensions = 4

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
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


def _case(case_id="c1", query="SYNTHETIC ALPHA", expected=None):
    return {
        "case_id": case_id,
        "query": query,
        "expected": [] if expected is None else expected,
    }


def _payload(*cases):
    return {"purpose": "synthetic_pipeline_test_only", "cases": list(cases)}


EXPECT_ALPHA = [
    {"source_key": "fixture-alpha", "version": "test-v1", "start_offset": 0}
]


# ------------------------------------------------------------- validation ---
def test_fixture_is_valid_and_marked_synthetic():
    payload = load_cases(FIXTURE)
    assert payload["purpose"] == "synthetic_pipeline_test_only"
    assert len(payload["cases"]) == 4
    by_id = {case["case_id"]: case for case in payload["cases"]}
    positives = [case for case in payload["cases"] if case["expected"]]
    assert len(positives) == 2
    keys = {case["expected"][0]["source_key"] for case in positives}
    assert keys == {"fixture-alpha", "fixture-beta"}
    for case in positives:
        assert case["expected"][0]["version"] == "test-v1"
        assert case["expected"][0]["start_offset"] == 0
    empty = [case for case in payload["cases"] if not case["expected"]]
    assert len(empty) == 2
    assert {"unrelated-topic", "draft-only-topic"} <= set(by_id)


def test_validate_cases_accepts_payload_object():
    loaded = validate_cases(_payload(_case(expected=EXPECT_ALPHA)))
    assert loaded["cases"][0]["expected"] == EXPECT_ALPHA


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "text",
        {"cases": [_case()]},
        {"purpose": "", "cases": [_case()]},
        {"purpose": "p", "cases": []},
        {"purpose": "p", "cases": "x"},
        {"purpose": "p", "cases": [1]},
        {"purpose": "p", "extra": 1, "cases": [_case()]},
        _payload(_case(case_id="")),
        _payload(_case(case_id="x" * 65)),
        _payload(_case(query="")),
        _payload(_case(query="   ")),
        _payload(_case(query="x" * 2001)),
        _payload(_case(query=None)),
        _payload({"case_id": "c1", "query": "SYNTHETIC ALPHA"}),
        _payload({**_case(), "extra": True}),
        _payload(_case(expected="x")),
        _payload(_case(expected=[{"source_key": "fixture-alpha", "version": "v"}])),
        _payload(
            _case(
                expected=[
                    {
                        "source_key": "fixture-alpha",
                        "version": "test-v1",
                        "start_offset": -1,
                    }
                ]
            )
        ),
        _payload(
            _case(
                expected=[
                    {
                        "source_key": "fixture-alpha",
                        "version": "test-v1",
                        "start_offset": True,
                    }
                ]
            )
        ),
        _payload(
            _case(
                expected=[
                    {
                        "source_key": "fixture-alpha",
                        "version": "test-v1",
                        "start_offset": 1.0,
                    }
                ]
            )
        ),
        _payload(
            _case(
                expected=[
                    {
                        "source_key": "",
                        "version": "test-v1",
                        "start_offset": 0,
                    }
                ]
            )
        ),
        _payload(
            _case(
                expected=[
                    {
                        "source_key": "fixture-alpha",
                        "version": "test-v1",
                        "start_offset": 0,
                        "chunk_id": "fixed",
                    }
                ]
            )
        ),
        _payload(
            _case(
                expected=[
                    EXPECT_ALPHA[0],
                    dict(EXPECT_ALPHA[0]),
                ]
            )
        ),
    ],
)
def test_validate_rejects_bad_payloads(payload):
    with pytest.raises(EvaluationError):
        validate_cases(payload)


def test_validate_rejects_duplicate_case_ids():
    with pytest.raises(EvaluationError):
        validate_cases(_payload(_case(case_id="same"), _case(case_id="same")))


def test_validate_bounds():
    many_expected = [
        {"source_key": "fixture-alpha", "version": "test-v1", "start_offset": offset}
        for offset in range(MAX_EXPECTED_PER_CASE + 1)
    ]
    with pytest.raises(EvaluationError):
        validate_cases(_payload(_case(expected=many_expected)))
    too_many = [
        _case(case_id=f"c{index}") for index in range(MAX_CASES + 1)
    ]
    with pytest.raises(EvaluationError):
        validate_cases(_payload(*too_many))


def test_load_cases_file_limits(tmp_path):
    with pytest.raises(EvaluationError):
        load_cases(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(EvaluationError) as bad_info:
        load_cases(bad)
    assert "not json" not in str(bad_info.value)
    huge = tmp_path / "huge.json"
    huge.write_text(" " * (MAX_FILE_BYTES + 1), encoding="utf-8")
    with pytest.raises(EvaluationError):
        load_cases(huge)
    # Oversized even though it has no trailing whitespace hint via stat size.
    exact = tmp_path / "exact.json"
    exact.write_text(" " * MAX_FILE_BYTES, encoding="utf-8")
    with pytest.raises(EvaluationError):
        load_cases(exact)
    deep = tmp_path / "deep.json"
    deep.write_text(
        "[" * 20000 + "]" * 20000, encoding="utf-8"
    )
    with pytest.raises(EvaluationError) as deep_info:
        load_cases(deep)
    assert "nested" in str(deep_info.value)
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\xfa")
    with pytest.raises(EvaluationError):
        load_cases(binary)
    with pytest.raises(EvaluationError):
        load_cases(Path(FIXTURE).parent)


def test_load_cases_requires_cases_key(tmp_path):
    for payload in ({}, {"purpose": "p"}, {"cases": None}):
        path = tmp_path / "payload.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(EvaluationError):
            load_cases(path)
        with pytest.raises(EvaluationError):
            load_cases(payload)


def test_evaluate_always_validates_before_retrieve():
    calls = []

    def retrieve(*_args, **_kwargs):
        calls.append(1)
        return []

    import app.rag_evaluation as module

    original = module.retrieve
    module.retrieve = retrieve
    bad_inputs = [
        None,
        [],
        "text",
        {"purpose": "p"},
        {"purpose": "p", "cases": None},
        {"purpose": "p", "cases": "x"},
        {"purpose": "p", "cases": [_case(), _case(case_id="c1")]},
        {
            "purpose": "p",
            "cases": [_case(case_id="ok"), _case(case_id="bad", query="")],
        },
    ]
    embedder = DoubleEmbedder()
    try:
        for payload in bad_inputs:
            with pytest.raises(EvaluationError):
                evaluate(object, payload, embedder, top_k=5, min_score=0.5)
    finally:
        module.retrieve = original
    assert calls == []
    assert embedder.calls == 0


def test_identity_strings_are_not_modified():
    payload = _payload(
        _case(
            expected=[
                {
                    "source_key": " padded-key ",
                    "version": " v1 ",
                    "start_offset": 0,
                }
            ]
        )
    )
    loaded = validate_cases(payload)
    expected = loaded["cases"][0]["expected"][0]
    assert expected["source_key"] == " padded-key "
    assert expected["version"] == " v1 "

    seen = []

    def retrieve(_db, _query, _embedder, *, top_k, min_score):
        seen.append(1)
        return [
            {
                "chunk_id": "c",
                "document_id": "d",
                "source_key": "padded-key",
                "version": "v1",
                "title": "t",
                "start_offset": 0,
                "end_offset": 5,
                "body": "body",
                "score": 1.0,
                "embedding_model": "m",
                "embedding_revision": "test-v1",
            },
            {
                "chunk_id": "c2",
                "document_id": "d2",
                "source_key": " padded-key ",
                "version": " v1 ",
                "title": "t",
                "start_offset": 0,
                "end_offset": 5,
                "body": "body",
                "score": 1.0,
                "embedding_model": "m",
                "embedding_revision": "test-v1",
            },
        ]

    import app.rag_evaluation as module

    original = module.retrieve
    module.retrieve = retrieve
    try:
        report = evaluate(object, payload, DoubleEmbedder(), top_k=5, min_score=0.5)
    finally:
        module.retrieve = original
    assert seen
    entry = report["cases"][0]
    # Only the exact byte-for-byte identity matches; the stripped one does not.
    assert len(entry["unexpected"]) == 1
    assert entry["unexpected"][0]["source_key"] == "padded-key"
    assert entry["missing"] == []
    assert report["matched_citations"] == 1


def test_purpose_is_bounded_and_min_score_overflow_is_safe():
    with pytest.raises(EvaluationError):
        validate_cases({"purpose": "p" * 501, "cases": [_case()]})
    assert validate_cases({"purpose": "p" * 500, "cases": [_case()]})["purpose"] == (
        "p" * 500
    )

    calls = []

    def retrieve(*_args, **_kwargs):
        calls.append(1)
        return []

    import app.rag_evaluation as module

    original = module.retrieve
    module.retrieve = retrieve
    embedder = DoubleEmbedder()
    try:
        with pytest.raises(EvaluationError):
            evaluate(object, _payload(_case()), embedder, top_k=5, min_score=10**400)
    finally:
        module.retrieve = original
    assert calls == []
    assert embedder.calls == 0


def test_invalid_cases_never_touch_embedder_or_db(tmp_path):
    bad = tmp_path / "cases.json"
    bad.write_text(
        json.dumps(_payload(_case(), _case())), encoding="utf-8"
    )
    embedder = DoubleEmbedder()
    with pytest.raises(EvaluationError):
        load_cases(bad)

    def forbidden_db():
        raise AssertionError("database must not be used")

    # evaluate() re-validates before retrieval, so a bogus db is never touched.
    with pytest.raises(EvaluationError):
        evaluate(
            forbidden_db,
            _payload(_case(), _case()),
            embedder,
            top_k=5,
            min_score=0.5,
        )
    assert embedder.calls == 0


# --------------------------------------------------------------- scoring ----
def test_empty_expectation_requires_truly_empty_results():
    def retrieve(_db, query, _embedder, *, top_k, min_score):
        if "ALPHA" in query:
            return [
                {
                    "chunk_id": "c",
                    "document_id": "d",
                    "source_key": "fixture-alpha",
                    "version": "test-v1",
                    "title": "t",
                    "start_offset": 0,
                    "end_offset": 10,
                    "body": "SYNTHETIC",
                    "score": 1.0,
                    "embedding_model": "m",
                    "embedding_revision": "test-v1",
                }
            ]
        return []

    import app.rag_evaluation as module

    original = module.retrieve
    module.retrieve = retrieve
    try:
        report = evaluate(
            object,
            _payload(
                _case(case_id="has-result", query="SYNTHETIC ALPHA"),
                _case(case_id="none", query="SYNTHETIC UNRELATED"),
            ),
            DoubleEmbedder(),
            top_k=5,
            min_score=0.5,
        )
    finally:
        module.retrieve = original
    by_id = {case["case_id"]: case for case in report["cases"]}
    assert by_id["has-result"]["passed"] is False
    assert by_id["has-result"]["unexpected"]
    assert by_id["none"]["passed"] is True
    assert report["empty_cases"] == 2 and report["correct_empty_cases"] == 1
    assert report["passed_cases"] == 1


def test_mismatched_source_version_or_offset_is_not_a_hit():
    def retrieve(_db, _query, _embedder, *, top_k, min_score):
        return [
            {
                "chunk_id": "c",
                "document_id": "d",
                "source_key": "fixture-alpha",
                "version": "other-version",
                "title": "t",
                "start_offset": 5,
                "end_offset": 15,
                "body": "SYNTHETIC",
                "score": 1.0,
                "embedding_model": "m",
                "embedding_revision": "test-v1",
            }
        ]

    import app.rag_evaluation as module

    original = module.retrieve
    module.retrieve = retrieve
    try:
        report = evaluate(
            object,
            _payload(_case(expected=EXPECT_ALPHA)),
            DoubleEmbedder(),
            top_k=5,
            min_score=0.5,
        )
    finally:
        module.retrieve = original
    entry = report["cases"][0]
    assert entry["passed"] is False
    assert entry["missing"] == EXPECT_ALPHA
    assert report["matched_citations"] == 0
    assert report["recall_at_k"] == 0.0
    json.dumps(report)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"top_k": 0, "min_score": 0.5},
        {"top_k": 21, "min_score": 0.5},
        {"top_k": True, "min_score": 0.5},
        {"top_k": 5, "min_score": 1.5},
        {"top_k": 5, "min_score": -0.5},
        {"top_k": 5, "min_score": float("nan")},
        {"top_k": 5, "min_score": True},
        {"top_k": 5, "min_score": 10**400},
    ],
)
def test_evaluate_rejects_bad_bounds(kwargs):
    with pytest.raises(EvaluationError):
        evaluate(object, _payload(_case()), DoubleEmbedder(), **kwargs)


# --------------------------------------------------- real PostgreSQL read-only
def _import(engine, source_key, body, version="test-v1"):
    with engine.begin() as connection, Session(bind=connection) as db:
        return import_document(
            db,
            source_key=source_key,
            version=version,
            title=f"Synthetic {source_key}",
            source_url=f"https://example.invalid/synthetic/{source_key.strip()}",
            body=body,
            chunk_size=100,
        ).id


def _snapshot(engine):
    with engine.connect() as connection:
        return (
            connection.execute(
                select(
                    KnowledgeDocument.id, KnowledgeDocument.published_at
                ).order_by(KnowledgeDocument.id)
            ).all(),
            connection.execute(
                select(KnowledgeChunk.id, KnowledgeChunk.body).order_by(
                    KnowledgeChunk.id
                )
            ).all(),
        )


def test_fixed_fixture_report_and_read_only(engine, tmp_path):
    alpha = _import(engine, "fixture-alpha", "SYNTHETIC ALPHA fixture text.")
    beta = _import(engine, "fixture-beta", "SYNTHETIC BETA fixture text.")
    draft = _import(engine, "fixture-draft", "SYNTHETIC DRAFT fixture text.")
    for doc_id in (alpha, beta):
        with engine.begin() as connection, Session(bind=connection) as db:
            publish_document(db, doc_id)
    embedder = DoubleEmbedder()
    with engine.begin() as connection, Session(bind=connection) as db:
        for doc_id in (alpha, beta, draft):
            index_document(db, doc_id, embedder)

    before = _snapshot(engine)
    cases_path = tmp_path / "rag_evaluation.json"
    shutil.copy(FIXTURE, cases_path)
    cases = load_cases(cases_path)
    with engine.begin() as connection, Session(bind=connection) as db:
        report = evaluate(db, cases, embedder, top_k=5, min_score=0.5)
    assert _snapshot(engine) == before

    assert report["total_cases"] == 4
    assert report["passed_cases"] == 4
    assert report["expected_citations"] == 2
    assert report["matched_citations"] == 2
    assert report["recall_at_k"] == 1.0
    assert report["empty_cases"] == 2
    assert report["correct_empty_cases"] == 2
    by_id = {case["case_id"]: case for case in report["cases"]}
    draft_case = by_id["draft-only-topic"]
    assert draft_case["retrieved"] == [] and draft_case["passed"] is True
    alpha_case = by_id["alpha-topic"]
    assert alpha_case["retrieved"][0]["source_key"] == "fixture-alpha"
    assert alpha_case["retrieved"][0]["version"] == "test-v1"
    assert alpha_case["retrieved"][0]["start_offset"] == 0
    assert alpha_case["retrieved"][0]["embedding_revision"] == "test-v1"
    alpha_citation = alpha_case["retrieved"][0]
    assert alpha_citation["body"] == "SYNTHETIC ALPHA fixture text."
    assert alpha_citation["body"] in "SYNTHETIC ALPHA fixture text."
    assert (
        alpha_citation["source_url"]
        == "https://example.invalid/synthetic/fixture-alpha"
    )
    assert alpha_citation["embedding_model"] == "synthetic-test-model"
    assert alpha_citation["title"] == "Synthetic fixture-alpha"
    assert isinstance(alpha_citation["chunk_id"], str)
    assert isinstance(alpha_citation["document_id"], str)
    assert alpha_citation["end_offset"] == len("SYNTHETIC ALPHA fixture text.")
    beta_case = by_id["beta-topic"]
    beta_citation = beta_case["retrieved"][0]
    assert beta_citation["body"] == "SYNTHETIC BETA fixture text."
    assert beta_citation["body"] in "SYNTHETIC BETA fixture text."
    assert (
        beta_citation["source_url"]
        == "https://example.invalid/synthetic/fixture-beta"
    )
    assert "正式" not in json.dumps(report, ensure_ascii=False)
    json.dumps(report)


def test_padded_source_identity_matches_original_retrieval(engine):
    key = " padded-alpha "
    version = " v1-padded "
    doc_id = _import(engine, key, "SYNTHETIC ALPHA padded identity text.", version)
    with engine.begin() as connection, Session(bind=connection) as db:
        publish_document(db, doc_id)
    embedder = DoubleEmbedder()
    with engine.begin() as connection, Session(bind=connection) as db:
        index_document(db, doc_id, embedder)

    stored = []
    with engine.connect() as connection:
        stored = connection.execute(
            select(KnowledgeDocument.source_key, KnowledgeDocument.version).where(
                KnowledgeDocument.id == doc_id
            )
        ).one()
    assert stored == (key, version)

    cases = _payload(
        _case(
            case_id="exact",
            expected=[{"source_key": key, "version": version, "start_offset": 0}],
        ),
        _case(case_id="stripped", expected=[
            {"source_key": key.strip(), "version": version.strip(), "start_offset": 0}
        ]),
    )
    with engine.begin() as connection, Session(bind=connection) as db:
        report = evaluate(db, cases, embedder, top_k=5, min_score=0.5)
    by_id = {case["case_id"]: case for case in report["cases"]}
    exact = by_id["exact"]
    assert exact["passed"] is True
    assert exact["retrieved"][0]["source_key"] == key
    assert exact["retrieved"][0]["version"] == version
    assert by_id["stripped"]["passed"] is False
    assert by_id["stripped"]["missing"] == [
        {"source_key": key.strip(), "version": version.strip(), "start_offset": 0}
    ]
    assert report["matched_citations"] == 1
