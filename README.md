# Enterprise AI assistant

An internal AI assistant for a company, built in three layers: an LLM gateway, a
retrieval (RAG) service that answers from company documents with citations, and
an agent system that asks a human before doing anything risky.

| Layer | Status |
|---|---|
| [LLM gateway](gateway/) | Working: OpenAI-compatible endpoint, three provider adapters, streaming, model aliases, failover, circuit breaker, team keys, budgets, rate limits, usage logs and a dashboard |
| [RAG service](rag/) | Working: Markdown, HTML and PDF ingestion, hybrid search with reranking, answers with checked citations, and an eval |
| [Agent service](agents/) | Working: a supervisor with research, writing, review and action agents, approval before anything risky, memory, background runs and an audit trail that can be replayed |
| [UI](ui/) | Working: chat with live answers and sources, the agents' steps, approvals, memory and administration, with an optional Google login |
| [Observability](observability/) | Working: one trace per request across all services, four Grafana dashboards, and JSON logs that carry the trace's id |
| [Deployment](deploy/) | Ready: one script sets up a server with HTTPS |

![The agents have written an email and wait for approval](docs/images/ui-approval.png)

*The approval card, with a stand-in for the model.*

![One task as a trace, from the UI through the agents to the model](docs/images/trace.png)

*What happened in that task, and how long each step took. [More](observability/README.md).*

## Agent results

12 tasks, with a small local model (`qwen3:4b-instruct`), so mostly a test of the method:

| System | Tasks done | Model calls | Tokens | Time | Cost per task |
|---|---|---|---|---|---|
| Team of agents | 6 of 12 | 10.5 | 8,601 | 207 s | $0.0031 |
| Single agent | 4 of 12 | 2.0 | 2,183 | 23 s | $0.0008 |

[What each got wrong, and how it was measured](docs/agents-eval.md)

## Gateway results

| Test, at 50 requests a second | Success rate | Overhead p50 | Overhead p95 | Overhead p99 |
|---|---|---|---|---|
| Steady load | 100% of 3,001 | 5.3 ms | 8.0 ms | 10.6 ms |
| Main provider killed mid-test | 100% of 3,001 | 5.2 ms | 8.2 ms | 11.7 ms |

Overhead is the time the gateway adds to a provider's own response time. The
providers were mocks that answer in 200 ms. Total latency was 208 ms at p50,
211 ms at p95 and 214 ms at p99 under steady load. [How it was measured, and how
to run it yourself](loadtests/README.md).

![Dashboard while the main provider is killed: traffic moves to the backup](docs/images/gateway-dashboard.png)

## RAG results

How often the right passage is in the top 5, on 42 questions about 189 documents:

| Search | Recall@5 | MRR@10 |
|---|---|---|
| Dense only | 0.690 | 0.499 |
| BM25 only | 0.548 | 0.382 |
| Hybrid | 0.762 | 0.481 |
| **Hybrid + rerank** | **0.810** | **0.662** |

[Method, chunking comparison and what it still misses](docs/rag-eval.md).

## Quick start

