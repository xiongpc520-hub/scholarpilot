"""Round 1 acceptance tests: three demo branches plus evidence gating."""

from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from algorithms.scheduler import Request, build_slots, schedule  # noqa: E402
from core.engine import (  # noqa: E402
    STATUS_CLARIFY,
    STATUS_GAP,
    STATUS_REJECTED,
    STATUS_VERIFIED,
    build_plan,
    load_cases,
    run_case,
)

CASES = {case["case_id"]: case for case in load_cases(ROOT / "data" / "demo_cases.json")}


class DemoCaseTests(unittest.TestCase):
    def test_case_data_is_self_consistent(self):
        for case in CASES.values():
            plan = build_plan(case["plan"])
            for task in plan.tasks.values():
                scheduled = sum(block.minutes for block in plan.blocks if block.task_id == task.task_id)
                self.assertEqual(scheduled, task.required_minutes, case["case_id"])

    def test_case1_local_repair_insufficient_then_rescheduled(self):
        result = run_case(CASES["C1_reschedule"])
        self.assertEqual(result.status, STATUS_VERIFIED)
        self.assertTrue(result.confirmable)
        self.assertEqual(
            result.path,
            ["deadline_changed", "local_repair_insufficient", "rescheduled", "verified"],
        )
        self.assertEqual(
            result.moved,
            [
                {
                    "task_id": "T1",
                    "from": ["2026-12-11T09:00/2026-12-11T10:00", "2026-12-11T10:00/2026-12-11T11:00"],
                    "to": ["2026-12-09T09:00/2026-12-09T10:00", "2026-12-10T09:00/2026-12-10T10:00"],
                },
                {
                    "task_id": "T2",
                    "from": ["2026-12-09T09:00/2026-12-09T10:00"],
                    "to": ["2026-12-11T09:00/2026-12-11T10:00"],
                },
            ],
        )
        self.assertEqual(result.verification["hard_violations"], 0)
        self.assertEqual(result.verification["remaining_minutes"], {"T1": 0, "T2": 0, "T3": 0, "T4": 0})
        self.assertEqual(result.gap_minutes, 0)

    def test_case1_keeps_frozen_blocks_untouched(self):
        result = run_case(CASES["C1_reschedule"])
        frozen = [block for block in result.plan.blocks if block.locked or block.completed]
        self.assertEqual(len(frozen), 2)
        for block in frozen:
            self.assertIn(block, result.proposed_blocks)

    def test_case2_ambiguous_reference_stops_before_any_change(self):
        case = CASES["C2_ambiguous"]
        original = build_plan(copy.deepcopy(case["plan"]))
        result = run_case(case)
        self.assertEqual(result.status, STATUS_CLARIFY)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.path, ["deadline_changed", "clarification_required"])
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.moved, [])
        self.assertEqual(result.plan.blocks, original.blocks)

    def test_case3_capacity_gap_is_exact_and_not_confirmable(self):
        case = CASES["C3_capacity_gap"]
        original = build_plan(copy.deepcopy(case["plan"]))
        result = run_case(case)
        self.assertEqual(result.status, STATUS_GAP)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.gap_minutes, 30)
        self.assertEqual(result.unassigned, [{"task_id": "T1", "minutes": 30}])
        self.assertEqual(
            result.path,
            ["deadline_changed", "local_repair_insufficient", "rescheduled", "gap"],
        )
        self.assertEqual(result.verification["hard_violations"], 0)
        self.assertEqual(result.verification["remaining_minutes"]["T1"], 30)
        self.assertEqual(result.plan.blocks, original.blocks)

    def test_expected_status_in_data_matches_engine(self):
        for case in CASES.values():
            self.assertEqual(run_case(case).status, case["expected_status"], case["case_id"])


