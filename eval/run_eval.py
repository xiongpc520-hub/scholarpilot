"""Offline evaluation of the evidence gate, the repair and the verifier.

Runs the 24 fixed synthetic cases in eval/cases.json through the engine and writes
evidence/eval_results.csv. Two baselines run on the same cases:

* a fixed-rule extraction that needs no model at all;
* a policy that only changes the deadline and never reschedules.

The model column stays not_run: this file measures validation, scheduling and the
fault branches, not a live supplier call.
"""

from __future__ import annotations

import csv
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.engine import build_plan, load_cases, parse_dt, run_case, verify  # noqa: E402

CASES_PATH = ROOT / "eval" / "cases.json"
CSV_PATH = ROOT / "evidence" / "eval_results.csv"

_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_COURSE_CODE = re.compile(r"\b([A-Z]{2,4}\d{4})\b")
_DATE = re.compile(
    r"(?P<day>\d{1,2})\s+(?P<month>January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+(?P<year>\d{4})"
    r"(?:,\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
    r"(?:\s*(?P<zone>MYT|UTC))?",
    re.IGNORECASE,
)
_NEW_CUE = re.compile(
    r"brought forward|extended to|moved to|rescheduled to|postponed to|now due|new deadline",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?]")


def _sentence_start(text: str, position: int) -> int:
    start = 0
    for match in _SENTENCE_END.finditer(text, 0, position):
        start = match.end()
    return start


def rule_extraction(case: dict) -> dict | None:
    """A no-model extraction: course code plus task name, first cued date."""
    text = case["notification_text"]
    plan = build_plan(case["plan"])
    lowered = " ".join(text.split()).lower()

    named = []
    for task in plan.tasks.values():
        code_match = _COURSE_CODE.search(task.title)
        if code_match is None:
            continue
        code = code_match.group(1)
        name = " ".join(
            (task.title[: code_match.start()] + " " + task.title[code_match.end() :]).split()
        ).lower()
        if re.search(r"\b%s\b" % re.escape(code.lower()), lowered) and name and name in lowered:
            named.append((task, code))

    if len(named) != 1:
        return None
    task, code = named[0]

    dated = None
    for match in _DATE.finditer(text):
        window = text[_sentence_start(text, match.start()) : match.start()]
        if _NEW_CUE.search(window):
            dated = match
            break
    if dated is None:
        return None

    hour = dated.group("hour")
    minute = dated.group("minute")
    if hour is None:
        hour, minute = "%02d" % task.deadline.hour, "%02d" % task.deadline.minute
    new_deadline = "%s-%02d-%02dT%s:%s" % (
        dated.group("year"),
        _MONTHS[dated.group("month").lower()],
        int(dated.group("day")),
        hour,
        minute,
    )

    code_start = text.find(code)
    return {
        "change_type": "deadline_moved_earlier"
        if parse_dt(new_deadline) < task.deadline
        else "deadline_moved_later",
        "task_id": task.task_id,
        "candidate_task_ids": [task.task_id],
        "old_deadline": task.deadline.isoformat(timespec="minutes"),
        "old_deadline_source": "snapshot",
        "new_deadline": new_deadline,
        "relative_date": False,
        "timezone": case.get("timezone", "MYT"),
        "evidence": {
            "task": text[code_start : code_start + len(code)],
            "new_deadline": text[dated.start() : dated.end()],
        },
    }


def deadline_only(case: dict) -> dict | None:
    """Change the deadline and keep every block where it is."""
    extraction = case["extraction"]
    task_id = extraction.get("task_id")
    new_deadline = extraction.get("new_deadline")
    plan = build_plan(case["plan"])
    if task_id not in plan.tasks or not new_deadline:
        return None
    deadlines = {tid: task.deadline for tid, task in plan.tasks.items()}
    deadlines[task_id] = parse_dt(new_deadline)
    return verify(plan, list(plan.blocks), deadlines)


