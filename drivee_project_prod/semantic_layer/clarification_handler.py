class ClarificationHandler:
    
    """
    Класс-утилита.
    В будущем можно расширить и сделать более разумное слияние контекстов от векторной БД и интент модели
    """

    def merge_context(self,previous_context: dict,new_user_query: str) -> str:
        prev_query = previous_context.get("normalized_query", "")
        return f"{prev_query}. Уточнение пользователя: {new_user_query}"