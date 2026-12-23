# UI

The screens of the assistant, in Streamlit. It holds no data and makes no decisions of
its own: it only calls the other services.

| Page | What it does |
|---|---|
| Chat | Answers questions from the documents, with their sources, or gives the agents a task and shows their steps and approvals |
| Tasks | Every earlier task, its result, and all that was recorded about it |
| Memory | What the assistant remembers about you, with a delete button for each item |
| Admin | Teams, keys, budgets, usage, and a link to Grafana |

![Approval card](../docs/images/ui-approval.png)

## Run it

It starts with every Compose profile. With everything:

```
docker compose --profile agents up -d --build --wait
```

Open <http://localhost:8501>. If a page needs a service that isn't running, it says so
and shows the command that starts it. The UI uses about 160 MB of memory.

## Good to know

- **Questions stand alone.** The document search doesn't see earlier questions, so "and
  for flights?" won't work.
- **The chat is lost when you reload the page.** Tasks aren't: they are on the Tasks
  page, along with any approval that still waits.
- **There is no login yet.** Everyone is the user `demo`, so the UI must stay on your own
  computer. The Admin page asks for `ADMIN_API_KEY`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `RAG_URL` | `http://localhost:8001` | Document search |
| `AGENTS_URL` | `http://localhost:8002` | Agent service |
| `GATEWAY_ADMIN_URL` | `http://localhost:8000` | Gateway, for the Admin page only |
| `GRAFANA_URL` | `http://localhost:3000` | Where the browser finds Grafana |
| `GRAFANA_INTERNAL_URL` | the same | Where the UI checks if Grafana runs |
| `JAEGER_URL`, `JAEGER_INTERNAL_URL` | `http://localhost:16686` | The same for Jaeger |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | none | Where traces go. Without it, there are none |
| `UI_USER_ID` | `demo` | The user whose tasks and memory are shown |

## Files

| Path | Contents |
|---|---|
| `main.py` | The list of pages |
| `app/services.py` | All calls to other services, and what to tell a person when one fails |
| `app/tracing.py` | Starts a trace for each question, task and decision |
| `app/text.py` | Makes text from models and documents safe to show |
| `app/chat.py`, `tasks.py`, `memory.py`, `admin.py` | The pages |
| `app/run_view.py`, `steps.py`, `approval_card.py` | One task: progress, steps, approval |

The reasoning is in [docs/ui-design.md](../docs/ui-design.md).

## Development

```
cd ui
python -m venv .venv
.venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check . && mypy
streamlit run main.py
```

The tests run the pages without a browser, against faked services. `tests/test_e2e.py`
uses the real ones with a stand-in model, and only runs when `E2E` is set. The last CI
job shows how to set that up.
