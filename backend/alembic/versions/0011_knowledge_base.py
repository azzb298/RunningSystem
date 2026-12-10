"""knowledge document storage, chunks and versions (DEV-E01-1)

Revision ID: knowledge_base
Revises: task_management
Create Date: 2026-12-07
"""

from alembic import op

revision = "knowledge_base"
down_revision = "task_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE knowledge_documents (
            id UUID NOT NULL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL,
            source_key VARCHAR(100) NOT NULL,
            version VARCHAR(50) NOT NULL,
            title VARCHAR(200) NOT NULL,
            source_url VARCHAR(500),
            body TEXT NOT NULL DEFAULT '',
            body_sha256 VARCHAR(64) NOT NULL DEFAULT '',
            chunk_size INTEGER NOT NULL DEFAULT 800,
            chunk_count INTEGER NOT NULL DEFAULT 1,
            chunk_fingerprint VARCHAR(64) NOT NULL DEFAULT '',
            published_at TIMESTAMPTZ,
            CONSTRAINT uq_knowledge_documents_source_version
                UNIQUE (source_key, version),
            CONSTRAINT ck_knowledge_documents_source_key_length
                CHECK (char_length(source_key) BETWEEN 1 AND 100),
            CONSTRAINT ck_knowledge_documents_version_length
                CHECK (char_length(version) BETWEEN 1 AND 50),
            CONSTRAINT ck_knowledge_documents_source_url_scheme
                CHECK (source_url IS NULL OR source_url ~ '^https?://[^[:space:]]+$'),
            CONSTRAINT ck_knowledge_documents_body_not_blank
                CHECK (btrim(body) <> ''),
            CONSTRAINT ck_knowledge_documents_chunk_count
                CHECK (chunk_count > 0),
            CONSTRAINT ck_knowledge_documents_chunk_size
                CHECK (chunk_size BETWEEN 100 AND 4000)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE knowledge_chunks (
            id UUID NOT NULL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL,
            document_id UUID NOT NULL
                REFERENCES knowledge_documents (id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            start_offset INTEGER NOT NULL,
            end_offset INTEGER NOT NULL,
            body TEXT NOT NULL,
            CONSTRAINT uq_knowledge_chunks_document_ordinal
                UNIQUE (document_id, ordinal),
            CONSTRAINT ck_knowledge_chunks_ordinal CHECK (ordinal >= 0),
            CONSTRAINT ck_knowledge_chunks_offsets
                CHECK (start_offset >= 0 AND end_offset > start_offset)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_document_id ON knowledge_chunks (document_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_chunks")
    op.execute("DROP TABLE IF EXISTS knowledge_documents")
