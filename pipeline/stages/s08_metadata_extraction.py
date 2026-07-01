"""
Stage 8 — METADATA_EXTRACTION

Uses Claude (via Instructor) to extract structured metadata for each
detected question:

    chapter              — e.g. "Kinematics", "Organic Chemistry - Hydrocarbons"
    topic                — e.g. "Projectile Motion", "Markovnikov's Rule"
    subject              — Physics | Chemistry | Mathematics | Biology | Other
    difficulty           — EASY | MEDIUM | HARD
    chapter_confidence   — 0.0–1.0 (model's self-reported certainty)
    topic_confidence     — 0.0–1.0
    difficulty_confidence — 0.0–1.0

Batching strategy:
    Questions are processed in batches of BATCH_SIZE (10) to balance
    API call overhead against prompt length. Each batch is one Claude
    call returning a list of structured results.

Failure handling (two levels):
    1. Batch failure  → fall back to individual calls (1 question per call).
    2. Individual failure → record null metadata (confidence 0.0).
    Neither level raises a job-level failure — Stage 11 routes low-confidence
    questions to the review queue automatically.

Rate-limit handling:
    RateLimitError → internal exponential backoff (60 s × attempt).
    APITimeoutError / APIConnectionError → raise LLMExtractionError
    (PipelineTransientError) → Celery retries the full job.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.exceptions import LLMExtractionError
from pipeline.llm_client import get_instructor_client, get_llm_model_name
from pipeline.models import IngestionJob, IngestionSet

logger = logging.getLogger(__name__)

_BATCH_SIZE = 10

# ── Instructor response models ────────────────────────────────────────────────

class SingleQuestionMeta(BaseModel):
    question_number: str = Field(
        description="Question number exactly as it appears in the input (e.g. '1', '23')"
    )
    chapter: str = Field(
        description=(
            "Chapter or unit from the standard JEE/NEET/CUET syllabus. "
            "Be specific: 'Kinematics' not 'Mechanics'; "
            "'Thermodynamics' not 'Heat'; "
            "'Organic Chemistry — Hydrocarbons' not 'Chemistry'."
        )
    )
    topic: str = Field(
        description=(
            "Specific concept or sub-topic being tested. "
            "Examples: 'Projectile Motion', 'Carnot Cycle', 'Markovnikov\\'s Rule', "
            "'Integration by Parts'."
        )
    )
    subject: Literal["Physics", "Chemistry", "Mathematics", "Biology", "Other"] = Field(
        description="Primary academic subject of the question."
    )
    difficulty: Literal["EASY", "MEDIUM", "HARD"] = Field(
        description=(
            "EASY = direct formula or single-step recall; "
            "MEDIUM = 2–3 step reasoning or concept combination; "
            "HARD = multi-concept, non-obvious approach, or tricky language."
        )
    )
    chapter_confidence: float = Field(
        ge=0.0, le=1.0,
        description=(
            "Your confidence in the chapter assignment. "
            "0.90+ = certain; 0.60–0.89 = probable; <0.60 = uncertain."
        )
    )
    topic_confidence: float = Field(
        ge=0.0, le=1.0,
        description="Your confidence in the topic assignment."
    )
    difficulty_confidence: float = Field(
        ge=0.0, le=1.0,
        description="Your confidence in the difficulty rating."
    )


class BatchMetadataResult(BaseModel):
    questions: list[SingleQuestionMeta] = Field(
        description="One entry per question in the same order as the input."
    )


# ── Prompt builders ───────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are an expert academic content categorizer for Indian competitive exams
(JEE Main, JEE Advanced, NEET, CUET).

Your task: for every question in the input, output structured metadata.
Use standard Indian competitive exam syllabus terminology.
If a question spans multiple chapters, choose the PRIMARY one being tested.
If the question text is incomplete or ambiguous, lower your confidence scores.
Always respond with every question number that was provided — never skip one.\
"""


