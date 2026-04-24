from typing import Dict, Any


class ContextChecker:

    """
    Класс, проверяющий контекст от семантики.
    Проверяет наличие извлеченных метрик, полей, фильтров
    """

    def check(self,intent_json: Dict[str, Any],retrieved_context: Dict[str, Any]) -> Dict[str, Any]:

        missing_fields = []

        metrics = intent_json.get("metrics", [])
        dimensions = intent_json.get("dimensions", [])
        time_filter = intent_json.get("time_filter", {})

        #retrieved_metrics = retrieved_context.get("metrics", []) if retrieved_context else []
        retrieved_columns = retrieved_context.get("columns", []) if retrieved_context else []

        if not metrics:
            missing_fields.append("metric")

        if dimensions and not retrieved_columns:
            missing_fields.append("dimension_mapping")

        normalized_query = intent_json.get("normalized_query", "").lower()
        if ("динамика" in normalized_query or "trend" in normalized_query) and not time_filter:
            missing_fields.append("time_filter")

        if missing_fields:
            return {
                "sufficient": False,
                "missing_fields": missing_fields,
                "clarification_question": self._build_question(missing_fields, intent_json)
            }

        return {
            "sufficient": True,
            "missing_fields": []
        }

    def _build_question(self, missing_fields, intent_json):
        if "metric" in missing_fields:
            return "Какую именно метрику вы хотите увидеть?"

        if "metric_mapping" in missing_fields:
            return "Уточните, какую метрику вы имеете в виду."

        if "dimension_mapping" in missing_fields:
            return "По какому разрезу показать данные?"

        if "time_filter" in missing_fields:
            return "За какой период показать данные?"

        return "Уточните ваш запрос."