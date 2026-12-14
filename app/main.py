"""Entry point: FastAPI app. On startup: connect DB, ingest past proposals, start the Slack Socket
Mode client. Exposes /health.

Run with `uv run python -m app.main`, not the `uvicorn` CLI: on Windows uvicorn defaults to the
Proactor event loop, which psycopg's async mode does not support, so the loop is set below.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from slack_bolt.adapter.socket_mode.aiohttp import AsyncSocketModeHandler

from app.config import settings
from app.db import repo
from app.rag import ingest
from app.slack.handlers import build_app

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await repo.apply_schema(settings.database_url)
    pool = await repo.open_pool(settings.database_url)
    await repo.backfill_transcript_fingerprints(pool)
    # Before Slack connects, so the knowledge base is ready for the first request. A failure
    # here stops startup on purpose: without it the bot cannot write proposals.
    await ingest.ingest_proposals(pool, settings.proposals_dir)
    socket_handler = AsyncSocketModeHandler(
        build_app(pool), settings.slack_app_token.get_secret_value()
    )
    # connect_async, not start_async: start_async sleeps forever and would block startup.
    await socket_handler.connect_async()
    app.state.pool = pool
    logger.info("Slack Socket Mode connected; app ready")
    try:
        yield
    finally:
        await socket_handler.close_async()
        await pool.close()
        logger.info("Shut down cleanly")


app = FastAPI(title="Proposal Assistant", lifespan=lifespan)


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    try:
        database_ok = await repo.check_database(request.app.state.pool)
    except psycopg.Error:
        logger.exception("Health check: database unreachable")
        database_ok = False
    status_code = 200 if database_ok else 503
    return JSONResponse(
        {"status": "ok" if database_ok else "degraded", "database": database_ok},
        status_code=status_code,
    )


def main() -> None:
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        loop="asyncio:SelectorEventLoop",
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
