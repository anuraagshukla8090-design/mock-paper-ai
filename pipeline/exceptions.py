"""
Pipeline exception hierarchy.

PipelineStageError   — non-retryable. Job moves to FAILED.
PipelineTransientError — retryable. Celery retries the full task.

The distinction matters: LLM rate limits are transient; malformed
PDFs are not. Celery's retry mechanism only fires for transient errors.
"""
from __future__ import annotations

from typing import Any


class PipelineError(Exception):
    """Base class for all pipeline errors."""

    def __init__(self, message: str, context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.context: dict[str, Any] = context or {}


class PipelineStageError(PipelineError):
    """
    Non-retryable error. The job is marked FAILED immediately.

    Use for: file not found, invalid PDF, schema validation failure,
    unsupported document format, unrecoverable parse error.
    """


class PipelineTransientError(PipelineError):
    """
    Retryable error. Celery will retry the task with backoff.

    Use for: network timeout, DB connection failure, LLM rate limit,
    Qdrant unavailable, temporary storage I/O error.
    """


class DuplicateQuestionError(PipelineStageError):
    """
    Raised when a question's content hash matches an existing question.
    The duplicate is skipped; processing continues for other questions.
    Not a job-level failure.
    """
    def __init__(self, existing_question_id: str, content_hash: str) -> None:
        super().__init__(
            f"Duplicate of existing question {existing_question_id}",
            context={"existing_question_id": existing_question_id, "content_hash": content_hash},
        )
        self.existing_question_id = existing_question_id
        self.content_hash = content_hash


class LLMExtractionError(PipelineTransientError):
    """LLM call failed or returned unparseable structured output."""


class PDFExtractionError(PipelineStageError):
    """pdfplumber could not extract text from the document."""


class StorageError(PipelineTransientError):
    """Diagram file could not be written to storage."""
