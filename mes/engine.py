"""MES transaction engine.

Every function here is one shop-floor transaction. Each one checks the
business rules first, then writes the change and an audit record in a
single database transaction, so the data can never be half-updated.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from .db import now_iso

DOWN_STATES = {"SCHEDULED_DOWN", "UNSCHEDULED_DOWN", "NON_SCHEDULED", "ENGINEERING"}


class MESError(Exception):
    """A business rule was broken. The message is safe to show an operator."""


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------

def _one(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def _lot(conn, lot_id) -> sqlite3.Row:
    row = _one(conn, "SELECT * FROM lots WHERE lot_id = ?", (lot_id,))
    if row is None:
        raise MESError(f"Lot {lot_id} does not exist")
    return row


def _routing_step(conn, product_id, seq) -> sqlite3.Row | None:
    return _one(
        conn,
        """SELECT rs.* FROM routing_steps rs
           JOIN products p ON p.routing_id = rs.routing_id
           WHERE p.product_id = ? AND rs.seq = ?""",
        (product_id, seq),
    )


def _next_seq(conn, product_id, seq) -> int | None:
    row = _one(
        conn,
        """SELECT MIN(rs.seq) AS s FROM routing_steps rs
           JOIN products p ON p.routing_id = rs.routing_id
           WHERE p.product_id = ? AND rs.seq > ?""",
        (product_id, seq),
    )
    return row["s"] if row else None


def _history(conn, lot_id, event, user, ts, **cols):
    fields = ["lot_id", "event", "user_id", "ts", *cols.keys()]
    conn.execute(
        f"INSERT INTO lot_history ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
        (lot_id, event, user, ts, *cols.values()),
    )


def _set_equipment_state(conn, equipment_id, to_state, user, ts, reason=None):
    eq = _one(conn, "SELECT state FROM equipment WHERE equipment_id = ?", (equipment_id,))
    if eq is None:
        raise MESError(f"Equipment {equipment_id} does not exist")
    if eq["state"] == to_state:
        return
    conn.execute(
        "UPDATE equipment SET state = ?, state_since = ? WHERE equipment_id = ?",
        (to_state, ts, equipment_id),
    )
    conn.execute(
        """INSERT INTO equipment_events (equipment_id, from_state, to_state, reason, user_id, ts)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (equipment_id, eq["state"], to_state, reason, user, ts),
    )


# ------------------------------------------------------------------
# work orders
# ------------------------------------------------------------------

