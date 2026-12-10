"""pgvector embedding profiles and chunk vectors (DEV-E01-2)

Revision ID: rag_vectors
Revises: knowledge_base
Create Date: 2026-12-08

The vector extension is expected to be installed by the platform in the
``public`` schema (pgvector 1.0.0). This migration never installs or alters an
extension: if ``public.vector`` is missing it fails with a clear error.
"""

from alembic import op

revision = "rag_vectors"
down_revision = "knowledge_base"
branch_labels = None
depends_on = None

_REQUIRE_EXTENSION = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE t.typname = 'vector' AND n.nspname = 'public'
    ) THEN
        RAISE EXCEPTION
            'pgvector extension is required: type public.vector is missing '
            '(install pgvector in schema public; this migration does not install it)';
    END IF;
    IF to_regprocedure('public.vector_dims(public.vector)') IS NULL THEN
        RAISE EXCEPTION
            'pgvector extension is required: function public.vector_dims is missing';
    END IF;
END
$$;
"""


def upgrade() -> None:
    op.execute(_REQUIRE_EXTENSION)
    op.execute(
        """
        CREATE TABLE embedding_profiles (
            id UUID NOT NULL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL,
            model VARCHAR(100) NOT NULL,
            revision VARCHAR(100) NOT NULL,
            dimensions INTEGER NOT NULL,
            CONSTRAINT uq_embedding_profiles_model_revision
                UNIQUE (model, revision),
            CONSTRAINT uq_embedding_profiles_id_dimensions
                UNIQUE (id, dimensions),
            CONSTRAINT ck_embedding_profiles_model_length
                CHECK (char_length(model) BETWEEN 1 AND 100),
            CONSTRAINT ck_embedding_profiles_revision_length
                CHECK (char_length(revision) BETWEEN 1 AND 100),
            CONSTRAINT ck_embedding_profiles_dimensions
                CHECK (dimensions BETWEEN 1 AND 2000)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE knowledge_embeddings (
            id UUID NOT NULL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL,
            chunk_id UUID NOT NULL
                REFERENCES knowledge_chunks (id) ON DELETE CASCADE,
            profile_id UUID NOT NULL,
            dimensions INTEGER NOT NULL,
            embedding public.vector NOT NULL,
            CONSTRAINT uq_knowledge_embeddings_chunk_profile
                UNIQUE (chunk_id, profile_id),
            CONSTRAINT fk_knowledge_embeddings_profile_dimensions
                FOREIGN KEY (profile_id, dimensions)
                REFERENCES embedding_profiles (id, dimensions)
                ON DELETE CASCADE,
            CONSTRAINT ck_knowledge_embeddings_dimensions
                CHECK (dimensions BETWEEN 1 AND 2000),
            CONSTRAINT ck_knowledge_embeddings_vector_dims
                CHECK (public.vector_dims(embedding) = dimensions)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_knowledge_embeddings_chunk_id "
        "ON knowledge_embeddings (chunk_id)"
    )
    op.execute(
        "CREATE INDEX ix_knowledge_embeddings_profile_id "
        "ON knowledge_embeddings (profile_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_embeddings")
    op.execute("DROP TABLE IF EXISTS embedding_profiles")
