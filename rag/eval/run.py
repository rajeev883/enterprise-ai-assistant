"""Measure the RAG service.

python -m eval.run retrieval   compare search methods and ways of chunking; calls no LLM
python -m eval.run answers     ask every question and have an LLM judge the answers

`answers` needs GATEWAY_API_KEY. It saves each result as it goes, so if a daily
limit stops it, run the same command later and it carries on.
"""

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import asyncpg
import chromadb
import httpx
from chromadb.config import Settings as ChromaSettings

from app import db
from app.answer import Answer, Answerer, split_claims
from app.chunking import Strategy, chunk_document
from app.config import Settings
from app.documents import Chunk, Document
from app.gateway import Gateway, GatewayError, complete_patiently
from app.ingest import open_keywords
from app.loaders import load
from app.models import LocalEmbedder, LocalReranker, Reranker
from app.retrieval import Mode, Passage, Retriever
from app.store import KeywordIndex, VectorStore
from eval.fetch_corpus import corpus_dir, read_corpus
from eval.scoring import (
    Question,
    first_relevant_rank,
    load_questions,
    mean_reciprocal_rank,
    missing_evidence,
    recall_at,
)

STRATEGIES: tuple[Strategy, ...] = ("structure", "fixed")
DEPTH = 10  # how far down the results MRR looks

JUDGE_PROMPT = """\
You grade an answer from a company's document assistant.

First compare the answer with the reference answer. Reply CORRECT if it gives the same key facts, \
even in other words or with extra true detail. Reply PARTIAL if it gives some of them. Reply WRONG \
if it misses them or contradicts them.

Then check each numbered claim against the passages it cites. Reply SUPPORTED only if those \
passages state it or it follows directly from them. Otherwise reply UNSUPPORTED.

Reply in exactly this form and write nothing else:
ANSWER: CORRECT
1: SUPPORTED
2: UNSUPPORTED
"""


def build_retriever(
    documents: Sequence[Document], settings: Settings, embedder: LocalEmbedder, reranker: Reranker
) -> Retriever:
    """Index the corpus in memory, away from the service's own data."""
    chunks: list[Chunk] = []
    for document in documents:
        chunks += chunk_document(document, settings.chunks, embedder.count_tokens)
    print(f"  {settings.chunks.strategy}: embedding {len(chunks)} passages", flush=True)
    client = chromadb.EphemeralClient(ChromaSettings(anonymized_telemetry=False))
    store = VectorStore(client, f"eval-{settings.chunks.strategy}")
    store.replace("*", chunks, embedder.embed_passages([chunk.search_text for chunk in chunks]))
    return Retriever(store, KeywordIndex.build(store.all()), embedder, reranker)


def measure_retrieval(
    retriever: Retriever, questions: Sequence[Question], mode: Mode
) -> dict[str, Any]:
    ranks: list[int | None] = []
    seconds: list[float] = []
    for question in questions:
        started = time.perf_counter()
        passages = retriever.retrieve(question.question, DEPTH, mode)
        seconds.append(time.perf_counter() - started)
        ranks.append(first_relevant_rank([passage.chunk for passage in passages], question))
    return {
        "recall_at_5": round(recall_at(ranks, 5), 3),
        "recall_at_8": round(recall_at(ranks, 8), 3),
        "mrr": round(mean_reciprocal_rank(ranks), 3),
        "median_ms": round(statistics.median(seconds) * 1000),
        "ranks": {question.id: rank for question, rank in zip(questions, ranks, strict=True)},
    }


async def run_retrieval(settings: Settings, rerankers: list[str], out: Path) -> None:
    documents = [load(raw) for raw in read_corpus(corpus_dir())]
    questions = [question for question in load_questions() if question.answerable]
    if missing := missing_evidence(questions, documents):
        # The HTML pages are a live website, so this can happen over time.
        print(f"Left out, because their document has changed: {', '.join(missing)}")
        questions = [question for question in questions if question.id not in missing]

    embedder = LocalEmbedder(settings.embedding_model)
    scorers: dict[str, Reranker] = {name: LocalReranker(name) for name in rerankers}
    rows: list[dict[str, Any]] = []
    for strategy in STRATEGIES:
        config = replace(settings, chunks=replace(settings.chunks, strategy=strategy))
        retriever = build_retriever(documents, config, embedder, scorers[rerankers[0]])
        modes: tuple[Mode, ...] = ("dense", "bm25", "hybrid")
        for mode in modes:
            result = measure_retrieval(retriever, questions, mode)
            rows.append({"chunking": strategy, "mode": mode, "reranker": None, **result})
        for name, scorer in scorers.items():
            retriever.reranker = scorer
            result = measure_retrieval(retriever, questions, "hybrid_rerank")
            rows.append({"chunking": strategy, "mode": "hybrid_rerank", "reranker": name, **result})

    print(f"\n{len(documents)} documents, {len(questions)} questions\n")
    print(retrieval_table(rows))
    report = {
        "documents": len(documents),
        "questions": len(questions),
        "embedding_model": settings.embedding_model,
        "results": rows,
    }
    write_json(out / "retrieval.json", report)
    summary = [{key: row[key] for key in row if key != "ranks"} for row in rows]
    await save_to_postgres(settings, "retrieval", report, {"results": summary})


