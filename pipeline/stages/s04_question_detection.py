"""
Stage 4 — QUESTION_DETECTION

Isolates individual questions from the structured layout blocks produced by
Stage 3. Handles:
  - Standard numbered questions: "1.", "Q1", "Question 1"
  - Sub-questions: "Q3(a)", "3a.", grouped under their parent
  - MCQ options: (A)(B)(C)(D) or A. B. C. D.
  - Question type classification: SINGLE_CORRECT, MULTIPLE_CORRECT, INTEGER,
    MATCHING, ASSERTION_REASON

Algorithm:
  1. Flatten all typed blocks from all structured_pages in reading order.
  2. Walk with a state machine — new question starts when a QUESTION_BLOCK
     boundary pattern matches; CONTENT blocks accumulate into the current Q.
  3. After grouping, extract options from the accumulated text.
  4. Classify question type from body text + presence of options.
  5. Group sub-questions (e.g. Q3a, Q3b) under their parent question number.

ANSWER_KEY blocks are collected and passed to Stage 5.
Questions that span page boundaries are handled naturally by the flat walk.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

# ── Question boundary pattern ─────────────────────────────────────────────────
# Allows up to 50 leading spaces — pdfplumber layout mode pads columns:
# left column ~5 spaces, right column ~42 spaces on A4 two-column papers.
_Q_START_RE = re.compile(
    r"^\s{0,50}"                        # generous leading whitespace
    r"(?:"
    r"(?:Q\.?\s*)(?P<qnum_q>\d{1,3})(?P<sub_q>[a-d])?\s*[.):\s]\s"  # Q1. / Q1) / Q1:
    r"|(?P<qnum_n>\d{1,3})(?P<sub_n>[a-d])?[.)]\s"                   # 27. / 27) / 1a.
    r"|Question\s+(?P<qnum_w>\d{1,3})\s*\.?\s"                       # Question 1
    r")",
    re.IGNORECASE,
)

# ── Option extraction ─────────────────────────────────────────────────────────
_OPTION_RE = re.compile(
    r"""
    ^\s*
    [\(\[]?             # optional open bracket
    ([A-Da-d])          # option letter
    [\)\]\.]            # closing bracket or dot
    \s+
    (.*)                # option text
    """,
    re.VERBOSE,
)

# ── Question type classifiers ─────────────────────────────────────────────────
_MULTIPLE_CORRECT_RE = re.compile(
    r"\b(?:one\s+or\s+more|may\s+be\s+correct|all\s+correct|"
    r"select\s+all|more\s+than\s+one|could\s+be\s+correct)\b",
    re.IGNORECASE,
)
_ASSERTION_RE = re.compile(r"\b(?:assertion|reason)\b", re.IGNORECASE)
_MATCHING_RE  = re.compile(
    r"\b(?:column[-\s]?[iI]+|match\s+the\s+(?:following|list)|list[-\s]?[iI]+)\b",
    re.IGNORECASE,
)


def _parse_q_start(line: str) -> tuple[str | None, str | None]:
    """Return (question_number, sub_label) or (None, None).

    Rejects bare small numbers (< 5) to avoid matching PDF page numbers
    or option labels like '(1)' or '(2)' that the regex might catch.
    """
    m = _Q_START_RE.match(line)
    if not m:
        return None, None
    qnum = m.group("qnum_q") or m.group("qnum_n") or m.group("qnum_w")
    sub  = m.group("sub_q")  or m.group("sub_n")  or None
    # Reject very small numbers — likely page numbers or option labels
    try:
        if int(qnum) < 5:
            return None, None
    except (ValueError, TypeError):
        pass
    return qnum, (sub.lower() if sub else None)


def _extract_options(lines: list[str]) -> tuple[list[str], dict[str, str]]:
    """
    Separate option lines from question body lines.
    Returns (body_lines, {A: text, B: text, ...}).
    """
    body_lines:  list[str]      = []
    options:     dict[str, str] = {}
    current_key: str | None     = None
    current_val: list[str]      = []

    for line in lines:
        m = _OPTION_RE.match(line)
        if m:
            if current_key is not None:
                options[current_key] = " ".join(current_val).strip()
            current_key = m.group(1).upper()
            current_val = [m.group(2).strip()]
        elif current_key is not None:
            stripped = line.strip()
            if stripped:
                current_val.append(stripped)
        else:
            body_lines.append(line)

    if current_key is not None and current_val:
        options[current_key] = " ".join(current_val).strip()

    return body_lines, options


def _classify_type(body: str, options: dict[str, str]) -> str:
    if _ASSERTION_RE.search(body):
        return "ASSERTION_REASON"
    if _MATCHING_RE.search(body):
        return "MATCHING"
    if _MULTIPLE_CORRECT_RE.search(body):
        return "MULTIPLE_CORRECT"
    if options:
        return "SINGLE_CORRECT"
    return "INTEGER"


class QuestionDetectionStage(BaseStage):
    stage_name = "QUESTION_DETECTION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        layout_result    = ctx.get("LAYOUT_ANALYSIS", {})
        structured_pages = layout_result.get("structured_pages", [])

        if not structured_pages:
            from pipeline.exceptions import PipelineStageError
            raise PipelineStageError("No structured pages received from LAYOUT_ANALYSIS.")

        # ── 1. Flatten all blocks in reading order ────────────────────────
        flat_blocks: list[dict] = [
            {**block, "page_number": page["page_number"]}
            for page in structured_pages
            for block in page["blocks"]
        ]

        # ── 2. Walk blocks with a state machine ───────────────────────────
        raw_questions:    list[dict] = []
        answer_key_blocks: list[str] = []
        current_section  = ""
        in_question      = False
        in_answer_key    = False
        current_q_number = ""
        current_q_sub:   str | None  = None
        current_lines:   list[str]   = []
        current_page     = 1

        def finalize() -> None:
            nonlocal in_question, current_q_number, current_q_sub, current_lines
            if not current_lines or not current_q_number:
                return
            body_lines, options = _extract_options(current_lines)
            body = "\n".join(body_lines).strip()
            raw_questions.append({
                "question_number": current_q_number,
                "sub_label":       current_q_sub,
                "question_text":   body,
                "options":         options or None,
                "question_type":   _classify_type(body, options),
                "page_number":     current_page,
                "section":         current_section,
                "raw_text":        "\n".join(current_lines).strip(),
            })
            current_lines    = []
            current_q_number = ""
            current_q_sub    = None
            in_question      = False

        for block in flat_blocks:
            btype = block["type"]
            btext = block["text"]
            bpage = block["page_number"]

            if btype == "ANSWER_KEY":
                in_answer_key = True
                finalize()
                answer_key_blocks.append(btext)
                continue

            if in_answer_key:
                answer_key_blocks.append(btext)
                continue

            if btype in ("HEADER_FOOTER", "BLANK", "INSTRUCTIONS"):
                continue

            if btype == "SECTION_HEADER":
                current_section = btext.strip()
                continue

            # Check whether this block starts a new question
            first_line   = btext.split("\n")[0]
            qnum, sub    = _parse_q_start(first_line)

            if qnum is not None:
                finalize()
                in_question      = True
                current_q_number = qnum
                current_q_sub    = sub
                current_page     = bpage
                current_lines    = btext.split("\n")
            elif in_question:
                # CONTENT or FIGURE_LABEL continuation of current question
                current_lines.extend(btext.split("\n"))
            # else: content before first question — skip

        finalize()  # flush last question

        # ── 3. Group sub-questions under their parent ─────────────────────
        final_questions: list[dict]      = []
        parent_map: dict[str, dict]      = {}

        for q in raw_questions:
            if q["sub_label"]:
                parent_num = q["question_number"]
                if parent_num not in parent_map:
                    parent = {
                        "question_number":  parent_num,
                        "sub_label":        None,
                        "question_text":    "",
                        "options":          None,
                        "question_type":    "SINGLE_CORRECT",
                        "page_number":      q["page_number"],
                        "section":          q["section"],
                        "raw_text":         "",
                        "has_sub_questions": True,
                        "sub_questions":    [],
                    }
                    parent_map[parent_num] = parent
                    final_questions.append(parent)
                parent_map[parent_num]["sub_questions"].append(q)
            else:
                q["has_sub_questions"] = False
                q["sub_questions"]     = []
                final_questions.append(q)

        total_sub = sum(len(q.get("sub_questions", [])) for q in final_questions)
        logger.info(
            "stage=%s job=%s questions=%d sub_questions=%d answer_key_blocks=%d",
            self.stage_name, job.id,
            len(final_questions), total_sub, len(answer_key_blocks),
        )

        return {
            "detected_questions": final_questions,
            "answer_key_blocks":  answer_key_blocks,
            "total_detected":     len(final_questions),
        }


QUESTION_DETECTION = QuestionDetectionStage()
