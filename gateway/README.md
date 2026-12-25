# LLM gateway

Every model call in this project goes through here. It has the same API as OpenAI, so an
app switches to it by changing one address. It adds team keys, budgets, rate limits,
failover between providers, and a record of what each call cost.

```
request -> key -> budget -> rate limit -> saved answer? -> first provider in the chain -> answer
                                              | yes             | fails
                                              v                 v
                                            answer          next provider
```

To start it and create a team key, follow the [quick start](../README.md#quick-start). It
runs at <http://localhost:8000>, with its API described at <http://localhost:8000/docs>.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible chat, with or without `stream` |
| `GET /v1/models` | The aliases you can ask for |
| `GET /health` | Liveness, and which providers have credentials. Needs no key |
| `GET /metrics` | Prometheus metrics. Needs no key, so don't expose it publicly |
| `GET /status` | Requests, speed and cost of the last days, by provider. Needs no key either, and names no team |
| `GET /admin/teams` | Every team with its budget, limits and working keys |
| `POST /admin/teams` | Create a team with a budget and rate limits |
| `PATCH /admin/teams/{id}` | Change a team's budget or limits |
| `POST /admin/teams/{id}/keys` | Create an API key for a team |
| `DELETE /admin/keys/{id}` | Revoke a key |
| `GET /admin/usage` | Each team's spend and traffic this month |

The `/v1` endpoints take a team's key as `Authorization: Bearer gw_...`. The
`/admin` endpoints take `X-Admin-Key`.

Callers ask for an alias (`smart`, `cheap` or `local`), never a provider's model.
`private-smart` and `private-cheap` use only providers that don't train on API data.
[`config/models.yaml`](config/models.yaml) maps each alias to an
ordered list of provider and model pairs. The gateway tries them in order and
leaves out providers that have no key.

## Budgets and rate limits

| Limit | Response when reached |
|---|---|
| Monthly budget in USD, reset on the 1st (UTC) | 402 `budget_exceeded` |
| Requests per minute (60 unless set) | 429 `rate_limit_exceeded`, with `Retry-After` |
| Tokens per minute (100,000 unless set) | 429 `rate_limit_exceeded`, with `Retry-After` |

Costs come from `prices_per_1m_usd` in `models.yaml`. Update it when a provider
changes its prices, then restart the gateway.

## Saved answers

The same request again gets the first answer from Redis, for $0 and without a provider.
That happens when all of these are true:

- the alias is in `cached_aliases` in `models.yaml`: `smart`, `cheap` and `local`
- `temperature` is 0, and the request has no tools
- the same team asked exactly the same less than an hour ago
- the alias's first choice wrote the answer, and it was complete

| Setting | Effect |
|---|---|
| `CACHE_TTL_SECONDS` in `.env` | How long answers are kept. 0 turns the cache off |
| Header `Cache-Control: no-store` | This request neither reads nor saves an answer |
| Header `Cache-Control: no-cache` | This request gets a new answer, which replaces the saved one |

`x-gateway-cache` in the response says `hit`, `miss` or `off`. A hit also has
`x-gateway-provider: cache` and its `age` in seconds. It counts as one request for the rate
limit, but its tokens and cost are 0. The `usage` in the body is that of the first answer.

## When a provider fails

| What happens | What the gateway does |
|---|---|
| Connection error or 5xx | Retries with a random, growing delay, then moves to the next provider |
| Timeout | Moves to the next provider without a retry. The last one is retried |
| Bad key, no credit, unknown model or rate limit | Moves to the next provider without a retry |
| The request itself is invalid (400) | Returns the error, because every provider would refuse it |
| 5 failures in a row | Skips that provider for 30 seconds, then sends one test request |
| Failure after the answer has started | Sends an error event in the stream |

The numbers are in the `routing` section of `models.yaml`. Every answer carries
an `x-gateway-provider` header, and `x-gateway-fallback: true` if the first
choice didn't serve it.

To see it work, set keys for two providers, then break the first key in `.env`
and rerun the `docker compose` command you started it with. The example script
still gets an answer and prints which model gave it.

## Limits

Docker Compose publishes the gateway on `127.0.0.1` only, also on a
public server, where only the UI is open to the internet. Images, `response_format` and
forcing a tool with `tool_choice` get a 400 instead of being ignored.

The reasoning behind the design is in [docs/gateway-design.md](../docs/gateway-design.md).

## Development

Python 3.11 or newer.

```
cd gateway
python -m venv .venv
.venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check . && mypy
```

The tests use fake providers, so they need no keys and cost nothing. The
end-to-end tests need Postgres and are skipped without it. To include them, start
it and say where it is, using the password from your `.env`:

```
docker compose up -d --wait
$env:TEST_DATABASE_URL = "postgresql://assistant:change-me-local-only@localhost:5432/assistant"
pytest
```

They create a temporary database and drop it afterwards, so your data is not
touched. Redis is simulated in memory unless `TEST_REDIS_URL` names a real one,
as CI does.
