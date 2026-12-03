"""
Translate a validated SELECT into relational-algebra notation, so every
AI-generated query can be read the way it is taught in a DBMS course:

    τ order (π columns (γ group; aggregates (σ condition (R ⋈ S))))

It is a faithful outline for the common shape (joins, filter, grouping,
projection, ordering, limit, set operations, CTEs); deeply nested subqueries
are summarised rather than expanded.
"""

from sqlglot import exp


def _s(node, limit: int = 90) -> str:
    text = node.sql(dialect="postgres") if node is not None else ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _relation(node) -> str:
    if isinstance(node, exp.Table):
        alias = node.alias
        return f"ρ_{alias}({node.name})" if alias and alias != node.name else node.name
    if isinstance(node, exp.Subquery):
        inner = to_algebra(node.this)
        return f"ρ_{node.alias}({inner})" if node.alias else f"({inner})"
    return _s(node, 40)


def _select(sel: exp.Select) -> str:
    from_ = sel.args.get("from_") or sel.args.get("from")
    expr = _relation(from_.this) if from_ is not None else "{()}"

    for j in sel.args.get("joins") or []:
        right = _relation(j.this)
        side = (j.side or "").upper()
        on = j.args.get("on")
        using = j.args.get("using")
        cond = _s(on, 60) if on is not None else (
            "using " + ", ".join(_s(u) for u in using) if using else "")
        op = {"LEFT": "⟕", "RIGHT": "⟖", "FULL": "⟗"}.get(side, "⋈")
        if (j.kind or "").upper() == "CROSS" or (not cond and op == "⋈"):
            expr = f"{expr} × {right}"
        else:
            expr = f"{expr} {op}_{{{cond}}} {right}"

    where = sel.args.get("where")
    if where is not None:
        expr = f"σ_{{{_s(where.this)}}}({expr})"

    group = sel.args.get("group")
    # π shows output names; the computation of an aliased column is shown
    # where it happens (in γ for aggregates, or as "expr → alias").
    projections = []
    for e in sel.expressions:
        if isinstance(e, exp.Alias) and not e.find(exp.AggFunc):
            projections.append(f"{_s(e.this, 40)} → {e.alias}" if not isinstance(e.this, exp.Column) else e.alias)
        elif isinstance(e, exp.Alias):
            projections.append(e.alias)
        else:
            projections.append(_s(e, 40))
    has_agg = any(e.find(exp.AggFunc) for e in sel.expressions)
    if group is not None or has_agg:
        keys = ", ".join(_s(g, 40) for g in group.expressions) if group is not None else ""
        aggs = ", ".join(f"{_s(e.this, 55)} → {e.alias}" if isinstance(e, exp.Alias) else _s(e, 55)
                         for e in sel.expressions if e.find(exp.AggFunc))
        expr = f"γ_{{{keys}{'; ' if keys else ''}{aggs}}}({expr})"
        having = sel.args.get("having")
        if having is not None:
            expr = f"σ_{{{_s(having.this)}}}({expr})"

    distinct = "δ " if sel.args.get("distinct") else ""
    expr = f"{distinct}π_{{{', '.join(projections)}}}({expr})"

    order = sel.args.get("order")
    if order is not None:
        expr = f"τ_{{{', '.join(_s(o, 40) for o in order.expressions)}}}({expr})"
    limit = sel.args.get("limit")
    if limit is not None:
        expr = f"limit_{{{_s(limit.expression)}}}({expr})"
    return expr


def to_algebra(tree) -> str:
    try:
        lines = []
        with_ = tree.args.get("with_") or tree.args.get("with")
        if with_ is not None:
            for cte in with_.expressions:
                lines.append(f"{cte.alias} ← {to_algebra(cte.this)}")
        if isinstance(tree, exp.Select):
            body = _select(tree)
        elif isinstance(tree, (exp.Union, exp.Intersect, exp.Except)):
            op = {exp.Union: "∪", exp.Intersect: "∩", exp.Except: "−"}[type(tree)]
            body = f"({to_algebra(tree.this)}) {op} ({to_algebra(tree.expression)})"
        else:
            body = _s(tree)
        lines.append(body)
        return "\n".join(lines)
    except Exception:  # never let a display helper break an answer
        return "(relational algebra not available for this query shape)"
