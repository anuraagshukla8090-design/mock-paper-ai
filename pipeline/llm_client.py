"""
Multi-provider LLM client factory.

Supported providers (set via LLM_PROVIDER env var):
    openrouter    — OpenAI-compatible API aggregator (recommended)
                    Supports Claude, GPT-4o, Gemini, Llama, etc.
                    Set OPENROUTER_MODEL to any model on openrouter.ai/models
    gemini        — Google Gemini via their OpenAI-compatible REST endpoint
                    No extra SDK required — uses openai package
    anthropic     — Direct Anthropic API (original default)

All providers return an Instructor-wrapped client so Stage 8 code
(structured extraction via Pydantic models) works identically across
all providers.

Embeddings are handled separately in Stage 9 (not here).
"""
from __future__ import annotations

import instructor
from instructor import Mode

from pipeline.config import get_pipeline_settings


def get_instructor_client() -> instructor.Instructor:
    """
    Return an Instructor-wrapped LLM client for the configured provider.

    Created fresh per-call — Celery workers fork after import and sharing
    connection objects across forks causes SSL / resource-leak errors.
    """
    settings = get_pipeline_settings()
    provider = settings.llm_provider.lower()

    if provider == "anthropic":
        import anthropic
        raw = anthropic.Anthropic(
            api_key    = settings.anthropic_api_key,
            timeout    = settings.llm_timeout_seconds,
            max_retries = 0,
        )
        return instructor.from_anthropic(raw, mode=Mode.ANTHROPIC_TOOLS)

    elif provider == "openrouter":
        import httpx
        import openai
        raw = openai.OpenAI(
            api_key  = settings.openrouter_api_key,
            base_url = settings.openrouter_base_url,
            timeout  = settings.llm_timeout_seconds,
            max_retries = 0,
            default_headers = {
                "HTTP-Referer": "https://github.com/mock-paper",
                "X-Title":      "Mock Paper - Assessment Intelligence Platform",
            },
            http_client = httpx.Client(
                headers={"Accept-Charset": "utf-8"},
            ),
        )
        return instructor.from_openai(raw, mode=Mode.JSON)

    elif provider == "gemini":
        import openai
        raw = openai.OpenAI(
            api_key  = settings.gemini_api_key,
            base_url = "https://generativelanguage.googleapis.com/v1beta/openai/",
            timeout  = settings.llm_timeout_seconds,
            max_retries = 0,
        )
        return instructor.from_openai(raw, mode=Mode.JSON)

    else:
        raise ValueError(
            f"Unknown LLM_PROVIDER: {provider!r}. "
            f"Valid values: 'openrouter', 'gemini', 'anthropic'"
        )


def get_llm_model_name() -> str:
    """Return the model name string to use in API calls."""
    settings = get_pipeline_settings()
    provider = settings.llm_provider.lower()
    if provider == "anthropic":
        return settings.anthropic_model
    elif provider == "openrouter":
        return settings.openrouter_model
    elif provider == "gemini":
        return settings.gemini_model
    return "unknown"