def retrieval_table(rows: Sequence[dict[str, Any]]) -> str:
    names = {
        "dense": "Dense only",
        "bm25": "BM25 only",
        "hybrid": "Hybrid",
        "hybrid_rerank": "Hybrid + rerank",
    }
    lines = [
        "| Chunking | Search | Recall@5 | Recall@8 | MRR@10 | Median time |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        reranker = f" ({row['reranker'].split('/')[-1]})" if row["reranker"] else ""
        lines.append(
            f"| {row['chunking']} | {names[row['mode']]}{reranker} | {row['recall_at_5']:.3f} "
            f"| {row['recall_at_8']:.3f} | {row['mrr']:.3f} | {row['median_ms']} ms |"
        )
    return "\n".join(lines)


async def run_answers(
    settings: Settings,
    answer_model: str,
    judge_model: str,
    limit: int | None,
    only: list[str] | None,
    out: Path,
) -> None:
    embedder = LocalEmbedder(settings.embedding_model)
    chroma = await asyncio.to_thread(
        chromadb.HttpClient, settings.chroma_host, settings.chroma_port
    )
    store = VectorStore(chroma, settings.collection)
    keywords = open_keywords(settings.index_dir / "bm25.json", store)
    if len(keywords) == 0:
        sys.exit("No documents are indexed. Run: python -m eval.fetch_corpus")
    retriever = Retriever(store, keywords, embedder, LocalReranker(settings.reranker_model))

    # Results from other models must not be mixed into this run.
    label = re.sub(r"[^a-z0-9.]+", "-", f"{answer_model}-{judge_model}".lower())
    progress = out / f"answers-{label}.jsonl"
    done = read_progress(progress)
    questions = load_questions()
    if only and (unknown := set(only) - {question.id for question in questions}):
        sys.exit(f"No such question: {', '.join(sorted(unknown))}")
    todo = [
        question
        for question in questions
        if question.id not in done and (not only or question.id in only)
    ][:limit]
    print(f"{len(done)} of {len(questions)} questions already done")

    async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5)) as client:
        gateway = Gateway(client, settings.gateway_url, settings.gateway_api_key, use_cache=False)
        patient = partial(complete_patiently, gateway)
        answerer = Answerer(patient, answer_model, settings.verify_model)
        for question in todo:
            passages = await asyncio.to_thread(
                retriever.retrieve, question.question, settings.passages
            )
            try:
                answer = await answerer.answer(question.question, passages)
                row = await judge(patient, judge_model, question, answer, passages)
            except GatewayError as exc:
                print(f"\nStopped at '{question.id}': {exc}")
                print("The finished questions are saved. Run the same command again to carry on.")
                break
            done[question.id] = row
            progress.parent.mkdir(parents=True, exist_ok=True)
            with progress.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  {question.id}: {row['verdict']}", flush=True)

    rows = [done[question.id] for question in questions if question.id in done]
    metrics = summarize_answers(rows)
    print(f"\n{answer_table(metrics)}")
    if len(rows) == len(questions):
        config = {
            "answer_model": answer_model,
            "verify_model": settings.verify_model,
            "judge_model": judge_model,
            "embedding_model": settings.embedding_model,
            "reranker": settings.reranker_model,
        }
        write_json(out / f"answers-{label}.json", {**config, "metrics": metrics})
        await save_to_postgres(settings, "answers", config, metrics)


