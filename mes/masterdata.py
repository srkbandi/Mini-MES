"""Master data for a semiconductor back-end line building a QFN package."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .db import now_iso

ROUTING = [
    # seq, operation, description, standard minutes per lot
    (10, "WAFER_SAW",   "Saw wafer into individual dies",       45),
    (20, "DIE_ATTACH",  "Attach dies to the leadframe",         60),
    (30, "WIRE_BOND",   "Bond gold wire from die to leads",     90),
    (40, "MOLD",        "Encapsulate in mold compound",         40),
    (50, "PLATE",       "Plate the exposed leads",              35),
    (60, "SINGULATE",   "Cut the strip into single packages",   30),
    (70, "FINAL_TEST",  "Electrical test and binning",          75),
    (80, "PACK",        "Tape and reel for shipment",           20),
]

OPERATION_MATERIALS = [
    ("WAFER_SAW", "WAFER"),
    ("DIE_ATTACH", "LEADFRAME"),
    ("DIE_ATTACH", "EPOXY"),
    ("WIRE_BOND", "GOLD_WIRE"),
    ("MOLD", "MOLD_COMPOUND"),
    ("PACK", "REEL"),
]

EQUIPMENT = [
    ("SAW-01", "Dicing saw 1", "WAFER_SAW"),
    ("SAW-02", "Dicing saw 2", "WAFER_SAW"),
    ("DA-01", "Die attacher 1", "DIE_ATTACH"),
    ("DA-02", "Die attacher 2", "DIE_ATTACH"),
    ("WB-01", "Wire bonder 1", "WIRE_BOND"),
    ("WB-02", "Wire bonder 2", "WIRE_BOND"),
    ("WB-03", "Wire bonder 3", "WIRE_BOND"),
    ("MOLD-01", "Mold press 1", "MOLD"),
    ("PLT-01", "Plating line 1", "PLATE"),
    ("SNG-01", "Singulation saw 1", "SINGULATE"),
    ("TST-01", "Final tester 1", "FINAL_TEST"),
    ("TST-02", "Final tester 2", "FINAL_TEST"),
    ("PCK-01", "Tape and reel 1", "PACK"),
]


def load(conn: sqlite3.Connection, ts: datetime | None = None) -> None:
    stamp = now_iso(ts)
    with conn:
        conn.execute("INSERT INTO routings VALUES ('RT-QFN', 'QFN assembly and test')")
        conn.executemany(
            "INSERT INTO routing_steps VALUES ('RT-QFN', ?, ?, ?, ?)", ROUTING)
        conn.execute(
            "INSERT INTO products VALUES ('QFN48-A', 'QFN-48 7x7mm power controller', 'EA', 'RT-QFN')")
        conn.executemany("INSERT INTO operation_materials VALUES (?, ?)", OPERATION_MATERIALS)
        conn.executemany(
            "INSERT INTO equipment (equipment_id, description, operation_id, state, state_since) "
            "VALUES (?, ?, ?, 'STANDBY', ?)",
            [(*e, stamp) for e in EQUIPMENT])
        conn.executemany(
            "INSERT INTO equipment_events (equipment_id, from_state, to_state, reason, user_id, ts) "
            "VALUES (?, NULL, 'STANDBY', 'commissioned', 'system', ?)",
            [(e[0], stamp) for e in EQUIPMENT])
