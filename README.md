# Enterprise AI assistant

An internal AI assistant for a company, built in three layers: an LLM gateway, a
retrieval (RAG) service that answers from company documents with citations, and
an agent system that asks a human before doing anything risky.

| Layer | Status |
|---|---|
| [LLM gateway](gateway/) | In progress: OpenAI-compatible endpoint, three provider adapters, streaming, model aliases, retries, failover and a circuit breaker |
| [RAG service](rag/) | Not started |
| [Agent service](agents/) | Not started |
| [UI](ui/) | Not started |

## Quick start

You need Docker Desktop. The commands work in PowerShell, macOS and Linux.

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
cp .env.example .env
```

Open `.env` and set at least one of `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or
`GEMINI_API_KEY`. Then start Postgres, Redis and the gateway:

```
docker compose --profile gateway up -d --build --wait
```

Check it at <http://localhost:8000/health>. `configured_providers` should list
the provider whose key you set. You can send a request from the browser at
<http://localhost:8000/docs>, or use the official OpenAI SDK:

```
pip install openai
python gateway/examples/chat.py "Explain what an LLM gateway does" cheap
```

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

### Stopping

```
docker compose --profile gateway --profile ollama down
```

Your data stays in Docker volumes. Adding `-v` deletes it.

## Using the gateway

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible chat, with or without `stream` |
| `GET /v1/models` | The aliases you can ask for |
| `GET /health` | Liveness, and which providers have credentials |

Callers ask for an alias (`smart`, `cheap` or `local`), never a provider's model.
[`gateway/config/models.yaml`](gateway/config/models.yaml) maps each alias to an
ordered list of provider and model pairs. The gateway tries them in order and
leaves out providers that have no key.

### When a provider fails

| What happens | What the gateway does |
|---|---|
| Timeout, connection error or 5xx | Retries with a random, growing delay, then moves to the next provider |
| Bad key, unknown model or rate limit | Moves to the next provider without a retry |
| The request itself is invalid (400) | Returns the error, because every provider would refuse it |
| 5 failures in a row | Skips that provider for 30 seconds, then sends one test request |
| Failure after the answer has started | Sends an error event in the stream |

The numbers are in the `routing` section of the same file. Every answer carries
an `x-gateway-provider` header, and `x-gateway-fallback: true` if the first
choice didn't serve it.

To see it work, set keys for two providers, then break the first key in `.env`
and rerun the `docker compose` command from the quick start. The example script
still gets an answer and prints which model gave it.

**Current limits.** The gateway has no authentication yet, so Docker Compose
publishes it on `127.0.0.1` only. Tool calling, images and `response_format` get a 400 instead of being
ignored.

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

The tests use fake providers, so they need no keys and cost nothing. They
also use an in-memory Redis unless `TEST_REDIS_URL` names a real one, as CI does.
