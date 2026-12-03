"""
Measures how often Ask PlaceIQ's AI writes SQL that returns the right data.

For each of the verified question -> SQL examples in app/nl2sql/knowledge.py,
the question is sent through the real pipeline (guard, retrieval, AI model,
validator, sandbox) and the AI's result is compared with the result of the
hand-written verified SQL.

Leave-one-out: while a question is being tested, its own verified example is
removed from retrieval, so the model never sees the answer SQL. The other
examples are still retrieved, as in normal use.

Two measures, both comparing data (not SQL text); numbers are rounded to 1
decimal and row and column order are ignored:

  answer match   the AI's result contains the verified answer: every
                 (label, value) pair the verified example charts, e.g.
                 (sector, avg_ctc_lpa); for a single-number answer, that
                 number; for a list, the same set of first-column values.
                 Extra rows or columns are allowed (e.g. all 12 companies
                 where the verified query keeps the top 10). If only the
                 label text differs ('9.0+' vs '9 and above'), the same
                 values in the same number of rows also count.
  exact match    same number of rows, and every column of the verified
                 result appears in the AI's result.

Answers from the offline fallback do not count.

    # with a key for each provider to test, e.g.
    GROQ_API_KEY=... GEMINI_API_KEY=... python deliverables/src/ask_eval.py groq gemini
Writes tests/results/ask_eval.json. Free tiers are rate-limited, so it paces itself.
"""

import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
import main  # noqa: E402
from nl2sql import llm, retriever, service  # noqa: E402
from nl2sql.knowledge import EXAMPLES  # noqa: E402

PAUSE = {"groq": 4.0, "gemini": 7.0, "openrouter": 8.0, "ollama": 2.0}   # seconds between questions


def norm(v):
    if v is None:
        return "∅"
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return f"{float(v):.1f}"
    try:
        return f"{float(str(v)):.1f}"
    except ValueError:
        return str(v).strip().lower()


def columns(cols, rows):
    return [tuple(sorted(norm(r[i]) for r in rows)) for i in range(len(cols))]


def same_data(expected, got):
    (ec, er), (gc, gr) = expected, got
    if len(er) != len(gr):
        return False, f"{len(gr)} rows, expected {len(er)}"
    pool = Counter(columns(gc, gr))
    for name, vec in zip(ec, columns(ec, er)):
        if pool[vec] <= 0:
            return False, f"no column matches '{name}'"
        pool[vec] -= 1
    return True, ""


def answer_match(chart, expected, got):
    (ec, er), (gc, gr) = expected, got
    if not er:
        return (not gr), "expected no rows"
    gcols = list(zip(*gr)) if gr else []
    if chart.get("x") and chart.get("y"):
        xi, yi = ec.index(chart["x"]), ec.index(chart["y"])
        want = {(norm(r[xi]), norm(r[yi])) for r in er}
        for a in range(len(gc)):
            for b in range(len(gc)):
                if a != b and want <= {(norm(r[a]), norm(r[b])) for r in gr}:
                    return True, ""
        # Labels are free text ('9.0+' vs '9 and above'): accept the same values
        # in the same number of rows, whatever the labels are called.
        vals = sorted(norm(r[yi]) for r in er)
        if len(gr) == len(er) and any(sorted(norm(v) for v in col) == vals for col in gcols):
            return True, ""
        return False, f"no ({chart['x']}, {chart['y']}) pairs match"
    if chart.get("y"):
        value = norm(er[0][ec.index(chart["y"])])
        return (any(norm(v) == value for col in gcols for v in col),
                f"{chart['y']} = {value} not in the result")
    want = {norm(r[0]) for r in er}
    return (any({norm(v) for v in col} == want for col in gcols), "list differs")


def verified_result(sql):
    with main.connect() as conn:
        cur = conn.execute(sql)
        cols = [c.name for c in cur.description]
        return cols, [list(r.values()) if isinstance(r, dict) else list(r) for r in cur.fetchall()]


