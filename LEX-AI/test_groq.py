"""Quick Groq connectivity diagnostic for LEX."""
from pathlib import Path
from dotenv import load_dotenv
from groq import Groq
import os

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env", override=True)
key = os.getenv("GROQ_API_KEY", "").strip()
if key.lower() == "put_your_groq_api_key_here":
    key = ""
model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
if not key:
    raise SystemExit("GROQ_API_KEY is missing from .env")
try:
    client = Groq(api_key=key)
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "Reply with exactly: LEX is online."}],
        max_completion_tokens=40,
    )
    print("LEX IS ONLINE")
    print(response.choices[0].message.content or "(empty response)")
except Exception as exc:
    print(f"Groq connection failed: {exc}")
    raise SystemExit(1)
