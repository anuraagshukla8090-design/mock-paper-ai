"""
Stage 7 — FORMULA_EXTRACTION

Detects and converts mathematical content in question text and options to LaTeX.

Detection layers (applied in order, highest confidence first):

  1. Already-formatted LaTeX delimiters ($...$, $$...$$, \\(...\\), \\[...\\])
     Confidence: 1.0 — explicitly marked by whoever typed the PDF.

  2. Unicode Greek letters (α β γ δ ... Ω)
     Confidence: 0.85 — unambiguously mathematical.

  3. Unicode math symbols (∫ ∑ ∏ √ ∞ ≤ ≥ ≠ ≈ ± × ÷ ∈ ∩ ∪ → etc.)
     Confidence: 0.85 — unambiguously mathematical.

  4. Unicode superscripts/subscripts (² ³ ₁ ₂ etc.)
     Confidence: 0.80 — very likely math context.

  5. ASCII power notation (x^2, e^{-x})
     Confidence: 0.75 — high likelihood in JEE/NEET text.

  6. Math function names (sin, cos, tan, log, ln, lim ...)
     Confidence: 0.70 — common in exam questions.

Outputs per question (keyed by question_number):
  latex_blocks       — list of {original, latex, confidence, position}
  has_formula        — bool — True if max(confidence) >= formula_min_confidence
  formula_confidence — max confidence across all detected blocks
  question_text_latex — question text with Unicode chars substituted inline

`formula_min_confidence` is read from PipelineSettings (env var,
default 0.40). Stage 8 (METADATA_EXTRACTION) passes latex_blocks to
the LLM prompt for richer chapter/topic inference.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

# ── Unicode → LaTeX mappings ──────────────────────────────────────────────────

_GREEK: dict[str, str] = {
    "α": r"\alpha",   "β": r"\beta",     "γ": r"\gamma",   "δ": r"\delta",
    "ε": r"\epsilon", "ζ": r"\zeta",     "η": r"\eta",     "θ": r"\theta",
    "ι": r"\iota",    "κ": r"\kappa",    "λ": r"\lambda",  "μ": r"\mu",
    "ν": r"\nu",      "ξ": r"\xi",       "π": r"\pi",      "ρ": r"\rho",
    "σ": r"\sigma",   "τ": r"\tau",      "υ": r"\upsilon", "φ": r"\phi",
    "χ": r"\chi",     "ψ": r"\psi",      "ω": r"\omega",
    "Γ": r"\Gamma",   "Δ": r"\Delta",    "Θ": r"\Theta",   "Λ": r"\Lambda",
    "Π": r"\Pi",      "Σ": r"\Sigma",    "Φ": r"\Phi",     "Ψ": r"\Psi",
    "Ω": r"\Omega",
}

_SYMBOLS: dict[str, str] = {
    "∫": r"\int",       "∬": r"\iint",    "∭": r"\iiint",
    "∑": r"\sum",       "∏": r"\prod",
    "√": r"\sqrt",      "∛": r"\sqrt[3]", "∜": r"\sqrt[4]",
    "∞": r"\infty",     "∂": r"\partial", "∇": r"\nabla",
    "≤": r"\leq",       "≥": r"\geq",     "≠": r"\neq",
    "≈": r"\approx",    "≡": r"\equiv",   "∝": r"\propto",
    "±": r"\pm",        "∓": r"\mp",
    "×": r"\times",     "÷": r"\div",     "·": r"\cdot",
    "∈": r"\in",        "∉": r"\notin",   "⊂": r"\subset",
    "⊃": r"\supset",    "∩": r"\cap",     "∪": r"\cup",
    "∅": r"\emptyset",
    "→": r"\to",        "←": r"\leftarrow",
    "↔": r"\leftrightarrow",
    "⟹": r"\implies",  "⟺": r"\iff",
    "°": r"^\circ",     "′": r"'",        "″": r"''",
}

_SUPERSCRIPTS: dict[str, str] = {
    "⁰": "^{0}", "¹": "^{1}", "²": "^{2}", "³": "^{3}",
    "⁴": "^{4}", "⁵": "^{5}", "⁶": "^{6}", "⁷": "^{7}",
    "⁸": "^{8}", "⁹": "^{9}",
}

_SUBSCRIPTS: dict[str, str] = {
    "₀": "_{0}", "₁": "_{1}", "₂": "_{2}", "₃": "_{3}",
    "₄": "_{4}", "₅": "_{5}", "₆": "_{6}", "₇": "_{7}",
    "₈": "_{8}", "₉": "_{9}",
}

# ── Regex patterns ────────────────────────────────────────────────────────────

# Already-formatted LaTeX
_EXISTING_LATEX_RE = re.compile(
    r"\$\$.+?\$\$|\$.+?\$|\\\(.+?\\\)|\\\[.+?\\\]",
    re.DOTALL,
)

# ASCII power notation: x^2, x^{n+1}, e^(-x)
_POWER_RE = re.compile(r"[a-zA-Z0-9]\^[{(]?[\w\-+]+[})]?")

# Math function names
_MATH_FUNC_RE = re.compile(
    r"\b(sin|cos|tan|cot|sec|cosec|log|ln|lim|max|min|det|tr|exp)\b",
    re.IGNORECASE,
)


def _extract_blocks(text: str, position: str) -> list[dict]:
    """
    Extract all detectable mathematical content from `text`.
    Returns list of {original, latex, confidence, position}.
    De-duplicates by (original, position) to avoid redundant entries.
    """
    blocks: list[dict]   = []
    seen:   set[str]     = set()

    def add(original: str, latex: str, confidence: float) -> None:
        key = f"{original}::{position}"
        if key not in seen:
            seen.add(key)
            blocks.append({
                "original":   original,
                "latex":      latex,
                "confidence": confidence,
                "position":   position,
            })

    # 1. Explicit LaTeX — confidence 1.0
    for m in _EXISTING_LATEX_RE.finditer(text):
        add(m.group(0), m.group(0), 1.0)

    # 2. Greek letters — confidence 0.85
    for char, cmd in _GREEK.items():
        if char in text:
            add(char, f"${cmd}$", 0.85)

    # 3. Math symbols — confidence 0.85
    for char, cmd in _SYMBOLS.items():
        if char in text:
            add(char, f"${cmd}$", 0.85)

    # 4. Unicode superscripts — confidence 0.80
    for char, suffix in _SUPERSCRIPTS.items():
        if char in text:
            add(char, f"${suffix}$", 0.80)

    # 5. Unicode subscripts — confidence 0.80
    for char, suffix in _SUBSCRIPTS.items():
        if char in text:
            add(char, f"${suffix}$", 0.80)

    # 6. ASCII power notation — confidence 0.75
    for m in _POWER_RE.finditer(text):
        original = m.group(0)
        add(original, f"${original}$", 0.75)

    # 7. Math functions — confidence 0.70
    for m in _MATH_FUNC_RE.finditer(text):
        fn = m.group(1).lower()
        add(m.group(0), f"$\\{fn}$", 0.70)

    return blocks


def _apply_substitutions(text: str) -> str:
    """Return `text` with Unicode math characters replaced inline by LaTeX."""
    for char, cmd in _GREEK.items():
        text = text.replace(char, f"${cmd}$")
    for char, cmd in _SYMBOLS.items():
        text = text.replace(char, f"${cmd}$")
    for char, suffix in _SUPERSCRIPTS.items():
        text = text.replace(char, suffix)
    for char, suffix in _SUBSCRIPTS.items():
        text = text.replace(char, suffix)
    return text


class FormulaExtractionStage(BaseStage):
    stage_name = "FORMULA_EXTRACTION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings  = get_pipeline_settings()
        q_result  = ctx.get("QUESTION_DETECTION", {})
        questions = q_result.get("detected_questions", [])
        min_conf  = settings.formula_min_confidence

        formula_results:       dict[str, dict] = {}
        questions_with_formula = 0

        for q in questions:
            qnum        = q["question_number"]
            q_text      = q.get("question_text", "")
            all_blocks: list[dict] = []

            # Question body
            all_blocks.extend(_extract_blocks(q_text, "question_text"))

            # Each option
            for opt_key, opt_text in (q.get("options") or {}).items():
                all_blocks.extend(_extract_blocks(opt_text, f"option_{opt_key}"))

            # Sub-questions
            for sq in q.get("sub_questions", []):
                all_blocks.extend(
                    _extract_blocks(sq.get("question_text", ""), "sub_question")
                )

            max_conf    = max((b["confidence"] for b in all_blocks), default=0.0)
            has_formula = max_conf >= min_conf
            latex_text  = _apply_substitutions(q_text) if has_formula else None

            formula_results[qnum] = {
                "latex_blocks":        all_blocks,
                "has_formula":         has_formula,
                "formula_confidence":  round(max_conf, 3),
                "question_text_latex": latex_text,
            }

            if has_formula:
                questions_with_formula += 1

        logger.info(
            "stage=%s job=%s questions=%d with_formula=%d",
            self.stage_name, job.id, len(questions), questions_with_formula,
        )

        return {
            "formula_results":         formula_results,
            "questions_with_formula":  questions_with_formula,
        }


FORMULA_EXTRACTION = FormulaExtractionStage()
