"""Lot genealogy: trace backward (what went into a lot) and forward (where a lot went).

Both directions use one recursive SQL query, so a trace through splits and
several levels of material takes a single round trip to the database.
"""
from __future__ import annotations

import sqlite3

BACKWARD_SQL = """
WITH RECURSIVE trace(lot_id, parent_lot_id, relation, qty, operation_id, depth) AS (
    SELECT child_lot_id, parent_lot_id, relation, qty, operation_id, 1
    FROM genealogy WHERE child_lot_id = :lot
    UNION ALL
    SELECT g.child_lot_id, g.parent_lot_id, g.relation, g.qty, g.operation_id, t.depth + 1
    FROM genealogy g JOIN trace t ON g.child_lot_id = t.parent_lot_id
    WHERE t.depth < 20
)
SELECT t.depth, t.lot_id AS child_lot, t.parent_lot_id AS parent_lot, t.relation,
       t.qty, t.operation_id, l.lot_type, l.material_type, l.supplier
FROM trace t JOIN lots l ON l.lot_id = t.parent_lot_id
ORDER BY t.depth, t.parent_lot_id
"""

FORWARD_SQL = """
WITH RECURSIVE trace(lot_id, child_lot_id, relation, qty, operation_id, depth) AS (
    SELECT parent_lot_id, child_lot_id, relation, qty, operation_id, 1
    FROM genealogy WHERE parent_lot_id = :lot
    UNION ALL
    SELECT g.parent_lot_id, g.child_lot_id, g.relation, g.qty, g.operation_id, t.depth + 1
    FROM genealogy g JOIN trace t ON g.parent_lot_id = t.child_lot_id
    WHERE t.depth < 20
)
SELECT t.depth, t.lot_id AS parent_lot, t.child_lot_id AS child_lot, t.relation,
       t.qty, t.operation_id, l.status, l.qty AS child_qty_now, l.work_order_id
FROM trace t JOIN lots l ON l.lot_id = t.child_lot_id
ORDER BY t.depth, t.child_lot_id
"""


def trace_backward(conn: sqlite3.Connection, lot_id: str) -> list[dict]:
    """Every material and parent lot that went into `lot_id`."""
    return [dict(r) for r in conn.execute(BACKWARD_SQL, {"lot": lot_id})]


def trace_forward(conn: sqlite3.Connection, lot_id: str) -> list[dict]:
    """Every lot that `lot_id` ended up in. Used to scope a quality recall."""
    return [dict(r) for r in conn.execute(FORWARD_SQL, {"lot": lot_id})]


def recall_scope(conn: sqlite3.Connection, material_lot_id: str) -> list[dict]:
    """Finished or in-process lots affected if a material lot turns out to be bad."""
    affected = {r["child_lot"] for r in trace_forward(conn, material_lot_id)}
    if not affected:
        return []
    marks = ",".join("?" * len(affected))
    rows = conn.execute(
        f"""SELECT l.lot_id, l.work_order_id, l.status, l.qty, rs.operation_id AS current_step
            FROM lots l
            LEFT JOIN products p ON p.product_id = l.product_id
            LEFT JOIN routing_steps rs ON rs.routing_id = p.routing_id AND rs.seq = l.current_seq
            WHERE l.lot_id IN ({marks}) AND l.lot_type = 'PRODUCTION'
            ORDER BY l.lot_id""",
        tuple(affected))
    return [dict(r) for r in rows]


def to_dot(conn: sqlite3.Connection, lot_id: str, direction: str = "backward") -> str:
    """Genealogy as Graphviz DOT, drawn in the Streamlit app."""
    rows = trace_backward(conn, lot_id) if direction == "backward" else trace_forward(conn, lot_id)
    lines = ['digraph G {', 'rankdir=LR;',
             'node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10];',
             f'"{lot_id}" [fillcolor="#cfe2ff"];']
    for r in rows:
        if r.get("material_type"):
            lines.append(f'"{r["parent_lot"]}" [label="{r["parent_lot"]}\\n{r["material_type"]}", '
                         f'fillcolor="#f1f3f5"];')
        lines.append(f'"{r["parent_lot"]}" -> "{r["child_lot"]}" '
                     f'[label="{r["relation"].lower()} {r["qty"]:g}", fontsize=9];')
    lines.append("}")
    return "\n".join(lines)


def to_mermaid(conn: sqlite3.Connection, lot_id: str) -> str:
    """Genealogy tree as Mermaid text, for docs and the UI."""
    lines = ["graph LR"]
    safe = lambda s: s.replace("-", "_").replace(".", "_")
    for r in trace_backward(conn, lot_id):
        label = r["material_type"] or "production lot"
        lines.append(f'  {safe(r["parent_lot"])}["{r["parent_lot"]}<br/>{label}"] '
                     f'-->|{r["relation"].lower()} {r["qty"]:g}| '
                     f'{safe(r["child_lot"])}["{r["child_lot"]}"]')
    return "\n".join(lines)
