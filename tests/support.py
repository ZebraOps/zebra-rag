"""Deterministic, fully offline stand-ins for the external services.

The production RAG pipeline talks to a hosted embedding endpoint and an LLM
endpoint.  Tests must never hit the network, so embedding is replaced with a
deterministic hashed bag-of-tokens vector and the LLM with a canned answer.
The vectors are *meaningful* for cosine distance: texts sharing tokens end up
closer together than texts that share nothing, which is what makes the
retrieval assertions possible.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Dict, List, Optional

# Must match app.models.document.Chunk.embedding -> Vector(1536)
VECTOR_DIM = 1536

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


def fake_vector(text: str) -> List[float]:
    """Hash every token into a fixed-dimension, L2-normalised vector."""
    vec = [0.0] * VECTOR_DIM
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % VECTOR_DIM
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[index] += sign

    norm = math.sqrt(sum(value * value for value in vec))
    if norm == 0.0:  # empty text / no tokens -> unit vector on dim 0
        vec[0] = 1.0
        return vec
    return [value / norm for value in vec]


def cosine_similarity(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class FakeEmbeddingService:
    """Same surface as TencentEmbeddingService, zero network calls."""

    def __init__(self) -> None:
        self.calls: List[List[str]] = []

    async def embed_text(self, text: str) -> List[float]:
        return fake_vector(text)

    async def embed_query(self, query: str) -> List[float]:
        return fake_vector(query)

    async def embed_batch(
        self, texts: List[str], batch_size: Optional[int] = None
    ) -> List[List[float]]:
        self.calls.append(list(texts))
        return [fake_vector(text) for text in texts]


class FakeLLMClient:
    """Records the prompt and returns a deterministic answer string."""

    def __init__(self) -> None:
        self.prompts: List[Dict[str, str]] = []

    async def chat_completion(self, messages, **kwargs) -> str:
        self.prompts.append({"messages": messages})
        return "FAKE_COMPLETION"

    async def generate_answer(
        self, question: str, context: str, system_prompt: Optional[str] = None
    ) -> str:
        self.prompts.append({"question": question, "context": context})
        return f"FAKE_ANSWER[{question}]ctx_chars={len(context)}"
