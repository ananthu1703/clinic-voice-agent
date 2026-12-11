"""Clinic information (hours, insurance, policies): ingestion and hybrid search.

Chunking: one chunk per `##` section. Clinic pages are FAQ-shaped, so a section is
exactly one answer ("Parking", "Cancellation policy"); fixed-size chunks would cut answers
in half or glue two topics together.

Search is hybrid retrieval inside Postgres plus two small local models:
1. keyword search (full-text, GIN-indexed tsvector) finds exact terms ("Aetna", "$25");
2. semantic search (pgvector, cosine distance) finds the same idea in other words
   ("where do I leave my car" -> "Parking");
3. reciprocal rank fusion (RRF) merges the two rankings without calibrating their scores;
4. a cross-encoder reranker reads the question with each candidate and orders them.
Only the fused top 5 are reranked (a cross-encoder costs ~40 ms per passage, and on a call
that's dead air). Weak matches are dropped, so a question the documents don't answer
returns nothing and the receptionist says it doesn't know instead of guessing.

Models were chosen by measurement on evals/retrieval_cases.json
(scripts/compare_search_models.py), not by reputation.

Freshness: syncing a changed document replaces all its chunks in one transaction and bumps
its version. Unchanged documents (same content hash) are skipped, so syncing is cheap.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import delete, func, literal_column
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import KnowledgeChunk, KnowledgeDocument
from app.models.common import utcnow
from app.services import embeddings

MAX_SECTION_CHARS = 1500


@dataclass(frozen=True)
class Section:
    heading: str
    content: str


def parse_markdown(text: str, fallback_title: str) -> tuple[str, list[Section]]:
    """Split a markdown page into (title, sections), one section per `##` heading.

    Text before the first `##` belongs to a section named after the title. A very long
    section is split on paragraph boundaries and keeps its heading.
    """
    title = fallback_title
    sections: list[Section] = []
    heading: str | None = None
    lines: list[str] = []

    def close() -> None:
        body = "\n".join(lines).strip()
        if body:
            sections.extend(_split_long(heading or title, body))
        lines.clear()

    for line in text.splitlines():
        if line.startswith("# ") and title == fallback_title and not sections and not lines:
            title = line[2:].strip()
        elif line.startswith("## "):
            close()
            heading = line[3:].strip()
        else:
            lines.append(line)
    close()
    return title, sections


def _split_long(heading: str, body: str) -> list[Section]:
    if len(body) <= MAX_SECTION_CHARS:
        return [Section(heading, body)]
    parts: list[Section] = []
    current = ""
    for paragraph in (p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()):
        if current and len(current) + len(paragraph) + 2 > MAX_SECTION_CHARS:
            parts.append(Section(heading, current))
            current = ""
        current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        parts.append(Section(heading, current))
    return parts


SyncOutcome = Literal["created", "updated", "unchanged"]


async def sync_document(
    session: AsyncSession, *, clinic_id: UUID, slug: str, text: str, now: datetime | None = None
) -> SyncOutcome:
    """Create or update one document from its source text. Commits."""
    now = now or utcnow()
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    document = (
        await session.exec(
            select(KnowledgeDocument).where(
                KnowledgeDocument.clinic_id == clinic_id, KnowledgeDocument.slug == slug
            )
        )
    ).first()
    if document is not None and document.content_hash == content_hash:
        return "unchanged"

    title, sections = parse_markdown(text, fallback_title=slug.replace("-", " ").capitalize())
    # Embed before touching the database, so the write transaction stays short.
    vectors = await embeddings.embed_passages(
        [embeddings.passage_text(title, s.heading, s.content) for s in sections]
    )

    outcome: SyncOutcome
    if document is None:
        document = KnowledgeDocument(
            clinic_id=clinic_id, slug=slug, title=title, content_hash=content_hash, updated_at=now
        )
        session.add(document)
        await session.flush()  # the document row must exist before its chunks
        outcome = "created"
    else:
        # Old and new chunks are swapped in one transaction: a search never sees a mix.
        await session.exec(
            delete(KnowledgeChunk).where(col(KnowledgeChunk.document_id) == document.id)
        )
        document.title = title
        document.content_hash = content_hash
        document.version += 1
        document.updated_at = now
        outcome = "updated"

    session.add_all(
        KnowledgeChunk(
            document_id=document.id,
            clinic_id=clinic_id,
            chunk_index=i,
            heading=section.heading,
            content=section.content,
            embedding=vector,
        )
        for i, (section, vector) in enumerate(zip(sections, vectors, strict=True))
    )
    await session.commit()
    return outcome


async def sync_folder(
    session: AsyncSession, *, clinic_id: UUID, folder: Path
) -> dict[str, list[str]]:
    """Make the clinic's documents match the `.md` files in `folder` (adds, updates, removes)."""
    report: dict[str, list[str]] = {"created": [], "updated": [], "unchanged": [], "removed": []}
    slugs = []
    for path in sorted(folder.glob("*.md")):
        slugs.append(path.stem)
        outcome = await sync_document(
            session, clinic_id=clinic_id, slug=path.stem, text=path.read_text(encoding="utf-8")
        )
        report[outcome].append(path.stem)

    stale = (
        await session.exec(
            select(KnowledgeDocument).where(
                KnowledgeDocument.clinic_id == clinic_id, col(KnowledgeDocument.slug).not_in(slugs)
            )
        )
    ).all()
    for document in stale:
        await session.delete(document)  # chunks go with it (ON DELETE CASCADE)
        report["removed"].append(document.slug)
    await session.commit()
    return report


