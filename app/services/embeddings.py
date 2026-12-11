"""Local text models for clinic-info search: embeddings and a reranker.

Both run on the CPU through fastembed (ONNX): no API key, no per-query cost, and no
network round trip in the middle of a phone call. The models are downloaded once into
MODEL_CACHE_DIR and loaded on first use (`warm_up` loads them at startup so the first
caller doesn't wait). Model calls are CPU-bound, so they run in a worker thread.
"""

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from asyncer import asyncify

from app.config import get_settings

if TYPE_CHECKING:
    from fastembed import TextEmbedding
    from fastembed.rerank.cross_encoder import TextCrossEncoder


def _cache_dir() -> str:
    return str(Path(get_settings().model_cache_dir).expanduser())


@lru_cache
def _embedder() -> "TextEmbedding":
    from fastembed import TextEmbedding  # imported lazily: loading onnxruntime takes a moment

    return TextEmbedding(get_settings().embedding_model, cache_dir=_cache_dir())


@lru_cache
def _reranker() -> "TextCrossEncoder":
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder(get_settings().rerank_model, cache_dir=_cache_dir())


def passage_text(title: str, heading: str, content: str) -> str:
    """What gets embedded and reranked: title and heading give a section its context."""
    return f"{title} - {heading}\n{content}"


async def embed_passages(texts: list[str]) -> list[list[float]]:
    def run() -> list[list[float]]:
        return [vector.tolist() for vector in _embedder().passage_embed(texts)]

    return await asyncify(run)() if texts else []


async def embed_query(text: str) -> list[float]:
    def run() -> list[float]:
        return next(iter(_embedder().query_embed([text]))).tolist()

    return await asyncify(run)()


async def rerank(query: str, texts: list[str]) -> list[float]:
    """Relevance of each text to the query (higher is better; a cross-encoder reads both)."""

    def run() -> list[float]:
        return [float(score) for score in _reranker().rerank(query, texts)]

    return await asyncify(run)() if texts else []


def load_models() -> None:
    """Load both models and run them once (synchronously), so the first query is fast."""
    next(iter(_embedder().query_embed(["warm up"])))
    list(_reranker().rerank("warm up", ["warm up"]))


async def warm_up() -> None:
    await asyncify(load_models)()
