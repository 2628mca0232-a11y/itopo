"""Stealth Playwright authentication for takeUforward using Email + Gmail OTP (IMAP primary, Gmail API fallback)."""

import base64
import email
import imaplib
import json
import os
import re
import subprocess
import time
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Optional, Tuple

TUF_POTD_URL = "https://takeuforward.org/potd"
SESSION_STATE_PATH = Path("/tmp/tuf_session.json")
SESSION_ENC_PATH = Path("/tmp/tuf_session.enc")


def _tuf_enc_key() -> str:
    return (
        (os.getenv("GMAIL_APP_PASSWORD") or "").strip()
        or (os.getenv("GMAIL_TOKEN_JSON") or "").strip()
    )


def _restore_encrypted_session() -> None:
    if SESSION_STATE_PATH.exists() or not SESSION_ENC_PATH.exists():
        return
    key = _tuf_enc_key()
    if not key or SESSION_ENC_PATH.stat().st_size == 0:
        return
    try:
        env = dict(os.environ, _TUF_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                "-in", str(SESSION_ENC_PATH),
                "-out", str(SESSION_STATE_PATH),
                "-pass", "env:_TUF_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print(f"[AUTH] Restored encrypted takeUforward session to {SESSION_STATE_PATH}")
    except Exception:
        SESSION_STATE_PATH.unlink(missing_ok=True)


def _save_encrypted_session() -> None:
    if not SESSION_STATE_PATH.exists() or SESSION_STATE_PATH.stat().st_size == 0:
        return
    key = _tuf_enc_key()
    if not key:
        return
    try:
        env = dict(os.environ, _TUF_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(SESSION_STATE_PATH),
                "-out", str(SESSION_ENC_PATH),
                "-pass", "env:_TUF_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print(f"[AUTH] Saved encrypted takeUforward session to {SESSION_ENC_PATH}")
    except Exception as exc:
        print(f"[AUTH] Warning: could not encrypt takeUforward session ({exc})")

CONTEXT_OTP_RE = re.compile(
    r"(?:verification|single[-\s]?use|security|login|sign[-\s]?in|takeuforward|tuf)?\s*"
    r"(?:code|otp|pin)[^\d]{0,40}(\d{4,6})\b",
    re.IGNORECASE,
)
GENERIC_OTP_RE = re.compile(r"\b(\d{6})\b")
SENDER_KEYWORDS = ("takeuforward", "tuf", "striver", "otp", "verification", "login", "code")
GMAIL_QUERY = "(from:takeuforward OR takeuforward OR tuf OR subject:(otp OR verification OR code)) newer_than:1d"


class GmailTokenExpiredError(RuntimeError):
    """Raised when Gmail IMAP or OAuth credentials are missing, invalid, or expired."""


class CaptchaBlockedError(RuntimeError):
    """Raised when an interactive CAPTCHA blocks login."""


def strip_html(raw: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return " ".join(unescape(cleaned).split())


def extract_otp_code(text: str) -> Optional[str]:
    if not text:
        return None
    m = CONTEXT_OTP_RE.search(text)
    if m:
        return m.group(1)
    m = GENERIC_OTP_RE.search(text)
    return m.group(1) if m else None


def _extract_email_body(msg) -> str:
    parts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                decoded = payload.decode(charset, errors="replace")
                parts.append(strip_html(decoded) if ctype == "text/html" else decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            parts.append(strip_html(decoded) if msg.get_content_type() == "text/html" else decoded)
    return "\n".join(parts)


def _poll_imap_once(email_addr: str, app_password: str, after_epoch: float) -> Optional[str]:
    pw = app_password.replace(" ", "")
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        mail.login(email_addr, pw)
    except imaplib.IMAP4.error as exc:
        raise GmailTokenExpiredError(f"Gmail IMAP login failed: {exc}") from exc

    try:
        mail.select("INBOX", readonly=True)
        status, data = mail.search(None, "ALL")
        if status != "OK" or not data or not data[0]:
            return None
        ids = data[0].split()[-15:]
        for msg_id in reversed(ids):
            status, msg_data = mail.fetch(msg_id, "(RFC822)")
            if status != "OK" or not msg_data or not msg_data[0]:
                continue
            raw_bytes = msg_data[0][1]
            if not isinstance(raw_bytes, (bytes, bytearray)):
                continue
            msg = email.message_from_bytes(raw_bytes)
            date_hdr = msg.get("Date")
            if date_hdr:
                try:
                    msg_epoch = parsedate_to_datetime(date_hdr).timestamp()
                    if msg_epoch < after_epoch - 120:
                        continue
                except Exception:
                    pass
            meta = f"{msg.get('From', '')} {msg.get('Subject', '')}".lower()
            if not any(k in meta for k in SENDER_KEYWORDS):
                continue
            body = _extract_email_body(msg)
            code = extract_otp_code(f"{msg.get('Subject', '')}\n{body}")
            if code:
                return code
        return None
    finally:
        try:
            mail.logout()
        except Exception:
            pass


def _decode_gmail_payload(payload: dict) -> str:
    chunks = []
    body = payload.get("body", {})
    if body.get("data"):
        raw = base64.urlsafe_b64decode(body["data"]).decode("utf-8", errors="replace")
        chunks.append(strip_html(raw) if payload.get("mimeType") == "text/html" else raw)
    for part in payload.get("parts", []) or []:
        chunks.append(_decode_gmail_payload(part))
    return "\n".join(c for c in chunks if c)


def _poll_gmail_api_once(token_json: str, after_epoch: float) -> Optional[str]:
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    try:
        info = json.loads(token_json)
    except Exception as exc:
        raise GmailTokenExpiredError(f"GMAIL_TOKEN_JSON is invalid JSON: {exc}") from exc

    if not info.get("refresh_token"):
        raise GmailTokenExpiredError("GMAIL_TOKEN_JSON is missing refresh_token.")

    creds = Credentials.from_authorized_user_info(
        info, scopes=["https://www.googleapis.com/auth/gmail.readonly"]
    )
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise GmailTokenExpiredError(f"GMAIL_TOKEN_JSON refresh failed: {exc}") from exc

    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    res = service.users().messages().list(userId="me", q=GMAIL_QUERY, maxResults=10).execute()
    for item in res.get("messages", []) or []:
        full = service.users().messages().get(userId="me", id=item["id"], format="full").execute()
        internal_ms = int(full.get("internalDate", "0"))
        if internal_ms / 1000.0 < after_epoch - 60:
            continue
        body_text = _decode_gmail_payload(full.get("payload", {}))
        code = extract_otp_code(body_text) or extract_otp_code(full.get("snippet", ""))
        if code:
            return code
    return None


def fetch_tuf_otp(after_epoch: float, timeout_s: int = 120, poll_s: int = 5) -> str:
    email_addr = (os.getenv("TUF_EMAIL") or "aman.data499@gmail.com").strip()
    app_password = (os.getenv("GMAIL_APP_PASSWORD") or "").strip()
    token_json = (os.getenv("GMAIL_TOKEN_JSON") or "").strip()

    if not app_password and not token_json:
        raise GmailTokenExpiredError(
            "Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is configured."
        )

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if app_password:
            code = _poll_imap_once(email_addr, app_password, after_epoch)
        else:
            code = _poll_gmail_api_once(token_json, after_epoch)
        if code:
            return code
        time.sleep(poll_s)

    raise TimeoutError(f"No takeUforward OTP email received within {timeout_s}s.")


def launch_stealth_context(playwright, storage_state=None):
    headless = not bool(os.getenv("DISPLAY"))
    browser = playwright.chromium.launch(
        headless=headless,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    kwargs = {
        "viewport": {"width": 1440, "height": 900},
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
    }
    if storage_state and Path(storage_state).exists():
        kwargs["storage_state"] = str(storage_state)
    context = browser.new_context(**kwargs)
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )

    cookies_env = (os.getenv("TUF_COOKIES") or "").strip()
    if cookies_env and not storage_state:
        try:
            cookies = json.loads(cookies_env)
            if isinstance(cookies, list) and cookies:
                context.add_cookies(cookies)
        except Exception as exc:
            print(f"[AUTH] Ignoring invalid TUF_COOKIES JSON: {exc}")

    return browser, context


def detect_captcha(page) -> bool:
    try:
        body = page.inner_text("body").lower()
    except Exception:
        body = ""
    for marker in ("verify you are human", "complete the captcha", "just a moment"):
        if marker in body:
            return True
    for frame in page.frames:
        url = (frame.url or "").lower()
        if any(k in url for k in ("recaptcha/api2/bframe", "turnstile", "hcaptcha", "challenges.cloudflare")):
            return True
    return False


def is_authenticated(page) -> bool:
    try:
        if page.locator("[class*='LoginRequiredDialog']").count() > 0:
            return False
        if page.locator("button[aria-label^='Streak:']").count() > 0:
            return True
    except Exception:
        pass
    return False


def _fill_otp(page, code: str) -> bool:
    boxes = page.locator("input[maxlength='1']")
    if boxes.count() >= len(code):
        for idx, ch in enumerate(code):
            boxes.nth(idx).fill(ch)
        return True
    for sel in (
        "input[name*='otp' i]",
        "input[placeholder*='otp' i]",
        "input[placeholder*='code' i]",
        "input[inputmode='numeric']",
        "input[type='tel']",
    ):
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.fill(code)
            return True
    return False


def _attempt_email_otp_login(page, email_addr: str) -> bool:
    page.goto(TUF_POTD_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    if is_authenticated(page):
        return True
    if detect_captcha(page):
        raise CaptchaBlockedError("CAPTCHA detected on takeUforward POTD page.")

    for sel in (
        "button:has-text('Log in/Sign up')",
        "a:has-text('Log in/Sign up')",
        "button:has-text('Login')",
        "button:has-text('Sign In')",
        "button:has-text('Log in')",
        "a:has-text('Login')",
        "a:has-text('Sign In')",
    ):
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            txt = (loc.first.inner_text() or "").strip()
            if "google" in txt.lower():
                continue
            loc.first.click(force=True)
            page.wait_for_timeout(2000)
            break

    if page.locator("input[type='email']:visible, input[name*='email' i]:visible").count() == 0:
        if "/potd" in (page.url or ""):
            solve_btn = page.locator("button:has-text('Solve Problem')")
            if solve_btn.count() > 0 and solve_btn.first.is_visible():
                solve_btn.first.click()
                page.wait_for_timeout(3000)
        run_btn = page.locator("button[aria-label='Run Code']")
        if run_btn.count() > 0 and run_btn.first.is_visible():
            run_btn.first.click()
            page.wait_for_timeout(2000)
        dialog_login = page.locator(
            "[role='dialog'] button:has-text('Get started'), [role='dialog'] button:has-text('Log in/Sign up'), "
            "[role='dialog'] button:has-text('Login'), [role='dialog'] button:has-text('Sign in'), "
            "[role='dialog'] a:has-text('Login'), [role='dialog'] a:has-text('Sign In'), "
            "[role='dialog'] a:has-text('Log in'), [role='dialog'] button:has-text('Login'), "
            "[role='dialog'] button:has-text('Sign In'), [role='dialog'] button:has-text('Log in')"
        )
        for i in range(dialog_login.count()):
            el = dialog_login.nth(i)
            if not el.is_visible():
                continue
            txt = (el.inner_text() or "").strip()
            if any(k in txt.lower() for k in ("google", "skip", "close")):
                continue
            el.click(force=True)
            page.wait_for_timeout(2000)
            break

    if page.locator("input[type='email']:visible, input[name*='email' i]:visible").count() == 0:
        for sel in (
            "button:has-text('Continue with Email')",
            "button:has-text('Email')",
            "button:has-text('OTP')",
        ):
            loc = page.locator(sel)
            clicked_email_opt = False
            for i in range(loc.count()):
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                txt = (el.inner_text() or "").strip()
                if "google" in txt.lower():
                    continue
                if txt in ("Continue with Email", "Email", "OTP") or any(
                    k in txt.lower() for k in ("continue with email", "email", "otp")
                ):
                    el.click()
                    page.wait_for_timeout(1500)
                    clicked_email_opt = True
                    break
            if clicked_email_opt:
                break
        change_btn = page.locator("button:has-text('Change')")
        if change_btn.count() > 0 and change_btn.first.is_visible():
            change_btn.first.click()
            page.wait_for_timeout(1500)
        email_input = None
    for sel in (
        "input[type='email']",
        "input[name*='email' i]",
        "input[placeholder*='email' i]",
        "[role='dialog'] input[type='text']",
    ):
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            email_input = loc.first
            break

    if email_input is None:
        btns = []
        btn_loc = page.locator("button:visible, a:visible")
        for i in range(min(btn_loc.count(), 100)):
            try:
                t = (btn_loc.nth(i).inner_text() or "").strip().replace("\n", " ")
                if t and t not in btns:
                    btns.append(t)
            except Exception:
                pass
        placeholders = []
        inp_loc = page.locator("input:visible")
        for i in range(inp_loc.count()):
            try:
                ph = (inp_loc.nth(i).get_attribute("placeholder") or "").strip()
                nm = (inp_loc.nth(i).get_attribute("name") or "").strip()
                tp = (inp_loc.nth(i).get_attribute("type") or "").strip()
                placeholders.append({"type": tp, "name": nm, "placeholder": ph})
            except Exception:
                pass
        print(f"[AUTH] Email input not found. Visible buttons: {btns[:40]}")
        print(f"[AUTH] Visible inputs: {placeholders}")
        return False

    email_input.fill(email_addr)
    request_epoch = time.time()

    clicked = False
    for sel in (
        "button:has-text('Send OTP')",
        "button:has-text('Get OTP')",
        "button:has-text('Continue')",
        "button:has-text('Next')",
        "button[type='submit']",
    ):
        loc = page.locator(sel)
        for i in range(loc.count()):
            el = loc.nth(i)
            if not el.is_visible():
                continue
            txt = (el.inner_text() or "").strip()
            if "google" in txt.lower():
                continue
            el.click()
            clicked = True
            break
        if clicked:
            break
    if not clicked:
        email_input.press("Enter")

    page.wait_for_timeout(3000)
    if detect_captcha(page):
        raise CaptchaBlockedError("CAPTCHA detected after submitting email.")

    print(f"[AUTH] Waiting for takeUforward OTP email for {email_addr}...")
    otp_code = fetch_tuf_otp(after_epoch=request_epoch, timeout_s=120, poll_s=5)
    print(f"[AUTH] OTP received ({len(otp_code)} digits). Entering code...")

    if not _fill_otp(page, otp_code):
        raise RuntimeError("Could not locate OTP input fields on takeUforward login modal.")

    for sel in (
        "button:has-text('Verify')",
        "button:has-text('Submit')",
        "button:has-text('Login')",
        "button:has-text('Continue')",
        "button[type='submit']",
    ):
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click()
            break

    page.wait_for_timeout(5000)
    if not is_authenticated(page):
        page.goto(TUF_POTD_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
    return is_authenticated(page)


def open_authenticated_session(playwright, email_addr: str, prefer_saved: bool = True) -> Tuple:
    if prefer_saved:
        _restore_encrypted_session()
    if prefer_saved and SESSION_STATE_PATH.exists():
        browser, context = launch_stealth_context(playwright, storage_state=SESSION_STATE_PATH)
        page = context.new_page()
        page.goto(TUF_POTD_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        if is_authenticated(page):
            context.storage_state(path=str(SESSION_STATE_PATH))
            _save_encrypted_session()
            print("[AUTH] Reused saved takeUforward session.")
            return browser, context, page
        browser.close()

    browser, context = launch_stealth_context(playwright)
    page = context.new_page()
    for attempt in range(1, 3):
        try:
            if _attempt_email_otp_login(page, email_addr):
                context.storage_state(path=str(SESSION_STATE_PATH))
                _save_encrypted_session()
                print("[AUTH] Authenticated on takeUforward via Email OTP.")
                return browser, context, page
        except (CaptchaBlockedError, GmailTokenExpiredError):
            raise
        except Exception as exc:
            print(f"[AUTH] Login attempt {attempt} failed: {exc}")
            if attempt == 2:
                raise
            page.wait_for_timeout(3000)

    raise RuntimeError("takeUforward Email OTP authentication did not complete.")


def parse_tuf_streak(page) -> int:
    loc = page.locator("button[aria-label^='Streak:']")
    if loc.count() > 0:
        label = loc.first.get_attribute("aria-label") or ""
        m = re.search(r"(\d+)", label)
        if m:
            return int(m.group(1))
    return -1
