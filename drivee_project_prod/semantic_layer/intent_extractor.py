import json

from models.schemas import ChatMessage, IntentOutput
from .llm_client import LLMClient

from .intent_settings import INTENT_SYSTEM_PROMPT


class IntentExtractorLLM:

    """
    Класс, извлекающий данные из сгенерированного ответа от интент модели
    """

    def __init__(self, llm_client: LLMClient):
        self.llm_client = llm_client

    def extract_intent(
        self,
        query: str,
    ) -> IntentOutput:

        messages = [
            ChatMessage(role="system", content=INTENT_SYSTEM_PROMPT),
            ChatMessage(role="user", content=query)
        ]

        response = self.llm_client.generate(
            messages=messages,
            json_mode=True
        )

        data = json.loads(response)
        return IntentOutput(**data)