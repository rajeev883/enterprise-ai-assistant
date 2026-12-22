CREATE TABLE teams (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name               text NOT NULL UNIQUE,
    monthly_budget_usd numeric(12, 2) NOT NULL CHECK (monthly_budget_usd >= 0),
    rpm_limit          integer NOT NULL CHECK (rpm_limit > 0),
    tpm_limit          integer NOT NULL CHECK (tpm_limit > 0),
    created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id    bigint NOT NULL REFERENCES teams (id),
    -- SHA-256 of the key. The key itself is never stored.
    key_hash   bytea NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

CREATE TABLE model_prices (
    provider          text NOT NULL,
    model             text NOT NULL,
    input_per_1k_usd  numeric(12, 8) NOT NULL CHECK (input_per_1k_usd >= 0),
    output_per_1k_usd numeric(12, 8) NOT NULL CHECK (output_per_1k_usd >= 0),
    PRIMARY KEY (provider, model)
);

CREATE TABLE usage_logs (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts            timestamptz NOT NULL DEFAULT now(),
    team_id       bigint NOT NULL REFERENCES teams (id),
    key_id        bigint NOT NULL REFERENCES api_keys (id),
    alias         text NOT NULL,
    provider      text,  -- null when no provider served the request
    model         text,
    input_tokens  integer NOT NULL,
    output_tokens integer NOT NULL,
    cost_usd      numeric(14, 8) NOT NULL,
    latency_ms    integer NOT NULL,
    ttft_ms       integer,  -- time to first token, streams only
    status        text NOT NULL CHECK (status IN ('ok', 'error', 'interrupted', 'cancelled')),
    fallback_used boolean NOT NULL
);

-- Serves the budget check, which sums one team's cost since the month began.
CREATE INDEX usage_logs_team_ts ON usage_logs (team_id, ts) INCLUDE (cost_usd);
