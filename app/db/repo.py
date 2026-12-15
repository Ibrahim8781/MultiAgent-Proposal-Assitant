"""All SQL for sessions, transcripts, proposal versions, messages, processed events. Agents never
write SQL directly.
"""

import hashlib
import logging
from pathlib import Path
from typing import Literal
from uuid import UUID

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.models import ClientProfile, Proposal, StoredVersion, TranscriptText

MessageRole = Literal["user", "assistant"]

logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


async def apply_schema(database_url: str) -> None:
    """Create the extension and tables if they do not exist. Uses its own connection so the
    pool's connections are only opened once the schema (and the vector type) exists."""
    async with await AsyncConnection.connect(database_url, autocommit=True) as conn:
        await conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    logger.info("Database schema applied")


async def configure_connection(conn: AsyncConnection) -> None:
    """Teach each pooled connection the pgvector type, so embeddings go in and out as arrays.
    The lookup opens a transaction; the pool rejects connections not left idle, so commit."""
    await register_vector_async(conn)
    await conn.commit()


async def open_pool(database_url: str) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(
        database_url, min_size=1, max_size=5, open=False, configure=configure_connection
    )
    await pool.open(wait=True)
    return pool


async def check_database(pool: AsyncConnectionPool) -> bool:
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT 1")
        return (await cursor.fetchone()) == (1,)


async def claim_event(pool: AsyncConnectionPool, event_id: str) -> bool:
    """Record a Slack event ID. True if this is the first time we see it, False for a duplicate.
    One statement, so two concurrent deliveries of the same event cannot both win."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "INSERT INTO processed_events (event_id) VALUES (%s) "
            "ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
            (event_id,),
        )
        return await cursor.fetchone() is not None


async def get_or_create_session(pool: AsyncConnectionPool, slack_channel_id: str) -> UUID:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "INSERT INTO sessions (slack_channel_id) VALUES (%s) "
            "ON CONFLICT (slack_channel_id) DO UPDATE SET updated_at = now() RETURNING id",
            (slack_channel_id,),
        )
        row = await cursor.fetchone()
        assert row is not None  # RETURNING always yields a row for an upsert
        return row[0]


async def save_transcript(
    pool: AsyncConnectionPool,
    session_id: UUID,
    slack_file_id: str,
    filename: str,
    text: str,
    word_count: int,
) -> UUID | None:
    """Store a transcript and return its ID, or None if the session already has it: the same
    Slack file, or the same text uploaded again (compared by SHA-256). One statement, so two
    uploads at the same moment cannot both be saved."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "INSERT INTO transcripts "
            "(session_id, slack_file_id, filename, text, word_count, content_hash) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (session_id, slack_file_id, filename, text, word_count, transcript_fingerprint(text)),
        )
        row = await cursor.fetchone()
        return row[0] if row else None


async def find_transcript(
    pool: AsyncConnectionPool, session_id: UUID, slack_file_id: str, text: str
) -> UUID | None:
    """The saved transcript that `save_transcript` refused to store twice."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT id FROM transcripts WHERE session_id = %s "
            "AND (content_hash = %s OR slack_file_id = %s) ORDER BY created_at LIMIT 1",
            (session_id, transcript_fingerprint(text), slack_file_id),
        )
        row = await cursor.fetchone()
        return row[0] if row else None


def transcript_fingerprint(text: str) -> str:
    """Whitespace is collapsed first, so a re-export with different line breaks still matches."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


async def list_transcripts(pool: AsyncConnectionPool, session_id: UUID) -> list[TranscriptText]:
    """Every transcript in the session, oldest first (Intake reads them all)."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT filename, text FROM transcripts WHERE session_id = %s ORDER BY created_at",
            (session_id,),
        )
        rows = await cursor.fetchall()
    return [TranscriptText(filename=filename, text=text) for filename, text in rows]


async def save_client_profile(
    pool: AsyncConnectionPool, session_id: UUID, profile: ClientProfile
) -> None:
    """Store the latest profile. The client name is set only when the company is known."""
    client_name = profile.company.value if profile.company.status == "present" else None
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sessions SET client_profile = %s, "
            "client_name = COALESCE(%s, client_name), updated_at = now() WHERE id = %s",
            (Jsonb(profile.model_dump(mode="json")), client_name, session_id),
        )


async def restore_client_profile(
    pool: AsyncConnectionPool, session_id: UUID, previous: ClientProfile | None
) -> None:
    """Put back the facts from before a failed upload (None: the session had none)."""
    if previous is not None:
        await save_client_profile(pool, session_id, previous)
        return
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sessions SET client_profile = NULL, client_name = NULL WHERE id = %s",
            (session_id,),
        )


async def load_client_profile(pool: AsyncConnectionPool, session_id: UUID) -> ClientProfile | None:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT client_profile FROM sessions WHERE id = %s", (session_id,)
        )
        row = await cursor.fetchone()
    if row is None or row[0] is None:
        return None
    return ClientProfile.model_validate(row[0])


async def save_proposal_version(
    pool: AsyncConnectionPool,
    session_id: UUID,
    proposal: Proposal,
    chunk_ids: list[UUID],
    change_note: str | None = None,
) -> int:
    """Store a new draft version (previous ones are kept) and return its number. The whole
    proposal JSON (title, client, sections) goes in `sections`; DOCX files are never stored."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "INSERT INTO proposal_versions (session_id, version, sections, change_note, chunk_ids) "
            "SELECT %(session_id)s, COALESCE(MAX(version), 0) + 1, %(sections)s, %(note)s, "
            "%(chunk_ids)s FROM proposal_versions WHERE session_id = %(session_id)s "
            "RETURNING version",
            {
                "session_id": session_id,
                "sections": Jsonb(proposal.model_dump(mode="json")),
                "note": change_note,
                "chunk_ids": chunk_ids,
            },
        )
        row = await cursor.fetchone()
        assert row is not None
        return row[0]


