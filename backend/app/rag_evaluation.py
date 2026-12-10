"""Fixed-query-set evaluation for the synthetic RAG pipeline (DEV-E01).

This module is strictly read-only with respect to knowledge storage: it never
imports, indexes, publishes or otherwise mutates documents, and it never calls
an LLM or any management action. It only embeds the ``query`` text of a fixed
query set through the supplied embedder and reads published citations.

The report is a *pipeline wiring* report. It must never be presented as proof
of semantic quality or as an approval of production knowledge.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .rag_service import retrieve

MAX_CASES = 100
MAX_EXPECTED_PER_CASE = 20
MAX_FILE_BYTES = 256 * 1024
MAX_CASE_ID = 64
MAX_QUERY = 2000
MAX_PURPOSE = 500
MAX_NOTE = 500
MAX_KEY = 100
MAX_VERSION = 50
MAX_OFFSET = 10_000_000

_ALLOWED_CASE_FIELDS = {"case_id", "query", "expected", "note"}
_ALLOWED_EXPECTED_FIELDS = {"source_key", "version", "start_offset"}
_CITE_FIELDS = (
    "chunk_id",
    "document_id",
    "source_key",
    "source_url",
    "version",
    "title",
    "start_offset",
    "end_offset",
    "body",
    "score",
    "embedding_model",
    "embedding_revision",
)


class EvaluationError(ValueError):
    """Raised for invalid evaluation input; never carries supplier payloads."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bounded_str(value: Any, name: str, limit: int) -> str:
    """Validate a bounded string, returning it unchanged.

    ``stripped`` is only used to reject blank input; identity strings such as
    ``source_key`` and ``version`` must be compared byte-for-byte with the
    imported values, so the original string (including leading/trailing
    whitespace) is returned.
    """
    if not isinstance(value, str):
        raise EvaluationError(f"{name} must be a string")
    if not value.strip():
        raise EvaluationError(f"{name} must not be empty")
    if len(value) > limit:
        raise EvaluationError(f"{name} must be at most {limit} characters")
    return value


def _parse_expected(raw: Any, where: str) -> dict:
    if not isinstance(raw, dict):
        raise EvaluationError(f"{where} must be a JSON object")
    extra = set(raw) - _ALLOWED_EXPECTED_FIELDS
    if extra:
        raise EvaluationError(f"{where} has unknown fields: {', '.join(sorted(extra))}")
    missing = _ALLOWED_EXPECTED_FIELDS - set(raw)
    if missing:
        raise EvaluationError(
            f"{where} is missing: {', '.join(sorted(missing))}"
        )
    start = raw["start_offset"]
    if not _is_int(start) or start < 0 or start > MAX_OFFSET:
        raise EvaluationError(
            f"{where}.start_offset must be an integer between 0 and {MAX_OFFSET}"
        )
    return {
        "source_key": _bounded_str(raw["source_key"], f"{where}.source_key", MAX_KEY),
        "version": _bounded_str(raw["version"], f"{where}.version", MAX_VERSION),
        "start_offset": start,
    }


def _parse_case(raw: Any, index: int) -> dict:
    where = f"cases[{index}]"
    if not isinstance(raw, dict):
        raise EvaluationError(f"{where} must be a JSON object")
    extra = set(raw) - _ALLOWED_CASE_FIELDS
    if extra:
        raise EvaluationError(f"{where} has unknown fields: {', '.join(sorted(extra))}")
    missing = {"case_id", "query", "expected"} - set(raw)
    if missing:
        raise EvaluationError(f"{where} is missing: {', '.join(sorted(missing))}")
    query = raw["query"]
    if not isinstance(query, str) or not query.strip():
        raise EvaluationError(f"{where}.query must be a non-empty string")
    if len(query) > MAX_QUERY:
        raise EvaluationError(f"{where}.query must be at most {MAX_QUERY} characters")
    expected_raw = raw["expected"]
    if not isinstance(expected_raw, list):
        raise EvaluationError(f"{where}.expected must be a list")
    if len(expected_raw) > MAX_EXPECTED_PER_CASE:
        raise EvaluationError(
            f"{where}.expected must have at most {MAX_EXPECTED_PER_CASE} items"
        )
    expected = []
    seen = set()
    for position, item in enumerate(expected_raw):
        parsed = _parse_expected(item, f"{where}.expected[{position}]")
        key = (
            parsed["source_key"],
            parsed["version"],
            parsed["start_offset"],
        )
        if key in seen:
            raise EvaluationError(
                f"{where}.expected[{position}] duplicates an earlier expectation"
            )
        seen.add(key)
        expected.append(parsed)
    case = {
        "case_id": _bounded_str(raw["case_id"], f"{where}.case_id", MAX_CASE_ID),
        "query": query,
        "expected": expected,
    }
    note = raw.get("note")
    if note is not None:
        if not isinstance(note, str) or len(note) > MAX_NOTE:
            raise EvaluationError(f"{where}.note must be a short string")
        case["note"] = note
    return case


