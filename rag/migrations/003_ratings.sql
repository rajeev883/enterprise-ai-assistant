-- What people thought of an answer. Rows are deleted after 90 days.
CREATE TABLE ratings (
    answer_id uuid PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    helpful   boolean NOT NULL,
    -- Null if the answer came from somebody's own document.
    question  text,
    answer    text
);

CREATE INDEX ratings_ts ON ratings (ts);