class EvidenceGateTests(unittest.TestCase):
    def test_tampered_quote_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        original = build_plan(copy.deepcopy(case["plan"]))
        case["extraction"]["evidence"]["new_deadline"] = (
            "brought forward to 12 December 2026, 23:59 MYT"
        )
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.path, ["deadline_changed", "evidence_rejected"])
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.plan.blocks, original.blocks)

    def test_old_deadline_conflicting_with_snapshot_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["old_deadline"] = "2026-12-13T23:59"
        self.assertEqual(run_case(case).status, STATUS_REJECTED)

    def test_relative_date_stops_for_clarification(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["relative_date"] = True
        result = run_case(case)
        self.assertEqual(result.status, STATUS_CLARIFY)
        self.assertEqual(result.proposed_blocks, [])


class SchedulerTests(unittest.TestCase):
    def test_earlier_deadline_wins_and_shortfall_is_reported(self):
        slots = build_slots([(datetime(2026, 12, 9, 9, 0), datetime(2026, 12, 9, 10, 0))])
        requests = [
            Request("late", 60, datetime(2026, 12, 12, 23, 59)),
            Request("early", 90, datetime(2026, 12, 10, 23, 59)),
        ]
        assigned, unassigned = schedule(requests, slots)
        self.assertEqual(len(assigned["early"]), 2)
        self.assertEqual(unassigned, [("early", 30), ("late", 60)])
        self.assertNotIn("late", assigned)

    def test_slot_after_deadline_is_not_used(self):
        slots = build_slots([(datetime(2026, 12, 11, 9, 0), datetime(2026, 12, 11, 10, 0))])
        assigned, unassigned = schedule(
            [Request("t", 60, datetime(2026, 12, 10, 23, 59))], slots
        )
        self.assertEqual(assigned, {})
        self.assertEqual(unassigned, [("t", 60)])


class GateRegressionTests(unittest.TestCase):
    """Round 2: results that must never be confirmable."""

    def test_missing_evidence_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["evidence"] = {}
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])

    def test_missing_new_deadline_evidence_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["evidence"].pop("new_deadline")
        self.assertEqual(run_case(case).status, STATUS_REJECTED)

    def test_selected_task_must_be_among_candidates(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["candidate_task_ids"] = ["T2"]
        self.assertEqual(run_case(case).status, STATUS_REJECTED)

    def test_new_deadline_not_stated_in_notification_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["new_deadline"] = "2026-12-09T23:59"
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])

    def test_old_deadline_quoted_as_new_deadline_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043 announcement: The Lab Report submission deadline has been brought forward to "
            "10 December 2026, 23:59 MYT. The previous deadline was 12 December 2026, 23:59 MYT."
        )
        case["extraction"]["new_deadline"] = "2026-12-12T23:59"
        case["extraction"]["evidence"]["new_deadline"] = "12 December 2026, 23:59 MYT"
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])
        self.assertIn("previous deadline", " ".join(result.reasons))

    def test_later_deadline_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043 announcement: The Lab Report submission deadline has been extended to "
            "14 December 2026, 23:59 MYT."
        )
        case["extraction"]["change_type"] = "deadline_moved_later"
        case["extraction"]["new_deadline"] = "2026-12-14T23:59"
        case["extraction"]["evidence"]["new_deadline"] = "extended to 14 December 2026, 23:59 MYT"
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)

    def test_locked_block_of_the_changed_task_is_never_dropped(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["plan"] = {
            "plan_start": "2026-12-08T09:00",
            "free_windows": [
                {"start": "2026-12-08T09:00", "end": "2026-12-08T11:00"},
                {"start": "2026-12-10T09:00", "end": "2026-12-10T10:00"},
                {"start": "2026-12-11T09:00", "end": "2026-12-11T11:00"},
            ],
            "tasks": [
                {
                    "task_id": "T1",
                    "title": "CS2043 Lab Report",
                    "deadline": "2026-12-12T23:59",
                    "required_minutes": 120,
                }
            ],
            "blocks": [
                {"task_id": "T1", "start": "2026-12-11T09:00", "end": "2026-12-11T10:00", "locked": True},
                {"task_id": "T1", "start": "2026-12-11T10:00", "end": "2026-12-11T11:00"},
            ],
        }
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertGreater(result.verification["hard_violations"], 0)
        self.assertEqual(result.verification["frozen_changed"], [])
        self.assertIn("T1", result.verification["after_deadline"])
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.moved, [])
        self.assertEqual(result.slack, [])

    def test_timezone_not_stated_as_myt_is_not_confirmable(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043 announcement: The Lab Report submission deadline has been brought forward to "
            "10 December 2026, 23:59 UTC."
        )
        case["extraction"]["evidence"]["new_deadline"] = (
            "brought forward to 10 December 2026, 23:59 UTC"
        )
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.plan.blocks, build_plan(copy.deepcopy(case["plan"])).blocks)

    def test_invalid_clock_time_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043 announcement: The Lab Report submission deadline has been brought forward to "
            "10 December 2026, 25:99 MYT."
        )
        case["extraction"]["evidence"]["new_deadline"] = (
            "brought forward to 10 December 2026, 25:99 MYT"
        )
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.plan.blocks, build_plan(copy.deepcopy(case["plan"])).blocks)

    def test_new_cue_in_another_sentence_does_not_label_a_date(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043: The Lab Report is now available. Office hours are on "
            "10 December 2026, 23:59 MYT."
        )
        case["extraction"]["evidence"]["task"] = "The Lab Report is now available"
        case["extraction"]["evidence"]["new_deadline"] = (
            "Office hours are on 10 December 2026, 23:59 MYT"
        )
        result = run_case(case)
        self.assertEqual(result.status, STATUS_CLARIFY)
        self.assertFalse(result.confirmable)
        self.assertEqual(result.proposed_blocks, [])
        self.assertEqual(result.plan.blocks, build_plan(copy.deepcopy(case["plan"])).blocks)

    def test_no_hard_violation_result_is_confirmable(self):
        for case in CASES.values():
            result = run_case(case)
            if result.verification.get("hard_violations", 0) > 0:
                self.assertFalse(result.confirmable, case["case_id"])
                self.assertNotEqual(result.status, STATUS_VERIFIED, case["case_id"])


