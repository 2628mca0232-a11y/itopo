import sys
import unittest
import urllib.error

sys.path.insert(0, "scripts")
from recovery import extract_code_block, is_transient_failure, retry_transient


class RecoveryTests(unittest.TestCase):
    def test_extracts_last_code_block(self):
        response = "Example:\n```python\nprint('old')\n```\n```python\nprint('new')\n```"
        self.assertEqual(extract_code_block(response), "print('new')")

    def test_returns_plain_code_when_no_block_exists(self):
        self.assertEqual(extract_code_block("  print('plain')  "), "print('plain')")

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
