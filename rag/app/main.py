"""The RAG service's HTTP API: add documents, ask questions, open sources."""

import asyncio
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import unquote
from uuid import UUID

import asyncpg
import chromadb
import chromadb.errors
import httpx
from chromadb.api import ClientAPI
from fastapi import FastAPI, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, StringConstraints

from app import db, ratings, telemetry, tracing
from app.answer import Answer, Answerer
from app.auth import CurrentPerson, Person
from app.config import Settings
from app.details import Record
from app.details import start as start_record
from app.documents import Chunk, RawDocument
from app.gateway import Gateway, GatewayError
from app.ingest import Ingestor, open_keywords
from app.models import Embedder, LocalEmbedder, LocalReranker, Reranker
from app.retrieval import Passage, Retriever
from app.store import VectorStore
from app.uploads import Limits, Upload, Uploads

logger = logging.getLogger("rag")

MAX_FILE_BYTES = 20 * 1024 * 1024

# httpx errors here come from ChromaDB. The gateway client turns its own into
# GatewayError.
_STORE_ERRORS = (
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    chromadb.errors.ChromaError,
    httpx.HTTPError,
    OSError,
    TimeoutError,
)


@dataclass(frozen=True)
class Overrides:
    """What tests replace. Production leaves these empty."""

    embedder: Embedder | None = None
    reranker: Reranker | None = None
    chroma: ClientAPI | None = None
    transport: httpx.AsyncBaseTransport | None = None  # stands in for the gateway
    limits: Limits = field(default_factory=Limits)


class Question(BaseModel):
    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=3, max_length=2000, pattern=r"^[^\x00]*$"
        ),
    ]
    private: bool = Field(
        default=False, description="Use only AI providers that don't train on what they get"
    )


class SourceOut(BaseModel):
    id: str
    source: str
    title: str
    section: str
    page: int | None
    url: str | None
    last_updated: str | None
    text: str

    @classmethod
    def of(cls, id_: str, chunk: Chunk) -> "SourceOut":
        return cls(
            id=id_,
            source=chunk.source,
            title=chunk.title,
            section=chunk.section_path,
            page=chunk.page,
            url=chunk.url,
            last_updated=chunk.last_updated,
            text=chunk.text,
        )


class CitationOut(SourceOut):
    number: int = Field(description="The number used in the answer, as in [2]")
    link: str = Field(description="Where this service returns the full passage")


class PassageOut(BaseModel):
    """A passage that the model was given, whether or not the answer uses it."""

    number: int
    title: str
    section: str
    cited: bool


class ModelCallOut(BaseModel):
    provider: str
    model: str
    seconds: float
    cost_usd: float = Field(description="At list prices, also on a free plan")
    from_backup: bool


class DetailsOut(BaseModel):
    seconds: float
    search_seconds: float
    passages: list[PassageOut]
    calls: list[ModelCallOut] = Field(description="The draft, then the check if there was one")

    @classmethod
    def of(cls, record: Record, answer: Answer) -> "DetailsOut":
        cited = {citation.number for citation in answer.citations}
        return cls(
            seconds=record.seconds,
            search_seconds=record.search_seconds,
            passages=[
                PassageOut(
                    number=number,
                    title=passage.chunk.title,
                    section=passage.chunk.section_path,
                    cited=number in cited,
                )
                for number, passage in enumerate(record.passages, start=1)
            ],
            calls=[ModelCallOut(**vars(call)) for call in record.calls],
        )


class AnswerOut(BaseModel):
    id: str = Field(description="Names the answer when somebody rates it")
    answer: str
    found: bool
    confidence: str = Field(
        description="high: every sentence was verified. low: some were removed, or part of the "
        "question isn't covered. none: the documents don't answer it"
    )
    citations: list[CitationOut]
    removed: list[str] = Field(description="Sentences left out because no passage supports them")
    private: bool = Field(default=False, description="From somebody's own PDF, so never stored")
    details: DetailsOut | None = Field(default=None, description="How the answer was made")

    @classmethod
    def of(cls, answer: Answer, record: Record | None = None) -> "AnswerOut":
        return cls(
            id=str(uuid.uuid4()),
            answer=answer.text,
            found=answer.found,
            confidence=answer.confidence,
            citations=[
                CitationOut(
                    number=citation.number,
                    link=f"/sources/{citation.passage.id}",
                    **SourceOut.of(citation.passage.id, citation.passage.chunk).model_dump(),
                )
                for citation in answer.citations
            ],
            removed=answer.removed,
            details=DetailsOut.of(record, answer) if record else None,
        )


class UploadOut(BaseModel):
    id: UUID
    name: str
    pages: int
    passages: int
    expires_at: datetime

    @classmethod
    def of(cls, upload: Upload) -> "UploadOut":
        return cls(**vars(upload))


class UploadsOut(BaseModel):
    """A person's PDFs, and what they may still do today."""

    files: list[UploadOut]
    max_files: int
    max_megabytes: int
    max_pages: int
    hours: int
    uploads_left: int
    questions_left: int


class IngestOut(BaseModel):
    source: str
    status: str
    chunks: int
    error: str | None


