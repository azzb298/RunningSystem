import re

from sqlalchemy import text

from alembic import context
from app.config import Settings
from app.db import database_engine
from app.models import Base
from app.vector_type import VECTOR_TYPE_SQL  # noqa: F401  (registers reflection)

config = context.config

#: ``ensure_hnsw_index`` (app.rag_service) creates one HNSW cosine expression
#: index per embedding profile, named
#: ``ix_knowledge_embeddings_hnsw_<32 lowercase hex of the profile uuid>``.
RUNTIME_HNSW_INDEX_PREFIX = "ix_knowledge_embeddings_hnsw_"
_RUNTIME_HNSW_INDEX = re.compile(
    "^" + re.escape(RUNTIME_HNSW_INDEX_PREFIX) + "[0-9a-f]{32}$"
)
RUNTIME_HNSW_TABLE = "knowledge_embeddings"
_HNSW_AM = "hnsw"


def _reflected_hnsw_index_names(connection) -> set[str]:
    """Return names of live HNSW indexes on ``knowledge_embeddings``."""
    if connection.dialect.name != "postgresql":
        return set()
    rows = connection.execute(
        text(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = ANY (current_schemas(false)) "
            "AND tablename = :table AND indexdef LIKE '%USING hnsw %'"
        ),
        {"table": RUNTIME_HNSW_TABLE},
    )
    return {str(row[0]) for row in rows}


def _make_include_object(connection):
    """Build an autogenerate filter for the runtime-managed HNSW indexes.

    Only indexes that are runtime-managed are excluded, and only when they are
    reflected (i.e. exist in the database) *and* unmatched by the target
    metadata (``compare_to is None``). Everything else stays visible so
    unexpected indexes are still reported by ``alembic check``.
    """
    hnsw_names = _reflected_hnsw_index_names(connection)

    def include_object(obj, name, type_, reflected, compare_to):
        if type_ != "index" or not reflected:
            return True
        # A metadata-declared counterpart means a real compare must happen.
        if compare_to is not None:
            return True
        # Only runtime-managed, dynamic per-profile HNSW indexes are excluded;
        # any other unmatched index is still reported by autogenerate.
        if obj.table is None or obj.table.name != RUNTIME_HNSW_TABLE:
            return True
        if name not in hnsw_names or not _RUNTIME_HNSW_INDEX.match(name or ""):
            return True
        return False

    return include_object


def run(connection):
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        include_object=_make_include_object(connection),
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Migrations require an explicit live PostgreSQL connection")
elif config.attributes.get("connection") is not None:
    run(config.attributes["connection"])
else:
    engine = database_engine(Settings().database_url)
    with engine.connect() as connection:
        run(connection)
    engine.dispose()
