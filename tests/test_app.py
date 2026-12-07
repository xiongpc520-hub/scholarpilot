"""Confirmation-state regression tests for the Streamlit prototype.

AppTest drives the real app.py, so these tests exercise the same session state a
browser user would see.
"""

from __future__ import annotations

import copy
import sys
import unittest
from datetime import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from streamlit.testing.v1 import AppTest  # noqa: E402

from core.engine import accepted_snapshot, load_cases, run_case  # noqa: E402

APP = ROOT / "app.py"
CASES = {case["case_id"]: case for case in load_cases(ROOT / "data" / "demo_cases.json")}
ACCEPTED_HEADER = "Accepted plan · this session"


def open_app():
    app = AppTest.from_file(str(APP), default_timeout=60)
    app.run()
    return app


def headers(app):
    return [item.value for item in app.subheader]


class ConfirmationStateTests(unittest.TestCase):
    def test_accepted_plan_survives_a_rerun_with_the_same_input(self):
        app = open_app()
        app.button[0].click().run()
        self.assertIn("accepted", app.session_state)
        app.run()
        self.assertIn("accepted", app.session_state)
        self.assertIn(ACCEPTED_HEADER, headers(app))

    def test_switching_case_and_back_does_not_restore_the_confirmation(self):
        app = open_app()
        app.button[0].click().run()
        app.selectbox[0].set_value("C2_ambiguous").run()
        self.assertNotIn("accepted", app.session_state)
        app.selectbox[0].set_value("C1_reschedule").run()
        self.assertNotIn("accepted", app.session_state)
        self.assertNotIn(ACCEPTED_HEADER, headers(app))

    def test_free_time_round_trip_does_not_restore_the_confirmation(self):
        app = open_app()
        app.button[0].click().run()
        app.sidebar.time_input[0].set_value(time(10, 30)).run()
        self.assertNotIn("accepted", app.session_state)
        app.sidebar.time_input[0].set_value(time(11, 0)).run()
        self.assertNotIn("accepted", app.session_state)
        self.assertNotIn(ACCEPTED_HEADER, headers(app))

    def test_accepted_plan_shows_the_new_deadline_and_the_new_slots(self):
        app = open_app()
        app.button[0].click().run()
        accepted = app.session_state["accepted"]
        self.assertEqual(accepted["new_deadline"], "2026-12-10T23:59")
        self.assertEqual(accepted["old_deadline"], "2026-12-12T23:59")
        slots = {
            (block.task_id, block.start.isoformat(timespec="minutes"), block.end.isoformat(timespec="minutes"))
            for block in accepted["blocks"]
        }
        self.assertIn(("T1", "2026-12-09T09:00", "2026-12-09T10:00"), slots)
        self.assertIn(("T1", "2026-12-10T09:00", "2026-12-10T10:00"), slots)
        self.assertIn(("T2", "2026-12-11T09:00", "2026-12-11T10:00"), slots)
        self.assertTrue(any("2026-12-10 23:59" in item.value for item in app.success))

    def test_original_plan_stays_visible_for_comparison(self):
        app = open_app()
        app.button[0].click().run()
        self.assertIn("Original plan", headers(app))
        original = app.dataframe[0].value
        self.assertEqual(len(original), 5)
        self.assertIn("2026-12-11 09:00", set(original["start"]))

    def test_clarify_gap_and_hard_violation_cannot_be_confirmed(self):
        for case_id in ("C2_ambiguous", "C3_capacity_gap"):
            app = open_app()
            app.selectbox[0].set_value(case_id).run()
            self.assertTrue(app.button[0].disabled, case_id)
            self.assertNotIn("accepted", app.session_state, case_id)
        app = open_app()
        app.sidebar.time_input[0].set_value(time(10, 30)).run()
        self.assertTrue(app.button[0].disabled)
        self.assertNotIn("accepted", app.session_state)

    def test_leaving_an_accepted_case_clears_the_accepted_plan(self):
        app = open_app()
        app.button[0].click().run()
        app.selectbox[0].set_value("C3_capacity_gap").run()
        self.assertNotIn("accepted", app.session_state)


class AcceptedSnapshotTests(unittest.TestCase):
    def test_snapshot_is_none_for_every_branch_that_must_not_be_accepted(self):
        for case_id in ("C2_ambiguous", "C3_capacity_gap"):
            self.assertIsNone(accepted_snapshot(CASES[case_id], run_case(CASES[case_id])), case_id)

        case = copy.deepcopy(CASES["C1_reschedule"])
        case["plan"]["free_windows"][0]["end"] = "2026-12-08T10:30"
        result = run_case(case)
        self.assertGreater(result.verification["hard_violations"], 0)
        self.assertIsNone(accepted_snapshot(case, result))

    def test_snapshot_is_none_for_a_rejected_extraction(self):
        case = copy.deepcopy(CASES["C1_reschedule"])
        case["extraction"]["evidence"] = {}
        self.assertIsNone(accepted_snapshot(case, run_case(case)))


class LabelTests(unittest.TestCase):
    def test_preset_extraction_is_labelled_as_not_connected_to_a_model(self):
        app = open_app()
        self.assertTrue(
            any("Preset extraction · live model not connected" in item.value for item in app.warning)
        )


if __name__ == "__main__":
    unittest.main()
