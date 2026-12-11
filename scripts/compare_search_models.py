"""Compare local embedding and reranker models on the clinic's retrieval eval set.

    uv run python scripts/compare_search_models.py

Runs in memory over the sections of knowledge/*.md (no database), so models with
different embedding sizes can be compared directly. Reports, per model:
- embeddings: hit@1 / hit@3 (is the right section first / in the top 3 by cosine similarity)
- rerankers: hit@1 over all sections, the best single cutoff that separates answerable
  from off-topic questions, the accuracy at that cutoff, and latency per query.
"""

import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.embeddings import passage_text
from app.services.knowledge import parse_markdown

CACHE = str(Path("~/.cache/clinic-voice-agent/models").expanduser())
EMBEDDERS = [
    "BAAI/bge-small-en-v1.5",
    "BAAI/bge-base-en-v1.5",
    "ibm-granite/granite-embedding-small-english-r2",
    "jinaai/jina-embeddings-v2-small-en",
]
RERANKERS = [
    "Xenova/ms-marco-MiniLM-L-6-v2",
    "Xenova/ms-marco-MiniLM-L-12-v2",
    "jinaai/jina-reranker-v1-tiny-en",
    "jinaai/jina-reranker-v1-turbo-en",
    "BAAI/bge-reranker-base",
    "BAAI/bge-reranker-v2-m3-int8",
]


def load_sections() -> list[tuple[str, str]]:
    """(heading, text to embed/rerank) for every section of every clinic page."""
    sections = []
    for path in sorted((ROOT / "knowledge").glob("*.md")):
        title, parsed = parse_markdown(path.read_text(), fallback_title=path.stem)
        sections += [(s.heading, passage_text(title, s.heading, s.content)) for s in parsed]
    return sections


def separation_accuracy(cut: float, right: list[float], off: list[float]) -> float:
    """Share of questions a cutoff classifies correctly: answerable ones keep their right
    section (score >= cut); off-topic ones get nothing (every score < cut)."""
    ok = sum(s >= cut for s in right) + sum(s < cut for s in off)
    return ok / (len(right) + len(off))


def main() -> None:
    cases = json.loads((ROOT / "evals" / "retrieval_cases.json").read_text())
    answerable, off_topic = cases["answerable"], cases["off_topic"]
    sections = load_sections()
    headings = [h for h, _ in sections]
    texts = [t for _, t in sections]
    print(f"{len(sections)} sections, {len(answerable)} answerable, {len(off_topic)} off-topic\n")

    print("EMBEDDINGS                                        hit@1  hit@3  ms/query")
    for name in EMBEDDERS:
        model = TextEmbedding(name, cache_dir=CACHE)
        docs = np.array(list(model.passage_embed(texts)))
        docs /= np.linalg.norm(docs, axis=1, keepdims=True)
        top1 = top3 = 0
        times = []
        for case in answerable:
            start = time.perf_counter()
            q = np.array(next(iter(model.query_embed([case["q"]]))))
            times.append((time.perf_counter() - start) * 1000)
            order = np.argsort(-(docs @ (q / np.linalg.norm(q))))
            ranked = [headings[i] for i in order[:3]]
            top1 += ranked[0] == case["heading"]
            top3 += case["heading"] in ranked
        n = len(answerable)
        print(f"{name:48}  {top1 / n:5.0%}  {top3 / n:5.0%}  {statistics.median(times):6.1f}")

    print("\nRERANKERS (over all sections)                     hit@1  sep.acc  cutoff  ms/query")
    for name in RERANKERS:
        model = TextCrossEncoder(name, cache_dir=CACHE)
        top1 = 0
        best_right: list[float] = []  # score of the correct section, per answerable question
        best_off: list[float] = []  # best score any section gets, per off-topic question
        times = []
        for case in answerable:
            start = time.perf_counter()
            scores = list(model.rerank(case["q"], texts))
            times.append((time.perf_counter() - start) * 1000)
            top1 += headings[int(np.argmax(scores))] == case["heading"]
            best_right.append(scores[headings.index(case["heading"])])
        for q in off_topic:
            best_off.append(max(model.rerank(q, texts)))
        # The single cutoff that classifies the most questions correctly
        # (answerable: right section >= cutoff; off-topic: every section < cutoff).
        cutoff = max(
            sorted(set(best_right + best_off)),
            key=lambda cut: separation_accuracy(cut, best_right, best_off),
        )
        n = len(answerable)
        print(
            f"{name:48}  {top1 / n:5.0%}  {separation_accuracy(cutoff, best_right, best_off):7.0%}  {cutoff:6.2f}"
            f"  {statistics.median(times):8.1f}"
        )


if __name__ == "__main__":
    main()
