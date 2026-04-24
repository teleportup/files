import decimal
import datetime
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv(dotenv_path=Path(__file__).parent / ".env")

from db_context import DB_CONTEXT
from db import create_pool
from sql_generator import generate_sql_with_retry, SQLAttemptResult
from llm_client import ChatMessage, call_model
from chart_builder import build_charts

def _serialize(obj):
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")

def _json_response(payload):
    return JSONResponse(content=json.loads(json.dumps(payload, default=_serialize)))


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("main")

PORT          = int(os.getenv("PORT", "3000"))
INTENT_MODEL  = os.getenv("INTENT_MODEL",  "openai/gpt-4.1-mini")
EXPLAIN_MODEL = os.getenv("EXPLAIN_MODEL", "openai/gpt-4.1")
SQL_MODEL     = os.getenv("SQL_MODEL",     "openai/gpt-4.1")

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="NL → Intent Router (chart + SQL)")

# ── Статические файлы ──────────────────────────────────────────
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/")
async def root():
    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return {"status": "API running. Place index.html in ./static/"}

@app.get("/health")
async def health():
    return {"ok": True}

# ── Модели ────────────────────────────────────────────────────
BindingKind = Literal["physical_column", "semantic_description", "derived_time_bucket", "semantic_entity"]

class SemanticBinding(BaseModel):
    kind: BindingKind = "semantic_description"
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None

class IntentMetric(BaseModel):
    aggregation: Optional[str] = None
    target_kind: Literal["physical_column", "semantic_description"] = "semantic_description"
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None

class IntentEvent(BaseModel):
    name: Optional[str] = None
    actor: Optional[str] = None
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None

class IntentDimension(BaseModel):
    name: Optional[str] = None
    kind: BindingKind = "semantic_description"
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None
    source_hint: Optional[str] = None

class IntentTime(BaseModel):
    range: Optional[str] = None
    anchor_event: Optional[str] = None
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None

class IntentFilter(BaseModel):
    field_semantic: Optional[str] = None
    operation: Optional[str] = None
    value: Optional[str] = None
    physical_column: Optional[str] = None
    semantic_description: Optional[str] = None

class IntentOutput(BaseModel):
    format: str = Field("chart")
    chart_type: Optional[str] = None
    x_axis_semantic: Optional[str] = None
    series_kind: Optional[str] = None

class UserIntent(BaseModel):
    request_kind: Optional[str] = None
    subject: SemanticBinding = Field(default_factory=SemanticBinding)
    metric: IntentMetric = Field(default_factory=IntentMetric)
    event: IntentEvent = Field(default_factory=IntentEvent)
    dimensions: List[IntentDimension] = Field(default_factory=list)
    time: IntentTime = Field(default_factory=IntentTime)
    filters: List[IntentFilter] = Field(default_factory=list)
    output: IntentOutput = Field(default_factory=IntentOutput)

class IntentExtractionResult(BaseModel):
    intent: UserIntent
    is_sufficient: bool
    missing_fields: List[str]
    clarification_question: Optional[str] = None
    reasoning: Optional[str] = None

class PendingClarification(BaseModel):
    original_user_message: str
    asked_at: int
    assistant_question: str

class ConversationState(BaseModel):
    user_id: str
    session_id: str
    history: List[ChatMessage]
    updated_at: int
    mode: str = "collecting_context"
    pending_clarification: Optional[PendingClarification] = None
    last_intent: Optional[UserIntent] = None
    last_explanation: Optional[str] = None
    last_confirmable_reason: Optional[str] = None

class ChatRequest(BaseModel):
    userId: str
    message: str

conversations: Dict[str, ConversationState] = {}
LOG_FILE_PATH = Path("chat_log.jsonl")
pool = None


async def get_pool():
    global pool
    if pool is None:
        pool = await create_pool()
        logger.info("DB pool created")
    return pool


def append_log(entry: dict) -> None:
    try:
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with LOG_FILE_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def get_or_create_conversation(user_id: str) -> ConversationState:
    existing = conversations.get(user_id)
    if existing:
        return existing
    state = ConversationState(
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        history=[],
        updated_at=int(time.time()),
    )
    conversations[user_id] = state
    return state


