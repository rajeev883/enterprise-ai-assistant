# Agent service

Takes a request such as "Read ticket 1001 and send Dana a reply that explains the
hotel rule", works through it in steps, and asks a person before it does anything
that can't be undone.

```
                 +-> researcher (document search, tickets) --+
                 |                                           |
request -> supervisor <--------------------------------------+
                 |                                           |
                 +-> writer -> reviewer ---------------------+
                 |     ^          | problems                 |
                 |     +----------+                          |
                 |                                           |
                 +-> actor -> your approval -> email, ticket +
                 |
                 +-> answer
```

| Agent | Job | Tools |
|---|---|---|
| Supervisor | Plans, and hands each step to a worker | none, it only chooses who is next |
| Researcher | Finds facts | `rag_search`, `ticket_lookup` |
| Writer | Drafts the email | `draft_email`, `style_lookup` |
| Reviewer | Checks the draft against the facts, fixed rules and tone | `rag_search`, `policy_check` |
| Actor | Prepares one action | `send_email`, `create_ticket`, `update_record` |

The actor's tools are high risk: they never run without an approval. Email and
tickets are mocks. Emails land in the `outbox` table, and three example tickets
(1001 to 1003) are there to try.

## Run it

Set up document search first, as in its [README](../rag/README.md#run-it). Then:

```
docker compose --profile agents up -d --build --wait
```

Open <http://localhost:8002/docs>:

1. Open `POST /runs`, click **Try it out** and send
   `{"message": "Read ticket 1001 and send Dana a short reply with the hotel price limit"}`.
   Copy the `id` from the reply.
2. Open `GET /runs/{run_id}` and send that id. `steps` grows while the agents work.
   When `status` is `waiting`, they need you.
3. Open `GET /approvals` to see the email they want to send. Copy its `id`.
4. Open `POST /approvals/{approval_id}` and send `{"decision": "approve"}`. To change
   the email first, send `{"decision": "edit", "args": {"body": "..."}}`. To stop it,
   send `{"decision": "reject", "note": "why"}`.
5. Look at the run again. `status` becomes `completed`.

A request like this makes about ten model calls. Free plans allow about ten a minute, so
a run may pause until it may go on.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /runs` | Start a run. Returns its id at once |
| `GET /runs` | Your latest runs |
| `GET /runs/{id}` | Status, every step so far, result and cost |
| `GET /approvals` | What is waiting for you |
| `POST /approvals/{id}` | Approve, edit or reject |
| `GET /memory` | What the assistant remembers about you |
| `DELETE /memory/preferences/{key}`, `DELETE /memory/notes/{id}` | Make it forget one thing |
| `GET /health` | Liveness |

With `AUTH_SECRET` set, every endpoint but `/health` and `/metrics` needs a token from the UI,
as `Authorization: Bearer ...`. The UI signs one for the person who is logged in. Without
`AUTH_SECRET`, everyone is the user `demo`, so the service must stay on your own computer.

| Run status | Meaning |
|---|---|
| `queued`, `running` | Being worked on |
| `waiting` | Needs a decision from you |
| `completed` | Done |
| `rejected` | You said no, and the action was not done |
| `stopped` | It reached a limit on turns, tool calls or tokens |
| `failed` | Something it needs is down or out of quota. The worker tries again up to three times, from where it stopped |

`cost_usd` covers the agents' own model calls. Document search pays for its calls
itself. The gateway's usage summary shows both together.

## Look at a run again

Every model call, tool call and decision is stored. This prints them, then runs the
whole thing again from the record, without calling a model or a tool, and checks that
the same result comes out:

```
docker compose exec agents python -m app.replay <run id>
```

## Compare with a single agent

```
docker compose exec agents-worker python -m eval.run
```

It gives 12 tasks to the team and to a single agent that has the same tools, and
checks what each did. Nothing is really sent. It needs more calls than a free plan
allows in a day, so if it stops, run it again the next day and it carries on.
[Results](../docs/agents-eval.md).

## Settings

All are environment variables. `AGENT_MODEL`, `ALLOWED_RECIPIENTS` and `AGENT_WORKERS`
can be set in `.env`.

| Variable | Default | Meaning |
|---|---|---|
| `AGENT_MODEL` | `smart` | The gateway alias that all agents use |
| `ALLOWED_RECIPIENTS` | `example.com` | Addresses and domains that may get email |
| `AUTH_SECRET` | none | The same value as in the UI, at least 32 characters |
| `AGENT_WORKERS` | `1` | Runs worked on at the same time |
| `MAX_SUPERVISOR_TURNS` | `8` | Then the run stops |
| `MAX_TOOL_CALLS` | `20` | Then the run stops |
| `MAX_RUN_TOKENS` | `60000` | Then the run stops |
| `PATIENCE_SECONDS` | `180` | How long one call waits for a rate limit |

## Files

| Path | Contents |
|---|---|
| `app/loop.py` | The hand-written agent loop that every agent runs in |
| `app/graph.py` | The supervisor and workers as a LangGraph graph |
| `app/prompts.py` | What each agent is told |
| `app/run.py` | The one way to a model or a tool: limits, audit, risk check |
| `app/tools/` | The tools, with typed inputs |
| `app/auth.py` | Checks the token that says who is asking |
| `app/approvals.py` | Approve, edit or reject, exactly once |
| `app/memory.py` | Preferences in Postgres, notes in ChromaDB |
| `app/services.py` | Starts and resumes runs |
| `app/worker.py`, `app/main.py` | The Celery worker and the API |
| `app/tracing.py`, `app/telemetry.py` | Traces, logs and metrics |
| `app/replay.py` | Runs a run again from its audit trail |
| `eval/` | Tasks, the single agent and the comparison |

The reasoning is in [docs/agents-design.md](../docs/agents-design.md).

## Development

```
cd agents
python -m venv .venv
.venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check . && mypy
```

The tests use a scripted model and need no keys. Those for whole runs need Postgres
and are skipped unless `TEST_DATABASE_URL` is set, as described in the [gateway's README](../gateway/README.md#development).
On Windows, run them in Docker or WSL: the Postgres driver doesn't work with Windows'
default event loop.
