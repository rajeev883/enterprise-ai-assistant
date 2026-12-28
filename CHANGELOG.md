# Changelog

## Unreleased

### Added

- Repository layout, and Docker Compose with Postgres and Redis. The gateway and
  Ollama sit behind profiles so the stack fits an 8 GB machine.
- Gateway requirements 1 to 3: `POST /v1/chat/completions`, `GET /v1/models` and
  `GET /health`; OpenAI, Anthropic and Ollama adapters with streaming; and model
  aliases in `gateway/config/models.yaml`. Gemini works through the OpenAI adapter.
- Gateway requirements 7 to 9: retries with backoff and jitter, failover along an
  alias's chain, a circuit breaker per provider kept in Redis, and failover for
  streams only before the first token. Responses carry an `x-gateway-fallback` header.
- Gateway requirements 4 to 6, 10 and 11: team API keys stored as hashes, monthly
  budgets, per-team request and token rate limits, a usage log with cost and
  latency, and admin endpoints. **The `/v1` endpoints now need a team's key.**
- Prometheus metrics at `/metrics`, a Grafana dashboard, and a k6 load test that
  can kill the main provider mid-run. Results are in `loadtests/README.md`.
- Groq as a provider, through the OpenAI adapter. With free Gemini and Groq keys,
  Gemini comes first for `smart` and Groq for `cheap`, and each backs up the other.
- Tool calling in the gateway, for all providers and for streams. Aliases skip
  models that can't use tools. Answers carry their cost in `x-gateway-cost-usd`.
- The agent service: a supervisor with research, writing, review and action agents,
  built as a LangGraph graph on a hand-written agent loop. Emails and ticket changes
  wait for a person, and runs resume from their last checkpoint. It has memory, a
  Celery worker, an audit trail that can be replayed, and an eval against a single
  agent on 12 tasks, with results in `docs/agents-eval.md`.
- The UI, in Streamlit: a chat that shows answers as they are written and the sources
  behind them, the agents' steps, approval cards, a memory page, and an admin page for
  teams, keys and budgets. It starts with every Compose profile, on port 8501.
- For the UI: `POST /ask/stream` in the RAG service, `GET /runs` and `DELETE /memory/...`
  in the agent service, and `GET /admin/teams` in the gateway.
- An end-to-end test in CI that goes through the UI from a question to a sent email.
- Tracing with OpenTelemetry. A question or a task is one trace from the UI to the
  provider that answered, also when it waits for an approval in between. Jaeger shows
  the traces, in the `observability` profile.
- Grafana dashboards for document search, agent runs, and cost against budget, and the
  metrics behind them. The agents had no metrics before.
- A login with Google, for a public site. `ADMIN_EMAILS` and `ALLOWED_EMAILS` say who gets
  in, and only admins see the Admin page. Each person has their own tasks, approvals and
  memory. Without the login, the UI only opens on the computer it runs on.
- A guest demo for the public site: with `GUEST_QUESTIONS` set, anyone can ask the documents a
  few questions a day without an account. There is a limit for each guest and one for all
  together. Guests' questions go only to AI providers that don't train on them.
- A privacy page at `/privacy` on the public site.
- People can upload their own PDF on the **Your PDF** page and ask about it. It is kept apart
  from the shared documents, visible to its owner only, and deleted after 24 hours. There are
  limits on its size, on files, and on uploads and questions a day.
- The gateway aliases `private-smart` and `private-cheap`, which use only providers that don't
  train on what they get.
- "How this answer was made" under each answer: the passages found, the models asked, the time
  and the cost. `POST /ask` returns this as `details`, and streams from the gateway carry their
  cost in the usage chunk.
- Thumbs up or down for answers, kept for 90 days without a name.
- A status page for admins, also on the public site: requests, success rate, speed, cost, which
  provider answered, and the ratings. The gateway serves the numbers at `GET /status`.
- Example questions stay under the latest answer, and one of them isn't in the documents.
- Deployment to a public server: `deploy/setup.sh` installs and updates everything on one
  Ubuntu machine, with HTTPS through Caddy. The guide in `deploy/README.md` uses AWS,
  where `deploy/aws.sh` creates, stops and starts the server.
- A README for the front page with the architecture, all results and the design decisions, a
  script for the demo video in `docs/demo-script.md`, and a README for the gateway.
- A demo video of 86 seconds with captions, linked at the top of the README.
- **The agent service no longer reads `X-User-Id`.** With `AUTH_SECRET` set it needs a
  signed token from the UI, and without it everyone is the user `demo`.