def trim_history(history: List[ChatMessage], max_messages: int = 20) -> List[ChatMessage]:
    return history if len(history) <= max_messages else history[-max_messages:]


def as_clean_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float, bool)):
        return str(value)
    return None


def normalize_subject(raw_subject: Any) -> Dict[str, Any]:
    if isinstance(raw_subject, dict):
        kind = raw_subject.get("kind") or "semantic_entity"
        physical_column = as_clean_str(raw_subject.get("physical_column"))
        semantic_description = as_clean_str(raw_subject.get("semantic_description"))
        if not semantic_description:
            semantic_description = (
                as_clean_str(raw_subject.get("name"))
                or as_clean_str(raw_subject.get("value"))
                or as_clean_str(raw_subject.get("subject"))
            )
        if physical_column and not semantic_description:
            semantic_description = physical_column
        return {
            "kind": kind if kind in {"physical_column", "semantic_description", "derived_time_bucket", "semantic_entity"} else "semantic_entity",
            "physical_column": physical_column,
            "semantic_description": semantic_description,
        }
    if isinstance(raw_subject, str):
        return {"kind": "semantic_entity", "physical_column": None, "semantic_description": raw_subject}
    return {"kind": "semantic_entity", "physical_column": None, "semantic_description": None}


def normalize_metric(raw_metric: Any) -> Dict[str, Any]:
    if isinstance(raw_metric, str):
        return {"aggregation": None, "target_kind": "semantic_description", "physical_column": None, "semantic_description": raw_metric}

    if isinstance(raw_metric, dict):
        aggregation = as_clean_str(raw_metric.get("aggregation"))
        target_kind = raw_metric.get("target_kind")
        physical_column = as_clean_str(raw_metric.get("physical_column"))
        semantic_description = as_clean_str(raw_metric.get("semantic_description"))
        legacy_target = raw_metric.get("target")

        known_columns = {
            "city_id","order_id","tender_id","user_id","driver_id","offset_hours",
            "status_order","status_tender","order_timestamp","tender_timestamp",
            "driveraccept_timestamp","driverarrived_timestamp","driverstarttheride_timestamp",
            "driverdone_timestamp","clientcancel_timestamp","drivercancel_timestamp",
            "order_modified_local","cancel_before_accept_local",
            "distance_in_meters","duration_in_seconds",
            "price_order_local","price_tender_local","price_start_local",
        }

        if isinstance(legacy_target, str):
            leg = legacy_target.strip()
            if leg in known_columns:
                physical_column = physical_column or leg
                target_kind = target_kind or "physical_column"
            else:
                semantic_description = semantic_description or leg
                target_kind = target_kind or "semantic_description"
        elif isinstance(legacy_target, dict):
            inner_physical = as_clean_str(
                legacy_target.get("physical_column") or legacy_target.get("field") or legacy_target.get("column")
            )
            inner_semantic = as_clean_str(
                legacy_target.get("semantic_description") or legacy_target.get("target") or legacy_target.get("name")
            )
            if inner_physical:
                physical_column = physical_column or inner_physical
                target_kind = target_kind or "physical_column"
            if inner_semantic:
                semantic_description = semantic_description or inner_semantic

        if target_kind not in {"physical_column", "semantic_description"}:
            target_kind = "physical_column" if physical_column else "semantic_description"
        if physical_column and not semantic_description:
            semantic_description = physical_column

        return {"aggregation": aggregation, "target_kind": target_kind, "physical_column": physical_column, "semantic_description": semantic_description}

    return {"aggregation": None, "target_kind": "semantic_description", "physical_column": None, "semantic_description": None}


