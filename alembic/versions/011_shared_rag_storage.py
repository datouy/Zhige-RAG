"""Add unified PostgreSQL storage for chunks/vectors, graph and raw blobs.

Revision ID: 011_shared_rag_storage
Revises: 010_ingest_job_sql
Create Date: 2026-12-21
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "011_shared_rag_storage"
down_revision: Union[str, None] = "010_ingest_job_sql"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_postgres_vector_tables() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_chunks (
            collection_name VARCHAR(255) NOT NULL,
            id VARCHAR(128) NOT NULL,
            source VARCHAR(1024) NOT NULL,
            chunk_index INTEGER NOT NULL DEFAULT 0,
            text TEXT NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            embedding vector,
            embedding_dim INTEGER,
            lexical_text TEXT NOT NULL DEFAULT '',
            lexical_tsv tsvector GENERATED ALWAYS AS
                (to_tsvector('simple', lexical_text)) STORED,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (collection_name, id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_rag_chunks_collection_source "
        "ON rag_chunks (collection_name, source)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_rag_chunks_lexical_tsv "
        "ON rag_chunks USING gin (lexical_tsv)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_collection_revisions (
            collection_name VARCHAR(255) PRIMARY KEY,
            revision BIGINT NOT NULL DEFAULT 0,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def _create_sqlite_vector_tables() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_chunks (
            collection_name TEXT NOT NULL,
            id TEXT NOT NULL,
            source TEXT NOT NULL,
            chunk_index INTEGER NOT NULL DEFAULT 0,
            text TEXT NOT NULL,
            metadata TEXT NOT NULL DEFAULT '{}',
            embedding_json TEXT NOT NULL DEFAULT '[]',
            embedding_dim INTEGER,
            lexical_text TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (collection_name, id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_rag_chunks_collection_source "
        "ON rag_chunks (collection_name, source)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_collection_revisions (
            collection_name TEXT PRIMARY KEY,
            revision INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def upgrade() -> None:
    op.create_table(
        "stored_document_blobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("kb_id", sa.String(36), nullable=False),
        sa.Column("source", sa.String(1024), nullable=False),
        sa.Column("original_name", sa.String(1024), nullable=False),
        sa.Column("content_type", sa.String(255), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("document_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    for name, columns in {
        "ix_stored_document_blobs_user_id": ["user_id"],
        "ix_stored_document_blobs_kb_id": ["kb_id"],
        "ix_stored_document_blobs_source": ["source"],
        "ix_stored_document_blobs_sha256": ["sha256"],
        "ix_stored_document_blobs_status": ["status"],
        "ix_stored_document_blobs_document_id": ["document_id"],
        "ix_document_blob_lookup": ["user_id", "kb_id", "source", "status"],
    }.items():
        op.create_index(name, "stored_document_blobs", columns)

    op.create_table(
        "kg_entities",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(512), primary_key=True),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("aliases_json", sa.Text(), nullable=False),
        sa.Column("attributes_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "kg_relations",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("source_name", sa.String(512), primary_key=True),
        sa.Column("target_name", sa.String(512), primary_key=True),
        sa.Column("relation_type", sa.String(128), primary_key=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("attributes_json", sa.Text(), nullable=False),
        sa.Column("source_doc", sa.String(1024), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("chunk_id", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_kg_relations_tenant_source",
        "kg_relations",
        ["tenant_id", "source_name"],
    )
    op.create_index(
        "ix_kg_relations_tenant_target",
        "kg_relations",
        ["tenant_id", "target_name"],
    )

    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == "postgresql":
        _create_postgres_vector_tables()
    elif dialect == "sqlite":
        _create_sqlite_vector_tables()
    else:
        raise RuntimeError(f"不支持统一存储迁移的数据库方言: {dialect}")


def downgrade() -> None:
    for table in (
        "rag_chunks",
        "rag_collection_revisions",
        "kg_relations",
        "kg_entities",
        "stored_document_blobs",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table}")
