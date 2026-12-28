import json
import sys
import unittest
from datetime import date
from urllib.error import HTTPError
from unittest.mock import MagicMock, patch

sys.path.insert(0, "scripts")
from check_solver_run import (
    maybe_dispatch_solver_retry,
    retry_decision,
    summarize_runs,
)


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

    def test_requests_one_fallback_when_no_run_exists(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False

        with patch("check_solver_run.urllib.request.urlopen", return_value=response) as urlopen:
            result = maybe_dispatch_solver_retry(
                [],
                None,
                "owner/repository",
                "token",
                "main",
                date(2026, 12, 27),
            )

        self.assertEqual(result["status"], "REQUESTED")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertIn("/actions/workflows/gfg-potd.yml/dispatches", request.full_url)
        self.assertEqual(json.loads(request.data), {"ref": "main"})

    def test_dispatches_after_failure_only_if_no_manual_run_already_exists(self):
        failed_schedule = {
            "id": 14,
            "event": "schedule",
            "created_at": "2026-12-27T03:17:00Z",
            "status": "completed",
            "conclusion": "failure",
        }
        self.assertEqual(retry_decision([failed_schedule], date(2026, 12, 27))["status"], "DISPATCH")

        prior_manual_dispatch = {
            **failed_schedule,
            "id": 15,
            "event": "workflow_dispatch",
            "created_at": "2026-12-27T05:00:00Z",
        }
        self.assertEqual(
            retry_decision([failed_schedule, prior_manual_dispatch], date(2026, 12, 27))["status"],
            "SKIPPED_RETRY_CAP",
        )

    def test_does_not_retry_success_or_in_progress_runs(self):
        base_run = {
            "id": 16,
            "event": "schedule",
            "created_at": "2026-12-27T03:17:00Z",
        }

        succeeded = retry_decision(
            [{**base_run, "status": "completed", "conclusion": "success"}],
            date(2026, 12, 27),
        )
        running = retry_decision(
            [{**base_run, "status": "in_progress", "conclusion": None}],
            date(2026, 12, 27),
        )

        self.assertEqual(succeeded["status"], "SKIPPED_SUCCESS")
        self.assertEqual(running["status"], "SKIPPED_IN_PROGRESS")

    def test_does_not_dispatch_when_run_status_cannot_be_read(self):
        result = maybe_dispatch_solver_retry(
            None,
            "GitHub Actions API returned HTTP 403.",
            "owner/repository",
            "token",
            "main",
            date(2026, 12, 27),
        )

        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIn("No fallback was started", result["details"])

    def test_surfaces_dispatch_api_failure(self):
        error = HTTPError(
            "https://api.github.com",
            403,
            "forbidden",
            {},
            None,
        )
        with patch("check_solver_run.urllib.request.urlopen", side_effect=error):
            result = maybe_dispatch_solver_retry(
                [],
                None,
                "owner/repository",
                "token",
                "main",
                date(2026, 12, 27),
            )

        self.assertEqual(result["status"], "FAILED")
        self.assertIn("HTTP 403", result["details"])


if __name__ == "__main__":
    unittest.main()
