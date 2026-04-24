from pathlib import Path
from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).parent / '.env')
import os, requests
from typing import List, Literal
from pydantic import BaseModel

class ChatMessage(BaseModel):
    role: Literal["system","user","assistant"]
    content: str

def call_model(*, model, messages: List[ChatMessage], user_id, session_id,
               temperature=0.1, max_tokens=800, json_mode=False) -> str:
    api_key = os.getenv("OPENROUTER_API_KEY","")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY missing — check .env")
    payload = {
        "model": model,
        "messages": [m.model_dump() for m in messages],
        "temperature": temperature,
        "max_completion_tokens": max(max_tokens, 16),
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    r = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://drivee-analytics.app",
            "X-Title": "Drivee Analytics",
        },
        json=payload, timeout=60,
    )
    if not r.ok:
        raise RuntimeError(f"OpenRouter {r.status_code}: {r.text[:300]}")
    content = r.json().get("choices",[{}])[0].get("message",{}).get("content")
    if content is None:
        import logging
        logging.getLogger("llm_client").error("call_model got None content: %s", r.json())
        return ""
    return content.strip()
