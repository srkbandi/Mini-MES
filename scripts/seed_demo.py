"""Build a demo database by simulating about 36 hours of production.

Every lot movement goes through the real MES engine, so the demo data obeys
the same rules as live use: routing order, material checks, holds and
equipment status.

    python scripts/seed_demo.py            # writes data/mes.db
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mes import engine, masterdata  # noqa: E402
from mes.db import DEFAULT_DB, connect, init_db, now_iso  # noqa: E402

START = datetime(2026, 11, 30, 6, 0)
CUTOFF = datetime(2026, 12, 1, 18, 0)        # "now" for the demo
rng = random.Random(42)

REJECT_RATE = {"WAFER_SAW": .004, "DIE_ATTACH": .003, "WIRE_BOND": .008, "MOLD": .005,
               "PLATE": .002, "SINGULATE": .003, "FINAL_TEST": .025, "PACK": .0005}
DEFECTS = {"WAFER_SAW": ["Chipping", "Die crack"], "DIE_ATTACH": ["Die tilt", "Epoxy void"],
           "WIRE_BOND": ["Non-stick on pad", "Wire sweep", "Ball lift"],
           "MOLD": ["Incomplete fill", "Mold void"], "PLATE": ["Plating thickness"],
           "SINGULATE": ["Burr", "Package chip"], "FINAL_TEST": ["Open/short", "Leakage",
           "Parametric fail"], "PACK": ["Orientation"]}
# material type -> quantity consumed per production lot
USAGE = {"WAFER": 2, "LEADFRAME": 25, "EPOXY": 1, "GOLD_WIRE": 0.5,
         "MOLD_COMPOUND": 1.5, "REEL": 1}
# Unplanned breakdowns: machine, start, minutes
BREAKDOWNS = [("WB-02", datetime(2026, 11, 30, 13, 10), 150, "Bond head alarm"),
              ("TST-01", datetime(2026, 12, 1, 15, 30), 240, "Handler jam")]


def main(db_path=DEFAULT_DB):
    Path(db_path).unlink(missing_ok=True)
    conn = connect(db_path)
    init_db(conn)
    masterdata.load(conn, START)

    receive_materials(conn)

    orders = [("WO-1001", 10000, START, "2026-12-02"),
              ("WO-1002", 12000, START + timedelta(hours=8), "2026-12-03"),
              ("WO-1003", 10000, START + timedelta(hours=24), "2026-12-04"),
              ("WO-1004", 8000, START + timedelta(hours=31), "2026-12-05")]
    queue = []   # (ready_time, lot_id)
    for wo, qty, released, due in orders:
        engine.create_work_order(conn, wo, "QFN48-A", qty, due, ts=released - timedelta(hours=2))
        for lot in engine.release_work_order(conn, wo, 2000, "planner", ts=released):
            queue.append((released, lot))
    engine.create_work_order(conn, "WO-1005", "QFN48-A", 6000, "2026-12-08",
                             ts=CUTOFF - timedelta(hours=3))

    # Engineering pulls 200 units off one lot as a separate sample lot.
    child = engine.split_lot(conn, "WO-1002-L02", 200, "engineer",
                             ts=START + timedelta(hours=8, minutes=5))
    queue.append((START + timedelta(hours=8, minutes=5), child))

    eq_free = {r["equipment_id"]: START for r in conn.execute("SELECT equipment_id FROM equipment")}
    down = {(m): (t, t + timedelta(minutes=mins)) for m, t, mins, _ in BREAKDOWNS}

    for ready, lot_id in sorted(queue):
        run_lot(conn, lot_id, ready, eq_free, down)

    log_breakdowns(conn)
    # Quality puts a waiting lot on hold after a wire-sweep alert.
    waiting = conn.execute(
        "SELECT lot_id FROM lots WHERE status = 'WAITING' AND current_seq = 40 LIMIT 1").fetchone()
    if waiting:
        engine.hold_lot(conn, waiting["lot_id"], "Wire sweep trend at WIRE_BOND, X-ray 5 units",
                        "quality", ts=CUTOFF - timedelta(minutes=40))
    print(f"Demo database written to {db_path}")
    for row in conn.execute("SELECT status, COUNT(*) n FROM lots WHERE lot_type='PRODUCTION' "
                            "GROUP BY status"):
        print(f"  {row['status']:<10} {row['n']} lots")
    return conn


def receive_materials(conn):
    t = START - timedelta(hours=12)
    stock = [("WFR-24K118", "WAFER", 25, "Foundry A"), ("WFR-24K119", "WAFER", 25, "Foundry A"),
             ("LF-55012", "LEADFRAME", 300, "Leadframe Co"), ("LF-55013", "LEADFRAME", 300, "Leadframe Co"),
             ("EPX-0931", "EPOXY", 25, "Adhesives Inc"), ("AUW-7781", "GOLD_WIRE", 6, "Wire Corp"),
             ("AUW-7782", "GOLD_WIRE", 6, "Wire Corp"), ("MC-3320", "MOLD_COMPOUND", 40, "Compound Ltd"),
             ("RL-9001", "REEL", 30, "Packaging Co")]
    for lot, mtype, qty, supplier in stock:
        engine.receive_material(conn, lot, mtype, qty, supplier, ts=t)


def pick_material(conn, mtype, qty):
    row = conn.execute(
        "SELECT lot_id FROM lots WHERE lot_type = 'MATERIAL' AND material_type = ? "
        "AND status = 'AVAILABLE' AND qty >= ? ORDER BY created_at, lot_id LIMIT 1",
        (mtype, qty)).fetchone()
    return row["lot_id"] if row else None


def run_lot(conn, lot_id, ready, eq_free, down):
    steps = conn.execute("SELECT seq, operation_id, std_cycle_min FROM routing_steps "
                         "WHERE routing_id = 'RT-QFN' ORDER BY seq").fetchall()
    start_seq = conn.execute("SELECT current_seq FROM lots WHERE lot_id = ?",
                             (lot_id,)).fetchone()["current_seq"]
    t = ready
    for step in steps:
        if step["seq"] < start_seq:
            continue
        machines = [r["equipment_id"] for r in conn.execute(
            "SELECT equipment_id FROM equipment WHERE operation_id = ?", (step["operation_id"],))]
        run = timedelta(minutes=step["std_cycle_min"] * rng.uniform(0.85, 1.3))

        def start_on(m):
            s = max(t, eq_free[m])
            if m in down:
                d0, d1 = down[m]
                if s < d1 and s + run > d0:
                    s = d1
            return s

        m = min(machines, key=start_on)
        s = start_on(m)
        if s >= CUTOFF:
            return                                   # still queued at this step
        engine.track_in(conn, lot_id, m, "op" + m[-2:], ts=s)
        qty = conn.execute("SELECT qty FROM lots WHERE lot_id = ?", (lot_id,)).fetchone()["qty"]
        for mtype in [r["material_type"] for r in conn.execute(
                "SELECT material_type FROM operation_materials WHERE operation_id = ?",
                (step["operation_id"],))]:
            use = round(USAGE[mtype] * qty / 2000, 2)
            engine.consume_material(conn, lot_id, pick_material(conn, mtype, use), use,
                                    "op" + m[-2:], ts=s + timedelta(minutes=2))
        end = s + run
        eq_free[m] = end
        if end > CUTOFF:
            return                                   # still running on the machine
        rate = REJECT_RATE[step["operation_id"]] * rng.uniform(0.5, 1.8)
        reject = int(round(qty * rate))
        reason = rng.choice(DEFECTS[step["operation_id"]]) if reject else None
        engine.track_out(conn, lot_id, qty - reject, reject, reason, "op" + m[-2:], ts=end)
        t = end + timedelta(minutes=rng.randint(10, 45))   # move and queue time


def log_breakdowns(conn):
    """Record the breakdowns the scheduler worked around as SEMI E10 state changes."""
    with conn:
        for m, t0, mins, reason in BREAKDOWNS:
            t1 = t0 + timedelta(minutes=mins)
            conn.execute("INSERT INTO equipment_events (equipment_id, from_state, to_state, reason, "
                         "user_id, ts) VALUES (?, 'STANDBY', 'UNSCHEDULED_DOWN', ?, 'tech', ?)",
                         (m, reason, now_iso(t0)))
            if t1 <= CUTOFF:
                conn.execute("INSERT INTO equipment_events (equipment_id, from_state, to_state, "
                             "reason, user_id, ts) VALUES (?, 'UNSCHEDULED_DOWN', 'STANDBY', "
                             "'repaired', 'tech', ?)", (m, now_iso(t1)))
            else:
                conn.execute("UPDATE equipment SET state = 'UNSCHEDULED_DOWN', state_since = ? "
                             "WHERE equipment_id = ?", (now_iso(t0), m))


if __name__ == "__main__":
    main()