def _format_question(q: dict, formula_results: dict) -> str:
    """Render one question as a compact text block for the LLM prompt."""
    qnum   = q["question_number"]
    qtype  = q.get("question_type", "UNKNOWN")
    body   = (q.get("question_text") or "").strip()
    lines  = [f"Q{qnum} [{qtype}]:", body]

    for opt_key, opt_text in sorted((q.get("options") or {}).items()):
        lines.append(f"  ({opt_key}) {opt_text}")

    # LaTeX hints help the model identify the domain/chapter
    fr = formula_results.get(qnum, {})
    if fr.get("has_formula"):
        sample = [
            b["latex"]
            for b in fr.get("latex_blocks", [])
            if b["confidence"] >= 0.75
        ][:4]
        if sample:
            lines.append(f"  [Math: {' | '.join(sample)}]")

    if q.get("section"):
        lines.append(f"  [Section: {q['section']}]")

    return "\n".join(lines)


def _build_user_prompt(
    questions:       list[dict],
    formula_results: dict,
    set_name:        str,
    paper_type:      str,
) -> str:
    header = (
        f"Categorize the following {len(questions)} question(s) "
        f"from: {set_name} ({paper_type})\n---"
    )
    body = "\n\n".join(
        _format_question(q, formula_results) for q in questions
    )
    prompt = f"{header}\n\n{body}"
    # Sanitise: replace non-ASCII chars so Windows cp1252 codec never fails
    # when the HTTP client writes the request body. Actual text in PG is intact.
    return prompt.encode("ascii", errors="replace").decode("ascii")


# ── LLM call with internal retry ─────────────────────────────────────────────

def _call_batch(
    client,
    model:       str,
    user_prompt: str,
    provider:    str,
) -> BatchMetadataResult:
    """Single synchronous Instructor call. Raises on any error."""
    if provider == "anthropic":
        # Anthropic uses .messages.create with system as top-level param
        return client.messages.create(
            model=model,
            max_tokens=4096,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
            response_model=BatchMetadataResult,
        )
    else:
        # OpenAI-compat (OpenRouter, Gemini) — system as first message
        return client.chat.completions.create(
            model=model,
            max_tokens=4096,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user",   "content": user_prompt},
            ],
            response_model=BatchMetadataResult,
        )


def _call_with_retry(
    client,
    model:       str,
    user_prompt: str,
    max_retries: int,
    stage_name:  str,
    job_id:      str,
    provider:    str,
) -> BatchMetadataResult:
    """
    Call _call_batch with exponential backoff on rate-limit errors.
    Handles both Anthropic and OpenAI-compat exceptions.
    """
    import openai as _openai
    try:
        import anthropic as ant
        _ant_rate  = ant.RateLimitError
        _ant_conn  = (ant.APITimeoutError, ant.APIConnectionError)
    except ImportError:
        _ant_rate = type(None)  # never matched
        _ant_conn = (type(None),)

    for attempt in range(max_retries + 1):
        try:
            return _call_batch(client, model, user_prompt, provider)

        except (_ant_rate, _openai.RateLimitError):
            if attempt < max_retries:
                wait_s = 60 * (attempt + 1)
                logger.warning(
                    "stage=%s job=%s rate_limit attempt=%d/%d sleeping=%ds",
                    stage_name, job_id, attempt + 1, max_retries, wait_s,
                )
                time.sleep(wait_s)
            else:
                raise LLMExtractionError(
                    "LLM rate limit exceeded after all retries",
                    context={"provider": provider, "max_retries": max_retries},
                )

        except (*_ant_conn, _openai.APIConnectionError, _openai.APITimeoutError) as exc:
            raise LLMExtractionError(
                f"LLM connectivity error: {exc}",
                context={"provider": provider, "error_type": type(exc).__name__},
            )

        except Exception as exc:
            raise LLMExtractionError(
                f"Unexpected LLM error: {exc}",
                context={"provider": provider, "error_type": type(exc).__name__},
            )

    raise LLMExtractionError("LLM call failed")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _null_meta() -> dict:
    """Returned when LLM fails for a question after all fallbacks."""
    return {
        "chapter":               None,
        "topic":                 None,
        "subject":               None,
        "difficulty":            None,
        "chapter_confidence":    0.0,
        "topic_confidence":      0.0,
        "difficulty_confidence": 0.0,
        "llm_error":             True,
    }


def _meta_from_result(m: SingleQuestionMeta) -> dict:
    return {
        "chapter":               m.chapter,
        "topic":                 m.topic,
        "subject":               m.subject,
        "difficulty":            m.difficulty,
        "chapter_confidence":    round(m.chapter_confidence, 3),
        "topic_confidence":      round(m.topic_confidence, 3),
        "difficulty_confidence": round(m.difficulty_confidence, 3),
        "llm_error":             False,
    }