def create_app(settings: Settings | None = None, overrides: Overrides | None = None) -> FastAPI:
    config = settings or Settings.from_env(os.environ)
    given = overrides or Overrides()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tracing.start_logs(config.log_level)
        tracing.start("rag", os.environ)
        embedder = given.embedder or await asyncio.to_thread(LocalEmbedder, config.embedding_model)
        reranker = given.reranker or await asyncio.to_thread(LocalReranker, config.reranker_model)
        chroma = given.chroma or await asyncio.to_thread(
            chromadb.HttpClient, config.chroma_host, config.chroma_port
        )
        store = await asyncio.to_thread(VectorStore, chroma, config.collection)
        keyword_path = config.index_dir / "bm25.json"
        keywords = await asyncio.to_thread(open_keywords, keyword_path, store)
        retriever = Retriever(store, keywords, embedder, reranker)
        async with (
            await db.open_pool(config.database_url) as pool,
            httpx.AsyncClient(
                timeout=httpx.Timeout(180, connect=5), transport=given.transport
            ) as client,
        ):
            await db.migrate(pool)
            gateway = Gateway(client, config.gateway_url, config.gateway_api_key)
            app.state.pool = pool
            app.state.store = store
            app.state.retriever = retriever
            app.state.passages = config.passages
            app.state.answerer = Answerer(
                gateway.complete, config.answer_model, config.verify_model
            )
            app.state.private_answerer = Answerer(
                gateway.complete, config.private_answer_model, config.private_verify_model
            )
            app.state.stream = gateway.stream
            app.state.auth_secret = config.auth_secret
            app.state.uploads = Uploads(pool, embedder, reranker, config.chunks, given.limits)
            app.state.ingestor = Ingestor(
                pool,
                store,
                embedder,
                retriever,
                config.chunks,
                config.index_version,
                keyword_path,
            )
            forgetting = asyncio.create_task(ratings.keep_forgetting(pool))
            logger.info("ready with %d passages", len(keywords))
            cleaning = asyncio.create_task(app.state.uploads.clean_up_regularly())
            yield
            cleaning.cancel()
            forgetting.cancel()
        tracing.stop()

    app = FastAPI(title="RAG service", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/metrics", metrics, methods=["GET"], include_in_schema=False)
    app.add_api_route("/ingest", ingest, methods=["POST"], response_model=list[IngestOut])
    app.add_api_route("/ask", ask, methods=["POST"], response_model=AnswerOut)
    app.add_api_route("/ask/stream", ask_stream, methods=["POST"], response_model=None)
    app.add_api_route("/sources/{id}", source, methods=["GET"], response_model=SourceOut)
    app.add_api_route("/uploads", uploads, methods=["GET"], response_model=UploadsOut)
    app.add_api_route("/uploads", add_upload, methods=["POST"], response_model=UploadOut)
    app.add_api_route("/uploads/{id}", delete_upload, methods=["DELETE"], status_code=204)
    app.add_api_route("/uploads/{id}/ask/stream", ask_upload, methods=["POST"], response_model=None)
    app.include_router(ratings.router)
    app.add_exception_handler(GatewayError, _on_gateway_error)
    for error in _STORE_ERRORS:
        app.add_exception_handler(error, _on_store_down)
    tracing.trace_requests(app)
    return app


async def health(request: Request) -> dict[str, Any]:
    """Liveness only: it does not call the gateway."""
    return {"status": "ok", "passages": len(request.app.state.retriever.keywords)}


async def metrics(request: Request) -> Response:
    telemetry.PASSAGES.set(len(request.app.state.retriever.keywords))
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


async def ingest(
    request: Request,
    files: list[UploadFile],
    urls: Annotated[list[str] | None, Form()] = None,
    last_updated: Annotated[list[str] | None, Form()] = None,
) -> list[IngestOut]:
    """Add or update documents. A file's name identifies it, so sending the same
    name again replaces it. `urls` and `last_updated` are optional, one per file.
    """
    for values, name in ((urls, "urls"), (last_updated, "last_updated")):
        if values and len(values) != len(files):
            raise HTTPException(400, f"Send one of '{name}' per file, or none")
    documents = []
    for position, file in enumerate(files):
        content = await file.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(413, f"{file.filename} is larger than 20 MB")
        documents.append(
            RawDocument(
                source=file.filename or f"file-{position + 1}",
                content=content,
                url=(urls[position] or None) if urls else None,
                last_updated=(last_updated[position] or None) if last_updated else None,
            )
        )
    results = await request.app.state.ingestor.ingest(documents)
    return [IngestOut(**vars(result)) for result in results]


async def ask(body: Question, request: Request) -> AnswerOut:
    state = request.app.state
    with _measured():
        record = start_record()
        passages = await _search(state.retriever, state.passages, body.question)
        record.searched(passages)
        return AnswerOut.of(await _answerer(state, body).answer(body.question, passages), record)


def _answerer(state: Any, body: Question) -> Answerer:
    chosen: Answerer = state.private_answerer if body.private else state.answerer
    return chosen


async def _search(retriever: Retriever, limit: int, question: str) -> list[Passage]:
    with telemetry.stage("retrieve"):
        return await asyncio.to_thread(retriever.retrieve, question, limit)


@contextmanager
def _measured() -> Iterator[None]:
    """Time a question that gets an answer, and count one that gets an error."""
    started = time.perf_counter()
    try:
        yield
    except GatewayError as exc:
        # A budget or rate limit is the caller's to solve, unlike an outage.
        telemetry.FAILURES.labels("limit" if exc.status in (402, 429) else "gateway").inc()
        raise
    except _STORE_ERRORS:
        telemetry.FAILURES.labels("storage").inc()
        raise
    telemetry.ANSWER_SECONDS.observe(time.perf_counter() - started)


async def ask_stream(body: Question, request: Request) -> StreamingResponse:
    """The same answer as it is being made, one JSON object per line:

    `{"draft": "..."}` is a piece of text that nobody has checked yet. The last line is
    `{"answer": {...}}`, as `/ask` returns it, or `{"error": {...}}`.
    """
    return _streamed(_answer_lines(request.app.state, body))


def _streamed(lines: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        lines,
        media_type="application/x-ndjson",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


async def _answer_lines(
    state: Any, body: Question, own_pdf: Retriever | None = None
) -> AsyncIterator[str]:
    answerer = state.private_answerer if own_pdf else _answerer(state, body)
    try:
        with _measured():
            record = start_record()
            passages = await _search(own_pdf or state.retriever, state.passages, body.question)
            record.searched(passages)
            async for part in answerer.answer_live(body.question, passages, state.stream):
                if isinstance(part, Answer):
                    answer = AnswerOut.of(part, record)
                    if own_pdf:
                        _make_private(answer)
                    yield _line({"answer": answer.model_dump()})
                else:
                    yield _line({"draft": part})
    except GatewayError as exc:
        # The 200 was sent with the first line, so the status goes in the line.
        yield _error_line(exc.status, str(exc), exc.retry_after)
    except _STORE_ERRORS as exc:
        logger.error("storage error: %s: %s", type(exc).__name__, exc)
        yield _error_line(503, "A database is unavailable")


def _line(value: dict[str, Any]) -> str:
    return json.dumps(value) + "\n"


def _error_line(status: int, detail: str, retry_after: str | None = None) -> str:
    return _line({"error": {"status": status, "detail": detail, "retry_after": retry_after}})


async def source(id: str, request: Request) -> SourceOut:
    found = await asyncio.to_thread(request.app.state.store.get, [id])
    if id not in found:
        raise HTTPException(404, "No such passage. Its document may have changed since.")
    return SourceOut.of(id, found[id])


# --- people's own PDFs ---


async def uploads(person: CurrentPerson, request: Request) -> UploadsOut:
    own: Uploads = request.app.state.uploads
    limits = own.limits
    return UploadsOut(
        files=[UploadOut.of(upload) for upload in await own.of(person)],
        max_files=limits.files_of(person),
        max_megabytes=limits.megabytes,
        max_pages=limits.pages,
        hours=limits.hours,
        uploads_left=await own.left_today(person, "upload"),
        questions_left=await own.left_today(person, "question"),
    )


async def add_upload(
    person: CurrentPerson, request: Request, x_file_name: Annotated[str, Header()] = ""
) -> UploadOut:
    """The body is the PDF itself. A form would be written to a temporary file on the way.
    The name is percent-encoded in a header, because addresses end up in logs and traces.
    """
    own: Uploads = request.app.state.uploads
    content = bytearray()
    async for part in request.stream():
        content += part
        if len(content) > own.limits.megabytes * 1024 * 1024:
            raise HTTPException(413, f"This PDF is larger than {own.limits.megabytes} MB.")
    return UploadOut.of(await own.add(person, unquote(x_file_name), bytes(content)))


async def delete_upload(id: UUID, person: CurrentPerson, request: Request) -> None:
    await request.app.state.uploads.delete(person, id)


async def ask_upload(
    id: UUID, body: Question, person: CurrentPerson, request: Request
) -> StreamingResponse:
    """Ask about one's own PDF. The lines are those of `/ask/stream`."""
    own: Uploads = request.app.state.uploads
    document = await own.open(person, id)
    await own.take_question(person)
    lines = _answer_lines(request.app.state, body, document)
    return _streamed(_give_back_on_error(lines, own, person))


async def _give_back_on_error(
    lines: AsyncIterator[str], own: Uploads, person: Person
) -> AsyncIterator[str]:
    async for line in lines:
        if "error" in json.loads(line):
            await own.give_back_question(person)
        yield line


def _make_private(answer: AnswerOut) -> None:
    answer.private = True
    for citation in answer.citations:
        citation.link = ""  # /sources only has the shared documents


async def _on_gateway_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, GatewayError)
    headers = {"retry-after": exc.retry_after} if exc.retry_after else {}
    return JSONResponse({"detail": str(exc)}, status_code=exc.status, headers=headers)


async def _on_store_down(_: Request, exc: Exception) -> JSONResponse:
    logger.error("storage error: %s: %s", type(exc).__name__, exc)
    return JSONResponse({"detail": "A database is unavailable"}, status_code=503)


app = create_app()
