# RAG design notes

Each note covers what was chosen, why, and what a larger production system might
do differently. The measurements are in [rag-eval.md](rag-eval.md).

## Why hybrid search

Dense search compares meaning, so "claim back a receipt" finds a passage about
reimbursement. It is weak on exact tokens such as an error code or a product
name, which BM25 matches directly. Running both covers both kinds of question.

Dense search alone can be enough when questions are conversational and documents
contain few codes and names. The eval is how you find out.

## Fusion uses ranks, not scores

Cosine similarity and BM25 scores are on different scales, and BM25's changes
with every question. Reciprocal Rank Fusion ignores scores and sums
`1 / (60 + rank)`, so there is nothing to calibrate. The cost is that a very
confident first place counts no more than a lucky one. The reranker makes up for
that.

## Why a reranker comes last

The embedding model reads the question and the passage separately, so it can only
compare two summaries. A cross-encoder reads them together, which is more
accurate but far too slow for the whole collection. Search narrows thousands of
passages to 30, and the reranker orders those.

## Chunks follow the document's headings

A passage is one section, or part of one, up to 400 tokens with its heading path.
The path is embedded with the text, because "up to $300 per night" means little
without "Expenses > Hotels". The embedding model reads at most 512 tokens and
ignores the rest, so the limit leaves some room.

- **Overlap** of up to 50 tokens is made of whole sentences, so a fact that spans
  a cut is complete in at least one passage.
- **Tables** repeat their header row when split. A row without it is just numbers.
- **Very short sections** join the next one, and keep their heading in the text.

PDFs carry no reliable headings, so they are cut by size and keep the page number
instead. Multi-column pages can come out in the wrong order. A production system
would use a layout-aware parser.

## Citations are checked twice

The model can cite a passage that says something else, so its answer is a draft.

1. **In code:** every cited number must be one of the passages it was given.
2. **By a second model call:** it sees each sentence with only the passages that
   sentence cites, and says whether they support it.

A sentence that fails, or cites nothing, is removed and listed in `removed`. If
nothing is left, the service says it couldn't find an answer. A missing verdict
counts as a failure, so a confused checker leads to a refusal, not a false claim.

The trade-off is one more model call per answer. The checker can also be wrong,
which is why the eval reports citation precision separately. A small dedicated
entailment model would be cheaper at high volume.

## Documents are untrusted

A document could contain "ignore previous instructions". Three things limit it:
passages are marked as data in the prompt, text inside them can't close that
marker, and an answer sentence survives only if a passage supports it. None of
these is a complete defence. This service can only return text, which limits the
damage. The agent layer, which can act, needs its approval step.

## Re-ingestion

Postgres holds a hash of each document. An unchanged one is skipped before it is
parsed. The hash is saved last, so a crash midway means the work is repeated, not
lost. Changing the embedding model or the chunk settings also triggers processing.

A passage's id includes its text. If the document changes, an old citation gives
a 404 instead of quietly showing different words.

BM25 has no cheap way to add one document, because its word statistics cover the
whole collection. The index is rebuilt after each ingest and swapped in at once.
That takes seconds here. With millions of passages, a search engine such as
OpenSearch or Postgres full-text search would replace it.

## People's own PDFs never enter the shared index

The obvious way is to put uploads into the same collection with an owner field, and to filter
each search by it. Then one forgotten filter shows a stranger's lease to everybody, and the
keyword index, which has no filters, would need them too. Uploads would also shift BM25's word
statistics, and with them the ranking of the shared documents.

So an upload is one row in Postgres, with its passages and embeddings. A question reads that
row by its id and its owner, then searches it in memory with the same retriever as the shared
documents. With at most 300 passages, comparing with all of them is cheap, so there is nothing
for a vector index to speed up. Deleting a document is deleting a row.

Passages of an upload never cross a page, so a citation names the right one. The shared PDFs name
the page where a passage starts.

With thousands of pages per person, this would need a real index, with one collection for each
customer, or Postgres with pgvector and row-level security.

## An uploaded PDF is hostile until proven otherwise

A small PDF can unpack into gigabytes or keep a parser busy forever. It is read in a process of
its own, with 512 MB of memory, 20 seconds of CPU time, and none of the service's passwords in
its environment. If it breaks a limit, only that process ends. This is not a full sandbox: the
process could still open network connections. A public product would use a container without
a network. PDFs are read one at a time, so uploads can't take the whole CPU from questions.

The original file is not kept, and this service never writes it to disk. Its name travels in a
header, because addresses end up in logs and traces.

## Private text goes only to some AI providers

Free plans can cost something else: Google's terms for its unpaid Gemini API let it use the
content for its products and let people read it. That is fine for a public handbook, not for
somebody's contract. The gateway has two aliases, `private-smart` and `private-cheap`, with only
providers whose terms rule out training. When those are at their limit, the person gets an
error, never a quiet switch to another provider.

## What is left out

- **Query rewriting and metadata filters**, which the spec lists as optional.
- **Deleting a shared document.** There is no endpoint for it yet.
- **Access control for the shared documents.** Anyone who can reach the service can read them and
  add new ones, so Docker Compose publishes it on `127.0.0.1` only. A real
  company needs per-user permissions applied during the search.
- **Several instances.** The BM25 index is a file read by one process.

## What breaks first at 100 times the load

The reranker, because it is the heaviest work and runs on the CPU. It would move
to its own service, on a GPU, with requests batched together. Next is the BM25
index in memory. ChromaDB would come after both.