def run(provider):
    os.environ["LLM_PROVIDER"] = provider
    llm._LAST_GOOD.clear()
    llm._LAST_PROVIDER.clear()
    original = retriever.INDEX.search
    results = []
    for n, ex in enumerate(EXAMPLES, 1):
        def search(q, k=5, kind=None, _skip=ex["question"]):
            hits = original(q, k=k + 1, kind=kind)
            return [h for h in hits if h.doc.payload.get("question") != _skip][:k] if kind == "example" else hits[:k]
        retriever.INDEX.search = search
        try:
            expected = verified_result(ex["sql"])
            t = time.perf_counter()
            r = service.AskService(main.connect).ask(ex["question"])
            secs = round(time.perf_counter() - t, 1)
        finally:
            retriever.INDEX.search = original
        ok, why, exact = False, "", False
        if r.get("mode") != "llm":
            why = f"not answered by the AI ({r.get('mode') or r.get('status')}): {r.get('fallback_reason') or r.get('answer', '')[:80]}"
        elif r.get("status") != "answered":
            why = f"{r.get('status')}: {str(r.get('answer', ''))[:80]}"
        else:
            ok, why = answer_match(ex.get("chart") or {}, expected, (r["columns"], r["rows"]))
            exact = same_data(expected, (r["columns"], r["rows"]))[0]
        retried = any(s.get("step") == "Self-correct" for s in r.get("trace", []))
        results.append({"n": n, "question": ex["question"], "correct": ok, "exact": exact, "why": "" if ok else why, "seconds": secs,
                        "model": r.get("provider", ""), "status": r.get("status"), "mode": r.get("mode"),
                        "self_corrected": retried, "sql": r.get("sql", "")})
        print(f"[{provider}] {n:2}/{len(EXAMPLES)} {'OK ' if ok else 'BAD'}{'=' if exact else ' '} {secs:5.1f}s  {ex['question'][:60]}  {'' if ok else why}")
        time.sleep(PAUSE.get(provider, 5.0))
    right = sum(r["correct"] for r in results)
    times = sorted(r["seconds"] for r in results if r["mode"] == "llm")
    return {"provider": provider, "questions": len(results), "correct": right,
            "accuracy_pct": round(100 * right / len(results), 1),
            "exact": sum(r["exact"] for r in results), "ai_answered": sum(r["mode"] == "llm" for r in results),
            "median_seconds": times[len(times) // 2] if times else None,
            "models_used": sorted({r["model"].split(" (")[0] for r in results if r["mode"] == "llm"}),
            "results": results}


def rescore(path):
    """Re-score a saved run without calling the AI again: re-runs each saved SQL read-only."""
    data = json.loads(path.read_text(encoding="utf-8"))
    by_q = {e["question"]: e for e in EXAMPLES}
    for run_ in data["runs"]:
        for r in run_["results"]:
            if r["mode"] != "llm" or r["status"] != "answered" or not r.get("sql"):
                continue
            ex = by_q[r["question"]]
            expected = verified_result(ex["sql"])
            with main.connect() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                cur = conn.execute(r["sql"])
                got = ([c.name for c in cur.description], [list(x.values()) if isinstance(x, dict) else list(x) for x in cur.fetchall()])
                conn.rollback()
            ok, why = answer_match(ex.get("chart") or {}, expected, got)
            r.update(correct=ok, why="" if ok else why, exact=same_data(expected, got)[0])
        run_["correct"] = sum(x["correct"] for x in run_["results"])
        run_["exact"] = sum(x["exact"] for x in run_["results"])
        run_["accuracy_pct"] = round(100 * run_["correct"] / run_["questions"], 1)
        print(f"{run_['provider']}: answer match {run_['correct']}/{run_['questions']}, exact {run_['exact']}")
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--rescore"]:
        rescore(ROOT / "tests" / "results" / "ask_eval.json")
        sys.exit()
    providers = sys.argv[1:] or ["groq"]
    out = {"run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "method": "leave-one-out; answer match and exact match against the verified examples' results", "runs": [run(p) for p in providers]}
    path = ROOT / "tests" / "results" / "ask_eval.json"
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    for r in out["runs"]:
        print(f"{r['provider']}: answer match {r['correct']}/{r['questions']} ({r['accuracy_pct']}%), exact {r['exact']}, median {r['median_seconds']} s")
    print("wrote", path)
