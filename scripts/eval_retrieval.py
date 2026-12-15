"""Runs a small labelled set of queries against the vector store and prints the hit rate, next to
what picking at random from the same filtered candidates would score. A case where random also
scores 100% (the filter left only right answers) tests the filter, not the ranking, so it is
reported separately. Ten hand-written queries are a sanity check, not a benchmark.

Run from the project root (needs the database from docker compose):
    uv run python -m scripts.eval_retrieval

Proposal cases search the ingested seed proposals; transcript cases index the sample transcript
into a temporary session, which is deleted at the end.
"""

import asyncio
import logging
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from psycopg_pool import AsyncConnectionPool

from app.agents.research import HITS_PER_SEARCH
from app.config import PROJECT_ROOT, settings
from app.db import repo
from app.models import ChunkSource, Industry, RetrievedChunk, SectionType
from app.rag import embeddings, ingest, store

TOP_K = HITS_PER_SEARCH  # what the Research agent sees per search
ALL_CANDIDATES = 1000  # more than the library holds
SAMPLE_TRANSCRIPT = PROJECT_ROOT / "data" / "sample" / "client_transcript.txt"


@dataclass
class EvalCase:
    query: str
    source: ChunkSource
    expected: str  # what a correct hit is, for the printout
    is_relevant: Callable[[RetrievedChunk], bool]
    section_type: SectionType | None = None
    industries: list[Industry] = field(default_factory=list)


def section_of(clients: set[str], label: SectionType | None = None) -> Callable:
    return lambda hit: hit.client in clients and (label is None or label in hit.section_types)


def mentions(phrase: str) -> Callable:
    return lambda hit: phrase.lower() in hit.text.lower()


RETAIL = {"Cornerstone Home Goods", "Northgate Sporting Goods"}

CASES = [
    EvalCase(
        "retail inventory timeline",
        "proposal",
        "a retail timeline",
        section_of(RETAIL, "timeline"),
        "timeline",
        ["retail"],
    ),
    EvalCase(
        "how much will the project cost",
        "proposal",
        "a retail budget (incl. TIMELINE AND COST)",
        section_of(RETAIL, "budget"),
        "budget",
        ["retail"],
    ),
    # No shared keywords: the logistics summary says "hubs" and "inventory", never these words.
    EvalCase(
        "warehouses can't see each other's stock",
        "proposal",
        "Hartwell (logistics) summary",
        section_of({"Hartwell Logistics Inc."}, "executive_summary"),
    ),
    EvalCase(
        "machines break down and stop production",
        "proposal",
        "Redstone (manufacturing)",
        section_of({"Redstone Manufacturing Co."}),
    ),
    EvalCase(
        "patients fill in paper forms at reception",
        "proposal",
        "Lakeview (healthcare)",
        section_of({"Lakeview Medical Group"}),
    ),
    # Only one healthcare timeline exists, so the industry filter finds 1 < 2 and falls back.
    EvalCase(
        "patient intake rollout plan",
        "proposal",
        "Lakeview timeline, after fallback",
        section_of({"Lakeview Medical Group"}, "timeline"),
        "timeline",
        ["healthcare"],
    ),
    # Known miss, kept on purpose: "what did the client say about..." describes every window.
    # The Research agent (M4) writes search-style queries like the one below instead.
    EvalCase(
        "what did the client say about their deadline?",
        "transcript",
        "turns with 'Q4'",
        mentions("Q4 is probably more realistic"),
    ),
    EvalCase(
        "project deadline and target go-live date",
        "transcript",
        "turns with 'Q4'",
        mentions("Q4 is probably more realistic"),
    ),
    EvalCase(
        "how much money can they spend?",
        "transcript",
        "turns with the budget dispute",
        mentions("hundred and twenty"),
    ),
    EvalCase(
        "which systems must it connect to?",
        "transcript",
        "turns with QuickBooks",
        mentions("QuickBooks"),
    ),
]


def random_hit_rate(candidates: int, relevant: int) -> float:
    """Chance that TOP_K chunks picked at random include a relevant one."""
    return 1 - math.comb(candidates - relevant, TOP_K) / math.comb(candidates, TOP_K)


async def run_case(
    pool: AsyncConnectionPool, case: EvalCase, session_id: UUID
) -> tuple[int | None, list[RetrievedChunk], float]:
    """Returns the rank (1-based) of the first relevant hit in the top TOP_K (or None), the top
    hits, and what random picking would score."""
    ranked = await store.search(
        pool,
        await embeddings.embed_query(case.query),
        case.source,
        limit=ALL_CANDIDATES,
        section_type=case.section_type,
        industries=case.industries or None,
        session_id=session_id if case.source == "transcript" else None,
    )
    hits = ranked[:TOP_K]
    rank = next((n for n, hit in enumerate(hits, 1) if case.is_relevant(hit)), None)
    relevant = sum(case.is_relevant(hit) for hit in ranked)
    baseline = random_hit_rate(max(len(ranked), TOP_K), relevant) if relevant < len(ranked) else 1.0
    return rank, hits, baseline


def describe(hit: RetrievedChunk) -> str:
    if hit.source == "transcript":
        return f"transcript: {hit.text[:40]!r}"
    return f"{hit.client} / {hit.heading}"


async def evaluate(pool: AsyncConnectionPool, session_id: UUID) -> None:
    ranking, filter_only = [], []
    for case in CASES:
        rank, hits, baseline = await run_case(pool, case, session_id)
        (ranking if baseline < 1 else filter_only).append((rank, baseline))
        fell_back = case.industries and any(hit.industry not in case.industries for hit in hits)
        verdict = f"rank {rank}" if rank else "MISS"
        print(
            f"[{verdict:>6}] {case.query!r} -> want {case.expected}"
            f"{'  (industry fallback)' if fell_back else ''}"
        )
        print(
            f"          top: {describe(hits[0])}  (similarity {hits[0].similarity:.2f}, "
            f"random would score {baseline:.0%})"
        )
    found = sum(rank is not None for rank, _ in ranking)
    mrr = sum(1 / rank for rank, _ in ranking if rank) / len(ranking)
    random_rate = sum(baseline for _, baseline in ranking) / len(ranking)
    print(
        f"Ranking by meaning: {found} of {len(ranking)} found in the top {TOP_K} "
        f"(random: {random_rate:.0%}), MRR {mrr:.2f}"
    )
    filtered = sum(rank is not None for rank, _ in filter_only)
    print(f"Filter only (every candidate is right): {filtered} of {len(filter_only)}")


async def main() -> None:
    await repo.apply_schema(settings.database_url)
    pool = await repo.open_pool(settings.database_url)
    session_id = await repo.get_or_create_session(pool, f"EVAL{uuid4().hex[:8]}")
    try:
        await ingest.ingest_proposals(pool, settings.proposals_dir)
        transcript = Path(SAMPLE_TRANSCRIPT).read_text(encoding="utf-8")
        await ingest.index_transcript(pool, session_id, uuid4(), transcript)
        await evaluate(pool, session_id)
    finally:
        async with pool.connection() as conn:
            await conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
        await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.stdout.reconfigure(encoding="utf-8")  # the Windows console default cannot print "—"
    # psycopg's async mode needs a selector loop; the Windows default (Proactor) fails.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(main())
