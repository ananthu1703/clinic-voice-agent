"""Run the simulated-call evaluation against a separate, freshly built database.

    uv run python scripts/run_evals.py                          # all scenarios, gpt-oss-120b
    uv run python scripts/run_evals.py --model openai/gpt-oss-20b
    uv run python scripts/run_evals.py --scenario emergency --scenario refill

Results are written to evals/results/<time>-<model>.json. Needs GROQ_API_KEY (.env).
Slow on the free tier (rate limits): roughly a minute per scenario.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")
# Point the app at the eval database before anything reads the settings.
os.environ["DATABASE_URL"] = os.environ.get(
    "EVAL_DATABASE_URL", "postgresql+asyncpg://clinic:clinic@localhost:5434/clinic_eval"
)

import asyncpg
from alembic.config import Config
from sqlalchemy import make_url

from alembic import command
from app.db import create_engine, create_session_factory
from app.evals.runner import (
    EvalRun,
    helper_models,
    load_scenarios,
    run_scenario,
    save,
)


async def recreate_database() -> None:
    url = make_url(os.environ["DATABASE_URL"])
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    conn = await asyncpg.connect(admin)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


async def main(model: str, only: list[str] | None) -> None:
    await recreate_database()
    await asyncio.to_thread(command.upgrade, Config(str(ROOT / "alembic.ini")), "head")
    patient_model, judge_model = helper_models(model)
    print(f"Model under test: {model}  (patient: {patient_model}, judge: {judge_model})\n")

    engine = create_engine(os.environ["DATABASE_URL"])
    run = EvalRun(model, patient_model, judge_model, datetime.now(UTC).isoformat())
    try:
        for scenario in load_scenarios(only):
            result = await run_scenario(
                scenario,
                agent_model=model,
                patient_model=patient_model,
                judge_model=judge_model,
                session_factory=create_session_factory(engine),
            )
            run.results.append(result)
            mark = "PASS" if result.passed else "FAIL"
            print(f"[{mark}] {result.title}  ({result.turns} turns, {result.duration_s}s)")
            for item in result.checks + result.judge:
                if not item["passed"]:
                    label = item.get("check") or item.get("question")
                    print(f"        ✗ {label}: {item.get('detail') or item.get('reason')}")
            if result.error:
                print(f"        ! errored, not counted: {result.error}")
                if "tokens per day" in result.error or "requests per day" in result.error:
                    run.aborted = "Groq daily limit reached"
                    print("\nStopping: Groq's daily limit is used up. Run again tomorrow.")
                    break
    finally:
        await engine.dispose()
    path = save(run)
    s = run.summary()
    if s["errors"]:
        print(f"\n{s['errors']} scenario(s) errored and are not counted.")
    print(
        f"\n{s['scenarios_passed']}/{s['scenarios']} scenarios passed · "
        f"checks {s['checks_passed']}/{s['checks']} · judge {s['judge_passed']}/{s['judge']}"
        f"\nSaved {path.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="openai/gpt-oss-120b")
    parser.add_argument("--scenario", action="append", help="run only these scenario ids")
    args = parser.parse_args()
    asyncio.run(main(args.model, args.scenario))
