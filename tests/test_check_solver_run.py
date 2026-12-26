import sys
import unittest
from datetime import date

sys.path.insert(0, "scripts")
from check_solver_run import summarize_runs


class SolverRunMonitorTests(unittest.TestCase):
    def test_reports_missing_when_no_run_exists_today(self):
        report = summarize_runs([], date(2026, 12, 27))

        self.assertEqual(report["status"], "MISSING")
        self.assertIn("2026-12-27", report["details"])

    def test_ignores_runs_from_other_ist_days(self):
        runs = [
            {
                "id": 12,
                "event": "schedule",
                "created_at": "2026-12-26T17:00:00Z",
                "status": "completed",
                "conclusion": "success",
            }
        ]

        report = summarize_runs(runs, date(2026, 12, 27))

        self.assertEqual(report["status"], "MISSING")

    def test_reports_latest_run_status_and_link(self):
        runs = [
            {
                "id": 12,
                "event": "schedule",
                "created_at": "2026-12-26T23:20:00Z",
                "status": "completed",
                "conclusion": "failure",
                "html_url": "https://github.com/example/repo/actions/runs/12",
            },
            {
                "id": 13,
                "event": "workflow_dispatch",
                "created_at": "2026-12-27T00:10:00Z",
                "status": "completed",
                "conclusion": "success",
                "html_url": "https://github.com/example/repo/actions/runs/13",
            },
        ]

        report = summarize_runs(runs, date(2026, 12, 27))

        self.assertEqual(report["status"], "SUCCESS")
        self.assertIn("#13", report["details"])
        self.assertEqual(report["url"], "https://github.com/example/repo/actions/runs/13")

    def test_reports_failed_and_in_progress_runs(self):
        base_run = {
            "id": 14,
            "event": "schedule",
            "created_at": "2026-12-27T03:17:00Z",
            "html_url": "https://github.com/example/repo/actions/runs/14",
        }

        failed = summarize_runs(
            [{**base_run, "status": "completed", "conclusion": "failure"}],
            date(2026, 12, 27),
        )
        running = summarize_runs(
            [{**base_run, "status": "in_progress", "conclusion": None}],
            date(2026, 12, 27),
        )

        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(running["status"], "IN_PROGRESS")

    def test_ignores_unrelated_run_events(self):
        runs = [
            {
                "id": 15,
                "event": "push",
                "created_at": "2026-12-27T03:17:00Z",
                "status": "completed",
                "conclusion": "success",
            }
        ]

        self.assertEqual(summarize_runs(runs, date(2026, 12, 27))["status"], "MISSING")


if __name__ == "__main__":
    unittest.main()
