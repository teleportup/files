
import decimal, datetime, json, logging, re
from typing import Any, Dict, List, Optional
logger = logging.getLogger(__name__)
try:
    import plotly.graph_objects as go
    import plotly.io as pio
    PLOTLY_OK = True
except ImportError:
    PLOTLY_OK = False
    logger.error("plotly not installed")

def _prim(v):
    if v is None: return None
    if isinstance(v, bool): return int(v)
    if isinstance(v, decimal.Decimal): return float(v)
    if isinstance(v, datetime.datetime): return v.isoformat()
    if isinstance(v, datetime.date): return v.isoformat()
    if isinstance(v, datetime.timedelta): return v.total_seconds()
    if isinstance(v, (int, float)):
        if v != v: return None          # NaN
        if v == float('inf') or v == float('-inf'): return None
        return v
    return str(v)

def _clean_rows(rows):
    out = []
    for row in rows:
        try:
            d = {k: _prim(row[k]) for k in row.keys()}
        except AttributeError:
            if isinstance(row, dict):
                d = {k: _prim(v) for k,v in row.items()}
            else:
                continue
        out.append(d)
    return out

def _safe_json(fig) -> Optional[str]:
    try:
        raw = pio.to_json(fig, validate=False)
        # replace JS non-finite values that break JSON.parse
        raw = re.sub(r'\bNaN\b', 'null', raw)
        raw = re.sub(r'\bInfinity\b', 'null', raw)
        raw = re.sub(r'\b-Infinity\b', 'null', raw)
        # validate it really is parseable
        json.loads(raw)
        return raw
    except Exception as e:
        logger.error("_safe_json failed: %s", e)
        try:
            # fallback: build manually
            raw2 = json.dumps(fig.to_dict(), default=str)
            json.loads(raw2)
            return raw2
        except Exception as e2:
            logger.error("_safe_json fallback failed: %s", e2)
            return None

def _get_axis_labels(intent: dict):
    dims = intent.get("dimensions") or []
    xl = "X"
    if dims and isinstance(dims[0], dict):
        xl = dims[0].get("semantic_description") or dims[0].get("name") or "X"
    m = intent.get("metric") or {}
    if not isinstance(m, dict): m = {}
    agg = m.get("aggregation") or ""
    tgt = m.get("semantic_description") or m.get("physical_column") or "value"
    yl = f"{agg}({tgt})" if agg else tgt
    return str(xl), str(yl)

def build_charts(rows, intent: dict, max_variants: int = 3) -> List[dict]:
    if not PLOTLY_OK:
        logger.error("build_charts: plotly not available")
        return []
    if not rows:
        logger.warning("build_charts: empty rows")
        return []

    rows = _clean_rows(rows)
    if not rows:
        logger.warning("build_charts: all rows filtered out after cleaning")
        return []

    keys = list(rows[0].keys())
    logger.info("build_charts: keys=%s  rows=%d", keys, len(rows))

    if len(keys) < 2:
        logger.warning("build_charts: need at least 2 columns, got %s", keys)
        return []

    xc = keys[0]
    yc = keys[-1]
    xv = [r[xc] for r in rows]
    yv = [r[yc] for r in rows]

    # coerce y to float
    try:
        yv_f = [float(v) if v is not None else 0.0 for v in yv]
    except Exception as e:
        logger.error("build_charts: y coerce failed: %s  sample=%s", e, yv[:5])
        return []

    xl, yl = _get_axis_labels(intent)
    out_cfg = intent.get("output") or {}
    ct = (out_cfg.get("chart_type") if isinstance(out_cfg, dict) else None) or "bar"

    logger.info("build_charts: chart_type=%s  x=%s  y=%s  xl=%s  yl=%s", ct, xv[:3], yv_f[:3], xl, yl)

    palette = ["#01696f", "#4f98a3", "#0c4e54"]

    variants = []

    # Variant 1 – requested type
    v1 = _make_chart(xv, yv_f, xl, yl, ct, "Основной вид", palette[0])
    if v1: variants.append(v1)

    # Variant 2 – alternative type
    alt = "line" if ct == "bar" else "bar"
    v2 = _make_chart(xv, yv_f, xl, yl, alt, "Альтернативный вид", palette[1])
    if v2: variants.append(v2)

    # Variant 3 – horizontal bar or multi-series
    if len(keys) >= 3:
        v3 = _make_multi(rows, keys, yl)
    else:
        v3 = _make_chart(yv_f, xv, yl, xl, "bar_h", "Горизонтальный вид", palette[2])
    if v3: variants.append(v3)

    logger.info("build_charts: produced %d variants", len(variants))
    return variants[:max_variants]


def _make_chart(xv, yv, xl, yl, ct, title, color):
    try:
        layout = go.Layout(
            title=dict(text=title, font=dict(size=14)),
            xaxis=dict(title=xl),
            yaxis=dict(title=yl),
            template="plotly_white",
            margin=dict(l=60, r=20, t=50, b=80),
            autosize=True,
        )
        if ct == "line":
            trace = go.Scatter(x=xv, y=yv, mode="lines+markers",
                               line=dict(width=2, color=color),
                               marker=dict(size=6, color=color))
        elif ct == "pie":
            fig = go.Figure(data=[go.Pie(labels=xv, values=yv, hole=0.3)],
                            layout=go.Layout(title=dict(text=title), template="plotly_white",
                                             autosize=True))
            raw = _safe_json(fig)
            if raw:
                logger.info("Variant '%s' OK (pie)", title)
                return {"title": title, "fig_json": raw}
            return None
        elif ct == "bar_h":
            trace = go.Bar(x=yv, y=xv, orientation="h", marker_color=color)
        else:  # bar
            trace = go.Bar(x=xv, y=yv, marker_color=color)

        fig = go.Figure(data=[trace], layout=layout)
        raw = _safe_json(fig)
        if raw:
            logger.info("Variant '%s' OK (%s)", title, ct)
            return {"title": title, "fig_json": raw}
        logger.warning("Variant '%s' _safe_json returned None", title)
        return None
    except Exception as e:
        logger.error("_make_chart(%s, %s): %s", title, ct, e)
        return None


def _make_multi(rows, keys, yl):
    try:
        xc, gc, yc = keys[0], keys[1], keys[-1]
        groups: Dict[str, tuple] = {}
        for r in rows:
            g = str(r.get(gc, ""))
            if g not in groups:
                groups[g] = ([], [])
            groups[g][0].append(r.get(xc))
            try:
                groups[g][1].append(float(r.get(yc) or 0))
            except (ValueError, TypeError):
                groups[g][1].append(0.0)

        traces = [go.Bar(name=g, x=xs, y=ys) for g, (xs, ys) in groups.items()]
        fig = go.Figure(data=traces, layout=go.Layout(
            title=dict(text="Мульти-серийный вид"), barmode="group",
            yaxis_title=yl, template="plotly_white",
            margin=dict(l=60, r=20, t=50, b=80), autosize=True))
        raw = _safe_json(fig)
        if raw:
            logger.info("Variant 'multi' OK")
            return {"title": "Мульти-серийный вид", "fig_json": raw}
        return None
    except Exception as e:
        logger.error("_make_multi: %s", e)
        return None