def normalize_event(raw_event: Any) -> Dict[str, Any]:
    known_time_columns = {
        "order_timestamp","tender_timestamp","driveraccept_timestamp","driverarrived_timestamp",
        "driverstarttheride_timestamp","driverdone_timestamp","clientcancel_timestamp",
        "drivercancel_timestamp","order_modified_local","cancel_before_accept_local",
    }
    if isinstance(raw_event, dict):
        name = as_clean_str(raw_event.get("name"))
        actor = as_clean_str(raw_event.get("actor"))
        physical_column = as_clean_str(raw_event.get("physical_column"))
        semantic_description = as_clean_str(raw_event.get("semantic_description"))
        if isinstance(raw_event.get("name"), str) and raw_event["name"] in known_time_columns:
            physical_column = physical_column or raw_event["name"]
        if physical_column and not semantic_description:
            semantic_description = physical_column
        return {"name": name, "actor": actor, "physical_column": physical_column, "semantic_description": semantic_description}
    if isinstance(raw_event, str):
        return {
            "name": raw_event, "actor": None,
            "physical_column": raw_event if raw_event in known_time_columns else None,
            "semantic_description": raw_event,
        }
    return {"name": None, "actor": None, "physical_column": None, "semantic_description": None}


def normalize_dimensions(raw_dimensions: Any) -> List[Dict[str, Any]]:
    if raw_dimensions is None:
        return []
    result = []
    if isinstance(raw_dimensions, str):
        raw_dimensions = [raw_dimensions]
    if isinstance(raw_dimensions, list):
        for item in raw_dimensions:
            if isinstance(item, str):
                kind = "derived_time_bucket" if item in {"month","day","hour","year"} else "semantic_description"
                result.append({"name": item, "kind": kind, "physical_column": None, "semantic_description": item, "source_hint": None})
                continue
            if isinstance(item, dict):
                name = as_clean_str(item.get("name"))
                kind = item.get("kind")
                physical_column = as_clean_str(item.get("physical_column"))
                semantic_description = as_clean_str(item.get("semantic_description")) or name
                source_hint = as_clean_str(item.get("source_hint"))
                if not kind:
                    kind = "derived_time_bucket" if name in {"month","day","hour","year"} else ("physical_column" if physical_column else "semantic_description")
                if kind not in {"physical_column","semantic_description","derived_time_bucket","semantic_entity"}:
                    kind = "semantic_description"
                result.append({"name": name, "kind": kind, "physical_column": physical_column, "semantic_description": semantic_description, "source_hint": source_hint})
    return result


def normalize_time(raw_time: Any) -> Dict[str, Any]:
    known_time_columns = {
        "order_timestamp","tender_timestamp","driveraccept_timestamp","driverarrived_timestamp",
        "driverstarttheride_timestamp","driverdone_timestamp","clientcancel_timestamp",
        "drivercancel_timestamp","order_modified_local","cancel_before_accept_local",
    }
    if isinstance(raw_time, dict):
        range_value = as_clean_str(raw_time.get("range"))
        anchor_event = as_clean_str(raw_time.get("anchor_event"))
        physical_column = as_clean_str(raw_time.get("physical_column"))
        semantic_description = as_clean_str(raw_time.get("semantic_description"))
        if anchor_event in known_time_columns:
            physical_column = physical_column or anchor_event
        if not semantic_description:
            semantic_description = range_value
        return {"range": range_value, "anchor_event": anchor_event, "physical_column": physical_column, "semantic_description": semantic_description}
    if isinstance(raw_time, str):
        return {"range": raw_time, "anchor_event": None, "physical_column": None, "semantic_description": raw_time}
    return {"range": None, "anchor_event": None, "physical_column": None, "semantic_description": None}


def normalize_filters(raw_filters: Any) -> List[Dict[str, Any]]:
    if raw_filters is None:
        return []
    if isinstance(raw_filters, str):
        raw_filters = [raw_filters]
    result = []
    if isinstance(raw_filters, list):
        for item in raw_filters:
            if isinstance(item, str):
                result.append({"field_semantic": item, "operation": None, "value": None, "physical_column": None, "semantic_description": item})
            elif isinstance(item, dict):
                result.append({
                    "field_semantic": as_clean_str(item.get("field_semantic")),
                    "operation": as_clean_str(item.get("operation")),
                    "value": as_clean_str(item.get("value")),
                    "physical_column": as_clean_str(item.get("physical_column")),
                    "semantic_description": as_clean_str(item.get("semantic_description")) or as_clean_str(item.get("field_semantic")),
                })
    return result


