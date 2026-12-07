-- Mini-MES schema
-- Models ISA-95 Level 3 (Manufacturing Operations) objects for a
-- semiconductor back-end (assembly and test) line.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------
-- Master data
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS products (
    product_id      TEXT PRIMARY KEY,          -- e.g. QFN48-A
    description     TEXT NOT NULL,
    uom             TEXT NOT NULL DEFAULT 'EA',
    routing_id      TEXT NOT NULL REFERENCES routings(routing_id)
);

CREATE TABLE IF NOT EXISTS routings (
    routing_id      TEXT PRIMARY KEY,
    description     TEXT NOT NULL
);

-- Ordered list of operations a lot must follow.
CREATE TABLE IF NOT EXISTS routing_steps (
    routing_id      TEXT NOT NULL REFERENCES routings(routing_id),
    seq             INTEGER NOT NULL,          -- 10, 20, 30 ...
    operation_id    TEXT NOT NULL,             -- e.g. WIRE_BOND
    description     TEXT NOT NULL,
    std_cycle_min   REAL NOT NULL,             -- standard minutes per lot
    PRIMARY KEY (routing_id, seq),
    UNIQUE (routing_id, operation_id)
);

-- Materials an operation must consume (bill of materials by operation).
CREATE TABLE IF NOT EXISTS operation_materials (
    operation_id    TEXT NOT NULL,
    material_type   TEXT NOT NULL,             -- e.g. WAFER, LEADFRAME
    PRIMARY KEY (operation_id, material_type)
);

CREATE TABLE IF NOT EXISTS equipment (
    equipment_id    TEXT PRIMARY KEY,          -- e.g. WB-01
    description     TEXT NOT NULL,
    operation_id    TEXT NOT NULL,             -- operation it is qualified for
    state           TEXT NOT NULL DEFAULT 'STANDBY'
                    CHECK (state IN ('PRODUCTIVE','STANDBY','ENGINEERING',
                                     'SCHEDULED_DOWN','UNSCHEDULED_DOWN','NON_SCHEDULED')),
    state_since     TEXT NOT NULL
);

-- ---------------------------------------------------------------
-- Production execution
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS work_orders (
    work_order_id   TEXT PRIMARY KEY,          -- e.g. WO-1001 (mirrors the ERP order)
    product_id      TEXT NOT NULL REFERENCES products(product_id),
    qty_ordered     INTEGER NOT NULL CHECK (qty_ordered > 0),
    status          TEXT NOT NULL DEFAULT 'CREATED'
                    CHECK (status IN ('CREATED','RELEASED','COMPLETE','CLOSED')),
    due_date        TEXT,
    created_at      TEXT NOT NULL
);

-- Production lots and purchased material lots share one table so that
-- genealogy can be traced with a single recursive query.
CREATE TABLE IF NOT EXISTS lots (
    lot_id          TEXT PRIMARY KEY,
    lot_type        TEXT NOT NULL CHECK (lot_type IN ('PRODUCTION','MATERIAL')),
    work_order_id   TEXT REFERENCES work_orders(work_order_id),
    product_id      TEXT REFERENCES products(product_id),
    material_type   TEXT,                      -- MATERIAL lots only
    supplier        TEXT,                      -- MATERIAL lots only
    qty             REAL NOT NULL CHECK (qty >= 0),
    current_seq     INTEGER,                   -- PRODUCTION lots: routing position
    status          TEXT NOT NULL
                    CHECK (status IN ('WAITING','RUNNING','ON_HOLD','COMPLETE',
                                      'SCRAPPED','AVAILABLE','CONSUMED')),
    equipment_id    TEXT REFERENCES equipment(equipment_id),
    hold_reason     TEXT,
    created_at      TEXT NOT NULL
);

-- Parent -> child relationships: material consumed into a lot, or a lot split.
CREATE TABLE IF NOT EXISTS genealogy (
    parent_lot_id   TEXT NOT NULL REFERENCES lots(lot_id),
    child_lot_id    TEXT NOT NULL REFERENCES lots(lot_id),
    relation        TEXT NOT NULL CHECK (relation IN ('CONSUMED','SPLIT')),
    qty             REAL NOT NULL,
    operation_id    TEXT,
    ts              TEXT NOT NULL,
    PRIMARY KEY (parent_lot_id, child_lot_id, relation)
);

-- Append-only audit trail of every transaction on a lot.
CREATE TABLE IF NOT EXISTS lot_history (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    lot_id          TEXT NOT NULL REFERENCES lots(lot_id),
    event           TEXT NOT NULL,             -- TRACK_IN, TRACK_OUT, HOLD ...
    seq             INTEGER,
    operation_id    TEXT,
    equipment_id    TEXT,
    qty_in          REAL,
    qty_good        REAL,
    qty_reject      REAL,
    reason          TEXT,
    user_id         TEXT NOT NULL,
    ts              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS equipment_events (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id    TEXT NOT NULL REFERENCES equipment(equipment_id),
    from_state      TEXT,
    to_state        TEXT NOT NULL,
    reason          TEXT,
    user_id         TEXT NOT NULL,
    ts              TEXT NOT NULL
);

-- ---------------------------------------------------------------
-- Integration: messages waiting to go to the ERP (Level 4)
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS erp_outbox (
    msg_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_type        TEXT NOT NULL CHECK (msg_type IN ('WO_COMPLETION','SCRAP','MATERIAL_ISSUE')),
    work_order_id   TEXT NOT NULL,
    payload         TEXT NOT NULL,             -- JSON
    status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','SENT')),
    created_at      TEXT NOT NULL,
    sent_at         TEXT
);

-- History must never be edited: block updates and deletes.
CREATE TRIGGER IF NOT EXISTS lot_history_no_update
BEFORE UPDATE ON lot_history
BEGIN SELECT RAISE(ABORT, 'lot_history is append-only'); END;

CREATE TRIGGER IF NOT EXISTS lot_history_no_delete
BEFORE DELETE ON lot_history
BEGIN SELECT RAISE(ABORT, 'lot_history is append-only'); END;

CREATE INDEX IF NOT EXISTS ix_lots_status       ON lots(status, current_seq);
CREATE INDEX IF NOT EXISTS ix_hist_lot          ON lot_history(lot_id, ts);
CREATE INDEX IF NOT EXISTS ix_gen_child         ON genealogy(child_lot_id);
CREATE INDEX IF NOT EXISTS ix_equip_events      ON equipment_events(equipment_id, ts);