def main() -> int:
    cases = load_cases(CASES_PATH)
    rows = []
    for case in cases:
        result = run_case(case)
        verification = result.verification or {}
        hard = verification.get("hard_violations", 0)
        remaining = verification.get("remaining_minutes", {})
        remaining_nonzero = sum(1 for value in remaining.values() if value)

        rule = rule_extraction(case)
        if rule is None:
            rule_status = "no_extraction"
        else:
            rule_case = dict(case)
            rule_case["extraction"] = rule
            rule_status = run_case(rule_case).status

        naive = deadline_only(case)
        comparable = case["group"] in ("repairable", "gap") or case["case_id"] in (
            "C3_no_timezone",
            "C5_moved_later",
            "C6_not_earlier_than_snapshot",
        )

        rows.append(
            {
                "case_id": case["case_id"],
                "group": case["group"],
                "input_source": case["input_source"],
                "expected_status": case["expected_status"],
                "engine_status": result.status,
                "status_match": result.status == case["expected_status"],
                "confirmable": result.confirmable,
                "expected_confirmable": case["expected_confirmable"],
                "confirmable_match": result.confirmable == case["expected_confirmable"],
                "gap_minutes": result.gap_minutes,
                "expected_gap_minutes": case["expected_gap_minutes"],
                "hard_violations": hard,
                "remaining_nonzero": remaining_nonzero,
                "proposed_blocks": len(result.proposed_blocks),
                "rule_baseline_status": rule_status,
                "rule_baseline_comparable": comparable,
                "rule_baseline_match": (rule_status == case["expected_status"]) if comparable else "",
                "deadline_only_hard_violations": "" if naive is None else naive["hard_violations"],
                "deadline_only_after_deadline": ""
                if naive is None
                else "|".join(naive["after_deadline"]),
                "model_status": "not_run",
                "note": case["note"],
            }
        )

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CSV_PATH, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    def group(name):
        return [row for row in rows if row["group"] == name]

    repairable = group("repairable")
    gaps = group("gap")
    gates = group("clarify_or_reject")
    faults = group("fault")

    repairable_ok = [
        row
        for row in repairable
        if row["engine_status"] == "verified"
        and row["confirmable"]
        and row["gap_minutes"] == 0
        and row["hard_violations"] == 0
        and row["remaining_nonzero"] == 0
    ]
    gap_ok = [
        row
        for row in gaps
        if row["engine_status"] == "gap"
        and not row["confirmable"]
        and row["gap_minutes"] == row["expected_gap_minutes"]
    ]
    gate_ok = [
        row
        for row in gates
        if row["status_match"] and not row["confirmable"] and row["proposed_blocks"] == 0
    ]
    fault_ok = [
        row
        for row in faults
        if not row["confirmable"] and row["proposed_blocks"] == 0 and row["hard_violations"] == 0
    ]
    confirmable_hard = [row for row in rows if row["confirmable"] and row["hard_violations"] > 0]

    print("cases: %d" % len(rows))
    print(
        "repairable: %d/%d verified, fully scheduled, no hard violation"
        % (len(repairable_ok), len(repairable))
    )
    print("gap: %d/%d gap with the expected shortfall" % (len(gap_ok), len(gaps)))
    print("clarify or reject: %d/%d as expected" % (len(gate_ok), len(gates)))
    print("fault: %d/%d never confirmable, no proposal" % (len(fault_ok), len(faults)))
    print("confirmable results with hard violations: %d" % len(confirmable_hard))

    comparable = [row for row in rows if row["rule_baseline_comparable"]]
    abstained = [row for row in rows if row["rule_baseline_status"] == "no_extraction"]
    print(
        "rule baseline final status equals the expected status in %d/%d comparable cases "
        "(final status only, not extraction accuracy); %d abstained, %d not comparable"
        % (
            sum(1 for row in comparable if row["rule_baseline_match"]),
            len(comparable),
            len(abstained),
            len(rows) - len(comparable),
        )
    )
    print(
        "rule baseline produced a confirmable plan in %d cases"
        % sum(1 for row in rows if row["rule_baseline_status"] == "verified")
    )
    naive_rows = [row for row in rows if row["deadline_only_hard_violations"] != ""]
    print(
        "deadline-only control over every applicable case, reject and fault inputs included: "
        "%d/%d break a hard constraint"
        % (
            sum(1 for row in naive_rows if row["deadline_only_hard_violations"] > 0),
            len(naive_rows),
        )
    )
    clear = [row for row in rows if row["group"] in ("repairable", "gap")]
    print(
        "deadline-only control on the %d clear earlier-deadline cases built to test plan "
        "repair: %d/%d leave a block after the new deadline"
        % (
            len(clear),
            sum(1 for row in clear if row["deadline_only_hard_violations"] > 0),
            len(clear),
        )
    )
    print("model column: not_run for every row")

    failures = []
    if len(repairable_ok) != len(repairable):
        failures.append("repairable")
    if len(gap_ok) != len(gaps):
        failures.append("gap")
    if len(gate_ok) != len(gates):
        failures.append("clarify_or_reject")
    if len(fault_ok) != len(faults):
        failures.append("fault")
    if confirmable_hard:
        failures.append("confirmable_hard_violations")
    if failures:
        print("FAILED: %s" % ", ".join(failures))
        return 1
    print("all required checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
