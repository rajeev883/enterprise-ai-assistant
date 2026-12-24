# UI

The screens of the assistant, in Streamlit. It holds no data and makes no decisions of
its own: it only calls the other services.

| Page | What it does |
|---|---|
| Chat | Answers questions from the documents, with their sources, or gives the agents a task and shows their steps and approvals |
| Your PDF | Takes a PDF of yours and answers questions about it. Only you can see it, for 24 hours |
| Tasks | Every earlier task, its result, and all that was recorded about it |
| Memory | What the assistant remembers about you, with a delete button for each item |
| Status | Which services run, requests to the AI models, success rate, speed, cost, who answered, and ratings. For admins only |
| Admin | Teams, keys, budgets, usage, live charts, and links to Grafana and the traces |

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
- **Without a login there is one user, `demo`.** The UI then only opens on the computer it
  runs on. The next section turns the login on.
- **The Admin page asks for `ADMIN_API_KEY`**, with or without a login.

## Turn on the login

People sign in with their Google account. It is free, and asks Google only for their name,
address and picture. In the [Google Cloud console](https://console.cloud.google.com/auth/clients):

1. Create a project if you have none, and answer the questions about the app. Choose
   **External** as the audience.
2. Under **Clients**, choose **Create client**, then **Web application**.
3. Under **Authorized redirect URIs**, add `http://localhost:8501/oauth2callback`. For a
   public site, add `https://your-domain/oauth2callback` too. Google refuses a bare IP
   address there.
4. Copy the client ID and the client secret. Google shows the secret only once.

Then fill in `.env`:

| Line | Value |
|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | The two values from Google |
| `AUTH_SECRET` | A long random value of at least 32 characters |
| `ADMIN_EMAILS` | Your own Google address |
| `ALLOWED_EMAILS` | Who else may sign in: addresses, domains, or `*` for anyone. Blank: nobody else |
| `PUBLIC_URL` | On a public site only: its address, such as `https://your-domain` |

Start the containers again with `docker compose --profile agents up -d --build --wait`. If
something is missing, the page says what. Open the site at exactly the address in
`PUBLIC_URL`: with `127.0.0.1` in place of `localhost`, the login doesn't work.

## Let guests try it

With `GUEST_QUESTIONS=5` in `.env`, the front page gets a **Try it** button. A guest needs no
account and can ask 5 questions a day, about the documents or an own PDF. The agents, tasks and memory stay for
people who sign in. All guests together get `GUEST_QUESTIONS_TOTAL` questions a day, 30 unless
you change it. A question takes two AI requests, and a free plan may allow only 100 a day.

A guest is recognised by the network address, which has limits: people in one office may
share an allowance, and somebody who changes networks gets a new one. The total holds in any
case.

The public site has a privacy page at `/privacy`, for guests and for Google's **Branding** page.
Its text is in `deploy/site/privacy.html`. Change it when you change what is stored or which AI
providers are used.

What was done as `demo` stays with `demo`. Each person starts with no tasks and no memory.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `RAG_URL` | `http://localhost:8001` | Document search |
| `AGENTS_URL` | `http://localhost:8002` | Agent service |
| `GATEWAY_ADMIN_URL` | `http://localhost:8000` | Gateway, for the Admin and Status pages |
| `GRAFANA_URL` | `http://localhost:3000` | Where the browser finds Grafana |
| `GRAFANA_INTERNAL_URL` | the same | Where the UI checks if Grafana runs |
| `JAEGER_URL`, `JAEGER_INTERNAL_URL` | `http://localhost:16686` | The same for Jaeger |
| `PROMETHEUS_INTERNAL_URL` | `http://localhost:9090` | Where the UI gets the numbers for the live charts |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | none | Where traces go. Without it, there are none |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | none | Turn on the login, as described above |
| `AUTH_SECRET` | none | Signs the login cookie and the tokens for the agent service |
| `ADMIN_EMAILS`, `ALLOWED_EMAILS` | none | Who sees the Admin page, and who else may sign in |
| `PUBLIC_URL` | `http://localhost:8501` | The address that people open |
| `GUEST_QUESTIONS` | `0` | Questions a day for each guest. 0 lets no guests in |
| `GUEST_QUESTIONS_TOTAL` | `30` | Questions a day for all guests together |
| `PERSON_QUESTIONS` | `100` | Questions a day for each person who signed in. 0 is no limit |
| `REDIS_URL` | `redis://localhost:6379/2` | Where guests' questions are counted |
| `OIDC_METADATA_URL` | Google's | Another OpenID Connect provider instead of Google |

## Files

| Path | Contents |
|---|---|
| `main.py` | The list of pages, once `login.py` lets the person in |
| `app/login.py` | Who is signed in, what they may see, and the token for the other services |
| `app/guests.py` | How much guests and signed-in people may ask |
| `app/guard.py`, `serve.py` | Limits each visitor's requests, open pages and files |
| `app/network.py` | Which network a visitor comes from |
| `app/start.py` | Writes Streamlit's login settings from the environment, then starts it |
| `app/services.py` | All calls to other services, and what to tell a person when one fails |
| `app/tracing.py` | Starts a trace for each question, task and decision |
| `app/text.py` | Makes text from models and documents safe to show |
| `app/chat.py`, `uploads.py`, `tasks.py`, `memory.py`, `admin.py` | The pages |
| `app/status.py` | The Status page |
| `app/details.py` | Under an answer: how it was made, and the thumbs |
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
python -m app.start
```

`tests/test_guests.py` needs an empty Redis database for some tests, named in `TEST_REDIS_URL`.

The tests run the pages without a browser, against faked services. `tests/test_e2e.py`
uses the real ones with a stand-in model, and only runs when `E2E` is set. The last CI
job shows how to set that up.
