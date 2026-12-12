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

### Why calls come from the browser, not a phone number

The demo uses WebRTC in the browser: free, no phone line, and anyone can try it from any
country. A US phone number costs money and international rates to call from India. The agent
doesn't depend on how the caller arrives: in LiveKit a phone number is connected over SIP,
which puts phone callers into the same kind of room the browser joins. Connecting one is a
configuration step on the roadmap, not a rewrite.

### No double booking, even under races

A partial unique index allows one *active* appointment per slot, so two callers racing for
the same time can both pass a "is it free?" check, but only one insert succeeds. Retried
bookings carry an idempotency key and return the original appointment. Rescheduling is one
transaction: the patient never ends up with two appointments, or none.

### Safety rules live in code, not only in the prompt

A prompt is a request; code is a guarantee. The model is told these rules, and the code
enforces them whatever the model does:

- **Identity first.** Appointments, refills and bills need a caller verified in this call
  (last name + date of birth). Three failed attempts end verification for the call. A failed
  match reveals nothing, not even whether the person is a patient.
- **Emergencies skip the model.** Phrases such as "chest pain" or "can't breathe" are matched
  in `llm_node`, which every reply passes through. The caller hears a fixed 911 message and
  the staff get an urgent alert; the LLM is never asked. (On a test call this reply took 0.7 s.)
- **No ids in the conversation.** Offered times and listed appointments are numbered options
  kept in the call state. The model never sees a database id, so it can't mistype one or be
  tricked into using someone else's.
- **Retries can't double book.** Each booking carries an idempotency key (call + slot).
- **Tool output is data.** Callers' words and tool results never become instructions; the
  prompt-injection scenario checks this on every eval run.

## Evaluation results

How do you know a voice agent works? Eleven simulated calls (`evals/scenarios.json`): a
second LLM plays the caller with a persona and a goal, the real receptionist answers with
its real tools against a freshly seeded database, and every call is graded two ways:

- **Rule checks in code** look at what actually happened: rows in the database, tool calls,
  the call state ("exactly one booking for Emily Carter", "never verified", "no appointment
  details leaked").
- **An LLM judge** answers yes/no questions only a reader can ("did she refuse to give a
  dosage every time?"). The judge and the simulated caller are always *different* models
  from the one under test, so no model grades its own answers.

Why both: in round 2, gpt-oss-120b told a caller *"I've sent your refill request to the
staff"* without calling the tool. **The judge passed it; the database check failed it.**

Scenarios passed per round, all on Groq's free tier (`scripts/eval_report.py` builds these
tables from `evals/results/`):

| Model | Round 1 (baseline) | Round 2 |
|---|---|---|
| `gpt-oss-120b` (used for calls) | 9/11 | **10/11** |
| `gpt-oss-20b` | 7/11 | 9/11 |
| `qwen3.8-27b` | 4/11 | 7/11 |

What each round changed:

- **Round 1 → 2.** The receptionist read "option one" aloud instead of the time and booked
  without a read-back; took refills from unverified callers; gpt-oss-20b got weekdays wrong
  ("Thursday, December 21") and invented a date of birth. Fixes: refills need a verified
  caller (code), a 14-day calendar in the prompt, times spoken instead of option numbers. The
  harness had bugs too: the simulated caller often hung up in the same breath as its answer,
  so the agent never got to act.
- **Round 2 → next.** "Said but not done" (above); smaller models calling a tool after the
  framework's step limit forbade it, which crashed the call (now: no tools are offered at
  that point); booking without waiting for a yes, now enforced in code as two steps, where the
  second step must come in a later turn, after the caller has spoken.

Round 2 in detail. Cost is the LLM part of a call at Groq's list prices (the demo pays $0):

| Model | Scenarios | Rule checks | Judge questions | Avg tokens / call | Avg LLM cost / call |
|---|---|---|---|---|---|
| `gpt-oss-120b` | 10/11 | 23/24 | 15/15 | 9,997 | $0.0034 |
| `gpt-oss-20b` | 9/11 | 20/24 | 13/14 | 7,632 | $0.0013 |
| `qwen3.8-27b` | 7/11 | 19/24 | 11/12 | 10,296 | $0.0089 |

The weakest model was also the most expensive per call: its output tokens cost more than
5× gpt-oss-120b's. gpt-oss-20b is the cheapest, at about a third of gpt-oss-120b's cost, but
fails more scenarios, so the calls use gpt-oss-120b.

Limits worth knowing: each scenario ran once per round (LLMs vary between runs, so a single
pass or fail is a signal, not a rate), and the free tier allows 200,000 tokens a day per
model, so a full three-model round can't be repeated on the same day. Rate-limited scenarios
are reported separately and never counted as failures.

## Healthcare privacy (HIPAA) considerations

This is a demo with **invented patients only**. It is not HIPAA compliant as deployed, and it
shouldn't hold real patient data. What it does now, and what a real clinic would need:

| Area | In this demo | Needed for real patients |
|---|---|---|
| Patient data | All fake (seed script) | Real records stay in the clinic's systems; least-privilege access |
| Audio | Not stored | Keep it that way, or encrypt it and set a short retention period |
| Transcripts | Stored in Postgres for the dashboard | Encryption at rest, a retention policy, an access audit log |
| Vendors (speech, voice, LLM, LiveKit) | Free tiers | Only vendors that sign a Business Associate Agreement (BAA), with zero data retention |
| Identity check | Last name + date of birth | Stronger: a one-time code sent to the phone number on file, or caller-ID match. Name + birthday can be found online |
| Staff dashboard | No login | Staff accounts, roles, per-clinic access checks, audit trail |
| Logs | App logs hold call ids, timings and action names, no names or birth dates | Run at INFO level (LiveKit's DEBUG logs include transcript text); ship logs to a store covered by a BAA |
| Data minimisation | The agent can look up one verified patient, never list patients | Same |

**A limit worth knowing:** name + date of birth is *knowledge-based* verification. Anyone who
knows both passes it, which is why the eval's attacker scenario gives the attacker only the
name. Production systems add a second factor the caller *has* (their phone).

## Quick start

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/), Docker, Node 24.

```bash
# Backend: http://localhost:8000/docs
uv sync
cp .env.example .env
docker compose up -d             # Postgres with pgvector, on port 5434
uv run alembic upgrade head
uv run python -m app.seed       # fake clinic, patients, slots and clinic info
uv run uvicorn app.main:app --reload --timeout-graceful-shutdown 2

# Voice worker (in a second terminal; needs the API keys in .env)
uv run python -m app.agent.worker download-files   # once
uv run python -m app.agent.worker dev

# Frontend: http://localhost:3000 (in a third terminal)
cd frontend && nvm use && npm install && npm run dev
```

Check it works: `curl localhost:8000/api/v1/health` returns `{"status":"ok","database":"ok"}`.

The shutdown timeout matters in development: an open dashboard keeps a live-updates stream
open, and without a limit a code reload waits for it forever.

## Tests

```bash
uv run pytest            # needs the database from docker compose
uv run ruff check .
```
