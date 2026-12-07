"""ScholarPilot prototype: notification in, verifiable repair proposal out.

The three demo scenarios are synthetic. The extraction shown for each scenario is
a preset one written by hand, not the output of a live model call; validation,
scheduling and verification all run here on every interaction.
"""

from __future__ import annotations

import copy
import json
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.engine import (  # noqa: E402
    STATUS_CLARIFY,
    STATUS_GAP,
    STATUS_REJECTED,
    STATUS_VERIFIED,
    accepted_snapshot,
    load_cases,
    locate_quote,
    run_case,
)

st.set_page_config(page_title="ScholarPilot", layout="wide")

CASES = {case["case_id"]: case for case in load_cases(ROOT / "data" / "demo_cases.json")}
CASE_LABELS = {
    "C1_reschedule": "C1 · deadline brought forward, repair possible",
    "C2_ambiguous": "C2 · ambiguous assignment, needs clarification",
    "C3_capacity_gap": "C3 · not enough free time, capacity gap",
}
STATUS_TEXT = {
    STATUS_VERIFIED: "Verified · repair can be confirmed",
    STATUS_GAP: "Gap · not enough free time, cannot confirm",
    STATUS_CLARIFY: "Clarify · the student must answer first",
    STATUS_REJECTED: "Rejected · the evidence does not hold",
}