def read_progress(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    return {row["id"]: row for row in rows}


async def judge(
    complete: Any, model: str, question: Question, answer: Answer, passages: Sequence[Passage]
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": question.id,
        "question": question.question,
        "answer": answer.text,
        "confidence": answer.confidence,
        "removed": answer.removed,
        "cited": [citation.passage.chunk.source for citation in answer.citations],
        "retrieved": first_relevant_rank([p.chunk for p in passages], question) is not None,
        "claims": 0,
        "claims_supported": 0,
    }
    if not question.answerable:
        return row | {"verdict": "ANSWERED" if answer.found else "REFUSED"}
    if not answer.found:
        return row | {"verdict": "REFUSED"}

    claims = [claim for claim in split_claims(answer.text) if claim.cited]
    numbered = {citation.number: citation.passage.chunk for citation in answer.citations}
    sources = "\n\n".join(f"[{n}]\n{chunk.search_text}" for n, chunk in numbered.items())
    listed = "\n".join(f"{n}. {claim.text.strip()}" for n, claim in enumerate(claims, start=1))
    reply = await complete(
        model,
        JUDGE_PROMPT,
        f"Question: {question.question}\n\nReference answer: {question.answer}\n\n"
        f"Answer to grade:\n{answer.text}\n\nPassages:\n{sources}\n\nClaims:\n{listed}",
        4000,
    )
    return row | read_judgement(reply, len(claims))


def read_judgement(reply: str, claims: int) -> dict[str, Any]:
    verdict = re.search(r"\b(CORRECT|PARTIAL|WRONG)\b", reply.upper())
    found = re.findall(r"^\W*(\d+)\W+(SUPPORTED|UNSUPPORTED)\b", reply.upper(), re.MULTILINE)
    supported = {int(number) for number, word in found if word == "SUPPORTED"}
    return {
        # Not guessed: a judge that ignores the format is reported as such.
        "verdict": verdict[1] if verdict else "UNREADABLE",
        "claims": claims,
        "claims_supported": len(supported & set(range(1, claims + 1))),
    }


def summarize_answers(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    unanswerable = {question.id for question in load_questions() if not question.answerable}
    known = [row for row in rows if row["id"] not in unanswerable]
    unknown = [row for row in rows if row["id"] in unanswerable]

    def share(part: int, whole: int) -> str:
        return f"{part}/{whole} ({part / whole:.0%})" if whole else "none yet"

    def verdicts(name: str) -> int:
        return sum(row["verdict"] == name for row in known)

    return {
        "correct": share(verdicts("CORRECT"), len(known)),
        "partly_correct": share(verdicts("PARTIAL"), len(known)),
        "wrong": share(verdicts("WRONG") + verdicts("UNREADABLE"), len(known)),
        "wrongly_refused": share(verdicts("REFUSED"), len(known)),
        "citation_precision": share(
            sum(row["claims_supported"] for row in known), sum(row["claims"] for row in known)
        ),
        "refusal_accuracy": share(
            sum(row["verdict"] == "REFUSED" for row in unknown), len(unknown)
        ),
        "sentences_removed": sum(len(row["removed"]) for row in rows),
    }


def answer_table(metrics: dict[str, Any]) -> str:
    names = {
        "correct": "Correct",
        "partly_correct": "Partly correct",
        "wrong": "Wrong",
        "wrongly_refused": "Refused, although the documents have the answer",
        "citation_precision": "Citation precision (cited passage supports the sentence)",
        "refusal_accuracy": "Unanswerable questions refused",
        "sentences_removed": "Sentences removed by the citation check",
    }
    lines = ["| Measure | Result |", "|---|---|"]
    return "\n".join([*lines, *(f"| {names[key]} | {value} |" for key, value in metrics.items())])


def write_json(path: Path, content: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(f"\nSaved to {path}")


async def save_to_postgres(
    settings: Settings, kind: str, config: dict[str, Any], metrics: dict[str, Any]
) -> None:
    config = {key: value for key, value in config.items() if key != "results"}
    try:
        async with await db.open_pool(settings.database_url) as pool:
            await db.migrate(pool)
            await db.save_eval(pool, kind, config, metrics)
    except (OSError, asyncpg.PostgresError) as exc:
        # The JSON file is already written, so a missing database loses nothing.
        print(f"Not saved to Postgres: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    settings = Settings.from_env(os.environ)
    commands = parser.add_subparsers(dest="command", required=True)
    retrieval = commands.add_parser("retrieval")
    retrieval.add_argument("--rerankers", nargs="+", default=[settings.reranker_model])
    answers = commands.add_parser("answers")
    answers.add_argument("--answer-model", default=settings.answer_model)
    answers.add_argument("--judge-model", default="smart")
    answers.add_argument("--only", nargs="+", metavar="ID", help="ask only these questions")
    answers.add_argument("--limit", type=int, help="stop after this many questions")
    for command in (retrieval, answers):
        command.add_argument("--out", type=Path, default=settings.index_dir / "eval")
    arguments = parser.parse_args()
    if arguments.command == "retrieval":
        asyncio.run(run_retrieval(settings, arguments.rerankers, arguments.out))
    else:
        asyncio.run(
            run_answers(
                settings,
                arguments.answer_model,
                arguments.judge_model,
                arguments.limit,
                arguments.only,
                arguments.out,
            )
        )


if __name__ == "__main__":
    main()
