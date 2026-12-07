# Mini-MES: a manufacturing execution system for a semiconductor assembly line

A working MES for a QFN package assembly and test line, built in Python and SQL. It does what an MES does on a real shop floor: releases work orders as lots, enforces the routing, tracks every unit through eight operations, records full lot genealogy, logs equipment states by the SEMI E10 standard, and sends completions to the ERP.

![Line overview](docs/screenshots/overview.png)

## Why I built it

I spent three years supporting FactoryTalk ProductionCentre at Rockwell Automation and now work in JD Edwards at PennEngineering. Commercial MES platforms hide their data model behind configuration screens. I wanted to build the core of one from the tables up, to show how the pieces fit: ISA-95 objects, routing rules, genealogy and the MES-to-ERP handoff.

## What it does

| Capability | How it works here |
| --- | --- |
| Work order release | An ERP order is split into lots of a fixed size and placed at the first routing step |
| Routing enforcement | A lot can only be tracked into a machine qualified for its current step. Wrong-step, held-lot and down-machine track-ins are refused with a clear operator message |
| Material control | Each operation has a bill of materials. Track-out is blocked until every required material lot is consumed, and the wrong material type is refused |
| Lot genealogy | Every material issue and lot split is a parent-child link. Recursive SQL traces backward (what went into this lot) and forward (which lots used this material), which scopes a recall in one query |
| Holds | Quality can hold a waiting lot with a reason and release it with a comment; the lot cannot move while held |
| Audit trail | Every transaction writes to `lot_history`, which database triggers make append-only, following the 21 CFR Part 11 idea that records can't be silently changed |
| Equipment states | Machines move between SEMI E10 states (productive, standby, unscheduled down, and others). Time in each state is calculated for utilization |
| KPIs | WIP by step, first-pass yield, rolled throughput yield, cycle time against standard, defect Pareto, work order progress |
| ERP integration | Completions, scrap and material issues go into an outbox table in the same database transaction as the production data, then a batch job sends them. An ERP outage never stops the line, and no completion is lost or sent twice |

## Architecture

```mermaid
flowchart LR
    subgraph L4["ISA-95 Level 4 · ERP"]
        ERP["ERP<br/>work orders, inventory"]
    end
    subgraph L3["ISA-95 Level 3 · Mini-MES"]
        UI["Streamlit UI<br/>operators, supervisors"]
        ENG["MES engine<br/>rules + transactions"]
        DB[("SQLite<br/>lots, history, genealogy")]
        OUT["ERP outbox"]
        UI --> ENG --> DB
        ENG --> OUT
    end
    subgraph L2["Level 2 · Equipment"]
        EQ["13 machines<br/>SEMI E10 states"]
    end
    ERP -- "work orders" --> ENG
    OUT -- "completions, scrap, issues" --> ERP
    EQ -- "state changes" --> ENG
```

Routing for the demo product, QFN48-A:

```mermaid
flowchart LR
    A[Wafer saw] --> B[Die attach] --> C[Wire bond] --> D[Mold] --> E[Plate] --> F[Singulate] --> G[Final test] --> H[Tape and reel]
```

The data model is described in [docs/data_model.md](docs/data_model.md).

## Screens

| Lot genealogy and history | Equipment states |
| --- | --- |
| ![Genealogy](docs/screenshots/genealogy.png) | ![Equipment](docs/screenshots/equipment.png) |

| Shop floor transactions | ERP outbox |
| --- | --- |
| ![Shop floor](docs/screenshots/shop_floor.png) | ![ERP outbox](docs/screenshots/erp_outbox.png) |

## Run it

```bash
git clone https://github.com/<your-username>/mini-mes.git
cd mini-mes
pip install -r requirements.txt
python scripts/seed_demo.py     # simulates 36 hours of production
streamlit run app.py
pytest                          # 12 tests on the business rules
```

The demo simulation runs every lot through the real engine, so its data obeys the same rules as live use. It includes two machine breakdowns, an engineering lot split, and a quality hold after a wire-sweep alert. On the Shop floor tab, try tracking a lot into the wrong machine or a held lot to see the rules at work.

## Example: scoping a recall

If gold wire lot `AUW-7781` is found to be bad, one call returns every affected lot, through splits and all steps:

```python
from mes import genealogy
from mes.db import connect

genealogy.recall_scope(connect(), "AUW-7781")
# [{'lot_id': 'WO-1001-L01', 'work_order_id': 'WO-1001', 'status': 'COMPLETE', ...}, ...]
```

## Project layout

```
mes/
  engine.py       shop-floor transactions and business rules
  genealogy.py    recursive backward and forward traces, recall scope
  kpi.py          WIP, yield, RTY, cycle time, E10 state hours
  erp.py          transactional outbox and batch send
  masterdata.py   routing, bill of materials, equipment
schema.sql        tables, constraints, append-only triggers
app.py            Streamlit UI
scripts/          demo data simulation
tests/            pytest suite
```

## What I'd add next

- An OPC UA or MQTT listener so machines report their own states (see my [OEE dashboard project](https://github.com/<your-username>/oee-dashboard))
- Recipe management and SPC charts at wire bond
- Electronic signatures on hold release
- PostgreSQL and a REST API for an ERP connector

## Skills shown

MES design · ISA-95 · SEMI E10 · lot genealogy · SQL (recursive CTEs, window functions, triggers) · Python · pandas · Streamlit · MES-to-ERP integration · automated testing
