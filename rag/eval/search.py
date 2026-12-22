"""Show what each search method finds for a question, without calling an LLM.

python -m eval.search "How much can I spend on a hotel?"
"""

import argparse
import os

import chromadb

from app.config import Settings
from app.ingest import open_keywords
from app.models import LocalEmbedder, LocalReranker
from app.retrieval import Mode, Retriever
from app.store import VectorStore

MODES: tuple[Mode, ...] = ("dense", "bm25", "hybrid", "hybrid_rerank")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--limit", type=int, default=5)
    arguments = parser.parse_args()

    settings = Settings.from_env(os.environ)
    store = VectorStore(
        chromadb.HttpClient(settings.chroma_host, settings.chroma_port), settings.collection
    )
    retriever = Retriever(
        store,
        open_keywords(settings.index_dir / "bm25.json", store),
        LocalEmbedder(settings.embedding_model),
        LocalReranker(settings.reranker_model),
    )
    for mode in MODES:
        print(f"\n{mode}")
        for rank, passage in enumerate(
            retriever.retrieve(arguments.question, arguments.limit, mode), start=1
        ):
            chunk = passage.chunk
            text = " ".join(chunk.text.split())[:110]
            print(f"  {rank}. {chunk.source} | {chunk.section_path}\n     {text}")


if __name__ == "__main__":
    main()
