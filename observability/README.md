# Observability

Grafana shows how the system is doing. Jaeger shows what happened in one request.

```
docker compose --profile agents --profile observability up -d --build --wait
```

Use `gateway` or `rag` instead of `agents` if that is all you run. Prometheus, Grafana
and Jaeger together used about 400 MB of memory in our test, and can use up to 1 GB.
Without the `observability` profile everything else works the same.

## Dashboards

Open <http://localhost:3000>. No login is needed. **Dashboards**, at the top left of each
one, leads to the others.

| Dashboard | Answers |
|---|---|
| LLM gateway | Is it fast and healthy? Which provider answers, and is a backup in use? |
| Document search | How often is there an answer? Which stage takes the time? How many sentences did the check remove? |
| Agent runs | How many runs succeed, how many steps do they need, and how often do they stop for a person? |
| Cost and budgets | What has each team spent this month and today, and who is close to the limit? |

To change one, sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env` (`admin` if
unset). To keep the change, export the dashboard as JSON over its file in
`grafana/dashboards/`.

Local models are free, so they show as $0.

## Traces

Open <http://localhost:16686>, choose the service `ui` and click **Find Traces**. Each
trace is one thing that a person did:

| Name | Shows |
|---|---|
| `question` | The search, the answer and the check of its sentences |
| `task` | The whole run: each agent, each tool, the wait for your approval, and what came after |
| `decision` | The click on an approval card. What it started is in the trace of the `task` |

![A task as one trace, from the UI to the model](../docs/images/trace.png)

*With a stand-in for the model, which takes 0.8 seconds for each reply.*

Below each call to the gateway is one line per provider that it tried. A failed one is
red, and the one after it is the backup. Click a line for its tokens, cost and team.

Traces hold names, numbers, times and error messages, but no questions, prompts or
answers. Jaeger keeps the latest 2,000 in memory, so a restart deletes them.

## Logs

The gateway, document search and the agents write one JSON object per line. A line that
belongs to a trace has its `trace_id`. To see what a request logged, copy the id from
Jaeger:

```
docker compose logs | Select-String 37118f5e
```

(On macOS and Linux, use `grep` instead of `Select-String`.)

## Raw metrics

| Service | Address |
|---|---|
| Gateway | <http://localhost:8000/metrics> |
| Document search | <http://localhost:8001/metrics> |
| Agents, decisions of people | <http://localhost:8002/metrics> |
| Agents, everything else | `agents-worker:9100/metrics`, inside Docker only |

They include team names and spend, so a public deployment must not expose them, nor
Grafana and Jaeger.

The reasoning behind all this is in
[docs/observability-design.md](../docs/observability-design.md).
