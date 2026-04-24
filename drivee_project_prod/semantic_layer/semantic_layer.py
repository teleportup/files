from .intent_extractor import IntentExtractorLLM
from .intent_validator import IntentValidator
from .retriever import Retriever
from .context_checker import ContextChecker
from .clarification_handler import ClarificationHandler
from models.schemas import ChatMessage


class SemanticLayer:
    """
    Семантический слой. Точка входа для всех методов семантического слоя
    """

    def __init__(
        self,
        llm_client,
        embedder,
        vector_searcher,
        conversation_manager
    ):
        self.extractor = IntentExtractorLLM(llm_client)
        self.validator = IntentValidator()
        self.retriever = Retriever(embedder, vector_searcher)
        self.context_checker = ContextChecker()
        self.clarification_handler = ClarificationHandler()
        self.conversation_manager = conversation_manager

    def process(self,user_id: str,user_query: str):

        """
        Полный цикл обработки пользовательского запроса.
        """

        # Создает диалог с пользователем. Лучше вынести в отдельный модуль        
        state = self.conversation_manager.create_conversation(user_id)

        # Добавление сообщения. Скорее всего, тоже лучше вынести в отдельный модуль конкретно для чатов
        self.conversation_manager.append_message(
            user_id=user_id,
            message=ChatMessage(role="user", content=user_query)
        )


        # Проваливается в условие, если есть запрос, у которого не хватает данных для последующего анализа
        if state.pending_question:
            
            merged_query = self.clarification_handler.merge_context(
                previous_context=state.pending_context or {},
                new_user_query=user_query
            )

            self.conversation_manager.clear_pending(user_id)

            user_query = merged_query

        intent = self.extractor.extract_intent(user_query)

        validation = self.validator.validate(intent)

        # Если не проходит валидацию, то ставим запрос в статус <Требует уточнения>
        if not validation["valid"]:
            self.conversation_manager.set_pending(
                user_id=user_id,
                question=validation["clarification_question"],
                context=intent.model_dump(),
                source="intent_model"
            )

            return {
                "status": "clarification_needed",
                "question": validation["clarification_question"]
            }

        retrieved_context = self.retriever.retrieve(intent.normalized_query)

        check_result = self.context_checker.check(
            intent_json=intent.model_dump(),
            retrieved_context=retrieved_context
        )

        # Если нет уверенности в полях или поля пропущены, то просим уточнить
        if not check_result["sufficient"]:
            self.conversation_manager.set_pending(
                user_id=user_id,
                question=check_result["clarification_question"],
                context={
                    **intent.model_dump(),
                    "missing_fields": check_result["missing_fields"]
                },
                source="context_checker"
            )

            return {
                "status": "clarification_needed",
                "question": check_result["clarification_question"],
                "missing_fields": check_result["missing_fields"]
            }

        # Возвращаем контекст от векторной БД и интент модели
        return {
            "status": "ok",
            "intent": intent.model_dump(),
            "retrieved_context": retrieved_context
        }