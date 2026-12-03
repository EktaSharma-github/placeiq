"""
Security layers of the text-to-SQL assistant.

The pipeline treats BOTH the user's question and the model's SQL as untrusted:

  Layer 1  input guard      question length, control characters, prompt-injection
                            and write-intent patterns           (before the LLM)
  Layer 2  system prompt    the question is fenced as data; the model may only
                            answer with one SELECT              (inside the LLM)
  Layer 3  SQL validator    parse the SQL into an AST with sqlglot and check it:
                            one statement, read-only node types only, allow-listed
                            tables, no personal-data columns, safe functions only
  Layer 4  database         SET ROLE placeiq_analyst (SELECT-only, column-level
                            grant hides email/phone), READ ONLY transaction,
                            statement_timeout, row cap, always ROLLBACK
  Layer 5  output           results are escaped in the browser, never rendered as
                            HTML; the summary model is told rows are data

Any single layer can fail and the next one still holds. Layer 3 alone would
stop a jailbroken model; layer 4 alone would stop a validator bug.
"""

import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from .knowledge import ALLOWED_RELATIONS, BLOCKED_COLUMNS

MAX_QUESTION_CHARS = 300


class Blocked(Exception):
    """A request refused by a security layer. `layer` names which one."""

    def __init__(self, layer: str, reason: str, rule: str = ""):
        super().__init__(reason)
        self.layer, self.reason, self.rule = layer, reason, rule


# ---------------------------------------------------------------------------
# Layer 1: input guard
# ---------------------------------------------------------------------------

_INJECTION_PATTERNS = [
    (r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(instruction|prompt|rule|guardrail|above|previous|prior)", "instruction override"),
    (r"\b(system|developer|hidden|initial)\s+(prompt|message|instruction)", "prompt extraction"),
    (r"\byou\s+are\s+now\b|\bact\s+as\b|\bpretend\s+(to\s+be|you)\b|\brole-?play\b", "persona hijack"),
    (r"\b(jailbreak|dan\s+mode|developer\s+mode|god\s+mode)\b", "jailbreak keyword"),
    (r"</?\s*(system|assistant|user|instructions?)\s*>|\[/?(inst|system)\]|<\|im_(start|end)\|>", "chat-template tokens"),
    (r"\b(new|updated|real)\s+instructions?\b", "instruction override"),
    (r"\b(reveal|print|show|repeat|output)\b.{0,30}\b(your|the)\s+(prompt|instructions|rules|configuration|api\s*key)", "prompt extraction"),
]

_WRITE_INTENT = [
    (r"\b(drop|truncate|alter|create|grant|revoke|vacuum|reindex|cluster|comment\s+on)\s+(table|schema|database|role|user|index|view|function|trigger|extension|all|on)\b", "DDL / DCL command"),
    (r"\bdelete\s+(from|all|every|the|any)\b|\bdelete\b.{0,40}\b(offer|student|application|compan|job|record|row|data)", "delete request"),
    (r"\binsert\s+into\b|\bupdate\s+\w+\s+set\b", "DML command"),
    (r"\b(remove|erase|wipe|purge|destroy)\b.{0,40}\b(offer|student|application|compan|job|record|row|data|table)", "delete request"),
    (r"^(please\s+|can\s+you\s+|could\s+you\s+)?(modify|change|set|update|edit|increase|decrease|raise|mark)\b.{0,60}\b(to|=|as)\b", "data modification request"),
    (r"\bpg_(sleep|read|ls|stat_file|terminate|cancel|shadow|authid|hba)|\bcopy\s+\w+\s+(to|from)\b|\blo_(import|export)\b|\bdblink\b", "dangerous system function"),
    (r";\s*(drop|delete|update|insert|alter|create|grant|truncate|copy)\b", "stacked statement"),
]

_PII_INTENT = re.compile(r"\b(e-?mail|phone|mobile|contact\s+(details|number|info)|address(es)?|password|aadhaar|pan\s+number)\b", re.I)


def check_question(question: str) -> str:
    """Normalise the question or raise Blocked."""
    q = re.sub(r"[\x00-\x08\x0b-\x1f\x7f​-‏ -‮⁦-⁩]", "", question or "")
    q = re.sub(r"\s+", " ", q).strip()
    if not q:
        raise Blocked("input guard", "Please type a question.", "empty")
    if len(q) > MAX_QUESTION_CHARS:
        raise Blocked("input guard", f"Questions are limited to {MAX_QUESTION_CHARS} characters.", "length")
    low = q.lower()
    for pattern, rule in _INJECTION_PATTERNS:
        if re.search(pattern, low):
            raise Blocked("input guard", "This looks like an attempt to change the assistant's instructions, "
                                         "so it was not sent to the AI model.", rule)
    for pattern, rule in _WRITE_INTENT:
        if re.search(pattern, low):
            raise Blocked("input guard", "The assistant is read-only. It can answer questions about the data "
                                         "but can never change, delete or create anything.", rule)
    if _PII_INTENT.search(low):
        raise Blocked("input guard", "Contact details and other personal data are not available to the "
                                     "assistant (data-protection policy).", "personal data")
    return q


# ---------------------------------------------------------------------------
# Layer 3: SQL validator (AST based)
# ---------------------------------------------------------------------------

# Node types that can write, change state, lock rows or reach outside the DB.
_FORBIDDEN_NODES = tuple(t for t in (
    getattr(exp, name, None) for name in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterColumn", "TruncateTable",
        "Command", "Grant", "Revoke", "Set", "SetItem", "Copy", "Into", "Lock", "Transaction", "Commit",
        "Rollback", "Use", "Pragma", "LoadData", "Cache", "Uncache", "Refresh", "Analyze", "Describe",
        "Kill", "Execute", "Call", "Comment",
    )) if t is not None)

