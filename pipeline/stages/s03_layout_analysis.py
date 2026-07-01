"""
Stage 3 — LAYOUT_ANALYSIS  (with 2-column layout support)

Segments the raw extracted text into structured layout blocks per page.

Key improvement over previous version:
    Two-column layout detection and splitting.

    Many JEE/NEET exam PDFs use a 2-column layout. PyMuPDF (Stage 2) returns
    word-level bounding boxes, which lets us detect the column midpoint and
    reconstruct each column as an independent text stream before block
    classification.

    Algorithm:
        1. Detect if page is 2-column (word x-coordinates cluster into two groups)
        2. Split words into LEFT (x0 < midpoint) and RIGHT (x0 >= midpoint)
        3. Sort each column's words by (y0, x0) — reading order
        4. Reconstruct text lines for each column separately
        5. Classify blocks in LEFT column, then RIGHT column (top-to-bottom)
        6. Merge block lists in order: all LEFT blocks then all RIGHT blocks

Identified block types (unchanged from before):
    INSTRUCTIONS   — general instructions / important notes
    SECTION_HEADER — SECTION A / SECTION - I / PART 1
    QUESTION_BLOCK — everything starting with a question number
    ANSWER_KEY     — answer key section in the same PDF
    FIGURE_LABEL   — Figure 1 / Diagram: hints
    BLANK          — dropped
    HEADER_FOOTER  — recurring page headers/footers, stripped
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any

from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

# ── Regex patterns ────────────────────────────────────────────────────────────

# Question boundary — generous leading whitespace for column-aligned PDFs
_Q_BOUNDARY = re.compile(
    r"^\s{0,50}"
    r"(?:Q\.?\s*\d+|Question\s+\d+|\d{1,3}[.)]\s)",
    re.IGNORECASE,
)

_SECTION_HEADER = re.compile(
    r"^(?:section|part|module)\s*[-:–]?\s*[a-zA-Z0-9]+",
    re.IGNORECASE,
)

_INSTRUCTIONS = re.compile(
    r"(?:instruction|note to|general instruction|important|directions to)",
    re.IGNORECASE,
)

_ANSWER_KEY = re.compile(
    r"^(?:answer\s*key|answers?|solutions?)\s*[-:–]?",
    re.IGNORECASE,
)

_FIGURE_LABEL = re.compile(
    r"(?:^fig(?:ure)?\.?\s*\d+|^diagram\s*\d*|^image\s*\d+)",
    re.IGNORECASE,
)

_HEADER_FOOTER_THRESHOLD = 0.40   # recurs on >= 40% of pages → strip

# ── Two-column detection parameters ──────────────────────────────────────────
# If >= this fraction of words are in the right half, page is 2-column
_TWO_COL_FRACTION  = 0.20
# Words whose x0 is within this many points of page midpoint may belong to
# either column — we assign them by their centre x rather than x0
_MIDPOINT_TOLERANCE = 20.0
# Minimum words on page to attempt column detection
_MIN_WORDS_FOR_COL  = 10


def _normalise_line(line: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", line.lower().strip())


def _detect_recurring(pages: list[dict]) -> set[str]:
    """Lines appearing on >= 40% of pages are headers/footers."""
    n_pages = len(pages)
    if n_pages < 3:
        return set()
    candidates: list[str] = []
    for page in pages:
        lines = page["text"].split("\n")
        for line in lines[:2] + lines[-2:]:
            norm = _normalise_line(line)
            if norm and len(norm) > 3:
                candidates.append(norm)
    freq = Counter(candidates)
    return {n for n, c in freq.items() if c / n_pages >= _HEADER_FOOTER_THRESHOLD}


# ── Column reconstruction ─────────────────────────────────────────────────────

def _words_to_lines(words: list[dict], line_gap: float = 4.0) -> list[str]:
    """
    Group words into lines based on y-coordinate proximity, then join.
    words must be sorted by (y0, x0) before calling.
    """
    if not words:
        return []

    lines: list[list[str]] = []
    current_line_words: list[dict] = [words[0]]
    current_y = words[0]["y0"]

    for w in words[1:]:
        if abs(w["y0"] - current_y) <= line_gap:
            current_line_words.append(w)
        else:
            lines.append([cw["text"] for cw in current_line_words])
            current_line_words = [w]
            current_y = w["y0"]

    if current_line_words:
        lines.append([cw["text"] for cw in current_line_words])

    return [" ".join(line_words) for line_words in lines]


def _split_columns(
    words: list[dict],
    page_width: float,
) -> tuple[list[str], list[str], bool]:
    """
    Detect two-column layout and return (left_lines, right_lines, is_two_col).

    If not two-column, returns (all_lines, [], False).
    """
    if len(words) < _MIN_WORDS_FOR_COL:
        sorted_words = sorted(words, key=lambda w: (w["y0"], w["x0"]))
        return _words_to_lines(sorted_words), [], False

    midpoint = page_width / 2.0

    # Count words clearly in the right half
    right_count = sum(1 for w in words if w["x0"] > midpoint + _MIDPOINT_TOLERANCE)
    right_frac  = right_count / len(words)

    if right_frac < _TWO_COL_FRACTION:
        # Single-column page
        sorted_words = sorted(words, key=lambda w: (w["y0"], w["x0"]))
        return _words_to_lines(sorted_words), [], False

    # Two-column: split by midpoint using word centre for boundary words
    left_words:  list[dict] = []
    right_words: list[dict] = []

    for w in words:
        centre_x = (w["x0"] + w["x1"]) / 2.0
        if centre_x < midpoint:
            left_words.append(w)
        else:
            right_words.append(w)

    left_words.sort(key=lambda w: (w["y0"], w["x0"]))
    right_words.sort(key=lambda w: (w["y0"], w["x0"]))

    return (
        _words_to_lines(left_words),
        _words_to_lines(right_words),
        True,
    )


# ── Block classification ──────────────────────────────────────────────────────

def _classify_line(line: str, in_instructions: bool, in_answer_key: bool) -> str:
    stripped = line.strip()
    if not stripped:
        return "BLANK"
    if _ANSWER_KEY.match(stripped):
        return "ANSWER_KEY"
    if _SECTION_HEADER.match(stripped):
        return "SECTION_HEADER"
    if _INSTRUCTIONS.search(stripped) and not in_instructions:
        return "INSTRUCTIONS"
    if _FIGURE_LABEL.match(stripped):
        return "FIGURE_LABEL"
    if _Q_BOUNDARY.match(line):
        return "QUESTION_BLOCK"
    if in_answer_key:
        return "ANSWER_KEY"
    return "CONTENT"


def _lines_to_blocks(
    lines: list[str],
    recurring: set[str],
    in_instructions: bool = False,
    in_answer_key: bool   = False,
) -> tuple[list[dict], bool, bool]:
    """
    Convert a list of text lines into typed layout blocks.
    Returns (blocks, in_instructions, in_answer_key) — caller threads state.
    """
    blocks:        list[dict] = []
    current_type:  str | None = None
    current_lines: list[str]  = []

    def flush():
        nonlocal current_type, current_lines
        if current_lines and current_type and current_type != "BLANK":
            blocks.append({
                "type":  current_type,
                "text":  "\n".join(current_lines).strip(),
                "lines": len(current_lines),
            })
        current_type  = None
        current_lines = []

    for line in lines:
        norm = _normalise_line(line)

        if norm in recurring:
            flush()
            blocks.append({"type": "HEADER_FOOTER", "text": line.strip(), "lines": 1})
            continue

        block_type = _classify_line(line, in_instructions, in_answer_key)

        if block_type == "BLANK":
            if current_lines:
                flush()
            continue

        if block_type == "ANSWER_KEY" and not in_answer_key:
            in_answer_key   = True
            in_instructions = False

        if block_type == "INSTRUCTIONS" and not in_instructions:
            in_instructions = True

        if current_type and block_type != current_type:
            flush()

        current_type = block_type
        current_lines.append(line)

    flush()
    return blocks, in_instructions, in_answer_key


# ── Stage ─────────────────────────────────────────────────────────────────────

class LayoutAnalysisStage(BaseStage):
    stage_name = "LAYOUT_ANALYSIS"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        text_result = ctx.get("TEXT_EXTRACTION", {})
        pages       = text_result.get("pages", [])

        if not pages:
            from pipeline.exceptions import PipelineStageError
            raise PipelineStageError("No pages received from TEXT_EXTRACTION stage.")

        recurring = _detect_recurring(pages)
        logger.info(
            "stage=%s job=%s recurring_header_footer_count=%d",
            self.stage_name, job.id, len(recurring),
        )

        structured_pages: list[dict] = []
        total_q_starts   = 0

        # Thread answer-key state across pages (answer key may span page break)
        in_instructions = False
        in_answer_key   = False

        for page in pages:
            words      = page.get("words", [])
            page_width = page.get("width", 595.0)   # A4 default

            # ── Column detection & reconstruction ─────────────────────────────
            left_lines, right_lines, is_two_col = _split_columns(words, page_width)

            if is_two_col:
                logger.info(
                    "stage=%s job=%s page=%d two-column detected",
                    self.stage_name, job.id, page["page_number"],
                )

            # ── Classify left column (or full page if single-column) ───────────
            left_blocks, in_instructions, in_answer_key = _lines_to_blocks(
                left_lines, recurring, in_instructions, in_answer_key,
            )

            # ── Classify right column (empty list → no-op) ────────────────────
            right_blocks, in_instructions, in_answer_key = _lines_to_blocks(
                right_lines, recurring, in_instructions, in_answer_key,
            )

            # Merge: left column first, then right column (reading order)
            all_blocks = left_blocks + right_blocks

            q_blocks        = [b for b in all_blocks if b["type"] == "QUESTION_BLOCK"]
            total_q_starts += len(q_blocks)

            structured_pages.append({
                "page_number":    page["page_number"],
                "quality":        page["quality"],
                "words":          words,
                "rects":          page.get("rects", []),
                "images":         page.get("images", []),
                "width":          page_width,
                "height":         page.get("height", 842.0),
                "blocks":         all_blocks,
                "question_count": len(q_blocks),
                "is_two_col":     is_two_col,
            })

        logger.info(
            "stage=%s job=%s pages=%d question_starts_detected=%d",
            self.stage_name, job.id, len(structured_pages), total_q_starts,
        )

        return {
            "structured_pages":           structured_pages,
            "total_question_starts":      total_q_starts,
            "recurring_patterns_removed": len(recurring),
        }


LAYOUT_ANALYSIS = LayoutAnalysisStage()
