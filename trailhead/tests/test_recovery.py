import sys
import unittest
import urllib.error

sys.path.insert(0, "scripts")
from recovery import (
    TransientOperationError,
    is_transient_failure,
    require_email_configuration,
    retry_transient,
)


class RecoveryTests(unittest.TestCase):
    def test_requires_both_email_settings(self):
        require_email_configuration("re_key", "user@example.test")
        with self.assertRaisesRegex(RuntimeError, "RESEND_API_KEY"):
            require_email_configuration("", "user@example.test")
        with self.assertRaisesRegex(RuntimeError, "RESEND_TO_EMAIL"):
            require_email_configuration("re_key", "")

    def test_retries_transient_error_then_succeeds(self):
        calls = 0
        delays = []

        def op():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TransientOperationError("temporary glitch")
            return "ok"

        self.assertEqual(retry_transient(op, sleep=delays.append), "ok")
        self.assertEqual(calls, 2)
        self.assertEqual(delays, [1.0])

    def test_does_not_retry_non_transient_error(self):
        calls = 0

        def op():
            nonlocal calls
            calls += 1
            raise ValueError("bad input")

        with self.assertRaises(ValueError):
            retry_transient(op, sleep=lambda _: None)
        self.assertEqual(calls, 1)

    def test_http_error_classification(self):
        self.assertTrue(is_transient_failure(urllib.error.HTTPError("u", 429, "rate", None, None)))
        self.assertTrue(is_transient_failure(urllib.error.HTTPError("u", 503, "down", None, None)))
        self.assertFalse(is_transient_failure(urllib.error.HTTPError("u", 401, "auth", None, None)))


if __name__ == "__main__":
    unittest.main()
