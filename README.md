# Clinic Voice Receptionist

An AI receptionist for a clinic that patients can talk to in the browser or over the phone.
It answers questions, books, moves and cancels appointments, and sends sensitive requests
to a human for approval.

**Status:** in development. See [TODO.md](TODO.md) for the plan.

All clinic and patient data in this project is fake.

**Stack:** FastAPI · SQLModel / SQLAlchemy (async) · PostgreSQL + pgvector · Alembic ·
LiveKit Agents · Deepgram · Cartesia · Groq / Claude · Next.js 16 · React 19 · Tailwind ·
pytest · GitHub Actions

## Quick start

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/), Docker, Node 24.

```bash
# Backend: http://localhost:8000/docs
uv sync
cp .env.example .env
docker compose up -d             # Postgres with pgvector, on port 5434
uv run alembic upgrade head
uv run fastapi dev

# Frontend: http://localhost:3000 (in a second terminal)
cd frontend && nvm use && npm install && npm run dev
```

Check it works: `curl localhost:8000/api/v1/health` returns `{"status":"ok","database":"ok"}`.

## Tests

```bash
uv run pytest            # needs the database from docker compose
uv run ruff check .
```
