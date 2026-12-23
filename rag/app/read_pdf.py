"""Reads a stranger's PDF in a process of its own: `python -m app.read_pdf`.

A PDF can be built to take forever or to unpack into gigabytes. Here that ends this
process, not the service. The PDF comes in on stdin, and JSON goes out on stdout.
"""

import asyncio
import io
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from app.documents import Block, RawDocument
from app.loaders import UnsupportedFile, load

_SERVICE_FOLDER = Path(__file__).resolve().parent.parent
MAX_PAGES = 50
MAX_CHARACTERS = 300_000
_CPU_SECONDS = 20
_WALL_SECONDS = 40  # more, because other work may be using the CPU
_MEMORY_BYTES = 512 * 1024 * 1024


class Unreadable(Exception):
    """The message is for the person who uploaded the file."""


@dataclass(frozen=True)
class ReadPdf:
    pages: int
    blocks: list[Block]


async def read_pdf(content: bytes) -> ReadPdf:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.read_pdf",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,  # it could quote the document
        cwd=_SERVICE_FOLDER,
        env={"PYTHONDONTWRITEBYTECODE": "1"},  # no passwords or keys
    )
    try:
        async with asyncio.timeout(_WALL_SECONDS):
            output, _ = await process.communicate(content)
    except TimeoutError:
        raise Unreadable("This PDF takes too long to read") from None
    finally:
        # Also when the person closes the page while it is being read.
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        raise Unreadable("This PDF is too complex to read")
    found = json.loads(output)
    if "error" in found:
        raise Unreadable(found["error"])
    return ReadPdf(
        found["pages"], [Block(block["text"], page=block["page"]) for block in found["blocks"]]
    )


def _limit_this_process() -> None:
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (_CPU_SECONDS, _CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_BYTES, _MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # it has no reason to write files


def _read(content: bytes) -> ReadPdf:
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("This PDF is protected with a password")
        pages = len(reader.pages)
    except Unreadable:
        raise
    except MemoryError:
        raise
    except Exception as exc:  # damaged files raise all kinds of errors
        raise Unreadable("This file is not a readable PDF") from exc
    if pages > MAX_PAGES:
        raise Unreadable(f"This PDF has {pages} pages. The limit is {MAX_PAGES}")
    try:
        document = load(RawDocument("upload.pdf", content))
    except UnsupportedFile as exc:
        if "no text" in str(exc):
            raise Unreadable(
                "There is no text in this PDF. It may be a scan, which is a picture of text"
            ) from exc
        raise Unreadable("This file is not a readable PDF") from exc
    blocks = [Block(_clean(block.text), page=block.page) for block in document.blocks]
    if sum(len(block.text) for block in blocks) > MAX_CHARACTERS:
        raise Unreadable("This PDF has too much text. Try a part of it")
    return ReadPdf(pages, blocks)


def _clean(text: str) -> str:
    """Drop what Postgres can't store: zero bytes and halves of characters."""
    return text.replace("\0", "").encode("utf-8", "ignore").decode("utf-8")


if __name__ == "__main__":
    _limit_this_process()
    try:
        read = _read(sys.stdin.buffer.read())
        reply = {
            "pages": read.pages,
            "blocks": [{"text": block.text, "page": block.page} for block in read.blocks],
        }
    except Unreadable as exc:
        reply = {"error": str(exc)}
    sys.stdout.write(json.dumps(reply))