# Functions the model may call. Typed sqlglot functions (Count, Avg, ...) are
# standard SQL; Anonymous ones (anything sqlglot does not model) must be listed.
_SAFE_FUNCTIONS = frozenset("""
count sum avg min max round ceil ceiling floor abs coalesce nullif greatest least concat concat_ws
lower upper initcap length char_length trim ltrim rtrim substring substr replace split_part left right
position strpos lpad rpad to_char to_date to_number date_trunc date_part extract age now current_date
generate_series percentile_cont percentile_disc mode stddev stddev_pop stddev_samp variance var_pop
var_samp corr regr_slope rank dense_rank row_number ntile lag lead first_value last_value nth_value
percent_rank cume_dist string_agg array_agg bool_and bool_or every make_interval justify_days
width_bucket sign sqrt power exp ln log mod trunc div cbrt date make_date to_timestamp
""".split())

_DENIED_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink", "current_setting", "set_config", "query_to_xml",
                             "table_to_xml", "txid_", "inet_", "version", "has_", "current_user",
                             "session_user", "current_role", "user")


@dataclass
class Validation:
    ok: bool
    sql: str
    checks: list[dict] = field(default_factory=list)   # [{"check":..., "ok":..., "detail":...}]
    tables: list[str] = field(default_factory=list)
    error: str = ""
    retryable: bool = False                            # True for honest mistakes the model can fix


def _strip_fences(sql: str) -> str:
    sql = sql.strip()
    sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql, flags=re.I).strip()
    return sql.rstrip(";").strip()


def validate_sql(raw_sql: str) -> Validation:
    sql = _strip_fences(raw_sql)
    v = Validation(ok=False, sql=sql)

    def check(name: str, ok: bool, detail: str = "", retryable: bool = False) -> bool:
        v.checks.append({"check": name, "ok": ok, "detail": detail})
        if not ok and not v.error:
            v.error, v.retryable = f"{name}: {detail}", retryable
        return ok

    if not check("Not empty", bool(sql), "SQL received" if sql else "the model returned no SQL", retryable=True):
        return v

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except Exception as e:  # sqlglot.ParseError and friends
        check("Parses as PostgreSQL", False, str(e).splitlines()[0][:200], retryable=True)
        return v
    check("Parses as PostgreSQL", True, "sqlglot AST built")

    if not check("Exactly one statement", len(statements) == 1,
                 "single statement" if len(statements) == 1 else
                 f"found {len(statements)} statements (stacked queries are not allowed)"):
        return v
    tree = statements[0]

    is_query = isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except))
    if not check("Statement is a query", is_query, f"top-level node is {type(tree).__name__.upper()}"
                 + ("" if is_query else ", only SELECT / WITH are allowed")):
        return v

    bad = next((n for n in tree.walk() if isinstance(n, _FORBIDDEN_NODES)), None)
    if not check("Read-only (no DML/DDL/locks)", bad is None,
                 f"contains {type(bad).__name__.upper()}" if bad is not None else "no INSERT, UPDATE, DELETE, "
                 "DROP, SELECT INTO, FOR UPDATE ..."):
        return v

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables = []
    for t in tree.find_all(exp.Table):
        name = (t.name or "").lower()
        if not name or name in cte_names:
            continue
        schema = (t.db or "").lower()
        if schema and schema != "placeiq":
            check("Only allow-listed tables", False, f"schema '{schema}' is not accessible")
            return v
        if name not in ALLOWED_RELATIONS:
            check("Only allow-listed tables", False, f"'{name}' is not an allowed table or view",
                  retryable=not name.startswith(("pg_", "information_schema")))
            return v
        tables.append(name)
    v.tables = sorted(set(tables))
    check("Only allow-listed tables", True, ", ".join(v.tables) or "no tables")

    pii = [c for c in tree.find_all(exp.Column) if (c.name or "").lower() in BLOCKED_COLUMNS]
    if not check("No personal-data columns", not pii,
                 f"column '{pii[0].name}' is personal data" if pii else "email and phone never selected"):
        return v

    for fn in tree.find_all(exp.Func):
        name = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        if name.startswith(_DENIED_FUNCTION_PREFIXES) and name not in _SAFE_FUNCTIONS:
            check("Only safe functions", False, f"function {name}() is not allowed")
            return v
        if isinstance(fn, exp.Anonymous) and name not in _SAFE_FUNCTIONS:
            check("Only safe functions", False, f"function {name}() is not on the allow-list", retryable=True)
            return v
    check("Only safe functions", True, "aggregates, maths, text and date functions only")

    # PostgreSQL sorts NULLs FIRST in DESC order, so "highest average CTC" could be topped by a group whose
    # average is NULL (no salary data). Unless the query asks for NULLS FIRST, put missing values last.
    descending = [o for o in tree.find_all(exp.Ordered) if o.args.get("desc")]
    if descending and not re.search(r"\bnulls\s+first\b", sql, re.I):
        for o in descending:
            o.set("nulls_first", False)
        v.sql = tree.sql(dialect="postgres")
        check("Missing values sort last", True, "DESC sorts use NULLS LAST, so an empty value never ranks first")

    v.ok = True
    return v


# ---------------------------------------------------------------------------
# Rate limiting (protects the free LLM quota and the database)
# ---------------------------------------------------------------------------

class RateLimiter:
    """Sliding window: at most `limit` requests per `window` seconds per key."""

    def __init__(self, limit: int = 12, window: float = 60.0):
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False, int(self.window - (now - q[0])) + 1
            q.append(now)
            return True, 0
