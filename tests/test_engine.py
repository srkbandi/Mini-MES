import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from mes import engine, erp, genealogy, kpi, masterdata
from mes.db import connect, init_db
from mes.engine import MESError

T0 = datetime(2026, 12, 1, 6, 0)


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_db(c)
    masterdata.load(c, T0)
    for lot, mtype, qty in [("WFR-1", "WAFER", 25), ("LF-1", "LEADFRAME", 100),
                            ("EPX-1", "EPOXY", 5), ("AUW-1", "GOLD_WIRE", 5),
                            ("MC-1", "MOLD_COMPOUND", 10), ("RL-1", "REEL", 10)]:
        engine.receive_material(c, lot, mtype, qty, "Supplier", ts=T0)
    engine.create_work_order(c, "WO-1", "QFN48-A", 3000, ts=T0)
    return c


MATERIAL_FOR = {"WAFER_SAW": ["WFR-1"], "DIE_ATTACH": ["LF-1", "EPX-1"],
                "WIRE_BOND": ["AUW-1"], "MOLD": ["MC-1"], "PACK": ["RL-1"]}
MACHINE_FOR = {"WAFER_SAW": "SAW-01", "DIE_ATTACH": "DA-01", "WIRE_BOND": "WB-01",
               "MOLD": "MOLD-01", "PLATE": "PLT-01", "SINGULATE": "SNG-01",
               "FINAL_TEST": "TST-01", "PACK": "PCK-01"}


def run_step(c, lot, op, good, reject=0, reason=None, t=T0):
    engine.track_in(c, lot, MACHINE_FOR[op], ts=t)
    for m in MATERIAL_FOR.get(op, []):
        engine.consume_material(c, lot, m, 1, ts=t)
    return engine.track_out(c, lot, good, reject, reason, ts=t + timedelta(minutes=30))


def test_release_splits_order_into_lots(conn):
    lots = engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    assert lots == ["WO-1-L01", "WO-1-L02"]
    qtys = [r["qty"] for r in conn.execute("SELECT qty FROM lots WHERE work_order_id='WO-1' ORDER BY lot_id")]
    assert qtys == [2000, 1000]


def test_routing_is_enforced(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    with pytest.raises(MESError, match="Wrong step"):
        engine.track_in(conn, "WO-1-L01", "WB-01", ts=T0)   # lot is at WAFER_SAW


def test_hold_blocks_processing_until_released(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    engine.hold_lot(conn, "WO-1-L01", "Suspect wafer lot", ts=T0)
    with pytest.raises(MESError, match="on hold"):
        engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)
    engine.release_hold(conn, "WO-1-L01", "X-ray OK", ts=T0)
    engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)


def test_down_equipment_cannot_run(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    engine.set_equipment_state(conn, "SAW-01", "UNSCHEDULED_DOWN", "Blade break", ts=T0)
    with pytest.raises(MESError, match="UNSCHEDULED_DOWN"):
        engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)


def test_one_lot_per_machine(conn):
    engine.release_work_order(conn, "WO-1", 1000, ts=T0)
    engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)
    with pytest.raises(MESError, match="already running"):
        engine.track_in(conn, "WO-1-L02", "SAW-01", ts=T0)


def test_quantities_must_balance_and_rejects_need_reason(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)
    engine.consume_material(conn, "WO-1-L01", "WFR-1", 2, ts=T0)
    with pytest.raises(MESError, match="must equal"):
        engine.track_out(conn, "WO-1-L01", 1990, 5, "Chipping", ts=T0)
    with pytest.raises(MESError, match="reason"):
        engine.track_out(conn, "WO-1-L01", 1995, 5, ts=T0)


def test_required_material_must_be_consumed(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)
    with pytest.raises(MESError, match="Missing material"):
        engine.track_out(conn, "WO-1-L01", 2000, ts=T0)


def test_wrong_material_type_is_rejected(conn):
    engine.release_work_order(conn, "WO-1", 2000, ts=T0)
    engine.track_in(conn, "WO-1-L01", "SAW-01", ts=T0)
    with pytest.raises(MESError, match="not used at WAFER_SAW"):
        engine.consume_material(conn, "WO-1-L01", "MC-1", 1, ts=T0)


def test_full_route_completes_lot_and_queues_erp_messages(conn, tmp_path):
    engine.release_work_order(conn, "WO-1", 3000, ts=T0)
    t = T0
    for _, op, *_ in masterdata.ROUTING:
        reject = 10 if op == "FINAL_TEST" else 0
        qty = conn.execute("SELECT qty FROM lots WHERE lot_id='WO-1-L01'").fetchone()["qty"]
        status = run_step(conn, "WO-1-L01", op, qty - reject, reject,
                          "Open/short" if reject else None, t)
        t += timedelta(hours=1)
    assert status == "COMPLETE"
    assert conn.execute("SELECT status FROM work_orders").fetchone()["status"] == "COMPLETE"

    types = [m["msg_type"] for m in erp.pending(conn)]
    assert types.count("WO_COMPLETION") == 1 and types.count("SCRAP") == 1
    completion = next(m for m in erp.pending(conn) if m["msg_type"] == "WO_COMPLETION")
    assert completion["payload"]["qty_completed"] == 2990

    path = erp.send_batch(conn, tmp_path, ts=t)
    assert json.loads(path.read_text())["count"] == len(types)
    assert erp.pending(conn) == []


def test_genealogy_traces_both_ways_through_a_split(conn):
    engine.release_work_order(conn, "WO-1", 3000, ts=T0)
    child = engine.split_lot(conn, "WO-1-L01", 500, ts=T0)
    run_step(conn, child, "WAFER_SAW", 500)

    back = {r["parent_lot"] for r in genealogy.trace_backward(conn, child)}
    assert back == {"WO-1-L01", "WFR-1"}
    affected = {r["lot_id"] for r in genealogy.recall_scope(conn, "WFR-1")}
    assert affected == {child}


def test_history_is_append_only(conn):
    engine.release_work_order(conn, "WO-1", 3000, ts=T0)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE lot_history SET user_id = 'someone_else'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM lot_history")


def test_yield_and_rty(conn):
    engine.release_work_order(conn, "WO-1", 3000, ts=T0)
    run_step(conn, "WO-1-L01", "WAFER_SAW", 2970, 30, "Chipping")
    run_step(conn, "WO-1-L01", "DIE_ATTACH", 2940, 30, "Die tilt", T0 + timedelta(hours=1))
    y = kpi.step_yield(conn)
    assert list(y.yield_pct) == [99.0, 98.99]
    assert y.rty_pct.iloc[-1] == 98.0
