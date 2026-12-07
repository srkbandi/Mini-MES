"""MES to ERP integration through an outbox.

Shop-floor transactions write messages to `erp_outbox` in the same database
transaction as the production data (the "transactional outbox" pattern).
A separate job sends them to the ERP, so a network or ERP outage never
blocks production, and no completion is ever lost or sent twice.

In a JD Edwards shop, WO_COMPLETION maps to a work order completion
(P31114), MATERIAL_ISSUE to an inventory issue to the order, and SCRAP to a
completion with scrap quantity. Here the "send" writes a JSON file that an
integration layer (for example an Orchestrator or AIS call) would pick up.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .db import now_iso


def pending(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM erp_outbox WHERE status = 'PENDING' ORDER BY msg_id").fetchall()
    return [dict(r) | {"payload": json.loads(r["payload"])} for r in rows]


def send_batch(conn: sqlite3.Connection, out_dir: str | Path,
               ts: datetime | None = None) -> Path | None:
    """Write all pending messages to one batch file and mark them SENT."""
    msgs = pending(conn)
    if not msgs:
        return None
    stamp = now_iso(ts)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"erp_batch_{stamp.replace(':', '').replace('-', '')}.json"
    path.write_text(json.dumps(
        {"batch_created": stamp, "count": len(msgs),
         "messages": [{"msg_id": m["msg_id"], "type": m["msg_type"], **m["payload"]}
                      for m in msgs]}, indent=2))
    with conn:
        conn.executemany(
            "UPDATE erp_outbox SET status = 'SENT', sent_at = ? WHERE msg_id = ?",
            [(stamp, m["msg_id"]) for m in msgs])
    return path
