"""Production KPIs calculated straight from the transaction data."""
from __future__ import annotations

import sqlite3

import pandas as pd


def wip_by_step(conn: sqlite3.Connection) -> pd.DataFrame:
    """Lots and units at each routing step, split by status."""
    return pd.read_sql_query(
        """SELECT rs.seq, rs.operation_id, l.status,
                  COUNT(*) AS lots, SUM(l.qty) AS units
           FROM lots l
           JOIN products p ON p.product_id = l.product_id
           JOIN routing_steps rs ON rs.routing_id = p.routing_id AND rs.seq = l.current_seq
           WHERE l.lot_type = 'PRODUCTION' AND l.status IN ('WAITING','RUNNING','ON_HOLD')
           GROUP BY rs.seq, rs.operation_id, l.status
           ORDER BY rs.seq""", conn)


def step_yield(conn: sqlite3.Connection) -> pd.DataFrame:
    """First-pass yield per step and rolled throughput yield (RTY) across the line."""
    df = pd.read_sql_query(
        """SELECT seq, operation_id,
                  SUM(qty_in) AS units_in, SUM(qty_good) AS units_good,
                  SUM(qty_reject) AS units_reject
           FROM lot_history WHERE event = 'TRACK_OUT'
           GROUP BY seq, operation_id ORDER BY seq""", conn)
    if df.empty:
        return df
    df["yield_pct"] = (df.units_good / df.units_in * 100).round(2)
    df["rty_pct"] = (df.units_good / df.units_in).cumprod().mul(100).round(2)
    return df


def cycle_times(conn: sqlite3.Connection) -> pd.DataFrame:
    """Actual vs standard run time per step, from TRACK_IN to TRACK_OUT."""
    return pd.read_sql_query(
        """WITH runs AS (
             SELECT i.lot_id, i.seq, i.operation_id,
                    (julianday(o.ts) - julianday(i.ts)) * 1440 AS run_min
             FROM lot_history i
             JOIN lot_history o ON o.lot_id = i.lot_id AND o.seq = i.seq
                               AND o.event = 'TRACK_OUT'
             WHERE i.event = 'TRACK_IN')
           SELECT r.seq, r.operation_id, COUNT(*) AS runs,
                  ROUND(AVG(r.run_min), 1) AS avg_run_min,
                  MAX(rs.std_cycle_min) AS std_run_min
           FROM runs r
           JOIN routing_steps rs ON rs.operation_id = r.operation_id
           GROUP BY r.seq, r.operation_id ORDER BY r.seq""", conn)


def defect_pareto(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT reason AS defect, operation_id, SUM(qty_reject) AS units
           FROM lot_history WHERE event = 'TRACK_OUT' AND qty_reject > 0
           GROUP BY reason, operation_id ORDER BY units DESC""", conn)


def work_order_progress(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT w.work_order_id, w.product_id, w.qty_ordered, w.status, w.due_date,
                  COALESCE(SUM(CASE WHEN l.status = 'COMPLETE' THEN l.qty END), 0) AS qty_complete,
                  COALESCE(SUM(CASE WHEN l.status IN ('WAITING','RUNNING','ON_HOLD')
                                    THEN l.qty END), 0) AS qty_wip,
                  SUM(CASE WHEN l.status = 'ON_HOLD' THEN 1 ELSE 0 END) AS lots_on_hold
           FROM work_orders w LEFT JOIN lots l ON l.work_order_id = w.work_order_id
           GROUP BY w.work_order_id ORDER BY w.work_order_id""", conn)


def equipment_state_hours(conn: sqlite3.Connection, until: str) -> pd.DataFrame:
    """Hours each machine spent in each SEMI E10 state, up to `until`."""
    return pd.read_sql_query(
        """WITH ev AS (
             SELECT equipment_id, to_state AS state, ts,
                    LEAD(ts, 1, :until) OVER (PARTITION BY equipment_id ORDER BY ts, event_id) AS ts_end
             FROM equipment_events)
           SELECT equipment_id, state,
                  ROUND(SUM((julianday(ts_end) - julianday(ts)) * 24), 2) AS hours
           FROM ev GROUP BY equipment_id, state ORDER BY equipment_id, state""",
        conn, params={"until": until})
