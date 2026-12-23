"""The two local models: one turns text into vectors, one scores passages."""

from collections.abc import Sequence
from typing import Protocol

Vector = Sequence[float]


class Embedder(Protocol):
    def embed_passages(self, texts: Sequence[str]) -> list[Vector]: ...
    def embed_query(self, text: str) -> Vector: ...
    def count_tokens(self, text: str) -> int: ...


class Reranker(Protocol):
    def score(self, question: str, passages: Sequence[str]) -> list[float]: ...


# BGE's documentation asks for this in front of questions, but not passages.
_QUERY_PREFIXES = {"BAAI/bge": "Represent this sentence for searching relevant passages: "}


class LocalEmbedder:
    def __init__(self, model_name: str) -> None:
        # Imported here because it loads PyTorch, which the tests don't need.
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(model_name, device="cpu")
        self._prefix = next(
            (text for name, text in _QUERY_PREFIXES.items() if model_name.startswith(name)), ""
        )

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        vectors = self._model.encode(
            list(texts), normalize_embeddings=True, batch_size=16, show_progress_bar=False
        )
        return [[float(value) for value in vector] for vector in vectors]

    def embed_query(self, text: str) -> Vector:
        return self.embed_passages([self._prefix + text])[0]

    def count_tokens(self, text: str) -> int:
        return len(self._model.tokenizer.encode(text, add_special_tokens=False))


class LocalReranker:
    def __init__(self, model_name: str) -> None:
        from sentence_transformers import CrossEncoder

        self._model = CrossEncoder(model_name, device="cpu", max_length=512)

    def score(self, question: str, passages: Sequence[str]) -> list[float]:
        pairs = [(question, passage) for passage in passages]
        return [
            float(score)
            for score in self._model.predict(pairs, batch_size=16, show_progress_bar=False)
        ]
