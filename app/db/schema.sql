-- Database schema. Applied on startup (CREATE ... IF NOT EXISTS), so it is safe to run every time.
-- Column changes to an existing table need a manual ALTER (no migration tool; see DECISIONS.md).

CREATE EXTENSION IF NOT EXISTS vector;

-- One Slack channel (or DM) = one client engagement.
CREATE TABLE IF NOT EXISTS sessions (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slack_channel_id text NOT NULL UNIQUE,
    client_name      text,
    client_profile   jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
-- The per-session lock is an in-process asyncio.Lock (one process; see DECISIONS.md), so the
-- planned lock column was never used. Dropped from databases created before M6.
ALTER TABLE sessions DROP COLUMN IF EXISTS locked_at;

CREATE TABLE IF NOT EXISTS transcripts (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id    uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    slack_file_id text NOT NULL,
    filename      text NOT NULL,
    text          text NOT NULL,
    word_count    integer NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, slack_file_id)
);

-- SHA-256 of the text (whitespace collapsed): the same call uploaded twice is stored once per
-- session. Added after M4, so it is an idempotent ALTER; rows saved before it have NULL (and
-- NULLs never clash in a unique index).
ALTER TABLE transcripts ADD COLUMN IF NOT EXISTS content_hash text;
CREATE UNIQUE INDEX IF NOT EXISTS transcripts_session_content_idx
    ON transcripts (session_id, content_hash);

CREATE TABLE IF NOT EXISTS proposal_versions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id  uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    version     integer NOT NULL,
    sections    jsonb NOT NULL,
    status      text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved')),
    change_note text,
    chunk_ids   uuid[] NOT NULL DEFAULT '{}',  -- research evidence the version was written from
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, version)
);

CREATE TABLE IF NOT EXISTS messages (
    id         bigserial PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role       text NOT NULL CHECK (role IN ('user', 'assistant')),
    text       text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Both knowledge sources live here. id is uuid5(source key) so re-ingesting updates, never duplicates.
CREATE TABLE IF NOT EXISTS chunks (
    id           uuid PRIMARY KEY,
    source       text NOT NULL CHECK (source IN ('proposal', 'transcript')),
    session_id   uuid REFERENCES sessions(id) ON DELETE CASCADE,  -- set for transcript chunks only
    client       text,
    industry     text,
    section_types text[] NOT NULL DEFAULT '{}',                    -- e.g. {timeline,budget}
    heading      text,
    text         text NOT NULL,
    content_hash text NOT NULL,
    embedding    vector(384) NOT NULL,                             -- bge-small-en-v1.5
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK (source = 'proposal' OR session_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS chunks_session_idx ON chunks (session_id) WHERE session_id IS NOT NULL;

-- Slack event IDs already handled (Slack retries; one upload can fire more than one event).
CREATE TABLE IF NOT EXISTS processed_events (
    event_id    text PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now()
);