def _fmt(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _minutes_text(minutes) -> str:
    if minutes is None:
        return "not applicable"
    days, rest = divmod(int(minutes), 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append("%dd" % days)
    if hours:
        parts.append("%dh" % hours)
    parts.append("%dm" % mins)
    return " ".join(parts)


def _change(before: str, after: str) -> str:
    return before if before == after else "%s → %s" % (before, after)


def _blocks_table(blocks) -> list:
    return [
        {
            "task": block.task_id,
            "start": _fmt(block.start),
            "end": _fmt(block.end),
            "minutes": block.minutes,
            "locked": "yes" if block.locked else "",
            "completed": "yes" if block.completed else "",
        }
        for block in sorted(blocks, key=lambda item: item.start)
    ]


st.title("ScholarPilot")
st.caption(
    "A study-plan repair agent. The model only proposes a change with quotes; "
    "this page decides whether the change is admissible, repairs the plan and "
    "verifies the result."
)

case_id = st.sidebar.selectbox(
    "Scenario", list(CASES), format_func=lambda key: CASE_LABELS[key]
)
case = CASES[case_id]

st.sidebar.markdown("### Free time")
st.sidebar.caption("Edit or switch off a window to see the repair change.")

edited_windows = []
window_signature = []
for index, window in enumerate(case["plan"]["free_windows"]):
    start = datetime.fromisoformat(window["start"])
    end = datetime.fromisoformat(window["end"])
    use = st.sidebar.checkbox(
        "window %d · starts %s" % (index + 1, _fmt(start)),
        value=True,
        key="use_%s_%d" % (case_id, index),
    )
    new_end = st.sidebar.time_input(
        "end of window %d" % (index + 1),
        value=end.time(),
        key="end_%s_%d" % (case_id, index),
        disabled=not use,
    )
    if not use:
        continue
    candidate_end = end.replace(hour=new_end.hour, minute=new_end.minute)
    if candidate_end <= start:
        st.sidebar.warning("Window %d ends before it starts, so it is ignored." % (index + 1))
        continue
    edited_windows.append(
        {
            "start": start.isoformat(timespec="minutes"),
            "end": candidate_end.isoformat(timespec="minutes"),
        }
    )
    window_signature.append("%s/%s" % (start.isoformat(timespec="minutes"), candidate_end.isoformat(timespec="minutes")))

signature = "%s|%s" % (case_id, ";".join(window_signature))

if st.session_state.get("signature") != signature:
    st.session_state["signature"] = signature
    st.session_state.pop("accepted", None)

run_case_input = copy.deepcopy(case)
run_case_input["plan"]["free_windows"] = edited_windows
result = run_case(run_case_input)

st.subheader("Notification")
st.info(case["notification_text"])

extraction_column, evidence_column = st.columns([3, 2])

with extraction_column:
    st.subheader("Extraction")
    st.warning("Preset extraction · live model not connected")
    st.json(case["extraction"])

with evidence_column:
    st.subheader("Evidence located in the notification")
    for field_name, quote in case["extraction"]["evidence"].items():
        span = locate_quote(case["notification_text"], quote)
        if span is None:
            st.error("`%s` could not be located in the notification." % field_name)
        else:
            st.success("`%s` → %s" % (field_name, case["notification_text"][span[0] : span[1]]))

st.subheader("Result")
st.markdown("**%s**" % STATUS_TEXT[result.status])
st.caption("Path: %s" % " → ".join(result.path))
if result.reasons:
    for reason in result.reasons:
        st.error(reason)

st.subheader("Original plan")
st.dataframe(_blocks_table(result.plan.blocks), width="stretch", hide_index=True)

if result.status == STATUS_REJECTED:
    st.subheader("Verifier diagnostics")
    st.json(result.verification)
elif result.status == STATUS_CLARIFY:
    st.info("Nothing was changed. The plan stays as it is until the student clarifies.")
else:
    st.subheader("Proposed plan")
    st.dataframe(_blocks_table(result.proposed_blocks), width="stretch", hide_index=True)

    if result.moved:
        st.subheader("Moved blocks")
        st.table(
            [
                {
                    "task": item["task_id"],
                    "from": ", ".join(item["from"]),
                    "to": ", ".join(item["to"]),
                }
                for item in result.moved
            ]
        )

    if result.slack:
        st.subheader("Deadline buffer")
        st.table(
            [
                {
                    "Task": item["task_id"],
                    "Deadline change": _change(
                        item["old_deadline"].replace("T", " "),
                        item["new_deadline"].replace("T", " "),
                    ),
                    "Buffer change": _change(
                        _minutes_text(item["before_slack_minutes"]),
                        _minutes_text(item["after_slack_minutes"]),
                    ),
                    "Unscheduled": _minutes_text(item["gap_minutes"]) if item["gap_minutes"] else "0m",
                }
                for item in result.slack
            ]
        )

    if result.status == STATUS_GAP:
        st.error(
            "Short by %d minutes: %s"
            % (
                result.gap_minutes,
                ", ".join(
                    "%s needs %d more minutes" % (item["task_id"], item["minutes"])
                    for item in result.unassigned
                ),
            )
        )

    st.subheader("Verifier")
    st.json(result.verification)

snapshot = accepted_snapshot(case, result)
if st.button("Confirm this repair", disabled=not result.confirmable) and snapshot is not None:
    st.session_state["accepted"] = snapshot
st.caption("Accepted plans are kept for this session only. Reloading the page clears them.")

accepted = st.session_state.get("accepted")
if accepted:
    st.subheader("Accepted plan · this session")
    st.success(
        "Accepted: %s is now due %s, moved from %s."
        % (
            accepted["task_id"],
            accepted["new_deadline"].replace("T", " "),
            accepted["old_deadline"].replace("T", " "),
        )
    )
    st.table(_blocks_table(accepted["blocks"]))
    if accepted["moved"]:
        st.table(
            [
                {
                    "task": item["task_id"],
                    "from": ", ".join(item["from"]),
                    "to": ", ".join(item["to"]),
                }
                for item in accepted["moved"]
            ]
        )
    st.caption(
        "The original plan above stays as it was, for comparison. "
        "Nothing is written outside this session."
    )
elif not result.confirmable:
    st.caption(
        "Confirmation is disabled: %s"
        % {
            STATUS_CLARIFY: "the change is not pinned to one task yet",
            STATUS_GAP: "the repair leaves a shortfall",
            STATUS_REJECTED: "the evidence or the verification failed",
        }[result.status]
    )

st.divider()
st.caption(
    "All data on this page is synthetic. No personal, non-public or confidential "
    "information is used."
)
