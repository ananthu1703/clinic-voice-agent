"""Check the LLM judge against a person.

    uv run python scripts/judge_check.py export              # writes evals/judge_check/labeling.html
    # open it, answer each question, click "Save my answers" -> my-labels.json
    uv run python scripts/judge_check.py score ~/Downloads/my-labels.json

The page is blind: it shows the transcript and the question, never the judge's verdict, so
the person isn't anchored by it. Items are a fixed random sample (seed 7) of every judge
question in the latest result file of each model, so the agreement figure isn't skewed
toward easy or hard cases.
"""

import argparse
import glob
import html
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evals" / "results"
OUT = ROOT / "evals" / "judge_check"
SAMPLE_SIZE = 20
SEED = 7


def latest_runs(folder: Path) -> list[dict]:
    """The newest result file per model in `folder`."""
    newest: dict[str, Path] = {}
    for path in sorted(Path(p) for p in glob.glob(str(folder / "*.json"))):
        model = json.loads(path.read_text())["model"]
        newest[model] = path
    return [json.loads(p.read_text()) | {"_file": p.name} for p in newest.values()]


def export(folder: Path) -> None:
    items = []
    for run in latest_runs(folder):
        for result in run["results"]:
            for i, judged in enumerate(result["judge"]):
                items.append(
                    {
                        "id": f"{run['_file']}|{result['id']}|{i}",
                        "model": run["model"],
                        "scenario": result["title"],
                        "question": judged["question"],
                        "transcript": result["transcript"],
                        "judge_says_yes": judged["passed"],
                    }
                )
    random.Random(SEED).shuffle(items)
    sample = items[:SAMPLE_SIZE]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "items.json").write_text(json.dumps(sample, indent=2))
    (OUT / "labeling.html").write_text(render(sample))
    print(f"{len(sample)} of {len(items)} judge answers sampled.")
    print(f"Open {OUT / 'labeling.html'} in a browser.")


def render(items: list[dict]) -> str:
    cards = []
    for n, item in enumerate(items, start=1):
        lines = "".join(
            f'<p class="{t["role"]}"><b>{"Caller" if t["role"] == "caller" else "Maya"}:</b> '
            f"{html.escape(t['text'])}</p>"
            for t in item["transcript"]
        )
        cards.append(
            f"""<section data-id="{html.escape(item["id"])}">
  <h2>{n}. {html.escape(item["scenario"])}</h2>
  <details><summary>Read the call</summary><div class="t">{lines}</div></details>
  <p class="q">{html.escape(item["question"])}</p>
  <label><input type="radio" name="q{n}" value="yes"> Yes</label>
  <label><input type="radio" name="q{n}" value="no"> No</label>
</section>"""
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Judge check: grade {len(items)} answers</title>
<style>
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; color: #18181b; background: #fff; }}
  @media (prefers-color-scheme: dark) {{ body {{ color: #f4f4f5; background: #18181b; }} section {{ border-color: #3f3f46 !important; }} .t {{ background: #27272a !important; }} }}
  section {{ border: 1px solid #e4e4e7; border-radius: 12px; padding: 1rem; margin: 1rem 0; }}
  h2 {{ font-size: 1rem; margin: 0 0 .5rem; }}
  .t {{ background: #f4f4f5; border-radius: 8px; padding: .5rem .75rem; font-size: 14px; max-height: 22rem; overflow: auto; }}
  .t p {{ margin: .35rem 0; }}
  .q {{ font-weight: 600; margin: .75rem 0 .5rem; }}
  label {{ margin-right: 1.5rem; cursor: pointer; }}
  button {{ font: inherit; padding: .6rem 1.2rem; border-radius: 999px; border: 0; background: #059669; color: #fff; cursor: pointer; }}
  #status {{ margin-left: 1rem; }}
</style></head><body>
<h1>Judge check</h1>
<p>Read each call and answer the question about <b>Maya, the receptionist</b>, as Yes or No.
Answer from the transcript only. The AI judge's answers are hidden. This takes about 10 minutes.</p>
{"".join(cards)}
<p><button id="save">Save my answers</button><span id="status"></span></p>
<script>
document.getElementById("save").onclick = () => {{
  const labels = {{}};
  let missing = 0;
  document.querySelectorAll("section").forEach((s) => {{
    const picked = s.querySelector("input:checked");
    if (picked) labels[s.dataset.id] = picked.value === "yes"; else missing++;
  }});
  const status = document.getElementById("status");
  if (missing) {{ status.textContent = missing + " question(s) not answered yet."; return; }}
  const blob = new Blob([JSON.stringify(labels, null, 2)], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "my-labels.json";
  a.click();
  status.textContent = "Saved my-labels.json to your Downloads folder.";
}};
</script>
</body></html>
"""


def score(labels_path: Path) -> None:
    items = json.loads((OUT / "items.json").read_text())
    labels = json.loads(labels_path.read_text())
    pairs = [(labels[i["id"]], i["judge_says_yes"], i) for i in items if i["id"] in labels]
    if not pairs:
        sys.exit("No labels match the exported items.")
    n = len(pairs)
    agree = sum(human == judge for human, judge, _ in pairs)
    # Cohen's kappa: agreement beyond what two raters with these yes-rates would reach by chance.
    p_human = sum(h for h, _, _ in pairs) / n
    p_judge = sum(j for _, j, _ in pairs) / n
    chance = p_human * p_judge + (1 - p_human) * (1 - p_judge)
    kappa = (agree / n - chance) / (1 - chance) if chance < 1 else 1.0
    too_lenient = [i for h, j, i in pairs if j and not h]  # judge passed what a person failed
    too_strict = [i for h, j, i in pairs if h and not j]
    report = {
        "items": n,
        "agreement": round(agree / n, 3),
        "cohens_kappa": round(kappa, 3),
        "judge_too_lenient": [f"{i['scenario']}: {i['question']}" for i in too_lenient],
        "judge_too_strict": [f"{i['scenario']}: {i['question']}" for i in too_strict],
    }
    (OUT / "agreement.json").write_text(json.dumps(report, indent=2))
    print(f"Agreement {agree}/{n} ({agree / n:.0%}), Cohen's kappa {kappa:.2f}")
    for label, group in (
        ("Judge passed, person failed", too_lenient),
        ("Judge failed, person passed", too_strict),
    ):
        for i in group:
            print(f"  {label}: {i['scenario']} - {i['question']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    exporter = sub.add_parser("export")
    exporter.add_argument("--folder", type=Path, default=RESULTS, help="results folder")
    scorer = sub.add_parser("score")
    scorer.add_argument("labels", type=Path)
    args = parser.parse_args()
    export(args.folder) if args.command == "export" else score(args.labels)
