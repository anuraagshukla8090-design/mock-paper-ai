"""
Stage 5 — ANSWER_EXTRACTION

Extracts correct answers for each detected question. MEMORY_BASED PDFs have
two possible answer sources, tried in priority order:

  1. INLINE  — Answer declared at the end of the question/options block
               e.g. "Answer: (c)", "Ans: C", "Answer: 42"
               Confidence: 0.95 (MCQ multi), 0.93 (MCQ single), 0.90 (integer)

  2. ANSWER_KEY_SECTION — A dedicated answer key block in the same PDF
               e.g. "1.(c)  2.(a)  3.42"
               Confidence: 0.85 (MCQ), 0.82 (integer)

If neither source yields an answer, the question is recorded with confidence
0.0 and source NOT_FOUND. Stage 11 (CONFIDENCE_ROUTING) will compute
answer_mapping_confidence from this and route low-confidence questions to
the review queue.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

# ── Inline answer patterns ────────────────────────────────────────────────────

# MCQ letter in parens: "Ans. (A)", "Ans. (B,C)", "Ans: (a)"
_INLINE_MCQ_PAREN_RE = re.compile(
    r"\b[Aa]ns(?:wer)?[.:\s]+\s*\(([A-Da-d])\)",
)

# MCQ bare letter: "Ans: A", "Ans: A,C", "Answer: (A)(C)"
_INLINE_MCQ_RE = re.compile(
    r"\b[Aa]ns(?:wer)?[.:\s]\s*((?:[\(\[]?[A-Da-d][\)\]]?(?:[,\s]and\s*)?)+)",
)

# Integer in parens — most common JEE format: "Ans. (2)", "Ans. (36)"
_INLINE_INT_PAREN_RE = re.compile(
    r"\b[Aa]ns(?:wer)?[.:\s]+\s*\(([+-]?\d+(?:\.\d+)?)\)",
)

# Integer bare: "Answer: 42", "Ans: -3.5"
_INLINE_INT_RE = re.compile(
    r"\b[Aa]ns(?:wer)?[.:\s]\s*([+-]?\d+(?:\.\d+)?)\b",
)

# ── Answer key section patterns ───────────────────────────────────────────────
# Matches: "1. (c)", "1) c", "1 → C", "1.A,C", "1. 42"
_KEY_ENTRY_RE = re.compile(
    r"""
    (?:^|\s)                                        # line start or whitespace
    (?P<qnum>\d{1,3})                               # question number
    [\.\)\s→\-:]+                                   # separator
    (?P<ans>
        (?:[\(\[]?[A-Da-d][\)\]]?(?:[,\s]+)?){1,4} # MCQ options
        | [+-]?\d+(?:\.\d+)?                        # integer
    )
    """,
    re.VERBOSE | re.IGNORECASE | re.MULTILINE,
)


def _parse_inline_answer(text: str) -> dict:
    """
    Scan text for inline answer declarations.
    Priority order:
      1. Ans. (A)   — MCQ letter in parens   → MCQ answer
      2. Ans. (2)   — digit(s) in parens     → integer answer  ← most common JEE
      3. Ans: A,C   — bare letters            → MCQ answer
      4. Ans: 42    — bare number             → integer answer
    """
    # 1. MCQ letter in parens: "Ans. (A)"
    m = _INLINE_MCQ_PAREN_RE.search(text)
    if m:
        opt = m.group(1).upper()
        return {
            "correct_options": [opt],
            "integer_answer":  None,
            "confidence":      0.93,
            "source":          "INLINE",
        }

    # 2. Integer in parens: "Ans. (36)" — must check before bare MCQ to avoid
    #    treating a numbered option like (2) as MCQ letter
    m = _INLINE_INT_PAREN_RE.search(text)
    if m:
        try:
            val = float(m.group(1))
            return {
                "correct_options": None,
                "integer_answer":  val,
                "confidence":      0.90,
                "source":          "INLINE",
            }
        except ValueError:
            pass

    # 3. MCQ bare letter: "Ans: A" or "Ans: A,C"
    m = _INLINE_MCQ_RE.search(text)
    if m:
        raw  = m.group(1)
        opts = sorted(set(re.findall(r"[A-Da-d]", raw, re.IGNORECASE)))
        opts = [o.upper() for o in opts]
        if opts:
            return {
                "correct_options": opts,
                "integer_answer":  None,
                "confidence":      0.95 if len(opts) > 1 else 0.93,
                "source":          "INLINE",
            }

    # 4. Integer bare: "Ans: 42"
    m = _INLINE_INT_RE.search(text)
    if m:
        try:
            val = float(m.group(1))
            return {
                "correct_options": None,
                "integer_answer":  val,
                "confidence":      0.90,
                "source":          "INLINE",
            }
        except ValueError:
            pass

    return {}


def _parse_key_section(key_blocks: list[str]) -> dict[str, dict]:
    """
    Parse answer key section text into {question_number: answer_dict}.
    Handles: "1.(c)  2.(a)  3.42  4.(A)(C)"
    """
    combined = "\n".join(key_blocks)
    answers: dict[str, dict] = {}

    for m in _KEY_ENTRY_RE.finditer(combined):
        qnum    = m.group("qnum")
        raw_ans = m.group("ans").strip()

        # Try MCQ options first
        opts = re.findall(r"[A-Da-d]", raw_ans, re.IGNORECASE)
        if opts:
            answers[qnum] = {
                "correct_options": sorted(set(o.upper() for o in opts)),
                "integer_answer":  None,
                "confidence":      0.85,
                "source":          "ANSWER_KEY_SECTION",
            }
            continue

        # Try integer
        try:
            val = float(raw_ans)
            answers[qnum] = {
                "correct_options": None,
                "integer_answer":  val,
                "confidence":      0.82,
                "source":          "ANSWER_KEY_SECTION",
            }
        except ValueError:
            pass

    return answers


class AnswerExtractionStage(BaseStage):
    stage_name = "ANSWER_EXTRACTION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        q_result   = ctx.get("QUESTION_DETECTION", {})
        questions  = q_result.get("detected_questions", [])
        key_blocks = q_result.get("answer_key_blocks", [])

        # Parse answer key section once (lower priority than inline)
        key_answers = _parse_key_section(key_blocks) if key_blocks else {}
        if key_answers:
            logger.info(
                "stage=%s job=%s answer_key_section_entries=%d",
                self.stage_name, job.id, len(key_answers),
            )

        answers: dict[str, dict] = {}
        found   = 0
        missing = 0

        for q in questions:
            qnum = q["question_number"]

            # Build full searchable text: question body + options
            options_text = " ".join(
                f"({k}) {v}" for k, v in (q.get("options") or {}).items()
            )
            full_text = (q.get("raw_text") or "") + "\n" + options_text

            # Priority 1: inline answer
            answer = _parse_inline_answer(full_text)

            # Priority 2: answer key section
            if not answer:
                answer = key_answers.get(qnum, {})

            if answer:
                answers[qnum] = answer
                found += 1
            else:
                answers[qnum] = {
                    "correct_options": None,
                    "integer_answer":  None,
                    "confidence":      0.0,
                    "source":          "NOT_FOUND",
                }
                missing += 1

        logger.info(
            "stage=%s job=%s total=%d answers_found=%d missing=%d",
            self.stage_name, job.id, len(questions), found, missing,
        )

        return {
            "answers":       answers,
            "found_count":   found,
            "missing_count": missing,
        }


ANSWER_EXTRACTION = AnswerExtractionStage()
