"""
Debug script: run Stages 1-4 on paper_01 and show exactly what text
is extracted per page and how many questions are detected.
"""
import sys, os, re
os.environ.setdefault("PYTHONUTF8", "1")

# ── Stage 2: raw text extraction ─────────────────────────────────────────────
from pipeline.stages.s02_text_extraction import TextExtractionStage
from pipeline.stages.s03_layout_analysis  import LayoutAnalysisStage
from pipeline.stages.s04_question_detection import QuestionDetectionStage

class FakeJob:
    id = "debug-job"
    file_path = "storage/uploads/paper_01.pdf"

class FakeSession:
    pass

job     = FakeJob()
session = FakeSession()

print("=" * 70)
print("STAGE 2 — TEXT EXTRACTION")
print("=" * 70)
s2 = TextExtractionStage()
ctx2 = s2.execute(session, job)
pages = ctx2.get("pages", [])
print(f"Total pages: {len(pages)}")
for p in pages:
    txt   = p.get("text", "")
    words = len(txt.split())
    qual  = p.get("quality_score", 0)
    print(f"\n  ── Page {p['page_number']} ({words} words, quality={qual:.2f}) ──")
    # Show all lines that look like question starts
    q_lines = [l.strip() for l in txt.splitlines() if re.match(r"^\s*\d{1,3}[\.\)]\s", l.strip())]
    if q_lines:
        print(f"  Q-start lines found: {q_lines[:8]}")
    else:
        print(f"  [NO question-start lines found]")
    print(f"  First 400 chars: {repr(txt[:400])}")

print("\n" + "=" * 70)
print("STAGE 3 — LAYOUT ANALYSIS")
print("=" * 70)
s3  = LayoutAnalysisStage()
ctx3 = s3.execute(session, job, **{"TEXT_EXTRACTION": ctx2})
sp  = ctx3.get("structured_pages", [])
print(f"Structured pages: {len(sp)}")
for p in sp:
    blocks = p.get("blocks", [])
    q_blocks = [b for b in blocks if b.get("block_type") == "QUESTION_BLOCK"]
    print(f"  Page {p['page_number']}: {len(blocks)} blocks, {len(q_blocks)} QUESTION_BLOCKs")

print("\n" + "=" * 70)
print("STAGE 4 — QUESTION DETECTION")
print("=" * 70)
s4   = QuestionDetectionStage()
ctx4 = s4.execute(session, job, **{"TEXT_EXTRACTION": ctx2, "LAYOUT_ANALYSIS": ctx3})
qs   = ctx4.get("detected_questions", [])
print(f"Total detected: {len(qs)}")
for q in qs:
    ans_line = ""
    if "Ans" in (q.get("raw_text") or ""):
        m = re.search(r"Ans[^\\n]{0,30}", q.get("raw_text",""))
        ans_line = f"  → {m.group(0)}" if m else ""
    print(f"  Q{q['question_number']:>3} | {q['question_type']:<18} | page={q.get('page_number')}{ans_line}")