def validate_cases(payload: Any) -> dict:
    """Validate a whole payload; raises before any embedder or DB call."""
    if not isinstance(payload, dict):
        raise EvaluationError("evaluation payload must be a JSON object")
    extra = set(payload) - {"purpose", "cases"}
    if extra:
        raise EvaluationError(
            "evaluation payload has unknown fields: " + ", ".join(sorted(extra))
        )
    purpose = payload.get("purpose")
    if not isinstance(purpose, str) or not purpose.strip():
        raise EvaluationError("evaluation payload needs a non-empty purpose")
    if len(purpose) > MAX_PURPOSE:
        raise EvaluationError(
            f"evaluation payload purpose must be at most {MAX_PURPOSE} characters"
        )
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        raise EvaluationError("evaluation payload needs a 'cases' list")
    if not raw_cases:
        raise EvaluationError("evaluation payload needs at least one case")
    if len(raw_cases) > MAX_CASES:
        raise EvaluationError(f"evaluation payload has more than {MAX_CASES} cases")
    cases = []
    seen = set()
    for index, raw in enumerate(raw_cases):
        case = _parse_case(raw, index)
        if case["case_id"] in seen:
            raise EvaluationError(f"duplicate case_id: {case['case_id']}")
        seen.add(case["case_id"])
        cases.append(case)
    return {"purpose": purpose, "cases": cases}


def load_cases(source: str | Path | dict) -> dict:
    """Load a fixed query set from a JSON file or an already parsed payload."""
    if isinstance(source, dict):
        return validate_cases(source)
    if not isinstance(source, (str, Path)):
        raise EvaluationError("evaluation source must be a JSON file path or payload")
    path = Path(source)
    try:
        handle = path.open("rb")
    except OSError as exc:
        raise EvaluationError(
            f"cannot read evaluation file: {exc.strerror or 'error'}"
        ) from None
    try:
        with handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise EvaluationError(
            f"cannot read evaluation file: {exc.strerror or 'error'}"
        ) from None
    if len(raw) > MAX_FILE_BYTES:
        raise EvaluationError(
            f"evaluation file is larger than {MAX_FILE_BYTES} bytes"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise EvaluationError("evaluation file is not valid UTF-8") from None
    try:
        payload = json.loads(text)
    except RecursionError:
        raise EvaluationError("evaluation file JSON is nested too deeply") from None
    except (ValueError, TypeError):
        raise EvaluationError("evaluation file is not valid JSON") from None
    return validate_cases(payload)


def _citation(item: dict) -> dict:
    return {name: item.get(name) for name in _CITE_FIELDS}


def _matches(expected: dict, item: dict) -> bool:
    return (
        item.get("source_key") == expected["source_key"]
        and item.get("version") == expected["version"]
        and item.get("start_offset") == expected["start_offset"]
    )


def evaluate(
    db: Any,
    cases: dict,
    embedder: Any,
    *,
    top_k: int,
    min_score: float,
) -> dict:
    """Score a validated fixed query set against published knowledge (read-only)."""
    validated = validate_cases(cases)
    if not isinstance(top_k, int) or isinstance(top_k, bool) or not 1 <= top_k <= 20:
        raise EvaluationError("top_k must be an integer between 1 and 20")
    if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
        raise EvaluationError("min_score must be a number between 0 and 1")
    try:
        score_value = float(min_score)
    except (OverflowError, ValueError, TypeError):
        raise EvaluationError("min_score must be a number between 0 and 1") from None
    if not 0.0 <= score_value <= 1.0:
        raise EvaluationError("min_score must be between 0 and 1")

    results = []
    total_expected = 0
    matched = 0
    passed_cases = 0
    empty_cases = 0
    correct_empty = 0
    for case in validated["cases"]:
        retrieved_raw = retrieve(
            db, case["query"], embedder, top_k=top_k, min_score=score_value
        )
        retrieved = [_citation(item) for item in retrieved_raw]
        expected = case["expected"]
        missing = []
        case_matched = 0
        for want in expected:
            if any(_matches(want, item) for item in retrieved):
                case_matched += 1
            else:
                missing.append(dict(want))
        unexpected = [
            item
            for item in retrieved
            if not any(_matches(want, item) for want in expected)
        ]
        passed = case_matched == len(expected) and not unexpected
        if not expected:
            empty_cases += 1
            if not retrieved:
                correct_empty += 1
        if passed:
            passed_cases += 1
        total_expected += len(expected)
        matched += case_matched
        entry = {
            "case_id": case["case_id"],
            "query": case["query"],
            "expected": [dict(item) for item in expected],
            "retrieved": retrieved,
            "missing": missing,
            "unexpected": unexpected,
            "passed": passed,
        }
        if "note" in case:
            entry["note"] = case["note"]
        results.append(entry)

    total_cases = len(results)
    return {
        "purpose": validated["purpose"],
        "top_k": top_k,
        "min_score": score_value,
        "total_cases": total_cases,
        "passed_cases": passed_cases,
        "expected_citations": total_expected,
        "matched_citations": matched,
        "recall_at_k": (matched / total_expected) if total_expected else None,
        "empty_cases": empty_cases,
        "correct_empty_cases": correct_empty,
        "cases": results,
    }
