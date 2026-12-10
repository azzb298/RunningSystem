"""pgvector column type without a runtime pgvector Python dependency (DEV-E01-2).

The database type is the extension's unqualified ``vector``. Because tests only
scope ``search_path`` to an isolated schema while the extension is installed in
``public``, every emitted reference is schema-qualified as ``public.vector``.

The application only ever binds/returns a JSON array of finite numbers; the
concrete per-dimension type is produced by an expression cast (see
``rag_service``), so the DDL index type is ``public.vector(<dims>)`` while the
stored column stays unbounded ``public.vector``.
"""

from __future__ import annotations

import math
import struct
from typing import Any

from sqlalchemy.dialects.postgresql.base import PGTypeCompiler, ischema_names
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.types import UserDefinedType

#: Schema-qualified name of the pgvector type. Interpolated only as this
#: constant, never from user/model text.
VECTOR_TYPE_SQL = "public.vector"

#: Runtime names the pgvector type is reflected under.
RUNTIME_VECTOR_NAME = "vector"
RUNTIME_VECTOR_QUALIFIED_NAME = "public.vector"

#: Hard technical bound: pgvector HNSW indexes currently support at most 2000
#: dimensions. This is an index capability limit, not a training rule.
MAX_DIMENSIONS = 2000
MIN_DIMENSIONS = 1


def validate_dimensions(value: object) -> int:
    """Return ``value`` as an int in ``[1, 2000]`` or raise ValueError."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("dimensions must be an integer")
    if not MIN_DIMENSIONS <= value <= MAX_DIMENSIONS:
        raise ValueError(
            f"dimensions must be between {MIN_DIMENSIONS} and {MAX_DIMENSIONS}"
        )
    return value


#: Largest finite magnitude of an IEEE-754 float32 component.
_FLOAT32_OVERFLOW = 3.4028234663852886e38  # (2 - 2 ** -23) * 2 ** 127


def _float32(value: float) -> float:
    """Return ``value`` rounded to IEEE-754 single precision (may be inf/0)."""
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return math.inf if value > 0.0 else -math.inf


def _normalise_float32(values: list[float]) -> list[float]:
    """Normalise values to float32 unit length and verify pgvector can store them.

    ``vector(n)`` columns store IEEE-754 single-precision components, so a
    finite Python double can still overflow (``1e100`` -> ``inf``) or
    underflow (``1e-100`` -> ``0.0``) once cast. The checks therefore run on
    float32 values: anything whose components, norm or normalised result are
    not finite for float32, or that normalises to zero, is rejected.
    """
    squared = 0.0
    for number in values:
        if abs(number) > _FLOAT32_OVERFLOW:
            raise ValueError("embedding value overflows float32")
        component = _float32(number)
        if not math.isfinite(component):
            raise ValueError("embedding value overflows float32")
        squared += component * component
    if not math.isfinite(squared) or squared <= 0.0:
        raise ValueError("embedding must not be a non-finite or zero vector")
    norm = math.sqrt(squared)
    inverse = 1.0 / norm
    if not math.isfinite(norm) or not math.isfinite(inverse):
        raise ValueError("embedding norm cannot be represented as float32")
    if inverse > _FLOAT32_OVERFLOW:
        raise ValueError("embedding underflows float32 and cannot be normalised")
    scale = _float32(inverse)
    if scale == 0.0 or not math.isfinite(scale):
        raise ValueError("embedding underflows float32 and cannot be normalised")
    result: list[float] = []
    for number in values:
        scaled = _float32(_float32(number) * scale)
        if not math.isfinite(scaled):
            raise ValueError("embedding value overflows float32")
        result.append(scaled)
    if all(component == 0.0 for component in result):
        raise ValueError("embedding underflows to the zero vector in float32")
    return result


def check_vector(values: object, dimensions: int) -> list[float]:
    """Validate one embedding vector and return a float32-safe unit list.

    Rejects non-sequences, wrong length, booleans, non-numeric values,
    non-finite values (NaN/Inf), zero-norm vectors and any vector that is not
    representable in pgvector's float32 storage (overflow such as ``1e100`` or
    underflow such as ``1e-100``). The returned values are normalised and
    exactly representable as ``vector(n)`` components.
    """
    dims = validate_dimensions(dimensions)
    if not isinstance(values, (list, tuple)):
        raise ValueError("embedding must be a list of numbers")
    if len(values) != dims:
        raise ValueError(
            f"embedding has {len(values)} dimensions, expected {dims}"
        )
    raw: list[float] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("embedding values must be numbers, not booleans")
        number = float(item)
        if not math.isfinite(number):
            raise ValueError("embedding values must be finite")
        raw.append(number)
    return _normalise_float32(raw)


class Vector(UserDefinedType):
    """Unbounded ``public.vector`` column, bound and returned as a Python list."""

    cache_ok = True

    def get_col_spec(self, **_: Any) -> str:
        return VECTOR_TYPE_SQL

    def bind_processor(self, dialect):
        def process(value):
            if value is None:
                return None
            if not isinstance(value, (list, tuple)):
                raise ValueError("vector value must be a list of numbers")
            return "[" + ",".join(repr(float(item)) for item in value) + "]"

        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None or isinstance(value, list):
                return value
            return _parse_vector(value)

        return process


#: Names PostgreSQL may report for the type after reflection. Besides plain
#: ``vector`` the server can format the extension type as ``public.vector``.
_VECTOR_REFLECTED_NAMES = (RUNTIME_VECTOR_NAME, RUNTIME_VECTOR_QUALIFIED_NAME)


def _render_vector(type_, compiler):
    if isinstance(compiler, PGTypeCompiler):
        return VECTOR_TYPE_SQL
    return type_.get_col_spec()


@compiles(Vector)
def _compile_vector(type_, compiler, **kw):
    return _render_vector(type_, compiler)


def reflect_vector(column_type=None, **kwargs):
    """Reflection handler resolving a reflected ``vector`` column to ``Vector``.

    PostgreSQL reports the column's formatted type as ``public.vector`` (the
    extension lives in ``public``) or, for an unqualified stored type, plain
    ``vector``. Both map to the same ``Vector`` so autogenerate sees no diff
    and no "did not recognize type" warning is emitted.

    ``column_type`` is optional on purpose: SQLAlchemy's reflection both calls
    ``ischema_names[name](**kwargs)`` (no type string) and passes the raw column
    type as the first positional argument, and SQLAlchemy 2.x invokes the
    callable with the reflected type string on some code paths.
    """
    return Vector()


for _reflected_name in _VECTOR_REFLECTED_NAMES:
    ischema_names[_reflected_name] = reflect_vector


def _parse_vector(value: object) -> list[float]:
    text = value if isinstance(value, str) else str(value)
    body = text.strip()
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1]
    body = body.strip()
    if not body:
        return []
    return [float(part) for part in body.split(",")]