- CI that runs ruff, mypy and the tests.
- RAG service (spec Section 5): `POST /ingest`, `POST /ask` and `GET /sources/{id}`.
  It reads Markdown, HTML and PDF, searches with ChromaDB and BM25, reranks, and
  removes answer sentences that their cited passage doesn't support.
- RAG eval: 50 questions on 189 public GitLab handbook documents, with results in
  `docs/rag-eval.md`. The answer eval can stop at a rate limit and carry on later.
- Saved answers in the gateway. An identical request within an hour gets the first answer again,
  also as a stream, for $0 and without a provider. It covers `smart`, `cheap` and `local` at
  temperature 0 without tools. The private aliases, the agents' own steps and the evals never
  use it. `CACHE_TTL_SECONDS=0` turns it off, and `Cache-Control: no-store` does so for one
  request. The answer details in the chat and the privacy page mention it.

### Changed

- The README starts with how to try the live site and where to look in the code. The setup
  steps moved to `docs/setup.md`.
- The Chat page has a menu with 10 questions and one with 5 tasks, all from the tests that came
  out right. The Admin page has live charts, and links to Grafana and the traces that work
  through SSH. The example cards, the front page and the demo script use tested examples too.
- A new look for all pages: a front page with an example, light and dark colours, marked source
  numbers in answers, and a list of tasks with their status. It fits phones better.
- Both evals have results with a hosted model, gpt-oss-120b. Document search answered 32 of 42
  questions correctly. A single agent did 12 of 12 tasks and the team of agents 7.
- Amazon Bedrock as a provider, with gpt-oss-120b and gpt-oss-20b in Mumbai. With its key set it
  answers first, and the free plans back it up. `deploy/aws.sh bedrock-key` makes the key and
  saves it on the server. The privacy page names it.
- The gateway, document search and the agents write their logs as JSON, with the id of
  the trace that a line belongs to.
- `GET /memory` returns each note with its id, so that it can be deleted.
- Five more providers through the OpenAI adapter: Cloudflare Workers AI and OpenRouter,
  which have free tiers, NVIDIA, which is free for testing only, and Cerebras and
  Mistral, which need a payment method. Each is off until its key is set.
- `deploy/setup.sh` no longer prints the Admin key at the end of each run, but says how to see
  it. Its output is easily passed on when asking for help.

- Protection of the public site after a security check. One visitor can no longer fill the UI's
  memory with files or open pages, a person has a daily share of questions and tasks, and a guest
  gets no new PDF uploads by reloading. The browser loads nothing from other sites. ChromaDB is
  cut off from the internet, containers run with fewer rights, and the gateway doesn't get
  secrets that it doesn't need. A weekly check looks for libraries with known holes. What
  was checked and what is left is in `docs/security.md`.

### Fixed

- Complete answers no longer end with "Part of the question isn't covered". The model often
  added that it found nothing, and the code believed it. Now it has to name what is missing.
- A text made of thousands of brackets or spaces could keep the UI busy for minutes for everyone.
- An error of an AI provider was shown to visitors as it came, which could name the account.
- A task with a zero byte or a huge ticket number ended in an error of the database.
- Ten Python packages (22 MB) that had got into the repository by mistake are removed.
- The agents' eval counted "I couldn’t find it" as a failure because of the curly apostrophe.
- OpenRouter answered with 429 whenever its free Gemma was busy. It now starts with
  Intellect-4 and tries two other free models within the same request.
- A provider that doesn't answer holds a question for 30 seconds, not 4 minutes. The
  gateway moves to the next provider after a timeout instead of trying again, and
  each provider in `models.yaml` can have its own `timeout_seconds`. After 75 seconds
  it starts no further provider.
- The gateway's overhead no longer includes the delays between retries.
- A busy computer no longer makes Docker call a working service unhealthy and refuse
  to start the agents. Health checks get 15 seconds instead of 3 to 5, and document
  search gets 5 minutes to load its models.
- Citations that Groq's gpt-oss models write as 【1】 are read as [1]. Document search
  removed those sentences and said it found nothing, and the agents lost their sources.
- The gateway no longer slows to a crawl near 100 requests a second, and allows
  1,000 provider calls at once instead of 100.
- An Anthropic account without credit now fails over to the next provider. Its 400
  used to be returned to the caller.
- A burst of requests no longer skips rate limits by using up the Redis connections.
