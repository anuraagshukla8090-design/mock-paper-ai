"""
Stage 9 — EMBEDDING_GENERATION

Generates dense vector embeddings for each detected question.

The embedding text is constructed as:
    "{subject}: {chapter} — {topic}\n{question_text}"

Using subject+chapter+topic as a prefix grounds the embedding in the
syllabus domain before the question text, improving nearest-neighbour
retrieval quality for questions with heavy formula content.

Embedding Providers (set EMBEDDING_PROVIDER in .env):
    openai              — text-embedding-3-small (1536 dim)
                          Requires OPENAI_API_KEY.
    sentence_transformers — runs fully locally, no API key or GPU needed.
                          Requires `pip install sentence-transformers`.
                          Default model: all-MiniLM-L6-v2 (384 dim, ~80 MB).
                          Set SENTENCE_TRANSFORMER_MODEL for a different model.
                          IMPORTANT: set EMBEDDING_DIM to match the model.

Batching (OpenAI only):
    OpenAI embedding API supports up to 2048 inputs per call.
    We use batches of 100 for predictable latency.
    sentence-transformers encodes all texts in one call (handles internally).

Output per question (keyed by question_number):
    embedding        — list[float] of length EMBEDDING_DIM
    embedding_model  — model name string
    text_embedded    — exact string that was embedded
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.exceptions import PipelineTransientError
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

_EMBED_BATCH_SIZE = 100


# ── Embedding text builder ────────────────────────────────────────────────────

def _build_embed_text(q: dict, meta: dict) -> str:
    subject = meta.get("subject") or "Unknown"
    chapter = meta.get("chapter") or ""
    topic   = meta.get("topic")   or ""
    q_text  = (q.get("question_text") or "").strip()

    prefix = subject
    if chapter:
        prefix += f": {chapter}"
    if topic:
        prefix += f" — {topic}"

    return f"{prefix}\n{q_text}" if q_text else prefix


# ── Provider backends ─────────────────────────────────────────────────────────

def _embed_openai(texts: list[str], settings) -> list[list[float]]:
    """Embed a batch of texts via OpenAI API."""
    import openai as _openai

    client = _openai.OpenAI(api_key=settings.openai_api_key)
    try:
        response = client.embeddings.create(
            model=settings.embedding_model,
            input=texts,
        )
    except _openai.RateLimitError as exc:
        raise PipelineTransientError(f"OpenAI rate limit: {exc}")
    except (_openai.APIConnectionError, _openai.APIError) as exc:
        raise PipelineTransientError(f"OpenAI API error: {exc}")

    # Return in original order
    ordered = sorted(response.data, key=lambda x: x.index)
    return [item.embedding for item in ordered]


def _embed_sentence_transformers(texts: list[str], settings) -> list[list[float]]:
    """
    Embed texts locally using sentence-transformers.
    Model is cached in memory after first load — subsequent calls are fast.
    No API key or internet connection required after first model download.
    """
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise RuntimeError(
            "sentence-transformers not installed. "
            "Run: pip install sentence-transformers"
        )

    model_name = settings.sentence_transformer_model
    # Module-level cache to avoid reloading on every batch
    if not hasattr(_embed_sentence_transformers, "_model_cache"):
        _embed_sentence_transformers._model_cache = {}

    cache = _embed_sentence_transformers._model_cache
    if model_name not in cache:
        logger.info("Loading sentence-transformers model: %s (first load only)", model_name)
        cache[model_name] = SentenceTransformer(model_name)

    model = cache[model_name]
    vectors = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
    return [v.tolist() for v in vectors]


def _embed_batch(texts: list[str], settings) -> list[list[float]]:
    provider = settings.embedding_provider.lower()
    if provider == "openai":
        return _embed_openai(texts, settings)
    elif provider == "sentence_transformers":
        return _embed_sentence_transformers(texts, settings)
    else:
        raise ValueError(
            f"Unknown EMBEDDING_PROVIDER: {provider!r}. "
            f"Valid: 'openai', 'sentence_transformers'"
        )


# ── Stage ─────────────────────────────────────────────────────────────────────

class EmbeddingGenerationStage(BaseStage):
    stage_name = "EMBEDDING_GENERATION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings         = get_pipeline_settings()
        q_result         = ctx.get("QUESTION_DETECTION", {})
        questions        = q_result.get("detected_questions", [])
        metadata_results = ctx.get("METADATA_EXTRACTION", {}).get("metadata_results", {})

        if not questions:
            return {"embeddings": {}, "embedded_count": 0, "total_tokens": 0}

        # Build (question_number, embed_text) pairs
        pairs: list[tuple[str, str]] = []
        for q in questions:
            qnum = q["question_number"]
            meta = metadata_results.get(qnum, {})
            pairs.append((qnum, _build_embed_text(q, meta)))

        embeddings: dict[str, dict] = {}
        total_tokens = 0   # only meaningful for OpenAI (others = 0)
        provider     = settings.embedding_provider.lower()
        model_name   = (
            settings.embedding_model if provider == "openai"
            else settings.sentence_transformer_model
        )

        # sentence-transformers encodes all at once (batch internally)
        if provider == "sentence_transformers":
            texts  = [p[1] for p in pairs]
            qnums  = [p[0] for p in pairs]
            logger.info(
                "stage=%s job=%s provider=sentence_transformers model=%s count=%d",
                self.stage_name, job.id, model_name, len(texts),
            )
            vectors = _embed_batch(texts, settings)
            for qnum, vec in zip(qnums, vectors):
                embeddings[qnum] = {
                    "embedding":       vec,
                    "embedding_model": model_name,
                    "text_embedded":   dict(pairs)[qnum],
                }

        else:
            # OpenAI — process in batches
            batches = [pairs[i: i + _EMBED_BATCH_SIZE] for i in range(0, len(pairs), _EMBED_BATCH_SIZE)]
            for idx, batch in enumerate(batches):
                texts  = [p[1] for p in batch]
                qnums  = [p[0] for p in batch]
                logger.info(
                    "stage=%s job=%s provider=openai batch=%d/%d size=%d",
                    self.stage_name, job.id, idx + 1, len(batches), len(texts),
                )
                vectors = _embed_batch(texts, settings)
                for qnum, vec, text in zip(qnums, vectors, texts):
                    embeddings[qnum] = {
                        "embedding":       vec,
                        "embedding_model": model_name,
                        "text_embedded":   text,
                    }

        logger.info(
            "stage=%s job=%s provider=%s embedded=%d",
            self.stage_name, job.id, provider, len(embeddings),
        )

        return {
            "embeddings":     embeddings,
            "embedded_count": len(embeddings),
            "total_tokens":   total_tokens,
        }


EMBEDDING_GENERATION = EmbeddingGenerationStage()
