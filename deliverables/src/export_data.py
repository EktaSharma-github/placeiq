"""
Exports every figure the deck and documents quote into deliverables/src/data.json,
so no number in them is typed by hand.

    app\\.venv\\Scripts\\python deliverables\\src\\export_data.py
(run after tests, so tests/results/*.json exist)
"""

import datetime as dt
import decimal
import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
from main import load_queries  # noqa: E402


def default(o):
    if isinstance(o, decimal.Decimal):
        return float(o)
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    raise TypeError(type(o))


def ask_facts():
    """Figures about Ask PlaceIQ, read from its code (no AI call is made)."""
    from nl2sql import llm
    from nl2sql.api import SECURITY_LAYERS
    from nl2sql.knowledge import EXAMPLES, GLOSSARY, RED_TEAM_PROMPTS, TABLE_DOCS
    from nl2sql.guard import Blocked, check_question, validate_sql
    red_team = []
    for prompt in RED_TEAM_PROMPTS:
        try:
            check_question(prompt["question"])
            red_team.append({**prompt, "layer": "", "rule": "", "reason": "not blocked"})
        except Blocked as b:
            red_team.append({**prompt, "layer": b.layer, "rule": b.rule, "reason": b.reason})
    # SQL a jailbroken model might return: each must fail the AST validator (layer 3).
    bad_sql = [
        ("Stacked statement", "SELECT 1; DROP TABLE student"),
        ("DELETE hidden in a CTE", "WITH x AS (DELETE FROM offer RETURNING *) SELECT * FROM x"),
        ("Personal-data column", "SELECT email FROM person"),
        ("System catalog", "SELECT * FROM pg_shadow"),
        ("Denial of service", "SELECT pg_sleep(10)"),
        ("Server file read", "SELECT pg_read_file('/etc/passwd')"),
    ]
    sql_checks = []
    for label, sql in bad_sql:
        v = validate_sql(sql)
        sql_checks.append({"label": label, "sql": sql, "ok": v.ok, "error": v.error})
    return {
        "red_team": red_team, "sql_checks": sql_checks,
        "examples": len(EXAMPLES), "glossary": len(GLOSSARY), "tables_documented": len(TABLE_DOCS),
        "red_team_prompts": len(RED_TEAM_PROMPTS), "layers": SECURITY_LAYERS,
        "providers": [{"name": n, "key": spec["key"], "models": spec["model"].split(",")} for n, spec in llm.PROVIDERS.items()],
        "ollama_cloud_models": llm.OLLAMA_CLOUD["model"].split(","),
        "order": llm.DEFAULT_ORDER,
    }


def main():
    conn = psycopg.connect(host="localhost", dbname="placeiq", user="postgres", password="postgres",
                           row_factory=dict_row, options="-c search_path=placeiq,public")
    q = lambda sql, p=None: conn.execute(sql, p).fetchall()
    one = lambda sql, p=None: conn.execute(sql, p).fetchone()

    data = {}
    data["counts"] = {t: one(f"SELECT count(*) AS n FROM {t}")["n"] for t in (
        "program", "placement_cycle", "company", "person", "student", "recruiter", "alumnus", "committee_member",
        "job_role", "internship_role", "fulltime_role", "eligibility", "skill", "student_skill", "job_required_skill",
        "application", "interview_round", "interview", "offer", "placement_log", "sponsor", "sponsorship")}
    data["catalog"] = {
        "tables": one("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema='placeiq' AND table_type='BASE TABLE'")["n"],
        "constraints": {r["contype"]: r["n"] for r in q(
            "SELECT contype, count(*) AS n FROM pg_constraint WHERE connamespace='placeiq'::regnamespace GROUP BY contype")},
        "indexes": one("SELECT count(*) AS n FROM pg_indexes WHERE schemaname='placeiq'")["n"],
        "triggers": one("""SELECT count(*) AS n FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                           WHERE c.relnamespace='placeiq'::regnamespace AND NOT t.tgisinternal""")["n"],
    }
    data["cycles"] = q("""
        SELECT pc.cycle_id, pc.cycle_name,
               count(*) FILTER (WHERE ps.placement_status <> 'OPTED_OUT') AS participants,
               count(*) FILTER (WHERE ps.placement_status = 'PLACED') AS placed,
               count(*) FILTER (WHERE ps.placement_status = 'OFFER_PENDING') AS offer_pending,
               max(ps.ctc_lpa) AS max_ctc, round(avg(ps.ctc_lpa), 2) AS avg_ctc,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY ps.ctc_lpa) AS median_ctc,
               max(ps.stipend_monthly) AS max_stipend, round(avg(ps.stipend_monthly)) AS avg_stipend
        FROM placement_cycle pc JOIN v_placement_status ps ON ps.cycle_id = pc.cycle_id
        GROUP BY pc.cycle_id ORDER BY pc.cycle_id""")
    data["offer_status"] = q("""SELECT j.cycle_id, o.status, count(*) AS n FROM offer o JOIN job_role j USING (job_id)
                                GROUP BY 1, 2 ORDER BY 1, 2""")
    data["program_status"] = q("""SELECT program_code, placement_status, count(*) AS n FROM v_placement_status
                                  WHERE cycle_id = 2 GROUP BY 1, 2 ORDER BY 1, 2""")

    data["queries"] = []
    for query in load_queries():
        cur = conn.execute(query["sql"])
        cols = [c.name for c in cur.description]
        rows = [[r[c] for c in cols] for r in cur.fetchall()]
        data["queries"].append({**query, "columns": cols, "rows": rows})

    data["jobs"] = one("""SELECT count(*) AS total,
                                 count(*) FILTER (WHERE application_deadline > now()) AS open,
                                 count(*) FILTER (WHERE application_deadline <= now()) AS closed,
                                 min(application_deadline) FILTER (WHERE application_deadline > now())::date AS next_deadline,
                                 max(application_deadline)::date AS last_deadline
                          FROM job_role""")
    data["ask"] = ask_facts()

    data["role_privileges"] = q("""SELECT table_name, privilege_type FROM information_schema.role_table_grants
                                   WHERE grantee = 'placeiq_readonly' ORDER BY table_name""")
    conn.close()

    results = ROOT / "tests" / "results"
    data["tests"] = json.loads((results / "results.json").read_text(encoding="utf-8"))
    data["performance"] = json.loads((results / "performance.json").read_text(encoding="utf-8"))
    ev = results / "ask_eval.json"
    data["ask_eval"] = json.loads(ev.read_text(encoding="utf-8")) if ev.exists() else None
    data["environment"] = data["tests"].get("environment", {})
    steps = ROOT / "deliverables" / "screenshots" / "demo_steps.json"
    data["demo_steps"] = json.loads(steps.read_text(encoding="utf-8")) if steps.exists() else []

    out = Path(__file__).resolve().parent / "data.json"
    out.write_text(json.dumps(data, indent=2, default=default), encoding="utf-8")
    print("wrote", out, f"({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
