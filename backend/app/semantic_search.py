import os
from functools import lru_cache
from typing import Iterator


DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_MODEL = os.getenv("DOCUMENT_INTEL_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
CHUNK_SIZE = 1200
ENCODE_BATCH_SIZE = 32


class EmbeddingUnavailableError(RuntimeError):
    """Raised when the configured local embedding model cannot be loaded."""


@lru_cache(maxsize=1)
def _load_model(model_name: str):
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        raise EmbeddingUnavailableError(
            "Semantic search requires sentence-transformers. Install the project requirements."
        ) from error
    return SentenceTransformer(model_name)


def _text_batches(text: str) -> Iterator[list[str]]:
    chunks = [
        text[start : start + CHUNK_SIZE].strip()
        for start in range(0, len(text), CHUNK_SIZE)
        if text[start : start + CHUNK_SIZE].strip()
    ]
    for start in range(0, len(chunks), ENCODE_BATCH_SIZE):
        yield chunks[start : start + ENCODE_BATCH_SIZE]


def embed_text(text: str) -> list[float]:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Cannot create an embedding for empty text")

    model = _load_model(EMBEDDING_MODEL)
    vector_sum: list[float] | None = None
    vector_count = 0
    for batch in _text_batches(cleaned):
        vectors = model.encode(
            batch,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        for vector in vectors.tolist():
            if vector_sum is None:
                vector_sum = [0.0] * len(vector)
            if len(vector) != len(vector_sum):
                raise RuntimeError("Embedding model returned inconsistent vector sizes")
            for index, value in enumerate(vector):
                vector_sum[index] += float(value)
            vector_count += 1

    if not vector_sum or vector_count == 0:
        raise ValueError("Document contains no text suitable for semantic search")
    mean_vector = [value / vector_count for value in vector_sum]
    magnitude = sum(value * value for value in mean_vector) ** 0.5
    if magnitude == 0:
        raise RuntimeError("Embedding model returned a zero-length vector")
    return [value / magnitude for value in mean_vector]
