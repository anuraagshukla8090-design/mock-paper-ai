import os, requests, json
from dotenv import load_dotenv
import psycopg2

load_dotenv(override=True)
key   = os.getenv('OPENROUTER_API_KEY')
model = os.getenv('OPENROUTER_MODEL')

# Grab a real question from DB
conn = psycopg2.connect('postgresql://postgres:Nothing%40123@localhost:5432/mockpaper')
cur  = conn.cursor()
cur.execute(
    "SELECT q.question_text, q.question_type, qs.exam_name "
    "FROM questions q "
    "JOIN question_sources qs ON qs.question_id = q.id "
    "WHERE q.status = 'APPROVED' LIMIT 1"
)
row = cur.fetchone()
conn.close()

q_text, q_type, exam = row
print(f"Question ({exam}): {q_text[:120]}...")
print()

prompt = (
    "You are a JEE/NEET syllabus expert. Extract metadata for this question.\n\n"
    f"Question: {q_text[:400]}\n"
    f"Type: {q_type}\n"
    f"Exam: {exam}\n\n"
    'Reply ONLY with valid JSON, no markdown:\n'
    '{"subject": "Physics|Chemistry|Mathematics|Biology", '
    '"chapter": "chapter name", '
    '"topic": "specific topic", '
    '"difficulty": "EASY|MEDIUM|HARD", '
    '"estimated_time_seconds": 120}'
)

resp = requests.post(
    'https://openrouter.ai/api/v1/chat/completions',
    headers={
        'Authorization': f'Bearer {key}',
        'Content-Type': 'application/json',
        'HTTP-Referer': 'http://localhost',
    },
    json={
        'model': model,
        'max_tokens': 150,
        'temperature': 0.1,
        'messages': [{'role': 'user', 'content': prompt}]
    },
    timeout=40
)

data = resp.json()
if 'choices' in data:
    content = data['choices'][0]['message']['content'].strip()
    tokens  = data.get('usage', {})
    print(f"LLM RESPONSE:\n{content}")
    print()
    print(f"Tokens: prompt={tokens.get('prompt_tokens','?')} completion={tokens.get('completion_tokens','?')}")
    try:
        raw = content
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        parsed = json.loads(raw.strip())
        print("\nPARSED OK:")
        for k, v in parsed.items():
            print(f"  {k}: {v}")
    except Exception as e:
        print(f"JSON parse failed: {e}")
else:
    print(f"ERROR: {json.dumps(data, indent=2)[:400]}")
