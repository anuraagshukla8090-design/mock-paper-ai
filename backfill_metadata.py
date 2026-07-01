"""
Re-populate chapter/topic/difficulty for all questions that have NULL metadata.
Calls Gemma 4 via OpenRouter for each question.
"""
import os, requests, json, time
import psycopg2
from dotenv import load_dotenv

load_dotenv(override=True)

KEY   = os.getenv('OPENROUTER_API_KEY')
MODEL = os.getenv('OPENROUTER_MODEL')
DSN   = 'postgresql://postgres:Nothing%40123@localhost:5432/mockpaper'

PROMPT_TEMPLATE = """\
You are a JEE/NEET syllabus expert. Extract metadata for this MCQ.

Question: {text}
Exam: {exam}
Options: {options}

Reply ONLY with valid JSON (no markdown fences):
{{"subject": "Physics|Chemistry|Mathematics|Biology", "chapter": "exact chapter name from standard syllabus", "topic": "specific sub-topic", "difficulty": "EASY|MEDIUM|HARD", "estimated_time_seconds": 90}}"""


def call_llm(text: str, exam: str, options: str) -> dict | None:
    prompt = PROMPT_TEMPLATE.format(
        text=text[:500], exam=exam, options=options[:200]
    )
    for attempt in range(3):
        try:
            resp = requests.post(
                'https://openrouter.ai/api/v1/chat/completions',
                headers={
                    'Authorization': f'Bearer {KEY}',
                    'Content-Type': 'application/json',
                    'HTTP-Referer': 'http://localhost',
                },
                json={
                    'model': MODEL,
                    'max_tokens': 150,
                    'temperature': 0.1,
                    'messages': [{'role': 'user', 'content': prompt}]
                },
                timeout=45
            )
            data = resp.json()
            if 'choices' not in data:
                err = data.get('error', {}).get('message', str(data))
                print(f"    API error: {err[:80]}")
                time.sleep(5 * (attempt + 1))
                continue
            raw = data['choices'][0]['message']['content'].strip()
            # Strip markdown fences if present
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            return json.loads(raw.strip())
        except json.JSONDecodeError as e:
            print(f"    JSON parse error: {e}")
        except Exception as e:
            print(f"    Request error: {e}")
            time.sleep(5)
    return None


def main():
    conn = psycopg2.connect(DSN)
    cur  = conn.cursor()

    # Get all questions with null metadata fields
    cur.execute("""
        SELECT q.id, q.question_text, q.options, qs.exam_name,
               qm.chapter, qm.topic, qm.difficulty
        FROM questions q
        JOIN question_metadata qm ON qm.question_id = q.id
        JOIN question_sources  qs ON qs.question_id  = q.id
        WHERE q.is_deleted = FALSE
          AND (qm.chapter IS NULL OR qm.topic IS NULL OR qm.difficulty IS NULL)
        ORDER BY q.created_at
    """)
    rows = cur.fetchall()
    print(f"Questions needing metadata: {len(rows)}")
    print()

    updated = 0
    failed  = 0

    for i, (qid, qtext, options_raw, exam, chap, topic, diff) in enumerate(rows, 1):
        options_str = ""
        if options_raw:
            try:
                opts = json.loads(options_raw) if isinstance(options_raw, str) else options_raw
                options_str = " | ".join(
                    f"{k}: {v}" for k, v in opts.items()
                ) if isinstance(opts, dict) else str(opts)[:200]
            except Exception:
                options_str = str(options_raw)[:200]

        print(f"[{i}/{len(rows)}] {qtext[:70]}...")
        meta = call_llm(qtext, exam, options_str)

        if meta:
            cur.execute("""
                UPDATE question_metadata
                SET chapter    = %s,
                    topic      = %s,
                    difficulty = %s::difficulty_enum,
                    updated_at = NOW()
                WHERE question_id = %s
            """, (
                meta.get('subject', '') + ' > ' + meta.get('chapter', ''),
                meta.get('topic'),
                meta.get('difficulty', 'MEDIUM'),
                str(qid),
            ))
            conn.commit()
            print(f"    ✅ {meta.get('subject')} | {meta.get('chapter')} | {meta.get('topic')} | {meta.get('difficulty')}")
            updated += 1
        else:
            print(f"    ❌ LLM failed — skipping")
            failed += 1

        # Rate-limit friendly: 1.5s between calls
        time.sleep(1.5)

    print()
    print(f"Done — updated: {updated}  failed: {failed}  total: {len(rows)}")
    cur.close()
    conn.close()


if __name__ == '__main__':
    main()
