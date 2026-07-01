"""Check exact leading spaces on question lines"""
import os, re
os.environ["PYTHONUTF8"] = "1"

from pipeline.stages.s02_text_extraction import TextExtractionStage

class FakeJob:
    id = "debug"
    file_path = "storage/uploads/paper_01.pdf"

class FakeSession: pass

s2 = TextExtractionStage()
ctx2 = s2.execute(FakeSession(), FakeJob())

Q_BOUNDARY = re.compile(
    r"""
    ^
    \s{0,4}
    (?:
        Q\.?\s*\d+
        | Question\s+\d+
        | \d{1,3}[.)]\s
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)

print("=== Checking leading spaces on question lines ===\n")
for p in ctx2["pages"][:4]:
    for line in p["text"].splitlines():
        stripped = line.strip()
        if re.match(r"^\d{1,3}[\.\)]\s", stripped):
            leading = len(line) - len(line.lstrip())
            matches = bool(Q_BOUNDARY.match(line))
            print(f"Page {p['page_number']} | leading_spaces={leading:3d} | regex_match={matches} | {repr(line[:60])}")
