import re
from sqlglot import parse_one, exp

MAX_LIMIT = 500

class ValidationError(Exception):
    pass

def validate_query(query):
    try:
        tree = parse_one(query, read="postgres")
    except Exception as e:
        raise ValidationError(f"Invalid SQL: {e}")
    if not isinstance(tree, exp.Select):
        raise ValidationError("Only SELECT allowed")
    if list(tree.find_all(exp.Union)):
        raise ValidationError("UNION not allowed")
    for node in tree.walk():
        if isinstance(node, (exp.Delete, exp.Update, exp.Insert, exp.Drop, exp.Alter, exp.Create)):
            raise ValidationError("Dangerous operation")
    return tree

def enforce_limit(tree):
    lim = tree.args.get("limit")
    if lim is None:
        tree.set("limit", exp.Limit(expression=exp.Literal.number(MAX_LIMIT)))
        return tree
    try:
        val = int(lim.expression.this)
    except:
        raise ValidationError("Invalid LIMIT")
    if val > MAX_LIMIT:
        raise ValidationError(f"LIMIT too large (max {MAX_LIMIT})")
    return tree

def process_query(query):
    sql = enforce_limit(validate_query(query)).sql(dialect="postgres")
    # sqlglot uppercases DATE_TRUNC string args — PostgreSQL 18 fails on subqueries with uppercase args
    sql = re.sub(
        r"DATE_TRUNC\('([^']+)'",
        lambda m: f"date_trunc('{m.group(1).lower()}'",
        sql,
        flags=re.IGNORECASE,
    )
    return sql