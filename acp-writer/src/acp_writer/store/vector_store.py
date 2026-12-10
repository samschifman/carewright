"""Vector Store — pluggable recommendation storage and retrieval.

Default implementation uses in-memory cosine similarity for dev.
PostgreSQL + pgvector implementation for production (Phase 3.3).
"""

import logging
import math
from abc import ABC, abstractmethod
from threading import Lock

from cpg_contracts import (
    Recommendation,
    RecommendationSearchRequest,
    RecommendationSearchResponse,
    RecommendationSearchResult,
    RecommendationSummary,
)
from cpg_contracts.tracing import trace_safe

from acp_writer.store.embedding import EmbeddingProvider

logger = logging.getLogger(__name__)


class VectorStore(ABC):
    """Interface for recommendation vector storage and retrieval."""

    @abstractmethod
    def add(self, recommendation: Recommendation) -> None:
        """Embed and store a single recommendation."""

    @abstractmethod
    def add_batch(self, recommendations: list[Recommendation]) -> None:
        """Embed and store a batch of recommendations."""

    @abstractmethod
    def replace_by_cpg(self, cpg_id: str, recommendations: list[Recommendation], digest: str) -> None:
        """Replace one guideline's complete set and its published bundle digest together."""

    @abstractmethod
    def bundle_digests(self) -> list[dict]:
        """Report the count and digest of each complete bundle still held."""

    @abstractmethod
    def get(self, rec_id: str) -> Recommendation | None:
        """Retrieve a recommendation by ID."""

    @abstractmethod
    def list_all(self, source_cpg: str | None = None) -> list[Recommendation]:
        """List recommendations, optionally filtered by source CPG."""

    @abstractmethod
    def search(self, request: RecommendationSearchRequest) -> RecommendationSearchResponse:
        """Search recommendations by vector similarity + metadata filters."""

    @abstractmethod
    def delete_by_cpg(self, cpg_id: str) -> int:
        """Delete all recommendations for a CPG. Returns count deleted."""

    @abstractmethod
    def count(self) -> int:
        """Return total number of stored recommendations."""


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


class InMemoryVectorStore(VectorStore):
    """In-memory vector store using cosine similarity.

    Suitable for dev/testing with <1,000 recommendations.
    Sequential scan gives exact results at this scale.
    """

    def __init__(self, embedding_provider: EmbeddingProvider):
        self._provider = embedding_provider
        self._entries: dict[str, tuple[Recommendation, list[float]]] = {}
        self._bundle_digests: dict[str, tuple[int, str]] = {}
        self._lock = Lock()

    def add(self, recommendation: Recommendation) -> None:
        self.add_batch([recommendation])

    def add_batch(self, recommendations: list[Recommendation]) -> None:
        if not recommendations:
            return
        texts = [f"{r.title}\n{r.content}" for r in recommendations]
        embeddings = self._provider.embed(texts)
        entries = list(zip(recommendations, embeddings, strict=True))
        with self._lock:
            for rec, embedding in entries:
                previous = self._entries.get(rec.id)
                if previous is not None:
                    self._bundle_digests.pop(previous[0].source_cpg, None)
                self._bundle_digests.pop(rec.source_cpg, None)
                self._entries[rec.id] = (rec, embedding)
        logger.info("Stored %d recommendations", len(recommendations))

    @trace_safe(name="vector_store.replace_by_cpg", ids=("cpg_id",))
    def replace_by_cpg(self, cpg_id: str, recommendations: list[Recommendation], digest: str) -> None:
        if any(rec.source_cpg != cpg_id for rec in recommendations):
            raise ValueError("recommendation-source-cpg-mismatch")
        if len({rec.id for rec in recommendations}) != len(recommendations):
            raise ValueError("duplicate-recommendation-id")
        texts = [f"{rec.title}\n{rec.content}" for rec in recommendations]
        embeddings = self._provider.embed(texts) if texts else []
        replacement = {
            rec.id: (rec, embedding)
            for rec, embedding in zip(recommendations, embeddings, strict=True)
        }
        with self._lock:
            retained = {
                rec_id: entry for rec_id, entry in self._entries.items()
                if entry[0].source_cpg != cpg_id
            }
            if retained.keys() & replacement.keys():
                raise ValueError("recommendation-id-owned-by-another-cpg")
            retained.update(replacement)
            self._entries = retained
            self._bundle_digests[cpg_id] = (len(replacement), digest)

    @trace_safe(name="vector_store.bundle_digests")
    def bundle_digests(self) -> list[dict]:
        with self._lock:
            return [
                {"source_cpg": cpg_id, "count": count, "digest": digest}
                for cpg_id, (count, digest) in sorted(self._bundle_digests.items())
            ]

    def get(self, rec_id: str) -> Recommendation | None:
        with self._lock:
            entry = self._entries.get(rec_id)
            return entry[0] if entry else None

    def list_all(self, source_cpg: str | None = None) -> list[Recommendation]:
        with self._lock:
            return [
                rec for rec, _ in self._entries.values()
                if source_cpg is None or rec.source_cpg == source_cpg
            ]

    def search(self, request: RecommendationSearchRequest) -> RecommendationSearchResponse:
        query_embedding = self._provider.embed([request.query])[0]
        with self._lock:
            entries = list(self._entries.values())

        scored: list[tuple[float, Recommendation]] = []
        for rec, emb in entries:
            if request.source_cpg and rec.source_cpg != request.source_cpg:
                continue
            if request.recommendation_type and rec.recommendation_type != request.recommendation_type:
                continue
            if request.strength_in and rec.certainty:
                if rec.certainty.strength not in request.strength_in:
                    continue

            score = _cosine_similarity(query_embedding, emb)
            scored.append((score, rec))

        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[: request.top_k]

        results = [
            RecommendationSearchResult(
                recommendation=RecommendationSummary(
                    id=rec.id,
                    title=rec.title,
                    source_cpg=rec.source_cpg,
                    recommendation_type=rec.recommendation_type,
                    certainty=rec.certainty,
                ),
                score=score,
                excerpt=rec.content[:200],
            )
            for score, rec in top
        ]
        return RecommendationSearchResponse(results=results)

    def delete_by_cpg(self, cpg_id: str) -> int:
        with self._lock:
            to_delete = [rid for rid, (rec, _) in self._entries.items() if rec.source_cpg == cpg_id]
            for rid in to_delete:
                del self._entries[rid]
            self._bundle_digests.pop(cpg_id, None)
        if to_delete:
            logger.info("Deleted %d recommendations for CPG %s", len(to_delete), cpg_id)
        return len(to_delete)

    def count(self) -> int:
        with self._lock:
            return len(self._entries)
