"""Diagnostic run for the six sealed rule-gap cases.

These cases are not part of eval/cases.json and do not enter any denominator.
They exist to locate where the fixed-rule extraction and the evidence gate
diverge, so this script records measurements and never returns a pass or fail.

Every row records, for the manual extraction and for the fixed-rule extraction:
joint exact match on assignment and time, abstention, final status and whether a
wrong result was confirmable. The model columns stay not_run.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from core.engine import load_cases, run_case  # noqa: E402
from run_eval import rule_extraction  # noqa: E402

CASES_PATH = ROOT / "eval" / "rule_gap_cases.json"
CSV_PATH = ROOT / "evidence" / "rule_gap_results.csv"


def joint_match(ground_truth: dict, task_id, new_deadline) -> bool:
    truth_task = ground_truth.get("task_id")
    truth_deadline = ground_truth.get("new_deadline")
    if truth_task is None and truth_deadline is None:
        return task_id is None and new_deadline is None
    return task_id == truth_task and new_deadline == truth_deadline


def main() -> int:
    cases = load_cases(CASES_PATH)
    rows = []
    for case in cases:
        truth = case["ground_truth"]
        manual = run_case(case)

        rule = rule_extraction(case)
        if rule is None:
            rule_task = None
            rule_deadline = None
            rule_status = "no_extraction"
            rule_confirmable = False
        else:
            rule_task = rule["task_id"]
            rule_deadline = rule["new_deadline"]
            rule_case = dict(case)
            rule_case["extraction"] = rule
            rule_result = run_case(rule_case)
            rule_status = rule_result.status
            rule_confirmable = rule_result.confirmable

        rule_matched = joint_match(truth, rule_task, rule_deadline)
        has_change = truth.get("task_id") is not None
        rows.append(
            {
                "case_id": case["case_id"],
                "group": case["group"],
                "ground_truth_has_change": has_change,
                "ground_truth_task": truth.get("task_id") or "no_change",
                "ground_truth_deadline": truth.get("new_deadline") or "no_change",
                "manual_task": case["extraction"].get("task_id") or "none",
                "manual_deadline": case["extraction"].get("new_deadline") or "none",
                "manual_expected_status": case["expected_status"],
                "manual_final_status": manual.status,
                "manual_end_to_end_pass": manual.status == case["expected_status"],
                "manual_confirmable": manual.confirmable,
                "rule_task": rule_task or "none",
                "rule_deadline": rule_deadline or "none",
                "rule_abstained": rule is None,
                "rule_joint_match": rule_matched,
                "rule_final_status": rule_status,
                "rule_confirmable": rule_confirmable,
                "rule_wrong_confirmable": rule_confirmable and not rule_matched,
                "model_joint_match": "not_run",
                "model_abstained": "not_run",
                "model_final_status": "not_run",
                "model_wrong_confirmable": "not_run",
                "note": case["note"],
            }
        )

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CSV_PATH, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print("cases: %d (diagnostic, no denominator)" % len(rows))
    print(
        "manual extraction end to end as pre-calibrated: %d/%d"
        % (sum(1 for row in rows if row["manual_end_to_end_pass"]), len(rows))
    )
    blocked = [
        row["case_id"]
        for row in rows
        if row["manual_final_status"] == "clarify"
        and row["manual_expected_status"] == "verified"
    ]
    print(
        "manual correct extraction still stopped by the gate: %s"
        % (", ".join(blocked) if blocked else "none")
    )
    changed = [row for row in rows if row["ground_truth_has_change"]]
    unchanged = [row for row in rows if not row["ground_truth_has_change"]]
    print(
        "of the %d cases that do state a deadline change, the fixed rule read %d correctly "
        "and abstained on %d"
        % (
            len(changed),
            sum(1 for row in changed if row["rule_joint_match"] and not row["rule_abstained"]),
            sum(1 for row in changed if row["rule_abstained"]),
        )
    )
    print(
        "cases with no deadline change: %d; the fixed rule abstained correctly on %d"
        % (
            len(unchanged),
            sum(1 for row in unchanged if row["rule_abstained"]),
        )
    )
    print("fixed-rule wrong confirmable: %d" % sum(1 for row in rows if row["rule_wrong_confirmable"]))
    print("model columns: not_run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
