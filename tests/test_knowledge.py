import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Clinic, KnowledgeChunk, KnowledgeDocument
from app.services.knowledge import parse_markdown, search_knowledge, sync_document, sync_folder
from tests.factories import make_clinic

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((ROOT / "evals" / "retrieval_cases.json").read_text())

PAGE = """# Hours

Intro line.

## Opening hours
Open 9 to 5.

## Parking
Free lot behind the building.
"""


def test_markdown_is_split_into_one_section_per_heading() -> None:
    title, sections = parse_markdown(PAGE, fallback_title="fallback")

    assert title == "Hours"
    assert [(s.heading, s.content) for s in sections] == [
        ("Hours", "Intro line."),
        ("Opening hours", "Open 9 to 5."),
        ("Parking", "Free lot behind the building."),
    ]


def test_a_very_long_section_is_split_but_keeps_its_heading() -> None:
    paragraph = "word " * 200
    _, sections = parse_markdown("## Long\n" + "\n\n".join([paragraph] * 4), fallback_title="x")

    assert len(sections) > 1
    assert {s.heading for s in sections} == {"Long"}


async def _chunk_headings(session: AsyncSession, document_id) -> list[str]:  # type: ignore[no-untyped-def]
    rows = await session.exec(
        select(KnowledgeChunk.heading)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(col(KnowledgeChunk.chunk_index))
    )
    return list(rows.all())


async def test_sync_creates_then_skips_unchanged_then_replaces_changed(
    session: AsyncSession,
) -> None:
    clinic = await make_clinic(session)
    later = datetime(2026, 12, 20, tzinfo=UTC)

    assert await sync_document(session, clinic_id=clinic.id, slug="hours", text=PAGE) == "created"
    assert await sync_document(session, clinic_id=clinic.id, slug="hours", text=PAGE) == "unchanged"
    edited = PAGE.replace("## Parking\nFree lot", "## Parking and bikes\nPaid lot")
    outcome = await sync_document(
        session, clinic_id=clinic.id, slug="hours", text=edited, now=later
    )

    assert outcome == "updated"
    document = (await session.exec(select(KnowledgeDocument))).one()
    assert document.version == 2
    assert document.updated_at == later
    # The old wording is gone entirely: no stale "Parking" chunk left behind.
    assert await _chunk_headings(session, document.id) == [
        "Hours",
        "Opening hours",
        "Parking and bikes",
    ]


async def test_sync_folder_removes_pages_whose_file_was_deleted(
    session: AsyncSession, tmp_path: Path
) -> None:
    clinic = await make_clinic(session)
    (tmp_path / "hours.md").write_text(PAGE)
    (tmp_path / "old-policy.md").write_text("# Old\n\n## Rule\nSomething outdated.")
    await sync_folder(session, clinic_id=clinic.id, folder=tmp_path)

    (tmp_path / "old-policy.md").unlink()
    report = await sync_folder(session, clinic_id=clinic.id, folder=tmp_path)

    assert report["removed"] == ["old-policy"]
    assert report["unchanged"] == ["hours"]
    count = (await session.exec(select(func.count()).select_from(KnowledgeChunk))).one()
    assert count == 3


@pytest.fixture
async def clinic_with_info(session: AsyncSession) -> Clinic:
    clinic = await make_clinic(session)
    await sync_folder(session, clinic_id=clinic.id, folder=ROOT / "knowledge")
    return clinic


async def test_search_never_returns_another_clinics_info(
    session: AsyncSession, clinic_with_info: Clinic
) -> None:
    other = await make_clinic(session)

    hits = await search_knowledge(session, clinic_id=other.id, query="do you take Aetna")

    assert hits == []


async def test_search_reports_how_each_hit_was_found(
    session: AsyncSession, clinic_with_info: Clinic
) -> None:
    hits = await search_knowledge(session, clinic_id=clinic_with_info.id, query="do you take Aetna")

    assert hits[0].heading == "Accepted insurance"
    assert hits[0].match in {"keyword", "both"}  # "Aetna" is an exact term in the page
    assert hits[0].document_title == "Insurance and billing"


# Retrieval quality on the labelled caller questions (evals/retrieval_cases.json).
# These are the bars the search must keep clearing as the documents and models change.
MIN_HIT_AT_3 = 0.95


async def test_retrieval_finds_the_right_section_for_caller_questions(
    session: AsyncSession, clinic_with_info: Clinic
) -> None:
    misses = []
    for case in CASES["answerable"]:
        hits = await search_knowledge(session, clinic_id=clinic_with_info.id, query=case["q"])
        if case["heading"] not in [h.heading for h in hits]:
            misses.append(f"{case['q']!r} -> {[h.heading for h in hits]}")

    hit_rate = 1 - len(misses) / len(CASES["answerable"])
    assert hit_rate >= MIN_HIT_AT_3, "\n".join(misses)


@pytest.mark.parametrize("question", CASES["off_topic"])
async def test_off_topic_questions_find_nothing(
    session: AsyncSession, clinic_with_info: Clinic, question: str
) -> None:
    """Nothing relevant must mean no results, so the receptionist says it doesn't know."""
    hits = await search_knowledge(session, clinic_id=clinic_with_info.id, query=question)

    assert hits == []
