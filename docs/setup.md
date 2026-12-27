# Run it yourself

You need Docker Desktop and 8 GB of memory. The commands work in PowerShell, macOS and
Linux. The first builds take longest: document search alone downloads about 1 GB.

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
cp .env.example .env
```

Open `.env` and set:

- the key of at least one model provider. Gemini, Groq, Cloudflare and OpenRouter have
  free tiers, and each one you set backs up the others. `.env` says where to get them.
- `ADMIN_API_KEY`, to a long random value you make up

Then start Postgres, Redis and the gateway:

```
docker compose --profile gateway up -d --build --wait
```

Check it at <http://localhost:8000/health>. `configured_providers` should list
the provider whose key you set.

## Create a team and its key

Every request needs a team's API key. Open the UI at <http://localhost:8501> and go
to **Admin**:

1. Enter your `ADMIN_API_KEY`.
2. Give your team a name and a monthly budget, then click **Create the team and a key**.
3. Copy the `GATEWAY_API_KEY=...` line it shows into `.env`. The key is shown only once.

The same is possible without the UI, through the `/admin` endpoints at
<http://localhost:8000/docs>.

## Send a request

In PowerShell (on macOS and Linux, use `export GATEWAY_API_KEY=gw_...`):

```
$env:GATEWAY_API_KEY = "gw_..."
pip install openai
python gateway/examples/chat.py "Explain what an LLM gateway does" cheap
```

## Ask your documents

With the key in `.env`, start the RAG service and index the example documents:

```
docker compose --profile rag up -d --build --wait
docker compose exec rag python -m eval.fetch_corpus
```

Ask questions on the UI's **Chat** page, <http://localhost:8501>.
[More about the RAG service](../rag/README.md).

## Give the agents a task

```
docker compose --profile agents up -d --build --wait
```

On the **Chat** page, choose **Give the agents a task** and send "Tell the person
who opened ticket 1002 by email what they have to do". The agents look it up, write the email
and wait for your approval. [The same through the API](../agents/README.md#run-it).

## Turn on the login

Without a login, there is one user and the UI opens on your own computer only. To let others
sign in with their Google account, follow [the steps for the UI](../ui/README.md#turn-on-the-login).

## Put it online

[One script](../deploy/README.md) sets up a server with HTTPS and the login.

## After a change

After changing `.env`, run the `docker compose` command again. After changing
`gateway/config/models.yaml`, run `docker compose restart gateway`.

## With a local model instead of a key

This needs up to 3 GB more memory. The Ollama image takes about 9 GB of disk and
the model another 1.3 GB, so use a hosted key if space is tight.

```
docker compose --profile gateway --profile ollama up -d --build --wait
docker compose exec ollama ollama pull llama3.2:1b
python gateway/examples/chat.py "Say hello" local
```

## Dashboards and traces

```
docker compose --profile agents --profile observability up -d --build --wait
```

- <http://localhost:3000> has four dashboards: the gateway, document search, the agents,
  and cost against budget.
- <http://localhost:16686> shows each request as one trace, from the UI through the
  agents and document search to the provider that answered. Choose the service `ui`.

Neither needs a login. They use about 400 MB more memory.
[More about them](../observability/README.md).

## Stopping

```
docker compose --profile agents --profile ollama --profile observability down
```

Your data stays in Docker volumes. Adding `-v` deletes it.