def normalize_output(raw_output: Any) -> Dict[str, Any]:
    result = {"format": "chart", "chart_type": None, "x_axis_semantic": None, "series_kind": None}
    if isinstance(raw_output, dict):
        result["chart_type"]      = as_clean_str(raw_output.get("chart_type"))
        result["x_axis_semantic"] = as_clean_str(raw_output.get("x_axis_semantic"))
        result["series_kind"]     = as_clean_str(raw_output.get("series_kind"))
        result["format"]          = as_clean_str(raw_output.get("format")) or "chart"
        return result
    if isinstance(raw_output, str):
        lower = raw_output.lower()
        if "line" in lower or "линейн" in lower:
            result["chart_type"] = "line"
        elif "bar" in lower or "столбчат" in lower:
            result["chart_type"] = "bar"
        elif "pie" in lower or "кругов" in lower:
            result["chart_type"] = "pie"
    return result


def normalize_intent_payload(raw_intent: Any) -> Dict[str, Any]:
    if not isinstance(raw_intent, dict):
        raw_intent = {}
    return {
        "request_kind": as_clean_str(raw_intent.get("request_kind")),
        "subject":    normalize_subject(raw_intent.get("subject")),
        "metric":     normalize_metric(raw_intent.get("metric")),
        "event":      normalize_event(raw_intent.get("event")),
        "dimensions": normalize_dimensions(raw_intent.get("dimensions")),
        "time":       normalize_time(raw_intent.get("time")),
        "filters":    normalize_filters(raw_intent.get("filters")),
        "output":     normalize_output(raw_intent.get("output")),
    }


