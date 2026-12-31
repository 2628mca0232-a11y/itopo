import sys
import unittest
from datetime import date

sys.path.insert(0, "scripts")
from check_runner import maybe_dispatch_runner_retry, retry_decision, summarize_runs


class CheckRunnerTests(unittest.TestCase):
    def test_missing_run_triggers_dispatch(self):
        today = date(2026, 12, 31)
        self.assertEqual(summarize_runs([], today)["status"], "MISSING")
        self.assertEqual(retry_decision([], today)["status"], "DISPATCH")

    def test_successful_run_skips_retry(self):
        today = date(2026, 12, 31)
        runs = [
            {
                "id": 101,
                "event": "schedule",
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-31T03:20:00Z",
                "html_url": "https:" + "//example.test/101",
            }
        ]
        self.assertEqual(summarize_runs(runs, today)["status"], "SUCCESS")
        self.assertEqual(retry_decision(runs, today)["status"], "SKIPPED_SUCCESS")

    def test_in_progress_run_skips_retry(self):
        today = date(2026, 12, 31)
        runs = [
            {
                "id": 102,
                "event": "schedule",
                "status": "in_progress",
                "conclusion": None,
                "created_at": "2026-12-31T04:00:00Z",
                "html_url": "https:" + "//example.test/102",
            }
        ]
        self.assertEqual(retry_decision(runs, today)["status"], "SKIPPED_IN_PROGRESS")

    def test_daily_retry_cap_blocks_second_dispatch(self):
        today = date(2026, 12, 31)
        runs = [
            {
                "id": 103,
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "failure",
                "created_at": "2026-12-31T06:00:00Z",
                "html_url": "https:" + "//example.test/103",
            }
        ]
        self.assertEqual(retry_decision(runs, today)["status"], "SKIPPED_RETRY_CAP")

    def test_fetch_error_returns_unavailable(self):
        res = maybe_dispatch_runner_retry(None, "HTTP 500", "org/repo", "tok", "main", date(2026, 12, 31))
        self.assertEqual(res["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
