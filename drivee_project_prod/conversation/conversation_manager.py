import time

import uuid
import json

from redis import Redis

from models.schemas import ChatMessage, ConversationState


class ConversationManager:

    def __init__(self, redis_client: Redis, ttl_seconds: int = 86400):
        self.redis = redis_client
        self.ttl_seconds = ttl_seconds

    def _get_key(self, user_id: str):
        return f'conversation:{user_id}'
    
    def create_conversation(self, user_id: str) -> ConversationState:
        key = self._get_key(user_id)

        exist = self.redis.get(key)
        if exist:
            data = json.loads(exist)
            return ConversationState(**data)
        
        state = ConversationState(
            user_id=user_id,
            session_id=str(uuid.uuid4()),
            history=[],
            updated_at=int(time.time()),
        )

        self.save_conversation(state)

        return state

    def save_conversation(self, state: ConversationState):
        key = self._get_key(state.user_id)

        state.updated_at = int(time.time())
        
        self.redis.set(
            key,
            state.model_dump_json(),
            ex=self.ttl_seconds
        )

    def trim_history(self, history: list, max_messages: int = 20):
        return history if len(history) <= max_messages else history[-max_messages:]
    
    def set_pending(self, user_id: str, question: str, context: dict = None, source: str = None):
        state = self.create_conversation(user_id)

        state.pending_question = question
        state.pending_context = context
        state.pending_source = source

        self.save_conversation(state)
        return state
    
    def clear_pending(self, user_id: str):
        state = self.create_conversation(user_id)

        state.pending_question = None
        state.pending_context = None
        state.pending_source = None

        self.save_conversation(state)
        return state

    def append_message(self, user_id: str, message: ChatMessage, max_messages: int = 20):
        state = self.create_conversation(user_id)

        state.history.append(message)
        state.history = self.trim_history(state.history, max_messages)

        self.save_conversation(state)
        return state