def extract_intent_and_check(
    *,
    user_id: str,
    session_id: str,
    history: List[ChatMessage],
    user_message: str,
    pending_clarification: Optional[PendingClarification],
) -> IntentExtractionResult:
    system_prompt = """
Ты работаешь как модуль извлечения намерений для аналитической системы (NL → Structured Intent).

Твоя задача: из естественного языка пользователя извлечь строго структурированный intent для построения графика.

Важно: не смешивай смысл запроса и физическую схему БД.

У тебя есть два уровня представления:
1. semantic_description — краткое естественное описание смысла;
2. physical_column — точное имя колонки, только если в нём есть высокая уверенность.

Правила:
- Если ты не уверен, что сущность соответствует реальной колонке БД, НЕ придумывай имя колонки.
- Не выдумывай snake_case названия колонок вроде trips_per_month, avg_trips, revenue_per_city, если их нет в схеме.
- Если привязка к колонке неочевидна, ставь physical_column = null и записывай краткое natural-language описание в semantic_description.
- Physical column используй только когда это действительно похоже на реальное имя поля, например order_timestamp, order_id, city_id, driver_id, distance_in_meters.
- metric.target_kind:
  - "physical_column" — только если metric.physical_column это реальная или очень вероятная колонка.
  - "semantic_description" — если target является смысловым описанием метрики.
- Результат всегда используется для построения графика.
- output.format всегда "chart".

Верни строго JSON следующего вида:

{
  "intent": {
    "request_kind": "...",
    "subject": {
      "kind": "semantic_entity" | "physical_column" | "semantic_description" | "derived_time_bucket",
      "physical_column": "..." | null,
      "semantic_description": "..." | null
    },
    "metric": {
      "aggregation": "count" | "sum" | "avg" | "min" | "max" | null,
      "target_kind": "physical_column" | "semantic_description",
      "physical_column": "..." | null,
      "semantic_description": "..." | null
    },
    "event": {
      "name": "..." | null,
      "actor": "..." | null,
      "physical_column": "..." | null,
      "semantic_description": "..." | null
    },
    "dimensions": [
      {
        "name": "..." | null,
        "kind": "semantic_entity" | "physical_column" | "semantic_description" | "derived_time_bucket",
        "physical_column": "..." | null,
        "semantic_description": "..." | null,
        "source_hint": "..." | null
      }
    ],
    "time": {
      "range": "..." | null,
      "anchor_event": "..." | null,
      "physical_column": "..." | null,
      "semantic_description": "..." | null
    },
    "filters": [
      {
        "field_semantic": "..." | null,
        "operation": "..." | null,
        "value": "..." | null,
        "physical_column": "..." | null,
        "semantic_description": "..." | null
      }
    ],
    "output": {
      "format": "chart",
      "chart_type": "bar" | "line" | "pie" | null,
      "x_axis_semantic": "time" | "category" | "rank" | null,
      "series_kind": "one_series" | "multi_series" | null
    }
  },
  "is_sufficient": true/false,
  "missing_fields": ["..."],
  "clarification_question": "..." или null,
  "reasoning": "..."
}

Правила по output:
- chart_type:
  - "line" — если явно просится динамика по времени;
  - "bar" — если нужно сравнение категорий;
  - "pie" — если пользователь явно просит доли/проценты/части.
- x_axis_semantic:
  - "time" — если ось X это время;
  - "category" — если ось X это категории;
  - "rank" — если это top-N.
- series_kind:
  - "one_series" — одна серия;
  - "multi_series" — несколько серий.

Ответ строго JSON. Никакого markdown. Никакого текста вне JSON.
""".strip()

    dialog_reconstruction = f"Последнее сообщение пользователя:\n{user_message}\n"
    if pending_clarification:
        dialog_reconstruction += (
            "\nРанее ассистент задал уточняющий вопрос:\n"
            f"{pending_clarification.assistant_question}\n"
            "\nИсходный пользовательский запрос:\n"
            f"{pending_clarification.original_user_message}\n"
            "\nЕсли текущее сообщение похоже на ответ на уточнение, восстанови полный intent по диалогу.\n"
        )

    messages = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(role="system", content=DB_CONTEXT),
        *trim_history(history, 10),
        ChatMessage(role="user", content=dialog_reconstruction),
    ]

    raw = call_model(
        model=INTENT_MODEL,
        messages=messages,
        user_id=user_id,
        session_id=session_id,
        temperature=0.1,
        max_tokens=1200,
        json_mode=True,
    )

    try:
        data = json.loads(raw)
        normalized_intent_payload = normalize_intent_payload(data.get("intent", {}))
        return IntentExtractionResult(
            intent=UserIntent(**normalized_intent_payload),
            is_sufficient=bool(data.get("is_sufficient", False)),
            missing_fields=list(data.get("missing_fields", [])),
            clarification_question=data.get("clarification_question"),
            reasoning=data.get("reasoning"),
        )
    except Exception as exc:
        return IntentExtractionResult(
            intent=UserIntent(),
            is_sufficient=False,
            missing_fields=["unknown"],
            clarification_question="Уточните, пожалуйста, какую метрику, период, разрезы и тип графика вы хотите увидеть.",
            reasoning=f"Intent parser returned invalid JSON: {exc}",
        )


def explain_intent_to_user(
    *,
    user_id: str,
    session_id: str,
    history: List[ChatMessage],
    intent: UserIntent,
) -> str:
    system_prompt = """
Ты помогаешь объяснить пользователю, как система поняла его аналитический запрос.

Обязательно упомяни:
- что считается;
- по каким разрезам;
- за какой период;
- какие ограничения;
- какой график будет построен.

Если intent содержит semantic_description вместо точной physical_column, объясняй это естественным языком, не делая вид, что это точное имя поля БД.

В конце задай короткий вопрос: "Всё верно?".
""".strip()

    messages = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(role="system", content=DB_CONTEXT),
        *trim_history(history, 8),
        ChatMessage(
            role="user",
            content=(
                "Вот intent в JSON:\n"
                + json.dumps(intent.model_dump(), ensure_ascii=False, indent=2)
                + "\n\nОбъясни пользователю, как система поняла его запрос и какой график будет построен."
            ),
        ),
    ]

    text = call_model(
        model=EXPLAIN_MODEL,
        messages=messages,
        user_id=user_id,
        session_id=session_id,
        temperature=0.3,
        max_tokens=600,
        json_mode=False,
    )
    if not text:
        return "Я понял запрос, но не смог корректно сформулировать интерпретацию. Всё ли верно?"
    return text


