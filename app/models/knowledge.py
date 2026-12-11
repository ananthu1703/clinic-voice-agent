from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import Column, Computed, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlmodel import Field, SQLModel

from app.models.common import created_at_field, timestamp_field

# Size of the embeddings stored per chunk (BAAI/bge-base-en-v1.5, see app/services/embeddings.py).
EMBEDDING_DIMENSIONS = 768


class KnowledgeDocument(SQLModel, table=True):
    """A clinic information page (hours, insurance, policies) the receptionist answers from.

    Re-syncing a changed file replaces its chunks and bumps `version`, so answers never mix
    old and new wording. An unchanged file (same `content_hash`) is skipped entirely.
    """

    __tablename__ = "knowledge_documents"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("clinic_id", "slug", name="uq_knowledge_documents_slug"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    slug: str = Field(max_length=200)  # stable name, e.g. the file name without ".md"
    title: str = Field(max_length=300)
    content_hash: str = Field(max_length=64)  # sha256 of the source text
    version: int = 1
    created_at: datetime = created_at_field()
    updated_at: datetime = timestamp_field()


class KnowledgeChunk(SQLModel, table=True):
    """One section of a document (one heading): the unit search returns and the agent cites."""

    __tablename__ = "knowledge_chunks"  # type: ignore[assignment]
    __table_args__ = (
        Index("ix_knowledge_chunks_search", "search_vector", postgresql_using="gin"),
        # Approximate nearest-neighbour search by cosine distance (pgvector HNSW).
        Index(
            "ix_knowledge_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    document_id: UUID = Field(foreign_key="knowledge_documents.id", ondelete="CASCADE", index=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    chunk_index: int
    heading: str = Field(max_length=300)
    content: str = Field(sa_type=Text)  # type: ignore[call-overload]
    # Maintained by Postgres itself: always in sync with heading + content.
    search_vector: str | None = Field(
        default=None,
        sa_column=Column(
            TSVECTOR,
            Computed("to_tsvector('english', heading || ' ' || content)", persisted=True),
        ),
    )
    embedding: list[float] = Field(sa_column=Column(Vector(EMBEDDING_DIMENSIONS), nullable=False))
