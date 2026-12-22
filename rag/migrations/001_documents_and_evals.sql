CREATE TABLE documents (
    source        text PRIMARY KEY,
    content_hash  text NOT NULL,
    -- The chunking and embedding settings used. A change means processing again.
    index_version text NOT NULL,
    title         text NOT NULL,
    chunk_count   integer NOT NULL,
    ingested_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE eval_runs (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts      timestamptz NOT NULL DEFAULT now(),
    kind    text NOT NULL CHECK (kind IN ('retrieval', 'answers')),
    -- The models and settings measured, so runs can be compared later.
    config  jsonb NOT NULL,
    metrics jsonb NOT NULL
);
