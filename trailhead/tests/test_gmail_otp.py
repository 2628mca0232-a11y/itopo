import base64
import sys
import unittest

sys.path.insert(0, "scripts")
from gmail_otp import (
    GmailTokenExpiredError,
    extract_otp_code,
    extract_text_from_payload,
    fetch_trailblazer_otp,
    load_gmail_credentials,
)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


class _FakeExec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class _FakeMessages:
    def __init__(self, items):
        self._items = items

    def list(self, **kwargs):
        return _FakeExec({"messages": [{"id": m["id"]} for m in self._items]})

    def get(self, userId, id, format):
        for m in self._items:
            if m["id"] == id:
                return _FakeExec(m)
        return _FakeExec({})


class _FakeService:
    def __init__(self, items):
        self._msgs = _FakeMessages(items)

    def users(self):
        return self

    def messages(self):
        return self._msgs


class GmailOtpTests(unittest.TestCase):
    def test_extract_otp_from_html_payload(self):
        payload = {
            "mimeType": "multipart/alternative",
            "parts": [
                {
                    "mimeType": "text/html",
                    "body": {"data": _b64("<p>Your Salesforce verification code is <b>482913</b>.</p>")},
                }
            ],
        }
        text = extract_text_from_payload(payload)
        self.assertEqual(extract_otp_code(text), "482913")

    def test_fetch_otp_ignores_stale_messages(self):
        service = _FakeService(
            [
                {
                    "id": "old",
                    "internalDate": str(1700000000 * 1000),
                    "payload": {"mimeType": "text/plain", "body": {"data": _b64("Code: 111111")}},
                },
                {
                    "id": "new",
                    "internalDate": str(1700000500 * 1000),
                    "payload": {"mimeType": "text/plain", "body": {"data": _b64("Your code is 739204")}},
                },
            ]
        )
        code = fetch_trailblazer_otp(
            after_epoch=1700000100,
            timeout_s=10,
            poll_s=1,
            service=service,
            sleep=lambda _: None,
        )
        self.assertEqual(code, "739204")

    def test_missing_token_raises_expired_error(self):
        with self.assertRaises(GmailTokenExpiredError):
            load_gmail_credentials("")


if __name__ == "__main__":
    unittest.main()
