import json
import logging
from pathlib import Path
import psycopg2, os, re

from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).parent / ".env")

logger = logging.getLogger(__name__)


class QueryError(Exception):
    pass




def _explain_sync(query: str) -> dict:
    conn = psycopg2.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        user=os.getenv("PGUSER", "drivee_readonly"),
        password=os.getenv("PGPASSWORD", ""),
        dbname=os.getenv("PGDATABASE", "drivee_db"),
    )
    try:
        with conn.cursor() as cur:
            explain_sql = f"EXPLAIN {query}"
            logger.warning("PSYCOPG2 EXPLAIN SQL: %s", explain_sql)
            cur.execute(explain_sql)
            rows = cur.fetchall()
        first_line = rows[0][0] if rows else ""
        logger.warning("PSYCOPG2 EXPLAIN RESULT: %s", first_line)
        cost_match = re.search(r'cost=[\d.]+\.\.([\d.]+)', first_line)
        rows_match = re.search(r'rows=(\d+)', first_line)
        cost = float(cost_match.group(1)) if cost_match else 0.0
        est_rows = int(rows_match.group(1)) if rows_match else 0
        return {"Plan": {"Total Cost": cost, "Plan Rows": est_rows}}
    except Exception as e:
        logger.error("PSYCOPG2 EXPLAIN ERROR: %s | SQL: %s", e, query)
        raise
    finally:
        conn.close()


async def explain_query(conn, query: str):
    """Run EXPLAIN via psycopg2 to avoid asyncpg/PG18 INTERVAL bug."""
    import asyncio
    try:
        loop = asyncio.get_event_loop()
        plan = await loop.run_in_executor(None, _explain_sync, query)
        return plan
    except QueryError:
        raise
    except Exception as exc:
        raise QueryError(f"Explain failed: {exc}") from exc


def analyze_plan(plan: dict) -> dict:
    """Validate plan cost/row estimates. Raises QueryError if too expensive."""
    if not isinstance(plan, dict):
        logger.warning("analyze_plan: unexpected plan type %s — skipping checks", type(plan))
        return {"cost": 0, "rows": 0}

    # plan may arrive as {"Plan": {...}} or directly as the plan node
    root = plan.get("Plan", plan)

    cost = float(root.get("Total Cost", 0) or 0)
    rows = int(root.get("Plan Rows", 0) or 0)

    # Raised thresholds — analytical tables easily exceed 100k
    if cost > 5_000_000:
        raise QueryError(f"Query too expensive (estimated cost {cost:.0f})")
    if rows > 2_000_000:
        raise QueryError(f"Too many rows expected ({rows:,})")

    return {"cost": cost, "rows": rows}


async def execute_query(conn, query: str) -> list[dict]:
    """Execute a read-only query and return rows as plain dicts."""
    try:
        async with conn.transaction():
            await conn.execute("SET statement_timeout = '10s'")
            await conn.execute("SET lock_timeout  = '2s'")
            records = await conn.fetch(query)
            # Convert asyncpg.Record → dict so rows are JSON-serialisable
            return [dict(r) for r in records]
    except QueryError:
        raise
    except Exception as exc:
        raise QueryError(f"Execution failed: {exc}") from exc