class QuoteMatchingTests(unittest.TestCase):
    def test_whitespace_difference_is_accepted(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["notification_text"] = (
            "CS2043 announcement: The Lab Report submission deadline has been brought forward to  "
            "10 December 2026,\n23:59 MYT. Submissions close on Moodle at that time."
        )
        self.assertEqual(run_case(case).status, STATUS_VERIFIED)

    def test_case_difference_is_not_normalised(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["evidence"]["new_deadline"] = (
            "Brought forward to 10 December 2026, 23:59 MYT"
        )
        self.assertEqual(run_case(case).status, STATUS_REJECTED)

    def test_truncated_quote_is_rejected(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["evidence"]["new_deadline"] = "brought forward to"
        result = run_case(case)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.confirmable)


class SlackTests(unittest.TestCase):
    def test_case1_reports_slack_change_for_moved_task(self):
        result = run_case(CASES["C1_reschedule"])
        entries = {item["task_id"]: item for item in result.slack}
        self.assertEqual(entries["T2"]["before_slack_minutes"], 5159)
        self.assertEqual(entries["T2"]["after_slack_minutes"], 2279)
        self.assertEqual(entries["T2"]["gap_minutes"], 0)
        self.assertEqual(entries["T1"]["old_deadline"], "2026-12-12T23:59")
        self.assertEqual(entries["T1"]["new_deadline"], "2026-12-10T23:59")

    def test_case3_slack_is_not_applicable_when_short(self):
        result = run_case(CASES["C3_capacity_gap"])
        entries = {item["task_id"]: item for item in result.slack}
        self.assertEqual(entries["T1"]["gap_minutes"], 30)
        self.assertIsNone(entries["T1"]["after_slack_minutes"])
        self.assertEqual(entries["T2"]["after_slack_minutes"], 3719)


if __name__ == "__main__":
    unittest.main()