def classify_confirmation_reply_llm(
    *,
    user_id: str,
    session_id: str,
    last_explanation: str,
    user_reply: str,
) -> str:
    system_prompt = """
Ты модуль-классификатор ответа пользователя на предложенную интерпретацию.

Верни ОДНО слово:
- "confirm"
- "reject"
- "clarify"
- "unknown"
""".strip()

    messages = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(role="user", content=f"Интерпретация:\n{last_explanation}\n\nОтвет пользователя:\n{user_reply}"),
    ]

    raw = call_model(
        model=INTENT_MODEL,
        messages=messages,
        user_id=user_id,
        session_id=session_id,
        temperature=0,
        max_tokens=32,
        json_mode=False,
    ).strip().lower()

    if "confirm" in raw: return "confirm"
    if "clarify" in raw: return "clarify"
    if "reject"  in raw: return "reject"
    if raw in ("confirm", "reject", "clarify", "unknown"):
        return raw
    return "unknown"


# ── API ───────────────────────────────────────────────────────

@app.post("/api/chat")
async def chat(request: ChatRequest):
    user_id = request.userId.strip()
    message = request.message.strip()

    if not user_id or not message:
        raise HTTPException(status_code=400, detail="userId and message are required")

    conv = get_or_create_conversation(user_id)
    conv.updated_at = int(time.time())

    try:
        # ── awaiting_confirmation ──────────────────────────────
        if conv.mode == "awaiting_confirmation" and conv.last_intent is not None:
            conv.history.append(ChatMessage(role="user", content=message))
            conv.history = trim_history(conv.history, 30)

            classification = classify_confirmation_reply_llm(
                user_id=conv.user_id,
                session_id=conv.session_id,
                last_explanation=conv.last_explanation or "",
                user_reply=message,
            )

            if classification == "confirm":
                intent_dict = conv.last_intent.model_dump()
                db_pool = await get_pool()
                sql_result: SQLAttemptResult = await generate_sql_with_retry(
                    pool=db_pool,
                    intent=intent_dict,
                    normalized_user_request=conv.last_confirmable_reason,
                    user_id=conv.user_id,
                    session_id=conv.session_id,
                    model=SQL_MODEL,
                    max_attempts=3,
                )

                if not sql_result.success:
                    response_payload = {
                        "type": "confirmed_but_sql_failed",
                        "message": "Интерпретация запроса зафиксирована, но не удалось сгенерировать безопасный SQL после нескольких попыток.",
                        "intent": intent_dict,
                        "approved_normalized_request": conv.last_confirmable_reason,
                        "sql": sql_result.sql,
                        "sql_error": sql_result.error,
                        "charts": [],
                        "rows": [],
                        "meta": {"sessionId": conv.session_id},
                    }
                else:
                    charts = []
                    if sql_result.rows:
                        try:
                            charts = build_charts(sql_result.rows, intent_dict)
                        except Exception as chart_exc:
                            logger.error("build_charts failed: %s", chart_exc)

                    response_payload = {
                        "type": "confirmed",
                        "message": "График готов.",
                        "intent": intent_dict,
                        "approved_normalized_request": conv.last_confirmable_reason,
                        "sql": sql_result.sql,
                        "plan_stats": sql_result.plan_stats,
                        "rows": sql_result.rows,
                        "charts": charts,
                        "meta": {"sessionId": conv.session_id},
                    }

                append_log({
                    "timestamp": int(time.time()),
                    "userId": conv.user_id,
                    "sessionId": conv.session_id,
                    "request": message,
                    "response_type": response_payload["type"],
                    "response_message": response_payload["message"],
                    "intent": intent_dict,
                    "sql": sql_result.sql,
                    "sql_error": sql_result.error,
                    "plan_stats": sql_result.plan_stats,
                    "charts_count": len(response_payload.get("charts", [])),
                    "meta": response_payload["meta"],
                })

                conv.mode = "collecting_context"
                conv.pending_clarification = None
                conv.last_explanation = None
                conv.last_intent = None
                conv.last_confirmable_reason = None
                return _json_response(response_payload)


            if classification in ("clarify", "reject"):
                conv.pending_clarification = PendingClarification(
                    original_user_message=json.dumps(conv.last_intent.model_dump(), ensure_ascii=False),
                    asked_at=int(time.time()),
                    assistant_question=conv.last_explanation or "",
                )
                conv.mode = "collecting_context"
                conv.last_intent = None
                conv.last_explanation = None
                conv.last_confirmable_reason = None
                # fall through to collecting_context below

            else:
                # unknown — спрашиваем подтверждение
                question = "Правильно ли я понял интерпретацию и график? Если да — подтвердите, если нет — коротко напишите, что именно нужно изменить."
                conv.history.append(ChatMessage(role="assistant", content=question))
                conv.history = trim_history(conv.history, 30)
                response_payload = {
                    "type": "clarification_required",
                    "message": question,
                    "meta": {"reason": "LLM could not classify confirmation reply", "sessionId": conv.session_id},
                }
                append_log({"timestamp": int(time.time()), "userId": conv.user_id, "sessionId": conv.session_id,
                            "request": message, "response_type": response_payload["type"],
                            "response_message": response_payload["message"], "meta": response_payload["meta"]})
                return _json_response(response_payload)

        # ── collecting_context ────────────────────────────────
        current_history = list(conv.history)
        extraction = extract_intent_and_check(
            user_id=conv.user_id,
            session_id=conv.session_id,
            history=current_history,
            user_message=message,
            pending_clarification=conv.pending_clarification,
        )

        conv.history.append(ChatMessage(role="user", content=message))
        conv.history = trim_history(conv.history, 30)

        if not extraction.is_sufficient:
            question = extraction.clarification_question or "Уточните, пожалуйста, какие именно метрики, период, разрезы и вид графика вас интересуют."
            conv.pending_clarification = PendingClarification(
                original_user_message=message if conv.pending_clarification is None else conv.pending_clarification.original_user_message,
                asked_at=int(time.time()),
                assistant_question=question,
            )
            conv.mode = "collecting_context"
            conv.history.append(ChatMessage(role="assistant", content=question))
            conv.history = trim_history(conv.history, 30)

            response_payload = {
                "type": "clarification_required",
                "message": question,
                "meta": {"missing_fields": extraction.missing_fields, "reason": extraction.reasoning, "sessionId": conv.session_id},
            }
            append_log({"timestamp": int(time.time()), "userId": conv.user_id, "sessionId": conv.session_id,
                        "request": message, "response_type": response_payload["type"],
                        "response_message": response_payload["message"],
                        "missing_fields": extraction.missing_fields, "reason": extraction.reasoning,
                        "meta": response_payload["meta"]})
            return _json_response(response_payload)

        conv.pending_clarification = None
        conv.mode = "awaiting_confirmation"
        conv.last_intent = extraction.intent
        conv.last_confirmable_reason = extraction.reasoning

        explanation = explain_intent_to_user(
            user_id=conv.user_id,
            session_id=conv.session_id,
            history=conv.history,
            intent=extraction.intent,
        )
        conv.last_explanation = explanation
        conv.history.append(ChatMessage(role="assistant", content=explanation))
        conv.history = trim_history(conv.history, 30)

        response_payload = {
            "type": "need_confirmation",
            "message": explanation,
            "intent": extraction.intent.model_dump(),
            "meta": {"reason": extraction.reasoning, "sessionId": conv.session_id},
        }
        append_log({"timestamp": int(time.time()), "userId": conv.user_id, "sessionId": conv.session_id,
                    "request": message, "response_type": response_payload["type"],
                    "response_message": response_payload["message"],
                    "intent": response_payload["intent"], "reason": extraction.reasoning,
                    "meta": response_payload["meta"]})
        return _json_response(response_payload)

    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Unhandled error in /api/chat")
        raise HTTPException(status_code=500, detail=str(error))


# ── Catch-all SPA (должен быть ПОСЛЕДНИМ маршрутом) ──────────
@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    """Отдаёт index.html для любого неизвестного GET (SPA-роутинг)."""
    if full_path.startswith("api/") or full_path == "health":
        raise HTTPException(status_code=404)
    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    raise HTTPException(status_code=404, detail=f"No static/index.html found")


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=PORT, reload=False)