def create_work_order(conn, work_order_id, product_id, qty, due_date=None,
                      ts: datetime | None = None):
    if qty <= 0:
        raise MESError("Order quantity must be greater than zero")
    if _one(conn, "SELECT 1 FROM products WHERE product_id = ?", (product_id,)) is None:
        raise MESError(f"Product {product_id} does not exist")
    with conn:
        conn.execute(
            """INSERT INTO work_orders (work_order_id, product_id, qty_ordered, due_date, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (work_order_id, product_id, qty, due_date, now_iso(ts)),
        )


def release_work_order(conn, work_order_id, lot_size, user="system",
                       ts: datetime | None = None) -> list[str]:
    """Release an order to the floor by splitting it into lots at the first step."""
    wo = _one(conn, "SELECT * FROM work_orders WHERE work_order_id = ?", (work_order_id,))
    if wo is None:
        raise MESError(f"Work order {work_order_id} does not exist")
    if wo["status"] != "CREATED":
        raise MESError(f"Work order {work_order_id} is already {wo['status']}")
    first = _next_seq(conn, wo["product_id"], -1)
    stamp = now_iso(ts)
    lot_ids, remaining, n = [], wo["qty_ordered"], 1
    with conn:
        while remaining > 0:
            qty = min(lot_size, remaining)
            lot_id = f"{work_order_id}-L{n:02d}"
            conn.execute(
                """INSERT INTO lots (lot_id, lot_type, work_order_id, product_id, qty,
                                     current_seq, status, created_at)
                   VALUES (?, 'PRODUCTION', ?, ?, ?, ?, 'WAITING', ?)""",
                (lot_id, work_order_id, wo["product_id"], qty, first, stamp),
            )
            _history(conn, lot_id, "LOT_CREATED", user, stamp, seq=first, qty_in=qty)
            lot_ids.append(lot_id)
            remaining -= qty
            n += 1
        conn.execute("UPDATE work_orders SET status = 'RELEASED' WHERE work_order_id = ?",
                     (work_order_id,))
    return lot_ids


# ------------------------------------------------------------------
# material
# ------------------------------------------------------------------

def receive_material(conn, lot_id, material_type, qty, supplier, user="receiving",
                     ts: datetime | None = None):
    stamp = now_iso(ts)
    with conn:
        conn.execute(
            """INSERT INTO lots (lot_id, lot_type, material_type, supplier, qty, status, created_at)
               VALUES (?, 'MATERIAL', ?, ?, ?, 'AVAILABLE', ?)""",
            (lot_id, material_type, supplier, qty, stamp),
        )
        _history(conn, lot_id, "RECEIVED", user, stamp, qty_in=qty)


def consume_material(conn, lot_id, material_lot_id, qty, user="operator",
                     ts: datetime | None = None):
    """Issue a material lot into a running production lot and record genealogy."""
    lot, mat = _lot(conn, lot_id), _lot(conn, material_lot_id)
    if lot["status"] != "RUNNING":
        raise MESError(f"Lot {lot_id} must be tracked in before consuming material")
    if mat["lot_type"] != "MATERIAL" or mat["status"] != "AVAILABLE":
        raise MESError(f"Material lot {material_lot_id} is not available")
    if qty <= 0 or qty > mat["qty"]:
        raise MESError(f"Material lot {material_lot_id} has only {mat['qty']:g} left")
    step = _routing_step(conn, lot["product_id"], lot["current_seq"])
    allowed = {r["material_type"] for r in conn.execute(
        "SELECT material_type FROM operation_materials WHERE operation_id = ?",
        (step["operation_id"],))}
    if mat["material_type"] not in allowed:
        raise MESError(f"{mat['material_type']} is not used at {step['operation_id']}")

    stamp = now_iso(ts)
    left = mat["qty"] - qty
    with conn:
        conn.execute("UPDATE lots SET qty = ?, status = ? WHERE lot_id = ?",
                     (left, "CONSUMED" if left == 0 else "AVAILABLE", material_lot_id))
        conn.execute(
            """INSERT INTO genealogy (parent_lot_id, child_lot_id, relation, qty, operation_id, ts)
               VALUES (?, ?, 'CONSUMED', ?, ?, ?)
               ON CONFLICT (parent_lot_id, child_lot_id, relation)
               DO UPDATE SET qty = qty + excluded.qty""",
            (material_lot_id, lot_id, qty, step["operation_id"], stamp),
        )
        _history(conn, lot_id, "MATERIAL_CONSUMED", user, stamp, seq=lot["current_seq"],
                 operation_id=step["operation_id"], qty_in=qty, reason=material_lot_id)
        conn.execute(
            """INSERT INTO erp_outbox (msg_type, work_order_id, payload, created_at)
               VALUES ('MATERIAL_ISSUE', ?, ?, ?)""",
            (lot["work_order_id"], json.dumps({
                "work_order": lot["work_order_id"], "lot": lot_id,
                "material_lot": material_lot_id, "material_type": mat["material_type"],
                "qty_issued": qty, "transaction_date": stamp}), stamp),
        )


# ------------------------------------------------------------------
# lot movement
# ------------------------------------------------------------------

def track_in(conn, lot_id, equipment_id, user="operator", ts: datetime | None = None):
    """Start a lot on a machine. Enforces routing, holds and equipment status."""
    lot = _lot(conn, lot_id)
    if lot["lot_type"] != "PRODUCTION":
        raise MESError(f"{lot_id} is a material lot")
    if lot["status"] == "ON_HOLD":
        raise MESError(f"Lot {lot_id} is on hold: {lot['hold_reason']}")
    if lot["status"] != "WAITING":
        raise MESError(f"Lot {lot_id} is {lot['status']}, not WAITING")

    step = _routing_step(conn, lot["product_id"], lot["current_seq"])
    eq = _one(conn, "SELECT * FROM equipment WHERE equipment_id = ?", (equipment_id,))
    if eq is None:
        raise MESError(f"Equipment {equipment_id} does not exist")
    if eq["operation_id"] != step["operation_id"]:
        raise MESError(
            f"Wrong step: lot {lot_id} is at {step['operation_id']} "
            f"but {equipment_id} runs {eq['operation_id']}")
    if eq["state"] in DOWN_STATES:
        raise MESError(f"Equipment {equipment_id} is {eq['state']}")
    busy = _one(conn, "SELECT lot_id FROM lots WHERE equipment_id = ? AND status = 'RUNNING'",
                (equipment_id,))
    if busy:
        raise MESError(f"Equipment {equipment_id} is already running lot {busy['lot_id']}")

    stamp = now_iso(ts)
    with conn:
        conn.execute("UPDATE lots SET status = 'RUNNING', equipment_id = ? WHERE lot_id = ?",
                     (equipment_id, lot_id))
        _set_equipment_state(conn, equipment_id, "PRODUCTIVE", user, stamp, f"lot {lot_id}")
        _history(conn, lot_id, "TRACK_IN", user, stamp, seq=lot["current_seq"],
                 operation_id=step["operation_id"], equipment_id=equipment_id,
                 qty_in=lot["qty"])


def track_out(conn, lot_id, good_qty, reject_qty=0, reject_reason=None,
              user="operator", ts: datetime | None = None) -> str:
    """Finish a lot at its current step and move it to the next one.

    Returns the lot's new status. On the last step the lot completes and a
    completion message is queued for the ERP.
    """
    lot = _lot(conn, lot_id)
    if lot["status"] != "RUNNING":
        raise MESError(f"Lot {lot_id} is not running")
    if good_qty < 0 or reject_qty < 0:
        raise MESError("Quantities cannot be negative")
    if good_qty + reject_qty != lot["qty"]:
        raise MESError(
            f"Good ({good_qty:g}) + reject ({reject_qty:g}) must equal the "
            f"{lot['qty']:g} units tracked in")
    if reject_qty and not reject_reason:
        raise MESError("A reject reason is required when rejecting units")

    step = _routing_step(conn, lot["product_id"], lot["current_seq"])
    required = {r["material_type"] for r in conn.execute(
        "SELECT material_type FROM operation_materials WHERE operation_id = ?",
        (step["operation_id"],))}
    used = {r["material_type"] for r in conn.execute(
        """SELECT l.material_type FROM genealogy g JOIN lots l ON l.lot_id = g.parent_lot_id
           WHERE g.child_lot_id = ? AND g.operation_id = ?""",
        (lot_id, step["operation_id"]))}
    if required - used:
        raise MESError(f"Missing material at {step['operation_id']}: "
                       f"{', '.join(sorted(required - used))}")

    nxt = _next_seq(conn, lot["product_id"], lot["current_seq"])
    if good_qty == 0:
        status, seq = "SCRAPPED", lot["current_seq"]
    elif nxt is None:
        status, seq = "COMPLETE", lot["current_seq"]
    else:
        status, seq = "WAITING", nxt

    stamp = now_iso(ts)
    with conn:
        conn.execute(
            """UPDATE lots SET status = ?, current_seq = ?, qty = ?, equipment_id = NULL
               WHERE lot_id = ?""",
            (status, seq, good_qty, lot_id))
        _set_equipment_state(conn, lot["equipment_id"], "STANDBY", user, stamp)
        _history(conn, lot_id, "TRACK_OUT", user, stamp, seq=lot["current_seq"],
                 operation_id=step["operation_id"], equipment_id=lot["equipment_id"],
                 qty_in=lot["qty"], qty_good=good_qty, qty_reject=reject_qty,
                 reason=reject_reason)
        if reject_qty:
            conn.execute(
                """INSERT INTO erp_outbox (msg_type, work_order_id, payload, created_at)
                   VALUES ('SCRAP', ?, ?, ?)""",
                (lot["work_order_id"], json.dumps({
                    "work_order": lot["work_order_id"], "lot": lot_id,
                    "operation": step["operation_id"], "qty_scrapped": reject_qty,
                    "reason_code": reject_reason, "transaction_date": stamp}), stamp))
        if status == "COMPLETE":
            conn.execute(
                """INSERT INTO erp_outbox (msg_type, work_order_id, payload, created_at)
                   VALUES ('WO_COMPLETION', ?, ?, ?)""",
                (lot["work_order_id"], json.dumps({
                    "work_order": lot["work_order_id"], "item": lot["product_id"],
                    "lot": lot_id, "qty_completed": good_qty, "uom": "EA",
                    "transaction_date": stamp}), stamp))
            _close_order_if_done(conn, lot["work_order_id"])
    return status


def _close_order_if_done(conn, work_order_id):
    open_lots = _one(
        conn,
        """SELECT COUNT(*) AS n FROM lots WHERE work_order_id = ?
           AND status NOT IN ('COMPLETE','SCRAPPED')""",
        (work_order_id,))["n"]
    if open_lots == 0:
        conn.execute("UPDATE work_orders SET status = 'COMPLETE' WHERE work_order_id = ?",
                     (work_order_id,))


def split_lot(conn, lot_id, qty, user="operator", ts: datetime | None = None) -> str:
    """Split units off a waiting lot into a new child lot at the same step."""
    lot = _lot(conn, lot_id)
    if lot["status"] not in ("WAITING", "ON_HOLD"):
        raise MESError(f"Only a waiting or held lot can be split; {lot_id} is {lot['status']}")
    if not 0 < qty < lot["qty"]:
        raise MESError(f"Split quantity must be between 1 and {lot['qty'] - 1:g}")
    n = _one(conn, "SELECT COUNT(*) AS n FROM genealogy WHERE parent_lot_id = ? "
                   "AND relation = 'SPLIT'", (lot_id,))["n"]
    child = f"{lot_id}.{n + 1}"
    stamp = now_iso(ts)
    with conn:
        conn.execute("UPDATE lots SET qty = qty - ? WHERE lot_id = ?", (qty, lot_id))
        conn.execute(
            """INSERT INTO lots (lot_id, lot_type, work_order_id, product_id, qty, current_seq,
                                 status, hold_reason, created_at)
               VALUES (?, 'PRODUCTION', ?, ?, ?, ?, ?, ?, ?)""",
            (child, lot["work_order_id"], lot["product_id"], qty, lot["current_seq"],
             lot["status"], lot["hold_reason"], stamp))
        conn.execute(
            """INSERT INTO genealogy (parent_lot_id, child_lot_id, relation, qty, ts)
               VALUES (?, ?, 'SPLIT', ?, ?)""", (lot_id, child, qty, stamp))
        # The child inherits its parent's history through genealogy.
        _history(conn, lot_id, "SPLIT", user, stamp, seq=lot["current_seq"], qty_in=qty,
                 reason=f"to {child}")
        _history(conn, child, "LOT_CREATED", user, stamp, seq=lot["current_seq"], qty_in=qty,
                 reason=f"split from {lot_id}")
    return child


def hold_lot(conn, lot_id, reason, user="quality", ts: datetime | None = None):
    lot = _lot(conn, lot_id)
    if not reason:
        raise MESError("A hold reason is required")
    if lot["status"] != "WAITING":
        raise MESError(f"Only a waiting lot can be put on hold; {lot_id} is {lot['status']}")
    stamp = now_iso(ts)
    with conn:
        conn.execute("UPDATE lots SET status = 'ON_HOLD', hold_reason = ? WHERE lot_id = ?",
                     (reason, lot_id))
        _history(conn, lot_id, "HOLD", user, stamp, seq=lot["current_seq"], reason=reason)


def release_hold(conn, lot_id, comment, user="quality", ts: datetime | None = None):
    lot = _lot(conn, lot_id)
    if lot["status"] != "ON_HOLD":
        raise MESError(f"Lot {lot_id} is not on hold")
    if not comment:
        raise MESError("A release comment is required")
    stamp = now_iso(ts)
    with conn:
        conn.execute("UPDATE lots SET status = 'WAITING', hold_reason = NULL WHERE lot_id = ?",
                     (lot_id,))
        _history(conn, lot_id, "RELEASE", user, stamp, seq=lot["current_seq"], reason=comment)


# ------------------------------------------------------------------
# equipment
# ------------------------------------------------------------------

def set_equipment_state(conn, equipment_id, state, reason, user="technician",
                        ts: datetime | None = None):
    """Change a machine's SEMI E10 state, for example to log a breakdown."""
    busy = _one(conn, "SELECT lot_id FROM lots WHERE equipment_id = ? AND status = 'RUNNING'",
                (equipment_id,))
    if busy and state in DOWN_STATES:
        raise MESError(f"Track out lot {busy['lot_id']} before taking {equipment_id} down")
    with conn:
        _set_equipment_state(conn, equipment_id, state, user, now_iso(ts), reason)