async def has_transcripts(pool: AsyncConnectionPool, session_id: UUID) -> bool:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM transcripts WHERE session_id = %s)", (session_id,)
        )
        row = await cursor.fetchone()
        return bool(row and row[0])


async def latest_version(pool: AsyncConnectionPool, session_id: UUID) -> StoredVersion | None:
    """The newest proposal version of the session (draft or approved), or None if there is none."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT version, status, sections, chunk_ids FROM proposal_versions "
            "WHERE session_id = %s ORDER BY version DESC LIMIT 1",
            (session_id,),
        )
        row = await cursor.fetchone()
    if row is None:
        return None
    version, status, sections, chunk_ids = row
    return StoredVersion(
        version=version,
        status=status,
        proposal=Proposal.model_validate(sections),
        chunk_ids=chunk_ids,
    )


async def save_message(
    pool: AsyncConnectionPool, session_id: UUID, role: MessageRole, text: str
) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO messages (session_id, role, text) VALUES (%s, %s, %s)",
            (session_id, role, text),
        )


async def recent_messages(pool: AsyncConnectionPool, session_id: UUID, limit: int) -> list[str]:
    """The last `limit` messages as 'role: text', oldest first (context for the Router)."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT role, text FROM messages WHERE session_id = %s ORDER BY id DESC LIMIT %s",
            (session_id, limit),
        )
        rows = await cursor.fetchall()
    return [f"{role}: {text}" for role, text in reversed(rows)]


async def approve_version(pool: AsyncConnectionPool, session_id: UUID, version: int) -> bool:
    """Approve `version` if it is the session's latest version and still a draft. One statement,
    so a double click or a newer version arriving at the same moment cannot approve an old one.
    False: outdated, already approved, or unknown (the caller explains which)."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "UPDATE proposal_versions SET status = 'approved' "
            "WHERE session_id = %(session_id)s AND version = %(version)s AND status = 'draft' "
            "AND version = (SELECT MAX(version) FROM proposal_versions "
            "WHERE session_id = %(session_id)s) RETURNING version",
            {"session_id": session_id, "version": version},
        )
        return await cursor.fetchone() is not None


async def latest_approved_version(pool: AsyncConnectionPool, session_id: UUID) -> int | None:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT MAX(version) FROM proposal_versions "
            "WHERE session_id = %s AND status = 'approved'",
            (session_id,),
        )
        row = await cursor.fetchone()
        return row[0] if row else None


async def backfill_transcript_fingerprints(pool: AsyncConnectionPool) -> tuple[int, int]:
    """Fill in content_hash for transcripts saved before fingerprints existed, so the duplicate
    check covers them too. Runs at startup; does nothing once every row has one. A row whose text
    is already fingerprinted in its session (an old duplicate upload) is left empty, because the
    unique index allows one copy. Returns (filled, left as duplicates)."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT id, session_id, text FROM transcripts WHERE content_hash IS NULL "
            "ORDER BY created_at"
        )
        rows = await cursor.fetchall()
        filled = 0
        for transcript_id, session_id, text in rows:
            update = await conn.execute(
                "UPDATE transcripts SET content_hash = %(hash)s WHERE id = %(id)s "
                "AND NOT EXISTS (SELECT 1 FROM transcripts WHERE session_id = %(session_id)s "
                "AND content_hash = %(hash)s)",
                {
                    "hash": transcript_fingerprint(text),
                    "id": transcript_id,
                    "session_id": session_id,
                },
            )
            filled += update.rowcount
    duplicates = len(rows) - filled
    if rows:
        logger.info(
            "Transcript fingerprints filled: %d; old duplicate uploads left without one: %d",
            filled,
            duplicates,
        )
    return filled, duplicates


async def delete_transcript(pool: AsyncConnectionPool, transcript_id: UUID) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM transcripts WHERE id = %s", (transcript_id,))


async def delete_version(pool: AsyncConnectionPool, session_id: UUID, version: int) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "DELETE FROM proposal_versions WHERE session_id = %s AND version = %s",
            (session_id, version),
        )