# How many candidates each retriever contributes, and the RRF constant (60 is the usual choice).
CANDIDATES = 20
RRF_K = 60
# Only the fused top few go to the reranker: a cross-encoder's cost grows with every
# passage (~40 ms each here), and on a phone call that time is dead air.
RERANK_CANDIDATES = 5
# Vector search always returns *something*, even for an unrelated question, and the
# any-word keyword fallback matches common words. So every result must reach this
# reranker score (bge-reranker-v2-m3 logits). Measured on evals/retrieval_cases.json:
# the right section scored -5.5 or higher for every caller question, the best section
# for any off-topic question -7.9 or lower; the cutoff sits in that gap.
MIN_RELEVANCE = -6.5


@dataclass(frozen=True)
class KnowledgeHit:
    document_title: str
    heading: str
    content: str
    updated_at: datetime
    match: Literal["keyword", "semantic", "both"]  # which retriever(s) found it
    relevance: float  # reranker score: only comparable within one search


async def search_knowledge(
    session: AsyncSession, *, clinic_id: UUID, query: str, limit: int = 3
) -> list[KnowledgeHit]:
    """The sections that best answer `query`, best first. Empty if nothing is relevant."""
    keyword = await _keyword_search(session, clinic_id, query)
    semantic = await _semantic_search(session, clinic_id, query)
    found_by_keyword = {chunk.id for chunk, _ in keyword}
    found_by_meaning = {chunk.id for chunk, _ in semantic}

    # Reciprocal rank fusion: high in either list scores high; found by both scores higher.
    fused: dict[UUID, float] = {}
    candidates: dict[UUID, tuple[KnowledgeChunk, KnowledgeDocument]] = {}
    for results in (keyword, semantic):
        for rank, (chunk, document) in enumerate(results):
            fused[chunk.id] = fused.get(chunk.id, 0.0) + 1 / (RRF_K + rank + 1)
            candidates[chunk.id] = (chunk, document)
    order = sorted(fused, key=fused.__getitem__, reverse=True)[:RERANK_CANDIDATES]
    shortlist = [candidates[i] for i in order]
    if not shortlist:
        return []

    scores = await embeddings.rerank(
        query,
        [embeddings.passage_text(d.title, c.heading, c.content) for c, d in shortlist],
    )
    ranked = sorted(
        (
            (score, chunk, document)
            for score, (chunk, document) in zip(scores, shortlist, strict=True)
            if score >= MIN_RELEVANCE
        ),
        key=lambda item: item[0],
        reverse=True,
    )[:limit]
    return [
        KnowledgeHit(
            document_title=document.title,
            heading=chunk.heading,
            content=chunk.content,
            updated_at=document.updated_at,
            match=(
                "both"
                if chunk.id in found_by_keyword and chunk.id in found_by_meaning
                else "keyword"
                if chunk.id in found_by_keyword
                else "semantic"
            ),
            relevance=round(score, 3),
        )
        for score, chunk, document in ranked
    ]


async def _keyword_search(
    session: AsyncSession, clinic_id: UUID, query: str
) -> list[tuple[KnowledgeChunk, KnowledgeDocument]]:
    """Full-text matches: all words first; if none, any word (callers ramble)."""
    hits = await _full_text(session, clinic_id, func.plainto_tsquery("english", query))
    if hits:
        return hits
    words = re.findall(r"\w+", query)
    if not words:
        return []
    any_word = func.websearch_to_tsquery("english", " or ".join(words))
    return await _full_text(session, clinic_id, any_word)


async def _full_text(
    session: AsyncSession, clinic_id: UUID, tsquery: Any
) -> list[tuple[KnowledgeChunk, KnowledgeDocument]]:
    vector = literal_column("knowledge_chunks.search_vector")
    result = await session.exec(
        select(KnowledgeChunk, KnowledgeDocument)
        .join(KnowledgeDocument, col(KnowledgeDocument.id) == KnowledgeChunk.document_id)
        .where(KnowledgeChunk.clinic_id == clinic_id, vector.op("@@")(tsquery))
        .order_by(func.ts_rank_cd(vector, tsquery).desc(), col(KnowledgeChunk.chunk_index))
        .limit(CANDIDATES)
    )
    return list(result.all())


async def _semantic_search(
    session: AsyncSession, clinic_id: UUID, query: str
) -> list[tuple[KnowledgeChunk, KnowledgeDocument]]:
    """Nearest sections by meaning (cosine distance between embeddings)."""
    query_vector = await embeddings.embed_query(query)
    distance = KnowledgeChunk.embedding.cosine_distance(query_vector)  # type: ignore[attr-defined]
    result = await session.exec(
        select(KnowledgeChunk, KnowledgeDocument)
        .join(KnowledgeDocument, col(KnowledgeDocument.id) == KnowledgeChunk.document_id)
        .where(KnowledgeChunk.clinic_id == clinic_id)
        .order_by(distance)
        .limit(CANDIDATES)
    )
    return list(result.all())
