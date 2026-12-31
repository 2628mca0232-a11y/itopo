"""Runtime Gmail API / IMAP reader for Salesforce / Trailhead 6-digit single-use OTP codes."""

from __future__ import annotations

import base64
import email as email_lib
import html
import imaplib
import json
import os
import re
import time
from email.utils import parsedate_to_datetime
from typing import Callable

GMAIL_SCOPES = ["https:" + "//www.googleapis.com/auth/gmail.readonly"]
OTP_QUERY = "from:salesforce OR from:trailhead OR subject:code newer_than:1d"
OTP_PATTERN = re.compile(r"\b(\d{6})\b")


class GmailTokenExpiredError(RuntimeError):
    """Raised when GMAIL_TOKEN_JSON is missing, invalid, or expired (e.g. 7-day Testing mode)."""


def load_gmail_credentials(token_json_raw: str | None = None):
    raw = (token_json_raw if token_json_raw is not None else os.getenv("GMAIL_TOKEN_JSON", "")).strip()
    if not raw:
        raise GmailTokenExpiredError("GMAIL_TOKEN_JSON secret is not set.")

    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GmailTokenExpiredError(f"GMAIL_TOKEN_JSON is not valid JSON: {exc}") from exc

    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_info(info, scopes=GMAIL_SCOPES)
    if not creds.valid:
        if not creds.refresh_token:
            raise GmailTokenExpiredError("GMAIL_TOKEN_JSON has no refresh_token; regenerate token.json.")
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise GmailTokenExpiredError(
                f"Gmail OAuth token refresh failed ({exc}). Regenerate token.json with scripts/get_gmail_token.py."
            ) from exc
        except Exception as exc:
            if "invalid_grant" in str(exc).lower():
                raise GmailTokenExpiredError(
                    "Gmail OAuth token expired (invalid_grant). Regenerate token.json."
                ) from exc
            raise
    return creds


def _decode_b64url(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(text)


def extract_text_from_payload(payload: dict) -> str:
    """Recursively decode plain-text and HTML parts from a Gmail message payload."""
    parts_text: list[str] = []
    mime = (payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data")

    if body_data:
        decoded = _decode_b64url(body_data)
        if "html" in mime:
            decoded = _strip_html(decoded)
        parts_text.append(decoded)

    for part in payload.get("parts") or []:
        nested = extract_text_from_payload(part)
        if nested:
            parts_text.append(nested)

    return "\n".join(parts_text)


def extract_otp_code(text: str) -> str | None:
    """Extract the 6-digit verification code from decoded email content."""
    if not text:
        return None
    contextual = re.search(
        r"(?:verification|single[-\s]?use|security|login|trailblazer|salesforce)?\s*(?:code|otp|pin)[^\d]{0,30}(\d{6})\b",
        text,
        re.I,
    )
    if contextual:
        return contextual.group(1)
    match = OTP_PATTERN.search(text)
    return match.group(1) if match else None


def _fetch_otp_via_imap(
    email_addr: str,
    app_password: str,
    after_epoch: int,
    timeout_s: int,
    poll_s: int,
    *,
    sleep: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.time,
) -> str:
    """Poll Gmail over IMAP SSL using a Google App Password for a 6-digit Trailblazer OTP."""
    cleaned_password = app_password.replace(" ", "")
    keywords = ("salesforce", "trailhead", "trailblazer", "code")
    deadline = now_fn() + timeout_s

    while True:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        try:
            try:
                mail.login(email_addr, cleaned_password)
            except imaplib.IMAP4.error as exc:
                raise GmailTokenExpiredError(f"Gmail IMAP login failed: {exc}") from exc

            mail.select("INBOX", readonly=True)
            status, data = mail.search(None, "ALL")
            if status == "OK" and data and data[0]:
                msg_ids = data[0].split()[-15:]
                for msg_id in reversed(msg_ids):
                    fetch_status, msg_data = mail.fetch(msg_id, "(RFC822)")
                    if fetch_status != "OK" or not msg_data:
                        continue
                    raw_bytes = None
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                            raw_bytes = bytes(item[1])
                            break
                    if not raw_bytes:
                        continue

                    msg = email_lib.message_from_bytes(raw_bytes)
                    date_header = msg.get("Date") or ""
                    if date_header:
                        try:
                            msg_ts = parsedate_to_datetime(date_header).timestamp()
                        except Exception:
                            msg_ts = 0.0
                        if msg_ts < after_epoch - 120:
                            continue

                    sender = (msg.get("From") or "").lower()
                    subject = (msg.get("Subject") or "").lower()
                    if not any(kw in sender or kw in subject for kw in keywords):
                        continue

                    parts_text: list[str] = []
                    if msg.is_multipart():
                        for part in msg.walk():
                            ctype = (part.get_content_type() or "").lower()
                            if ctype not in ("text/plain", "text/html"):
                                continue
                            payload = part.get_payload(decode=True)
                            if not payload:
                                continue
                            charset = part.get_content_charset() or "utf-8"
                            decoded = payload.decode(charset, errors="replace")
                            if ctype == "text/html":
                                decoded = _strip_html(decoded)
                            parts_text.append(decoded)
                    else:
                        ctype = (msg.get_content_type() or "").lower()
                        payload = msg.get_payload(decode=True)
                        if payload:
                            charset = msg.get_content_charset() or "utf-8"
                            decoded = payload.decode(charset, errors="replace")
                            if ctype == "text/html":
                                decoded = _strip_html(decoded)
                            parts_text.append(decoded)

                    code = extract_otp_code("\n".join(parts_text))
                    if code:
                        return code
        finally:
            try:
                mail.logout()
            except Exception:
                pass

        if now_fn() >= deadline:
            raise TimeoutError(
                f"Timed out after {timeout_s}s waiting for a Trailblazer 6-digit OTP email after epoch {after_epoch}."
            )
        sleep(poll_s)


def fetch_trailblazer_otp(
    after_epoch: int,
    timeout_s: int = 90,
    poll_s: int = 5,
    *,
    service=None,
    sleep: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.time,
) -> str:
    """Poll Gmail (IMAP App Password or Gmail API) for a Salesforce/Trailhead 6-digit OTP received at or after after_epoch."""
    if service is None:
        app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
        email_addr = os.getenv("TRAILHEAD_EMAIL", "").strip()
        if app_password and email_addr:
            return _fetch_otp_via_imap(
                email_addr,
                app_password,
                after_epoch,
                timeout_s,
                poll_s,
                sleep=sleep,
                now_fn=now_fn,
            )

        from googleapiclient.discovery import build

        creds = load_gmail_credentials()
        service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    deadline = now_fn() + timeout_s
    while True:
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=OTP_QUERY, maxResults=10)
            .execute()
        )
        for item in resp.get("messages") or []:
            msg_id = item.get("id")
            if not msg_id:
                continue
            msg = (
                service.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )
            internal_ms = int(msg.get("internalDate", "0"))
            if (internal_ms / 1000.0) < after_epoch:
                continue
            body_text = extract_text_from_payload(msg.get("payload") or {})
            snippet = msg.get("snippet") or ""
            code = extract_otp_code(body_text) or extract_otp_code(snippet)
            if code:
                return code

        if now_fn() >= deadline:
            raise TimeoutError(
                f"Timed out after {timeout_s}s waiting for a Trailblazer 6-digit OTP email after epoch {after_epoch}."
            )
        sleep(poll_s)