You need Docker Desktop. The commands work in PowerShell, macOS and Linux.

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
cp .env.example .env
```

Open `.env` and set:

- at least one of `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` or
  `GROQ_API_KEY`. Gemini and Groq have free tiers, and with both set each backs up
  the other.
- `ADMIN_API_KEY`, to a long random value you make up

Then start Postgres, Redis and the gateway:

```
docker compose --profile gateway up -d --build --wait
```

Check it at <http://localhost:8000/health>. `configured_providers` should list
the provider whose key you set.

### Create a team and its key

Every request needs a team's API key. Open the UI at <http://localhost:8501> and go
to **Admin**:

1. Enter your `ADMIN_API_KEY`.
2. Give your team a name and a monthly budget, then click **Create the team and a key**.
3. Copy the `GATEWAY_API_KEY=...` line it shows into `.env`. The key is shown only once.

The same is possible without the UI, through the `/admin` endpoints at
<http://localhost:8000/docs>.

### Send a request

In PowerShell (on macOS and Linux, use `export GATEWAY_API_KEY=gw_...`):

```
$env:GATEWAY_API_KEY = "gw_..."
pip install openai
python gateway/examples/chat.py "Explain what an LLM gateway does" cheap
```

### Ask your documents

With the key in `.env`, start the RAG service and index the example documents:

```
docker compose --profile rag up -d --build --wait
docker compose exec rag python -m eval.fetch_corpus
```

Ask questions on the UI's **Chat** page, <http://localhost:8501>.
[More about the RAG service](rag/README.md).

### Give the agents a task

```
docker compose --profile agents up -d --build --wait
```

On the **Chat** page, choose **Give the agents a task** and send "Read ticket 1001 and
send Dana a reply with the hotel price limit". The agents look it up, write the email
and wait for your approval. [The same through the API](agents/README.md#run-it).

### Turn on the login

Without a login, there is one user and the UI opens on your own computer only. To let others
sign in with their Google account, follow [the steps for the UI](ui/README.md#turn-on-the-login).

### Put it online

[One script](deploy/README.md) sets up a server with HTTPS and the login.

### After a change

After changing `.env`, run the `docker compose` command again. After changing
`gateway/config/models.yaml`, run `docker compose restart gateway`.

### With a local model instead of a key

This needs up to 3 GB more memory. The Ollama image takes about 9 GB of disk and
the model another 1.3 GB, so use a hosted key if space is tight.

```
docker compose --profile gateway --profile ollama up -d --build --wait
docker compose exec ollama ollama pull llama3.2:1b
python gateway/examples/chat.py "Say hello" local
```

### Dashboards and traces

```
docker compose --profile agents --profile observability up -d --build --wait
```

- <http://localhost:3000> has four dashboards: the gateway, document search, the agents,
  and cost against budget.
- <http://localhost:16686> shows each request as one trace, from the UI through the
  agents and document search to the provider that answered. Choose the service `ui`.

Neither needs a login. They use about 400 MB more memory.
[More about them](observability/README.md).

### Stopping

```
docker compose --profile agents --profile ollama --profile observability down
```

Your data stays in Docker volumes. Adding `-v` deletes it.

## Using the gateway

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible chat, with or without `stream` |
| `GET /v1/models` | The aliases you can ask for |
| `GET /health` | Liveness, and which providers have credentials. Needs no key |
| `GET /metrics` | Prometheus metrics. Needs no key, so don't expose it publicly |
| `GET /admin/teams` | Every team with its budget, limits and working keys |
| `POST /admin/teams` | Create a team with a budget and rate limits |
| `PATCH /admin/teams/{id}` | Change a team's budget or limits |
| `POST /admin/teams/{id}/keys` | Create an API key for a team |
| `DELETE /admin/keys/{id}` | Revoke a key |
| `GET /admin/usage` | Each team's spend and traffic this month |

The `/v1` endpoints take a team's key as `Authorization: Bearer gw_...`. The
`/admin` endpoints take `X-Admin-Key`.

Callers ask for an alias (`smart`, `cheap` or `local`), never a provider's model.
[`gateway/config/models.yaml`](gateway/config/models.yaml) maps each alias to an
ordered list of provider and model pairs. The gateway tries them in order and
leaves out providers that have no key.

### Budgets and rate limits

| Limit | Response when reached |
|---|---|
| Monthly budget in USD, reset on the 1st (UTC) | 402 `budget_exceeded` |
| Requests per minute (60 unless set) | 429 `rate_limit_exceeded`, with `Retry-After` |
| Tokens per minute (100,000 unless set) | 429 `rate_limit_exceeded`, with `Retry-After` |

Costs come from `prices_per_1m_usd` in `models.yaml`. Update it when a provider
changes its prices, then restart the gateway.

### When a provider fails

| What happens | What the gateway does |
|---|---|
| Timeout, connection error or 5xx | Retries with a random, growing delay, then moves to the next provider |
| Bad key, no credit, unknown model or rate limit | Moves to the next provider without a retry |
| The request itself is invalid (400) | Returns the error, because every provider would refuse it |
| 5 failures in a row | Skips that provider for 30 seconds, then sends one test request |
| Failure after the answer has started | Sends an error event in the stream |

The numbers are in the `routing` section of the same file. Every answer carries
an `x-gateway-provider` header, and `x-gateway-fallback: true` if the first
choice didn't serve it.

To see it work, set keys for two providers, then break the first key in `.env`
and rerun the `docker compose` command from the quick start. The example script
still gets an answer and prints which model gave it.

**Current limits.** Docker Compose publishes the gateway on `127.0.0.1` only, also on a
public server, where only the UI is open to the internet. Images, `response_format` and
forcing a tool with `tool_choice` get a 400 instead of being ignored.

The reasoning behind the design is in [docs/gateway-design.md](docs/gateway-design.md).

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
