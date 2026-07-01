"""
Pipeline settings — all from environment variables.

Thresholds (confidence, weights) are NOT here.
They live in tenant_settings and are read fresh for every job.
These are infrastructure credentials and provider selection only.

LLM Providers (LLM_PROVIDER):
    openrouter   — OpenAI-compatible, routes to any model
    gemini       — Google Gemini via OpenAI-compat endpoint (free tier available)
    anthropic    — Direct Anthropic SDK (original)

Embedding Providers (EMBEDDING_PROVIDER):
    openai              — text-embedding-3-small (1536 dim, best quality)
    sentence_transformers — runs fully locally, no API key needed
                           Model: SENTENCE_TRANSFORMER_MODEL (default: all-MiniLM-L6-v2, 384 dim)

Storage Backends (STORAGE_BACKEND):
    local   — saves to STORAGE_BASE_PATH on disk
    r2      — uploads to Cloudflare R2 (S3-compatible)
"""
from __future__ import annotations

from functools import lru_cache
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class PipelineSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Database (sync — pipeline uses psycopg2) ──────────────────────────
    database_url: str = Field(..., description="PostgreSQL URL (any driver — normalised to psycopg2)")

    # ── Celery / Redis ────────────────────────────────────────────────────
    redis_url: str = Field(..., description="Redis connection URL for Celery broker + backend")

    # ── LLM Provider ──────────────────────────────────────────────────────
    # Choose one: openrouter | gemini | anthropic
    llm_provider: str = Field(
        default="openrouter",
        description="LLM provider: 'openrouter', 'gemini', or 'anthropic'",
    )

    # OpenRouter (recommended — access any model via one API key)
    openrouter_api_key:  Optional[str] = Field(default=None, description="OpenRouter API key from openrouter.ai")
    openrouter_base_url: str           = Field(default="https://openrouter.ai/api/v1")
    openrouter_model:    str           = Field(
        default="google/gemini-flash-1.5",
        description="Any model from openrouter.ai/models — e.g. anthropic/claude-3.5-sonnet, google/gemini-flash-1.5",
    )

    # Gemini (direct — free tier available at ai.google.dev)
    gemini_api_key: Optional[str] = Field(default=None, description="Google AI Studio API key")
    gemini_model:   str           = Field(default="gemini-1.5-flash")

    # Anthropic (direct — fallback / original)
    anthropic_api_key: Optional[str] = Field(default=None, description="Anthropic API key")
    anthropic_model:   str           = Field(default="claude-3-5-sonnet-20241022")

    # Shared LLM settings
    llm_timeout_seconds: int = Field(default=90,  description="LLM API call timeout")
    llm_max_retries:     int = Field(default=3,   description="LLM call retry attempts on transient error")

    # ── Embeddings ────────────────────────────────────────────────────────
    # Choose one: openai | sentence_transformers
    embedding_provider: str = Field(
        default="sentence_transformers",
        description="Embedding provider: 'openai' or 'sentence_transformers'",
    )

    # OpenAI embeddings
    openai_api_key:  Optional[str] = Field(default=None, description="OpenAI API key (needed only if EMBEDDING_PROVIDER=openai)")
    embedding_model: str           = Field(default="text-embedding-3-small")
    embedding_dim:   int           = Field(
        default=384,
        description="Embedding vector dimension — must match model: openai=1536, all-MiniLM-L6-v2=384, all-mpnet-base-v2=768",
    )

    # sentence-transformers (local, no API key, no GPU required)
    sentence_transformer_model: str = Field(
        default="all-MiniLM-L6-v2",
        description=(
            "HuggingFace sentence-transformers model. "
            "all-MiniLM-L6-v2 (384 dim, fast) | "
            "all-mpnet-base-v2 (768 dim, better) | "
            "BAAI/bge-small-en-v1.5 (384 dim, best free)"
        ),
    )

    # ── Qdrant ────────────────────────────────────────────────────────────
    qdrant_url:        str           = Field(default="http://localhost:6333", description="Qdrant server URL")
    qdrant_api_key:    Optional[str] = Field(default=None, description="Qdrant API key (cloud only — leave blank for local)")
    qdrant_collection: str           = Field(default="questions", description="Collection name")

    # ── Storage (Stage 6 — diagram crops + PDF uploads) ───────────────────
    # STORAGE_BACKEND=local  → crops saved to STORAGE_BASE_PATH on disk.
    # STORAGE_BACKEND=r2     → uploads to Cloudflare R2.
    storage_backend:   str = Field(default="local", description="Storage backend: 'local' or 'r2'")
    storage_base_path: str = Field(default="./storage", description="Base path for local file storage")

    # Cloudflare R2 (required only when STORAGE_BACKEND=r2)
    r2_account_id:        Optional[str] = Field(default=None)
    r2_access_key_id:     Optional[str] = Field(default=None)
    r2_secret_access_key: Optional[str] = Field(default=None)
    r2_bucket_name:       Optional[str] = Field(default=None)
    r2_public_url:        Optional[str] = Field(default=None)

    # ── Pipeline behaviour ────────────────────────────────────────────────
    pdf_max_size_mb:        int   = Field(default=50,   description="PDF size limit in MB")
    diagram_min_area_px:    int   = Field(default=2500, description="Min bounding-box area to keep a crop")
    formula_min_confidence: float = Field(default=0.40, description="Min LaTeX detection confidence")


@lru_cache(maxsize=1)
def get_pipeline_settings() -> PipelineSettings:
    return PipelineSettings()
