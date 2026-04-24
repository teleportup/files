import json, logging
from typing import List, Optional
from pydantic import BaseModel
from validator import process_query, ValidationError
from executor import explain_query, analyze_plan, execute_query, QueryError
from llm_client import ChatMessage, call_model
logger = logging.getLogger(__name__)

_SYS = """You are a strict PostgreSQL SQL generator.
Table: public.train  (see schema in next message).
Rules:
1. Output ONE bare SELECT — no markdown, no backticks, no comments.
2. Forbidden: INSERT UPDATE DELETE DROP ALTER CREATE UNION EXPLAIN.
3. Always FROM public.train.
4. trips/orders -> COUNT(DISTINCT order_id); tenders -> COUNT(DISTINCT tender_id).
5. Default time field -> order_timestamp.
6. GROUP BY must match non-aggregated SELECT expressions.
7. Use DATE_TRUNC for time buckets.
8. LIMIT must match user request (e.g. "top 10" -> LIMIT 10, "top 5" -> LIMIT 5). Default LIMIT 100. Max 500.
9. CRITICAL: When using subqueries, the outer SELECT must reference only column aliases
   from the subquery — never repeat expressions like date_trunc(...) in the outer query.
   CORRECT:
     SELECT month, AVG(cnt) FROM (
       SELECT date_trunc('month', order_timestamp) AS month, COUNT(DISTINCT order_id) AS cnt
       FROM public.train GROUP BY 1
     ) sub GROUP BY month ORDER BY month LIMIT 500
   WRONG:
     SELECT date_trunc('month', order_timestamp) AS month, AVG(cnt) FROM (...) sub GROUP BY month
10. Never repeat column expressions from subquery in outer SELECT — use aliases only.
11. When user requests multiple metrics (e.g. client cancels AND driver cancels), use separate
    FILTER clauses for each metric in one query — never split into multiple queries:
    COUNT(DISTINCT order_id) FILTER (WHERE clientcancel_timestamp IS NOT NULL) AS client_cancels,
    COUNT(DISTINCT order_id) FILTER (WHERE drivercancel_timestamp IS NOT NULL) AS driver_cancels
12. When user requests breakdown (разбивка) by category, add a separate column per category
    using FILTER or CASE WHEN — do not use separate rows unless explicitly asked.
13. Always use CURRENT_TIMESTAMP (not CURRENT_DATE) for timestamp comparisons to include
    today's data correctly.
14. Prefer CTEs (WITH ...) for complex queries with multiple aggregations to avoid
    repeating expressions and improve readability.
Previous errors: {errors}
User request: {request}
Intent JSON: {intent}
Generate SQL now."""

class SQLAttemptResult(BaseModel):
    success: bool
    sql: Optional[str]=None
    error: Optional[str]=None
    plan_stats: Optional[dict]=None
    rows: Optional[list]=None

class SQLGenerationError(Exception): pass

def _strip(raw):
    raw=raw.strip()
    if raw.startswith("```"):
        raw=raw.lstrip("`")
        if "\n" in raw:
            head,rest=raw.split("\n",1)
            if head.strip().lower() in ("sql","postgres","postgresql",""):
                raw=rest
        raw=raw.rstrip("`").strip()
    return raw

async def _attempt(*, pool, intent, request, user_id, session_id, errors, model):
    prompt=_SYS.format(
        errors="\n".join(f"- {e}" for e in errors) if errors else "None",
        request=request or "(not provided)",
        intent=json.dumps(intent,ensure_ascii=False,indent=2))
    raw=call_model(model=model,
        messages=[ChatMessage(role="system",content=prompt)],
        user_id=user_id,session_id=session_id,temperature=0.15,max_tokens=4000)
    raw=_strip(raw)
    logger.warning("GENERATED SQL: %s", raw)
    try: safe=process_query(raw)
    except ValidationError as e: return SQLAttemptResult(success=False,sql=raw,error=f"Validation: {e}")
    async with pool.acquire() as conn:
        try: stats=analyze_plan(await explain_query(conn,safe))
        except QueryError as e: return SQLAttemptResult(success=False,sql=safe,error=f"Explain: {e}")
        try:
            rows = await execute_query(conn, safe)
            logger.warning("EXECUTE rows=%d first=%s", len(rows) if rows else 0, rows if rows else None)
        except QueryError as e:
            logger.error("EXECUTE FAILED: %s", e)
            return SQLAttemptResult(success=False, sql=safe, error=f"Execute: {e}")
    return SQLAttemptResult(success=True, sql=safe, plan_stats=stats, rows=rows)

async def generate_sql_with_retry(*, pool, intent, normalized_user_request,
                                   user_id, session_id, model, max_attempts=3):
    errors=[]; last=None
    for i in range(1,max_attempts+1):
        logger.info("SQL attempt %d/%d",i,max_attempts)
        r=await _attempt(pool=pool,intent=intent,request=normalized_user_request,
                         user_id=user_id,session_id=session_id,errors=errors,model=model)
        last=r
        if r.success: return r
        logger.warning("Attempt %d failed: %s",i,r.error)
        if r.error: errors.append(f"Attempt {i}: {r.error}")
    if last is None: raise SQLGenerationError("No attempts")
    return last