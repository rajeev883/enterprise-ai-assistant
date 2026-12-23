# RAG service

Answers questions from company documents and cites the passage behind each
sentence. If the documents don't have the answer, it says so.

```
question -> dense search (ChromaDB) --+
                                      +-> rank fusion -> reranker -> best 8 passages
question -> keyword search (BM25) ----+                                    |
                                                                           v
                 answer <- unsupported sentences removed <- check <- LLM draft
```

The embedding model and the reranker run locally on the CPU. The draft and the
check go through the [LLM gateway](../gateway/).

## Run it

Set up the gateway and create a team key first, as in the
[main README](../README.md#quick-start). Put the key in `.env` as
`GATEWAY_API_KEY`, then:

```
docker compose --profile rag up -d --build --wait
```

The first build downloads about 1 GB. Then download the example documents, 189
pages of GitLab's public handbook, and index them:

```
docker compose exec rag python -m eval.fetch_corpus
```

Ask something at <http://localhost:8001/docs>: open `POST /ask`, click **Try it
out** and send `{"question": "How much can I spend per night on a hotel?"}`. Each
citation in the reply has a `link`. Open it after `http://localhost:8001` to see
the full passage.

To see what each search method finds, without using an LLM:

```
docker compose exec rag python -m eval.search "How much can I spend on a hotel?"
```

## Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /ingest` | Add or update Markdown, HTML and PDF files. The file name identifies the document |
| `POST /ask` | Question in, checked answer with citations out |
| `POST /ask/stream` | The same, as it is written: one JSON object per line, first the unchecked draft in pieces, then the checked answer or an error |
| `PUT /ratings/{answer id}`, `DELETE ...` | Rate an answer as helpful or not, or take that back |
| `GET /ratings` | How many of each, and the latest unhelpful answers |
| `GET /sources/{id}` | The full passage behind a citation |
| `GET /uploads` | A person's own PDFs, and what they may still do today |
| `POST /uploads` | Add an own PDF. The body is the file, and its name is in the `X-File-Name` header |
| `DELETE /uploads/{id}` | Delete an own PDF at once |
| `POST /uploads/{id}/ask/stream` | Ask about one own PDF, with the same reply as `/ask/stream` |
| `GET /health` | Liveness, and how many passages are indexed |
| `GET /metrics` | Prometheus metrics: the time each stage takes, and answers by confidence |

`confidence` in an answer is `high` if every sentence passed the check, `low` if
some were removed or part of the question isn't covered, and `none` if the
documents don't have the answer.

`details` says how the answer was made: the passages found, and each model call with its
provider, time and cost. Ratings are deleted after 90 days.

The `/uploads` endpoints need a token from the UI that says who is asking, if `AUTH_SECRET` is
set. Without it, everybody is the user `demo`.

## Limits on own PDFs

They are in `Limits` in `app/uploads.py`. Days start at midnight UTC.

| | Signed in | Guest |
|---|---|---|
| Size | 5 MB, 50 pages | the same |
| PDFs at the same time | 3 | 1 |
| Uploads a day | 5, and 30 for everyone | 5, and 15 for all guests |
| Questions a day | 10, and 40 for everyone | 10, and 20 for all guests |
| Kept for | 24 hours | the same |

In the UI, a guest's questions also count towards `GUEST_QUESTIONS`.

## Measure it

```
docker compose exec rag python -m eval.run retrieval
docker compose exec rag python -m eval.run answers
```

The first compares the search methods and calls no LLM. The second asks all 50
questions, using up to three LLM calls each. It waits when a rate limit is
reached. If a daily limit stops it, run it again the next day and it carries on
where it stopped. [Results and method](../docs/rag-eval.md).

## Files

| Path | Contents |
|---|---|
| `app/loaders.py` | Reads Markdown, HTML and PDF |
| `app/chunking.py` | Splits documents into passages |
| `app/ingest.py` | Skips unchanged documents, embeds and indexes the rest |
| `app/store.py` | The ChromaDB and BM25 indexes |
| `app/retrieval.py` | Search, rank fusion and reranking |
| `app/uploads.py` | People's own PDFs: storage, search and limits |
| `app/read_pdf.py` | Reads an uploaded PDF in a separate process with little memory and time |
| `app/auth.py` | Checks the UI's token for own PDFs |
| `app/answer.py` | The prompt, and the check of every citation |
| `app/details.py` | Records the search and the model calls behind one answer |
| `app/ratings.py` | Thumbs up or down |
| `eval/` | Document list, questions and the eval |

The reasoning is in [docs/rag-design.md](../docs/rag-design.md).

## Development

```
cd rag
python -m venv .venv
.venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check . && mypy
```

The tests use small stand-ins for the models and the gateway, so they need no
downloads or keys. The end-to-end tests need Postgres and are skipped unless
`TEST_DATABASE_URL` is set, as described in the [gateway's README](../gateway/README.md#development).
