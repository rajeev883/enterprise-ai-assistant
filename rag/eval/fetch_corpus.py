"""Download the document set listed in corpus.yaml and add it to the RAG service.

python -m eval.fetch_corpus            download, then send to the service
python -m eval.fetch_corpus --no-send  download only
"""

import argparse
import asyncio
import io
import json
import os
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.documents import RawDocument

CORPUS_FILE = Path(__file__).with_name("corpus.yaml")
_PROJECT = "gitlab-com/content-sites/handbook"
_API = f"https://gitlab.com/api/v4/projects/{_PROJECT.replace('/', '%2F')}"
_ARCHIVE = f"{_API}/repository/archive.tar.gz"
_SITE = "https://handbook.gitlab.com/handbook"
_BATCH = 10


@dataclass(frozen=True)
class Item:
    source: str
    url: str
    last_updated: str | None = None


def corpus_dir() -> Path:
    return Path(os.environ.get("INDEX_DIR") or "data") / "corpus"


def _page_url(path: str) -> str:
    page = path.removesuffix(".md").removesuffix("_index").removesuffix("index").strip("/")
    return f"{_SITE}/{page}/"


async def _get(client: httpx.AsyncClient, url: str, **params: str) -> bytes:
    for attempt in range(4):
        try:
            response = await client.get(url, params=params)
            if response.status_code == 429 or response.status_code >= 500:
                raise httpx.TransportError(f"HTTP {response.status_code}")
            response.raise_for_status()
            return response.content
        except httpx.TransportError:
            if attempt == 3:
                raise
            await asyncio.sleep(2 * 2**attempt)
    raise AssertionError("unreachable")


async def download(folder: Path) -> None:
    corpus: dict[str, Any] = yaml.safe_load(CORPUS_FILE.read_text("utf-8"))
    commit = corpus["commit"]
    items: list[Item] = []
    files: dict[str, bytes] = {}
    slots = asyncio.Semaphore(4)

    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:

        async def archive(section: str) -> None:
            """One archive per top-level folder is quicker than 100 separate files."""
            async with slots:
                data = await _get(client, _ARCHIVE, sha=commit, path=f"content/handbook/{section}")
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                for member in tar:
                    # Drops the archive's own top folder and "content/handbook/".
                    path = "/".join(member.name.split("/")[3:])
                    if path in corpus["markdown"] and (file := tar.extractfile(member)):
                        files[path] = file.read()

        async def single(source: str, url: str) -> None:
            async with slots:
                files[source] = await _get(client, url)

        sections = sorted({path.split("/")[0] for path in corpus["markdown"]})
        jobs = [archive(section) for section in sections]
        for path, date in corpus["markdown"].items():
            items.append(Item(path, _page_url(path), str(date)))
        for path in corpus["html"]:
            items.append(Item(f"{path}.html", f"{_SITE}/{path}/"))
            jobs.append(single(f"{path}.html", f"{_SITE}/{path}/"))
        for path in corpus["pdf"]:
            url = f"https://gitlab.com/{_PROJECT}/-/raw/{commit}/static/pdfs/{path}"
            items.append(Item(path, url))
            jobs.append(single(path, url))
        await asyncio.gather(*jobs)

    if missing := [item.source for item in items if item.source not in files]:
        sys.exit(f"Not in the archive: {', '.join(missing)}")
    for source, content in files.items():
        target = folder / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (folder / "manifest.json").write_text(json.dumps([vars(item) for item in items], indent=1))
    print(f"Downloaded {len(items)} documents to {folder}")


def read_corpus(folder: Path) -> list[RawDocument]:
    manifest = folder / "manifest.json"
    if not manifest.exists():
        sys.exit("No documents yet. Run: python -m eval.fetch_corpus")
    return [
        RawDocument(
            item["source"],
            (folder / item["source"]).read_bytes(),
            item["url"],
            item["last_updated"],
        )
        for item in json.loads(manifest.read_text())
    ]


def send(documents: list[RawDocument], service: str) -> None:
    counts: dict[str, int] = {}
    with httpx.Client(timeout=900) as client:
        for start in range(0, len(documents), _BATCH):
            batch = documents[start : start + _BATCH]
            response = client.post(
                f"{service}/ingest",
                files=[("files", (document.source, document.content)) for document in batch],
                data={
                    "urls": [document.url or "" for document in batch],
                    "last_updated": [document.last_updated or "" for document in batch],
                },
            )
            if response.status_code != 200:
                sys.exit(f"The service answered {response.status_code}: {response.text[:300]}")
            for result in response.json():
                counts[result["status"]] = counts.get(result["status"], 0) + 1
                if result["error"]:
                    print(f"  {result['error']}")
            print(f"  {min(start + _BATCH, len(documents))} of {len(documents)} sent", flush=True)
    print("Done:", ", ".join(f"{count} {status}" for status, count in sorted(counts.items())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-send", action="store_true")
    parser.add_argument("--service", default="http://localhost:8001")
    arguments = parser.parse_args()
    asyncio.run(download(corpus_dir()))
    if not arguments.no_send:
        send(read_corpus(corpus_dir()), arguments.service)
