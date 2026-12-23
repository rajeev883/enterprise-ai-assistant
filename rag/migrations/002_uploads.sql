-- PDFs that people upload for themselves. They stay apart from the shared documents,
-- which live in ChromaDB and the keyword index: no shared search ever reads this table.
CREATE TABLE uploads (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner      text NOT NULL,
    name       text NOT NULL,
    pages      integer NOT NULL,
    -- The text as [{"text": ..., "page": ...}, ...]. The PDF itself is not kept.
    passages   jsonb NOT NULL,
    -- One embedding per passage, as 32-bit floats.
    vectors    bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX uploads_owner ON uploads (owner);
CREATE INDEX uploads_expires_at ON uploads (expires_at);

-- How much each person used today, without any content.
CREATE TABLE upload_use (
    day    date NOT NULL,
    owner  text NOT NULL,
    kind   text NOT NULL CHECK (kind IN ('upload', 'question')),
    guest  boolean NOT NULL,
    amount integer NOT NULL,
    PRIMARY KEY (day, owner, kind)
);
