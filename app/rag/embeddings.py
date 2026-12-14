"""Local embeddings with fastembed (bge-small-en-v1.5). Separate functions for documents vs
queries.

fastembed runs on the CPU and blocks, so the async wrappers run it in a worker thread; otherwise
the Slack connection would stall while a transcript is embedded.
"""

import asyncio
import logging
from functools import cache

import numpy as np
from fastembed import TextEmbedding

from app.config import settings

logger = logging.getLogger(__name__)


@cache
def get_model() -> TextEmbedding:
    """Loaded once per process. The first run downloads the model (~70 MB) into the project's
    .cache folder, so it survives Windows temp-folder clean-ups."""
    logger.info("Loading embedding model %s", settings.embedding_model)
    return TextEmbedding(settings.embedding_model, cache_dir=str(settings.embedding_cache_dir))


def embed_passages_sync(texts: list[str]) -> list[np.ndarray]:
    return list(get_model().passage_embed(texts))


def embed_query_sync(query: str) -> np.ndarray:
    # BGE also documents a query instruction prefix; on our eval set it did not help (MRR 0.68
    # with it, 0.73 without), so queries are embedded as written. See DECISIONS.md.
    return next(iter(get_model().query_embed(query)))


async def embed_passages(texts: list[str]) -> list[np.ndarray]:
    return await asyncio.to_thread(embed_passages_sync, texts)


async def embed_query(query: str) -> np.ndarray:
    return await asyncio.to_thread(embed_query_sync, query)
