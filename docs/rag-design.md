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

## What is left out

- **Query rewriting and metadata filters**, which the spec lists as optional.
- **Deleting a document.** There is no endpoint for it yet.
- **Access control.** Anyone who can reach the service can read every document and
  add new ones, so Docker Compose publishes it on `127.0.0.1` only. A real
  company needs per-user permissions applied during the search.
- **Several instances.** The BM25 index is a file read by one process.

## What breaks first at 100 times the load

The reranker, because it is the heaviest work and runs on the CPU. It would move
to its own service, on a GPU, with requests batched together. Next is the BM25
index in memory. ChromaDB would come after both.
