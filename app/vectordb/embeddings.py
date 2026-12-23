"""Embeddings: text -> vectors.

An embedding turns a piece of text into a list of numbers (a vector) so that
texts with similar meaning end up with similar vectors. The vector database
uses these to find the chunks most relevant to a user's question.

EMBEDDING_MODEL picks the backend:
  fastembed:BAAI/bge-small-en-v1.5   local ONNX model, no API key
  hash                               bag-of-words hashing, no model at all (tests / offline)
  openai:text-embedding-3-small      hosted

How the pieces fit together:
  get_embedder()  -> the one shared Embedder for the whole app
  Embedder        -> what the rest of the app calls (embed_documents / embed_query)
  Backend         -> the thing that actually produces vectors (FastEmbed / Hash / OpenAI)
"""

from __future__ import annotations

import hashlib
import math
import re
from functools import cached_property, lru_cache
from typing import Protocol

from langsmith import traceable

from app.config import get_settings

# Used when EMBEDDING_MODEL is not set in the settings.
DEFAULT_MODEL = "fastembed:BAAI/bge-small-en-v1.5"

# Matches one "word": a run of lowercase letters and digits. Used by HashBackend.
_WORD = re.compile(r"[a-z0-9]+")


# --- LangSmith trace helpers -------------------------------------------------
# Vectors are hundreds of floats each, so logging them in full would bloat the
# traces. These helpers replace the real output with a small summary instead.


def _count_only(vectors: list[list[float]]) -> dict[str, int]:
    """Trace summary for a batch: how many vectors, and how long each one is."""
    return {"vector_count": len(vectors), "dimension": len(vectors[0]) if vectors else 0}


def _dimension_only(vector: list[float]) -> dict[str, int]:
    """Trace summary for a single vector: just its length."""
    return {"dimension": len(vector)}


# --- Backends ----------------------------------------------------------------


class Backend(Protocol):
    """The shape every backend must have: a list of texts in, one vector per text out.

    This is a Protocol, so backends don't need to inherit from it. Any class
    with a matching `embed` method counts as a Backend.
    """

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedBackend:
    """Runs an embedding model locally on this machine (no API key, no network calls)."""

    def __init__(self, model: str, batch_size: int = 16, threads: int = 0) -> None:
        # Imported here, not at the top of the file, so the app can start
        # without fastembed installed when a different backend is in use.
        from fastembed import TextEmbedding

        # Downloads the model on first use, then loads it from the local cache.
        # threads=None lets the model use every CPU core.
        self.model = TextEmbedding(model, threads=threads or None)
        # fastembed's default batch is 256 texts, which can need ~2 GB of memory for long chunks
        # and gets the server killed on a 512 MB host. A small batch is barely slower.
        self.batch_size = batch_size

    def embed(self, texts: list[str]) -> list[list[float]]:
        # fastembed yields numpy arrays; convert each one to a plain Python list.
        return [vector.tolist() for vector in self.model.embed(texts, batch_size=self.batch_size)]


class HashBackend:
    """A fake "model" for tests and offline use: counts words into fixed buckets.

    It only captures which words appear, not what they mean, so search quality
    is poor. Its advantages are that it is instant, needs no download, and
    always gives the same vector for the same text.
    """

    def __init__(self, dimension: int = 256) -> None:
        self.dimension = dimension  # length of every vector this backend produces

    def _one(self, text: str) -> list[float]:
        """Embed a single text."""
        vector = [0.0] * self.dimension

        for word in _WORD.findall(text.lower()):
            # Hash the word to a big number, then wrap it into the range
            # 0..dimension-1 to pick a bucket. The same word always lands in
            # the same bucket; different words may occasionally share one.
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dimension] += 1.0

        # Scale the vector to length 1 so long and short texts are comparable.
        # `or 1.0` avoids dividing by zero when the text has no words.
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]


class OpenAIBackend:
    """Calls OpenAI's hosted embedding API (needs OPENAI_API_KEY and network access)."""

    def __init__(self, model: str) -> None:
        # Lazy import, for the same reason as in FastEmbedBackend.
        from langchain_openai import OpenAIEmbeddings

        # chunk_size=100 -> send at most 100 texts per API request.
        self.model = OpenAIEmbeddings(model=model, chunk_size=100)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self.model.embed_documents(texts)


def _backend(name: str, batch_size: int = 16, threads: int = 0) -> Backend:
    """Build the backend described by an EMBEDDING_MODEL value such as "openai:text-embedding-3-small"."""
    # Split "kind:model" at the first colon.
    #   "fastembed:BAAI/bge-small-en-v1.5" -> kind="fastembed", model="BAAI/bge-small-en-v1.5"
    #   "hash"                             -> kind="hash",      model=""
    kind, _, model = name.partition(":")

    if kind == "hash":
        return HashBackend()
    if kind == "fastembed":
        # `model or ...` falls back to a default when only "fastembed" was given.
        return FastEmbedBackend(model or "BAAI/bge-small-en-v1.5", batch_size, threads)
    if kind == "openai":
        return OpenAIBackend(model or "text-embedding-3-small")
    return OpenAIBackend(name)  # a bare name is treated as an OpenAI model, as before


# --- Public API --------------------------------------------------------------


class Embedder:
    """What the rest of the app uses. Wraps a backend and adds tracing."""

    def __init__(self, model: str, batch_size: int = 16, threads: int = 0) -> None:
        self.name = model  # the full EMBEDDING_MODEL string, e.g. "hash"
        self.backend = _backend(model, batch_size, threads)

    @cached_property
    def dimension(self) -> int:
        """Length of the vectors this model produces.

        Found by embedding a throwaway word and measuring the result.
        cached_property means this runs once, on first access, and the answer
        is reused afterwards.
        """
        return len(self.backend.embed(["example"])[0])

    # @traceable records each call in LangSmith; process_outputs swaps the raw
    # vectors for the small summaries defined at the top of this file.
    @traceable(run_type="embedding", name="embed_documents", process_outputs=_count_only)
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed many texts at once (used when indexing document chunks)."""
        # Skip the backend call entirely for an empty list.
        return self.backend.embed(texts) if texts else []

    @traceable(run_type="embedding", name="embed_query", process_outputs=_dimension_only)
    def embed_query(self, text: str) -> list[float]:
        """Embed a single text (used for the user's search question)."""
        # Backends work on lists, so wrap the text in one and unwrap the result.
        return self.backend.embed([text])[0]


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    """Return the app-wide Embedder.

    lru_cache(maxsize=1) means the Embedder is built on the first call and the
    same object is returned every time after that, so the model is only loaded
    once.
    """
    settings = get_settings()
    return Embedder(
        settings.embedding_model or DEFAULT_MODEL, settings.embedding_batch_size, settings.embedding_threads
    )
