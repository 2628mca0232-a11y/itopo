import sys
import unittest
import urllib.error

sys.path.insert(0, "scripts")
from recovery import (
    extract_code_block,
    is_transient_failure,
    parse_live_metrics,
    require_email_configuration,
    retry_transient,
    sanitize_env_for_tests,
    validate_solution_code,
    validate_test_code,
)


class RecoveryTests(unittest.TestCase):
    def test_extracts_last_code_block(self):
        response = "Example:\n```python\nprint('old')\n```\n```python\nprint('new')\n```"
        self.assertEqual(extract_code_block(response), "print('new')")

    def test_returns_plain_code_when_no_block_exists(self):
        self.assertEqual(extract_code_block("  print('plain')  "), "print('plain')")

    def test_validates_solution_class_and_starter_method(self):
        source = "class Solution:\n    def solve(self, value):\n        return value\n"

        self.assertIsNone(validate_solution_code(source, "solve"))
        self.assertIn("class Solution", validate_solution_code("def solve(): pass", "solve"))
        self.assertIn("starter method", validate_solution_code(source, "missing"))
        self.assertIn("syntax", validate_solution_code("class Solution\n", "solve"))

    def test_validates_test_code_blocks_unsafe_imports_and_calls(self):
        safe_test = "import sys\nsys.path.insert(0, '.')\nfrom solutions.day_6 import Solution\nassert Solution().minSubsets([1]) == 1\n"
        self.assertIsNone(validate_test_code(safe_test))
        self.assertIn("disallowed import", validate_test_code("import os\nprint(os.environ)\n"))
        self.assertIn("disallowed import", validate_test_code("from subprocess import run\n"))
        self.assertIn("disallowed call", validate_test_code("eval('1+1')\n"))
        self.assertIn("syntax", validate_test_code("def broken(:\n"))

    def test_sanitizes_sensitive_env_vars_for_tests(self):
        raw_env = {
            "PATH": "/usr/bin",
            "PYTHONPATH": ".",
            "GFG_EMAIL": "a@b.com",
            "GFG_PASSWORD": "secret",
            "GFG_COOKIES": "[]",
            "LLM_API_KEY": "sk-123",
            "RESEND_API_KEY": "re_123",
            "GITHUB_TOKEN": "ghp_123",
            "CUSTOM_SECRET": "xyz",
        }
        cleaned = sanitize_env_for_tests(raw_env)
        self.assertEqual(cleaned, {"PATH": "/usr/bin", "PYTHONPATH": "."})

    def test_parse_live_metrics_ignores_promotional_days_text(self):
        body = (
            "7 Days refund policy on courses\n"
            "Current Streak 6 Days\n"
            "2 days to go for bonus\n"
            "17 Geekbits\n"
        )
        self.assertEqual(parse_live_metrics(body), (6, 17, 2))

    def test_requires_both_email_settings(self):
        require_email_configuration("api-key", "recipient@example.test")
        with self.assertRaisesRegex(RuntimeError, "RESEND_API_KEY"):
            require_email_configuration("", "recipient@example.test")
        with self.assertRaisesRegex(RuntimeError, "RESEND_TO_EMAIL"):
            require_email_configuration("api-key", "")

    def test_retries_transient_failure_then_succeeds(self):
        calls = 0
        delays = []

        def operation():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("request timed out")
            return "ok"

        result = retry_transient(operation, sleep=delays.append)

        self.assertEqual(result, "ok")
        self.assertEqual(calls, 2)
        self.assertEqual(delays, [1.0])

    def test_does_not_retry_non_transient_failure(self):
        calls = 0

        def operation():
            nonlocal calls
            calls += 1
            raise ValueError("invalid credentials")

        with self.assertRaisesRegex(ValueError, "invalid credentials"):
            retry_transient(operation, sleep=lambda _: None)

        self.assertEqual(calls, 1)

    def test_stops_after_bounded_transient_retries(self):
        calls = 0

        def operation():
            nonlocal calls
            calls += 1
            raise TimeoutError("request timed out")

        with self.assertRaises(TimeoutError):
            retry_transient(operation, attempts=3, sleep=lambda _: None)

        self.assertEqual(calls, 3)

    def test_retries_service_errors_but_not_authentication_errors(self):
        service_error = urllib.error.HTTPError("url", 503, "unavailable", None, None)
        auth_error = urllib.error.HTTPError("url", 401, "unauthorized", None, None)

        self.assertTrue(is_transient_failure(service_error))
        self.assertFalse(is_transient_failure(auth_error))


if __name__ == "__main__":
    unittest.main()
