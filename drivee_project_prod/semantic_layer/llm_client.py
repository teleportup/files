from models.schemas import ChatMessage

from typing import List

import requests

class LLMClient:

    """
    Низкоуровневый клиент для вазимодействия с интент моделью
    """

    def __init__(self, model_name: str):
        self.model_name = model_name

    def generate(
        self,
        messages: List[ChatMessage],
        temperature: float = 0.1,
        max_tokens: int = 800,
        json_mode: bool = False
    ) -> str:
        api_key = 'токен'
        if not api_key:
            raise RuntimeError("OPENROUTER_API_KEY missing")

        payload = {
            "model": self.model_name,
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
            json=payload,
            timeout=60,
        )

        if not r.ok:
            raise RuntimeError(f"OpenRouter {r.status_code}: {r.text[:300]}")

        return r.json()["choices"][0]["message"]["content"].strip()