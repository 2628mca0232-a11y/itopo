"""Unstop authentication: cookie/session reuse, AES-256-CBC cache, and Gmail OTP login."""

from __future__ import annotations

import email
import imaplib
import json
import os
import re
import subprocess
import time
from datetime import timezone
from pathlib import Path

UNSTOP_CODING_URL = "https://unstop.com/practice/coding"
UNSTOP_LOGIN_URL = "https://unstop.com/auth/login"
SESSION_STATE_PATH = Path("/tmp/unstop_session.json")
SESSION_ENC_PATH = Path("/tmp/unstop_session.enc")

CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class UnstopBlockedError(RuntimeError):
    """Raised when Unstop WAF / 403 / CAPTCHA blocks runner access."""


def _enc_key() -> str:
    return (
        os.getenv("GMAIL_APP_PASSWORD", "").strip()
        or os.getenv("GMAIL_TOKEN_JSON", "").strip()
        or os.getenv("UNSTOP_EMAIL", "").strip()
    )


def restore_encrypted_session() -> bool:
    if SESSION_STATE_PATH.exists() and SESSION_STATE_PATH.stat().st_size > 0:
        return True
    if not SESSION_ENC_PATH.exists() or SESSION_ENC_PATH.stat().st_size == 0:
        return False
    key = _enc_key()
    if not key:
        return False
    try:
        env = dict(os.environ, _UNSTOP_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                "-in", str(SESSION_ENC_PATH),
                "-out", str(SESSION_STATE_PATH),
                "-pass", "env:_UNSTOP_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print("[UNSTOP-AUTH] Restored encrypted session cache.", flush=True)
        return True
    except Exception:
        SESSION_STATE_PATH.unlink(missing_ok=True)
        return False


def save_encrypted_session() -> None:
    if not SESSION_STATE_PATH.exists() or SESSION_STATE_PATH.stat().st_size == 0:
        return
    key = _enc_key()
    if not key:
        return
    try:
        env = dict(os.environ, _UNSTOP_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(SESSION_STATE_PATH),
                "-out", str(SESSION_ENC_PATH),
                "-pass", "env:_UNSTOP_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print("[UNSTOP-AUTH] Saved encrypted session cache.", flush=True)
    except Exception as exc:
        print(f"[UNSTOP-AUTH] Warning: could not encrypt session ({exc})", flush=True)


def parse_cookies_env() -> list[dict]:
    raw = (os.getenv("UNSTOP_COOKIES") or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("cookies"), list):
            return data["cookies"]
        if isinstance(data, list):
            cleaned = []
            for c in data:
                if not isinstance(c, dict) or not c.get("name"):
                    continue
                item = {
                    "name": str(c["name"]),
                    "value": str(c.get("value", "")),
                    "domain": str(c.get("domain", ".unstop.com")),
                    "path": str(c.get("path", "/")),
                }
                if "httpOnly" in c:
                    item["httpOnly"] = bool(c["httpOnly"])
                if "secure" in c:
                    item["secure"] = bool(c["secure"])
                cleaned.append(item)
            return cleaned
    except Exception as exc:
        print(f"[UNSTOP-AUTH] Ignoring invalid UNSTOP_COOKIES JSON: {exc}", flush=True)
    return []


def fetch_unstop_otp_imap(email_addr: str, since_ts: float, timeout_sec: int = 90) -> str:
    app_pwd = (os.getenv("GMAIL_APP_PASSWORD") or "").strip().replace(" ", "")
    if not app_pwd:
        raise RuntimeError("GMAIL_APP_PASSWORD secret is required to read Unstop OTP emails.")

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL("imap.gmail.com") as mail:
                mail.login(email_addr, app_pwd)
                mail.select("INBOX")
                status, data = mail.search(None, '(FROM "unstop")')
                ids = (data[0] or b"").split() if status == "OK" else []
                for msg_id in reversed(ids[-8:]):
                    _, msg_data = mail.fetch(msg_id, "(RFC822)")
                    raw_bytes = msg_data[0][1]
                    msg = email.message_from_bytes(raw_bytes)
                    date_hdr = msg.get("Date")
                    if date_hdr:
                        try:
                            msg_dt = email.utils.parsedate_to_datetime(date_hdr)
                            if msg_dt.tzinfo is None:
                                msg_dt = msg_dt.replace(tzinfo=timezone.utc)
                            if msg_dt.timestamp() < since_ts - 30:
                                continue
                        except Exception:
                            pass
                    body = ""
                    if msg.is_multipart():
                        for part in msg.walk():
                            ctype = part.get_content_type()
                            if ctype in ("text/plain", "text/html"):
                                payload = part.get_payload(decode=True)
                                if payload:
                                    body += payload.decode("utf-8", errors="ignore") + "\n"
                    else:
                        payload = msg.get_payload(decode=True)
                        if payload:
                            body = payload.decode("utf-8", errors="ignore")
                    m = re.search(r"\b(\d{4,6})\b", body)
                    if m:
                        return m.group(1)
        except Exception as exc:
            print(f"[UNSTOP-AUTH] IMAP poll error: {exc}", flush=True)
        time.sleep(5)
    raise TimeoutError("Timed out waiting for Unstop OTP email in Gmail.")


def is_403_or_blocked(page) -> bool:
    try:
        title = (page.title() or "").lower()
        body = (page.inner_text("body") or "").lower()[:1500]
        return (
            "403 forbidden" in title
            or "403 forbidden" in body
            or "access denied" in title
            or "attention required" in title
        )
    except Exception:
        return False


def is_logged_in(page) -> bool:
    try:
        body = (page.inner_text("body") or "").lower()
        if "login" in page.url.lower():
            return False
        login_btn = page.locator("a:has-text('Login'), button:has-text('Login')").count()
        return login_btn == 0 and ("practice" in body or "code conquest" in body or "potd" in body)
    except Exception:
        return False


def open_authenticated_session(playwright, email_addr: str, *, prefer_saved: bool = True):
    if prefer_saved:
        restore_encrypted_session()

    browser = playwright.chromium.launch(
        headless=not bool(os.getenv("DISPLAY")),
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    ctx_kwargs: dict = {
        "user_agent": CHROME_USER_AGENT,
        "viewport": {"width": 1440, "height": 900},
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
        "extra_http_headers": {"Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8"},
    }
    if SESSION_STATE_PATH.exists() and SESSION_STATE_PATH.stat().st_size > 0:
        ctx_kwargs["storage_state"] = str(SESSION_STATE_PATH)

    context = browser.new_context(**ctx_kwargs)
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )

    env_cookies = parse_cookies_env()
    if env_cookies:
        try:
            context.add_cookies(env_cookies)
            print(f"[UNSTOP-AUTH] Loaded {len(env_cookies)} cookie(s) from UNSTOP_COOKIES.", flush=True)
        except Exception as exc:
            print(f"[UNSTOP-AUTH] Could not apply UNSTOP_COOKIES: {exc}", flush=True)

    page = context.new_page()
    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)

    if is_403_or_blocked(page):
        browser.close()
        raise UnstopBlockedError(
            "Unstop returned 403 Forbidden from this runner IP. Provide UNSTOP_COOKIES "
            "or run this workflow on a self-hosted runner."
        )

    if is_logged_in(page):
        context.storage_state(path=str(SESSION_STATE_PATH))
        save_encrypted_session()
        print("[UNSTOP-AUTH] Reused authenticated Unstop session.", flush=True)
        return browser, context, page

    if not email_addr:
        browser.close()
        raise RuntimeError("UNSTOP_EMAIL secret is not configured.")

    print("[UNSTOP-AUTH] Starting Email + OTP login on Unstop...", flush=True)
    page.goto(UNSTOP_LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    if is_403_or_blocked(page):
        browser.close()
        raise UnstopBlockedError("Unstop login page returned 403 Forbidden.")

    email_input = page.locator("input[type='email'], input[name*='email' i], input[placeholder*='email' i]").first
    email_input.wait_for(state="visible", timeout=20000)
    email_input.fill(email_addr)
    page.wait_for_timeout(500)

    otp_sent_at = time.time()
    otp_btn = page.locator("button:has-text('Continue with OTP'), button:has-text('Send OTP'), button:has-text('Continue')").first
    otp_btn.click()
    page.wait_for_timeout(3000)

    otp_code = fetch_unstop_otp_imap(email_addr, since_ts=otp_sent_at)
    otp_inputs = page.locator("input[type='tel'], input[inputmode='numeric'], input[name*='otp' i]")
    count = otp_inputs.count()
    if count >= len(otp_code):
        for idx, digit in enumerate(otp_code):
            otp_inputs.nth(idx).fill(digit)
    elif count >= 1:
        otp_inputs.first.fill(otp_code)
    else:
        browser.close()
        raise RuntimeError("Could not locate Unstop OTP input field(s).")

    verify_btn = page.locator("button:has-text('Verify'), button:has-text('Login'), button:has-text('Submit')").first
    if verify_btn.count():
        verify_btn.click()
    page.wait_for_timeout(5000)

    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    if not is_logged_in(page):
        browser.close()
        raise RuntimeError("Unstop OTP login did not establish an authenticated session.")

    context.storage_state(path=str(SESSION_STATE_PATH))
    save_encrypted_session()
    print("[UNSTOP-AUTH] Logged into Unstop and cached encrypted session.", flush=True)
    return browser, context, page


def parse_unstop_streak(page) -> int:
    try:
        text = page.inner_text("body") or ""
        for pat in (
            r"(\d{1,3})\s*/\s*30\s*(?:days?|potd)",
            r"streak\s*[:\-]?\s*(\d{1,3})",
            r"(\d{1,3})\s*day(?:s)?\s*streak",
        ):
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return -1
