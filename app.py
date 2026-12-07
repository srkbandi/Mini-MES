"""Mini-MES web app.

    streamlit run app.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from mes import engine, erp, genealogy, kpi
from mes.db import DEFAULT_DB, connect
from mes.engine import MESError

st.set_page_config(page_title="Mini-MES", page_icon="🏭", layout="wide")

if not Path(DEFAULT_DB).exists():
    subprocess.run([sys.executable, "scripts/seed_demo.py"], check=True)


@st.cache_resource
def get_conn():
    return connect(DEFAULT_DB)


conn = get_conn()


def q(sql, args=()):
    return pd.read_sql_query(sql, conn, params=args)


def run(fn, *args, ok="Done", **kwargs):
    """Run an MES transaction and show the operator a clear result."""
    try:
        result = fn(conn, *args, **kwargs)
        st.success(f"{ok}{f': {result}' if isinstance(result, str) else ''}")
    except MESError as e:
        st.error(str(e))


# ------------------------------------------------------------------ header
st.title("Mini-MES · QFN assembly and test line")
st.caption("Semiconductor back-end MES: work orders, lot tracking, genealogy, "
           "SEMI E10 equipment states and ERP integration.")

wip = kpi.wip_by_step(conn)
y = kpi.step_yield(conn)
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Lots in WIP", int(wip.lots.sum()) if not wip.empty else 0)
c2.metric("Units in WIP", f"{int(wip.units.sum()):,}" if not wip.empty else 0)
c3.metric("Rolled throughput yield", f"{y.rty_pct.iloc[-1]:.1f}%" if not y.empty else "n/a")
c4.metric("Lots on hold", int(q("SELECT COUNT(*) n FROM lots WHERE status='ON_HOLD'").n[0]))
c5.metric("Machines down", int(q("SELECT COUNT(*) n FROM equipment WHERE state LIKE '%DOWN'").n[0]))

tab_line, tab_lot, tab_floor, tab_eq, tab_erp = st.tabs(
    ["Line overview", "Lot tracker & genealogy", "Shop floor", "Equipment", "ERP outbox"])

# ------------------------------------------------------------------ line overview
with tab_line:
    left, right = st.columns(2)
    with left:
        st.subheader("WIP by step")
        steps = q("SELECT seq, operation_id FROM routing_steps ORDER BY seq")
        if wip.empty:
            st.info("No lots in process.")
        else:
            order = list(steps.operation_id)
            fig = px.bar(wip, x="operation_id", y="units", color="status",
                         category_orders={"operation_id": list(steps.operation_id)},
                         color_discrete_map={"WAITING": "#adb5bd", "RUNNING": "#0d6efd",
                                             "ON_HOLD": "#dc3545"},
                         labels={"operation_id": "", "units": "Units"})
            fig.update_layout(height=340, margin=dict(t=10, b=10), legend_title_text="")
            fig.update_xaxes(categoryorder="array", categoryarray=order, range=[-0.5, len(order) - 0.5])
            st.plotly_chart(fig, width='stretch')
    with right:
        st.subheader("Yield by step")
        if not y.empty:
            fig = px.line(y, x="operation_id", y="rty_pct", markers=True,
                          labels={"operation_id": "", "rty_pct": "Yield %"})
            fig.data[0].name, fig.data[0].showlegend = "Rolled throughput yield", True
            fig.add_bar(x=y.operation_id, y=y.yield_pct, name="Step yield", opacity=0.35)
            fig.update_layout(height=340, margin=dict(t=10, b=10), yaxis_range=[90, 100.5],
                              legend=dict(orientation="h", y=1.08))
            st.plotly_chart(fig, width='stretch')

    st.subheader("Work orders")
    wo = kpi.work_order_progress(conn)
    wo["progress"] = (wo.qty_complete / wo.qty_ordered).clip(0, 1)
    st.dataframe(wo, hide_index=True, width='stretch', column_config={
        "progress": st.column_config.ProgressColumn("Complete", format="percent", min_value=0,
                                                    max_value=1)})

    a, b = st.columns(2)
    with a:
        st.subheader("Defect Pareto")
        d = kpi.defect_pareto(conn)
        if not d.empty:
            fig = px.bar(d.head(10), x="units", y="defect", color="operation_id", orientation="h",
                         labels={"defect": "", "units": "Rejected units"})
            fig.update_layout(height=320, margin=dict(t=10, b=10), yaxis={"categoryorder": "total ascending"})
            st.plotly_chart(fig, width='stretch')
    with b:
        st.subheader("Cycle time vs standard (min per lot)")
        ct = kpi.cycle_times(conn)
        if not ct.empty:
            fig = px.bar(ct, x="operation_id", y=["avg_run_min", "std_run_min"], barmode="group",
                         labels={"operation_id": "", "value": "Minutes", "variable": ""})
            fig.update_layout(height=320, margin=dict(t=10, b=10))
            st.plotly_chart(fig, width='stretch')

# ------------------------------------------------------------------ lot tracker
with tab_lot:
    lots = q("SELECT lot_id, lot_type FROM lots ORDER BY lot_type DESC, lot_id")
    lot_id = st.selectbox("Lot", lots.lot_id, index=0)
    lot = q("SELECT * FROM lots WHERE lot_id = ?", (lot_id,)).iloc[0]
    info = st.columns(4)
    info[0].metric("Type", lot.lot_type)
    info[1].metric("Status", lot.status)
    info[2].metric("Quantity", f"{lot.qty:,.0f}" if lot.lot_type == "PRODUCTION" else f"{lot.qty:g}")
    info[3].metric("Work order" if lot.lot_type == "PRODUCTION" else "Material",
                   lot.work_order_id or lot.material_type)
    if lot.status == "ON_HOLD":
        st.warning(f"On hold: {lot.hold_reason}")

    if lot.lot_type == "PRODUCTION":
        st.subheader("Backward genealogy: what went into this lot")
        st.graphviz_chart(genealogy.to_dot(conn, lot_id, "backward"))
        st.subheader("Lot history")
        st.dataframe(q("""SELECT ts, event, operation_id, equipment_id, qty_in, qty_good,
                                 qty_reject, reason, user_id
                          FROM lot_history WHERE lot_id = ? ORDER BY event_id""", (lot_id,)),
                     hide_index=True, width='stretch')
    else:
        st.subheader("Recall scope: every production lot that used this material")
        scope = pd.DataFrame(genealogy.recall_scope(conn, lot_id))
        if scope.empty:
            st.info("This material has not been used yet.")
        else:
            st.caption(f"{len(scope)} lots, {int(scope.qty.sum()):,} units affected")
            st.dataframe(scope, hide_index=True, width='stretch')
            st.graphviz_chart(genealogy.to_dot(conn, lot_id, "forward"))

# ------------------------------------------------------------------ shop floor
with tab_floor:
    st.caption("Operator transactions. Every rule is enforced by the MES engine: try tracking a "
               "lot into the wrong machine or a held lot.")
    active = q("""SELECT l.lot_id, l.status, l.qty, rs.operation_id AS step, l.equipment_id
                  FROM lots l JOIN products p ON p.product_id = l.product_id
                  JOIN routing_steps rs ON rs.routing_id = p.routing_id AND rs.seq = l.current_seq
                  WHERE l.status IN ('WAITING','RUNNING','ON_HOLD') ORDER BY rs.seq, l.lot_id""")
    st.dataframe(active, hide_index=True, width='stretch')
    equip = q("SELECT equipment_id, operation_id, state FROM equipment ORDER BY equipment_id")
    mats = q("SELECT lot_id, material_type, qty FROM lots WHERE lot_type='MATERIAL' AND status='AVAILABLE'")

    col_a, col_b = st.columns(2)
    with col_a:
        with st.form("track_in"):
            st.markdown("**Track in**")
            l = st.selectbox("Lot", active[active.status == "WAITING"].lot_id, key="ti_lot")
            e = st.selectbox("Equipment", equip.equipment_id, key="ti_eq")
            if st.form_submit_button("Track in"):
                run(engine.track_in, l, e, ok="Tracked in")
        with st.form("consume"):
            st.markdown("**Consume material**")
            l = st.selectbox("Lot", active[active.status == "RUNNING"].lot_id, key="cm_lot")
            m = st.selectbox("Material lot", mats.lot_id + "  (" + mats.material_type + ")", key="cm_mat")
            qty = st.number_input("Quantity", min_value=0.01, value=1.0, key="cm_qty")
            if st.form_submit_button("Consume"):
                run(engine.consume_material, l, m.split()[0] if m else None, qty, ok="Consumed")
    with col_b:
        with st.form("track_out"):
            st.markdown("**Track out**")
            l = st.selectbox("Lot", active[active.status == "RUNNING"].lot_id, key="to_lot")
            good = st.number_input("Good units", min_value=0, step=1, key="to_good")
            rej = st.number_input("Rejected units", min_value=0, step=1, key="to_rej")
            reason = st.text_input("Reject reason", key="to_reason")
            if st.form_submit_button("Track out"):
                run(engine.track_out, l, good, rej, reason or None, ok="New status")
        with st.form("hold"):
            st.markdown("**Hold / release**")
            l = st.selectbox("Lot", active[active.status.isin(["WAITING", "ON_HOLD"])].lot_id, key="h_lot")
            note = st.text_input("Reason or release comment", key="h_note")
            h1, h2 = st.columns(2)
            if h1.form_submit_button("Put on hold"):
                run(engine.hold_lot, l, note, ok="Lot on hold")
            if h2.form_submit_button("Release hold"):
                run(engine.release_hold, l, note, ok="Hold released")

# ------------------------------------------------------------------ equipment
with tab_eq:
    st.subheader("Current state")
    st.dataframe(q("""SELECT e.equipment_id, e.description, e.operation_id, e.state, e.state_since,
                             l.lot_id AS running_lot
                      FROM equipment e LEFT JOIN lots l
                        ON l.equipment_id = e.equipment_id AND l.status = 'RUNNING'
                      ORDER BY e.operation_id, e.equipment_id"""),
                 hide_index=True, width='stretch')
    st.subheader("Time in each SEMI E10 state")
    last = q("SELECT MAX(ts) t FROM lot_history").t[0]
    hours = kpi.equipment_state_hours(conn, max(last, q("SELECT MAX(ts) t FROM equipment_events").t[0]))
    fig = px.bar(hours, x="hours", y="equipment_id", color="state", orientation="h",
                 color_discrete_map={"PRODUCTIVE": "#198754", "STANDBY": "#ced4da",
                                     "UNSCHEDULED_DOWN": "#dc3545", "SCHEDULED_DOWN": "#fd7e14",
                                     "ENGINEERING": "#6f42c1", "NON_SCHEDULED": "#343a40"},
                 labels={"equipment_id": "", "hours": "Hours"})
    fig.update_layout(height=460, margin=dict(t=10, b=10), legend_title_text="")
    st.plotly_chart(fig, width='stretch')
    with st.form("eq_state"):
        st.markdown("**Log an equipment state change**")
        e = st.selectbox("Equipment", equip.equipment_id)
        s = st.selectbox("New state", ["STANDBY", "UNSCHEDULED_DOWN", "SCHEDULED_DOWN",
                                       "ENGINEERING", "NON_SCHEDULED"])
        r = st.text_input("Reason")
        if st.form_submit_button("Save"):
            run(engine.set_equipment_state, e, s, r, ok="State changed")

# ------------------------------------------------------------------ ERP
with tab_erp:
    st.caption("Production transactions queue messages for the ERP in the same database "
               "transaction (outbox pattern), so an ERP outage never stops the line and no "
               "completion is lost. In JD Edwards these map to work order completions (P31114), "
               "inventory issues and scrap.")
    msgs = q("SELECT msg_id, msg_type, work_order_id, status, created_at, sent_at, payload "
             "FROM erp_outbox ORDER BY msg_id DESC")
    counts = msgs.groupby(["msg_type", "status"]).size().reset_index(name="messages")
    st.dataframe(counts, hide_index=True)
    if st.button("Send pending messages to ERP"):
        path = erp.send_batch(conn, "data/erp_out")
        st.success(f"Sent to {path}" if path else "Nothing pending")
    st.dataframe(msgs.head(200), hide_index=True, width='stretch')