def _process_batch(
    client,
    settings,
    batch:           list[dict],
    formula_results: dict,
    set_name:        str,
    paper_type:      str,
    stage_name:      str,
    job_id:          str,
) -> dict[str, dict]:
    """
    Run one batch call. On failure, fall back to individual calls.
    Always returns a full {question_number: meta} dict for all questions in batch.
    """
    results: dict[str, dict] = {}

    user_prompt = _build_user_prompt(batch, formula_results, set_name, paper_type)

    provider    = settings.llm_provider
    model_name  = get_llm_model_name()

    try:
        batch_result = _call_with_retry(
            client, model_name, user_prompt,
            settings.llm_max_retries, stage_name, job_id,
            provider=provider,
        )
        result_map = {r.question_number: r for r in batch_result.questions}
        for q in batch:
            qnum = q["question_number"]
            if qnum in result_map:
                results[qnum] = _meta_from_result(result_map[qnum])
            else:
                logger.warning(
                    "stage=%s job=%s qnum=%s missing from batch LLM response",
                    stage_name, job_id, qnum,
                )
                results[qnum] = _null_meta()

    except LLMExtractionError as batch_exc:
        logger.warning(
            "stage=%s job=%s batch_failed=%s — falling back to individual calls",
            stage_name, job_id, batch_exc,
        )
        # Individual fallback
        for q in batch:
            qnum        = q["question_number"]
            ind_prompt  = _build_user_prompt([q], formula_results, set_name, paper_type)
            try:
                ind_result = _call_with_retry(
                    client, model_name, ind_prompt,
                    max_retries=1, stage_name=stage_name, job_id=job_id,
                    provider=provider,
                )
                if ind_result.questions:
                    results[qnum] = _meta_from_result(ind_result.questions[0])
                else:
                    results[qnum] = _null_meta()
            except Exception as ind_exc:
                logger.warning(
                    "stage=%s job=%s qnum=%s individual_failed=%s — null metadata",
                    stage_name, job_id, qnum, ind_exc,
                )
                results[qnum] = _null_meta()

    return results


# ── Stage class ───────────────────────────────────────────────────────────────

class MetadataExtractionStage(BaseStage):
    stage_name = "METADATA_EXTRACTION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings = get_pipeline_settings()

        q_result         = ctx.get("QUESTION_DETECTION", {})
        questions        = q_result.get("detected_questions", [])
        formula_results  = ctx.get("FORMULA_EXTRACTION", {}).get("formula_results", {})

        if not questions:
            logger.info("stage=%s job=%s no_questions — skipping LLM", self.stage_name, job.id)
            return {"metadata_results": {}, "processed": 0, "llm_errors": 0}

        # Load ingestion set for context (set_name, paper_type)
        ingestion_set = session.get(IngestionSet, job.set_id)
        set_name   = getattr(ingestion_set, "set_name",   "Unknown Paper") if ingestion_set else "Unknown Paper"
        paper_type = str(getattr(ingestion_set, "paper_type", "UNKNOWN"))  if ingestion_set else "UNKNOWN"

        client = get_instructor_client()
        metadata_results: dict[str, dict] = {}

        # Split into batches
        batches = [
            questions[i : i + _BATCH_SIZE]
            for i in range(0, len(questions), _BATCH_SIZE)
        ]

        for idx, batch in enumerate(batches):
            logger.info(
                "stage=%s job=%s batch=%d/%d questions_in_batch=%d",
                self.stage_name, job.id, idx + 1, len(batches), len(batch),
            )
            batch_results = _process_batch(
                client, settings, batch, formula_results,
                set_name, paper_type, self.stage_name, str(job.id),
            )
            metadata_results.update(batch_results)

        llm_errors = sum(1 for m in metadata_results.values() if m.get("llm_error"))
        logger.info(
            "stage=%s job=%s processed=%d llm_errors=%d",
            self.stage_name, job.id, len(metadata_results), llm_errors,
        )

        return {
            "metadata_results": metadata_results,
            "processed":        len(metadata_results),
            "llm_errors":       llm_errors,
        }


METADATA_EXTRACTION = MetadataExtractionStage()
