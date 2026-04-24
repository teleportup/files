from models.schemas import IntentOutput


class IntentValidator:

    def validate(self, intent: IntentOutput) -> dict:
        if intent.ambiguous:
            return {
                "valid": False,
                "clarification_question": intent.clarification_question
            }

        return {
            "valid": True
        }