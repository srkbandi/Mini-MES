# Data model

```mermaid
erDiagram
    ROUTINGS ||--o{ ROUTING_STEPS : has
    ROUTINGS ||--o{ PRODUCTS : used_by
    PRODUCTS ||--o{ WORK_ORDERS : ordered_as
    WORK_ORDERS ||--o{ LOTS : released_as
    LOTS ||--o{ LOT_HISTORY : records
    LOTS ||--o{ GENEALOGY : parent
    LOTS ||--o{ GENEALOGY : child
    EQUIPMENT ||--o{ EQUIPMENT_EVENTS : logs
    EQUIPMENT ||--o{ LOTS : runs
    WORK_ORDERS ||--o{ ERP_OUTBOX : reports
```

| Table | ISA-95 object | Purpose |
| --- | --- | --- |
| `routings`, `routing_steps` | Product segment / process segment | The ordered operations a product must follow, with standard times |
| `operation_materials` | Material specification | Which material types each operation must consume |
| `products` | Material definition | Finished goods and their routing |
| `equipment` | Equipment | Machines, the operation each is qualified for, and current SEMI E10 state |
| `work_orders` | Production request | Orders received from the ERP |
| `lots` | Material lot | Production lots and purchased material lots in one table, so genealogy needs one recursive query |
| `genealogy` | Material consumed / produced | Parent-child links for material issues and lot splits |
| `lot_history` | Production performance | Append-only record of every transaction, protected by triggers |
| `equipment_events` | Equipment capability | Every state change, used to calculate time in each state |
| `erp_outbox` | Production performance to Level 4 | Messages waiting to be sent to the ERP |

## Design decisions

**One `lots` table for material and production lots.** Genealogy edges then always point lot to lot, and a single recursive CTE walks any depth: wafer lot → assembly lot → split lot.

**Business rules live in the engine, integrity rules live in the database.** The engine checks routing, holds and quantities so it can give operators readable errors. The schema still enforces foreign keys, status values and append-only history, so bad data can't get in even through a direct SQL connection.

**Transactional outbox for the ERP.** Writing the ERP message in the same transaction as the track-out means the two can never disagree. The sender can retry safely, and production keeps running if the ERP is down.

**Timestamps are passed in.** Every transaction takes an optional timestamp, so the simulation and tests can replay history deterministically.
