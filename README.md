# Clinic Voice Receptionist

An AI receptionist for a clinic that patients can talk to in the browser or over the phone.
It answers questions, books, moves and cancels appointments, and sends sensitive requests
to a human for approval.

**Status:** in development. See [TODO.md](TODO.md) for the plan.

All clinic and patient data in this project is fake.

**Stack:** FastAPI · SQLModel / SQLAlchemy (async) · PostgreSQL + pgvector · Alembic ·
LiveKit Agents · Deepgram · Cartesia · Groq / Claude · Next.js 16 · React 19 · Tailwind ·
pytest · GitHub Actions

## Design decisions

### Answering clinic questions: hybrid search, chosen by measurement

Callers don't use the documents' words ("where do I leave my car" → *Parking*), and an
off-topic question must get "I don't know", not the nearest guess. Search is hybrid,
all inside Postgres plus two local models (no API key, no network hop mid-call):

1. **Chunking by heading.** Clinic pages are FAQ-shaped, so one `##` section is one answer.
2. **Keyword search** (Postgres full-text) for exact terms like "Aetna" or "$25".
3. **Semantic search** (pgvector, HNSW index) for the same idea in other words.
4. **Reciprocal rank fusion** merges the two rankings without calibrating their scores.
5. **A cross-encoder reranks only the top 5** and drops anything below a measured cutoff.

The models were picked with `scripts/compare_search_models.py` on a labelled set of 34
caller questions and 10 off-topic ones (`evals/retrieval_cases.json`):

| Reranker | Right section first | Separates off-topic | Time (all 22 sections) |
|---|---|---|---|
| ms-marco-MiniLM-L-6 (first choice) | 85% | 93% | 108 ms |
| bge-reranker-base | 88% | 98% | 874 ms |
| **bge-reranker-v2-m3 (int8)** | **94%** | **100%** | 1,012 ms |

The best reranker was too slow to score every section on a live call, so it scores only the
fused top 5 (≈210 ms). Embeddings alone (`bge-base-en-v1.5`: 94% first, 97% in top 3) find the
right section but **can't** reject off-topic questions: their similarity scores overlap. The
end-to-end result, enforced by `tests/test_knowledge.py`:

- every caller question finds its section in the top 2 (32/34 first);
- every off-topic question returns nothing (the cutoff sits between the lowest correct score,
  −5.5, and the highest off-topic score, −7.9);
- about 230 ms per search on a laptop CPU.

Editing a page and re-syncing replaces all its chunks in one transaction (no stale wording
left behind); unchanged pages are skipped by content hash.

### No double booking, even under races

A partial unique index allows one *active* appointment per slot, so two callers racing for
the same time can both pass a "is it free?" check, but only one insert succeeds. Retried
bookings carry an idempotency key and return the original appointment. Rescheduling is one
transaction: the patient never ends up with two appointments, or none.

## Quick start

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/), Docker, Node 24.

```bash
# Backend: http://localhost:8000/docs
uv sync
cp .env.example .env
docker compose up -d             # Postgres with pgvector, on port 5434
uv run alembic upgrade head
uv run python -m app.seed       # fake clinic, patients, slots and clinic info
uv run fastapi dev

# Voice worker (in a second terminal; needs the API keys in .env)
uv run python -m app.agent.worker download-files   # once
uv run python -m app.agent.worker dev

# Frontend: http://localhost:3000 (in a third terminal)
cd frontend && nvm use && npm install && npm run dev
```

Check it works: `curl localhost:8000/api/v1/health` returns `{"status":"ok","database":"ok"}`.

## Tests

```bash
uv run pytest            # needs the database from docker compose
uv run ruff check .
```
