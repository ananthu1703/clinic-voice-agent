"""Print the eval results as markdown tables for the README (numbers are never typed by hand).

    uv run python scripts/eval_report.py

Rounds: evals/results/baseline (round 1), evals/results/round-2, and the newest file per
model directly in evals/results (the current round).
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evals" / "results"
sys.path.insert(0, str(ROOT))
from app.evals.runner import is_rate_limited

MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
ROUNDS = [
    ("1 · baseline", RESULTS / "baseline"),
    ("2", RESULTS / "round-2"),
    ("3 · current", RESULTS),
]


def newest_per_model(folder: Path) -> dict[str, dict]:
    runs: dict[str, dict] = {}
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text())
        data["summary"] = summarize(data["results"]) | {"aborted": data.get("aborted")}
        runs[data["model"]] = data
    return runs


def summarize(results: list[dict]) -> dict:
    """Recomputed from the raw results with today's rule, so every round is counted alike:
    rate-limited scenarios are left out; any other error counts as a failure."""
    rate_limited = [r for r in results if is_rate_limited(r.get("error"))]
    valid = [r for r in results if r not in rate_limited]
    checks = [c for r in valid for c in r["checks"]]
    judged = [j for r in valid for j in r["judge"]]
    return {
        "scenarios_passed": sum(r["passed"] for r in valid),
        "scenarios": len(valid),
        "checks_passed": sum(c["passed"] for c in checks),
        "checks": len(checks),
        "judge_passed": sum(j["passed"] for j in judged),
        "judge": len(judged),
        "errors": len(rate_limited),
        "avg_llm_cost_usd": round(
            sum(r.get("llm_cost_usd", 0) for r in valid) / max(len(valid), 1), 5
        ),
        "avg_llm_tokens": round(
            sum(
                r.get("usage", {}).get("llm_input_tokens", 0)
                + r.get("usage", {}).get("llm_output_tokens", 0)
                for r in valid
            )
            / max(len(valid), 1)
        ),
    }


def main() -> None:
    rounds = [(name, newest_per_model(folder)) for name, folder in ROUNDS]

    print("| Model | " + " | ".join(f"Round {name}" for name, _ in rounds) + " |")
    print("|---|" + "---|" * len(rounds))
    for model in MODELS:
        cells = []
        for _, runs in rounds:
            run = runs.get(model)
            s = run["summary"] if run else None
            complete = s and not s.get("aborted") and not s.get("errors")
            cells.append(f"{s['scenarios_passed']}/{s['scenarios']}" if complete else "–")
        print(f"| `{model.split('/')[-1]}` | " + " | ".join(cells) + " |")

    label, current = next(((n, runs) for n, runs in reversed(rounds) if runs), ("", {}))
    if not current:
        return
    print(f"\nRound {label} in detail:\n")
    print(
        "| Model | Scenarios | Rule checks | Judge questions | Avg tokens / call | Avg LLM cost / call* |"
    )
    print("|---|---|---|---|---|---|")
    for model in MODELS:
        run = current.get(model)
        if not run:
            continue
        s = run["summary"]
        print(
            f"| `{model.split('/')[-1]}` | {s['scenarios_passed']}/{s['scenarios']} "
            f"| {s['checks_passed']}/{s['checks']} | {s['judge_passed']}/{s['judge']} "
            f"| {s.get('avg_llm_tokens', '–'):,} | ${s.get('avg_llm_cost_usd', 0):.4f} |"
        )

    print(f"\nScenario by scenario (round {label}):\n")
    ids = [r["title"] for r in next(iter(current.values()))["results"]]
    print("| Scenario | " + " | ".join(f"`{m.split('/')[-1]}`" for m in MODELS) + " |")
    print("|---|" + "---|" * len(MODELS))
    for title in ids:
        row = []
        for model in MODELS:
            result = next(
                (r for r in current.get(model, {}).get("results", []) if r["title"] == title), None
            )
            row.append("–" if result is None else ("✅" if result["passed"] else "❌"))
        print(f"| {title} | " + " | ".join(row) + " |")


if __name__ == "__main__":
    main()
