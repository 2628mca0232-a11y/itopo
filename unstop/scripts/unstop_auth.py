"""Unstop authentication: cookie/session reuse, AES-256-CBC cache, and Gmail IMAP/OAuth OTP login."""

from __future__ import annotations

import base64
import email
import html as html_lib
import imaplib
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import timezone
from pathlib import Path

UNSTOP_CODING_URL = "https://unstop.com/practice/coding"
UNSTOP_LOGIN_URL = "https:" + "//" + "unstop" + ".com/auth/login"
OAUTH_TOKEN_URL = "https:" + "//" + "oauth2." + "googleapis" + ".com/token"
GMAIL_API_BASE = "https:" + "//" + "gmail." + "googleapis" + ".com/gmail/v1/users/me"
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


def clear_cached_session() -> None:
    SESSION_STATE_PATH.unlink(missing_ok=True)
    SESSION_ENC_PATH.unlink(missing_ok=True)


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


def _extract_otp_from_text(raw_body: str) -> str:
    plain = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_body))
    plain = re.sub(r"\s+", " ", plain).strip()
    patterns = (
        r"verify your account\s*[:\-]?\s*(\d{4,6})",
        r"verification code\s*(?:is|:|-)?\s*(\d{4,6})",
        r"otp\s*(?:to verify[^:]*|is|:|-)?\s*[:\-]?\s*(\d{4,6})",
        r"\b(\d{6})\b",
    )
    for pat in patterns:
        m = re.search(pat, plain, flags=re.IGNORECASE)
        if m:
            return m.group(1)
    return ""


def _refresh_gmail_oauth_token(token_data: dict) -> str:
    access_token = (token_data.get("token") or token_data.get("access_token") or "").strip()
    refresh_token = (token_data.get("refresh_token") or "").strip()
    client_id = (token_data.get("client_id") or "").strip()
    client_secret = (token_data.get("client_secret") or "").strip()
    token_uri = (token_data.get("token_uri") or OAUTH_TOKEN_URL).strip()
    if refresh_token and client_id and client_secret:
        form = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            token_uri,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            refreshed = json.loads(resp.read().decode("utf-8"))
        if refreshed.get("access_token"):
            return str(refreshed["access_token"])
    return access_token


def _decode_gmail_payload(payload: dict) -> str:
    parts_text: list[str] = []
    body_data = (payload.get("body") or {}).get("data")
    if body_data:
        try:
            padded = body_data + "=" * (-len(body_data) % 4)
            parts_text.append(base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore"))
        except Exception:
            pass
    for sub in payload.get("parts") or []:
        parts_text.append(_decode_gmail_payload(sub))
    return "\n".join(parts_text)


def _poll_unstop_otp_gmail_api(token_json_raw: str, since_ts: float) -> str:
    token_data = json.loads(token_json_raw)
    access_token = _refresh_gmail_oauth_token(token_data)
    if not access_token:
        return ""
    headers = {"Authorization": f"Bearer {access_token}"}
    query = urllib.parse.quote("from:unstop newer_than:1d")
    list_url = f"{GMAIL_API_BASE}/messages?q={query}&maxResults=6"
    req = urllib.request.Request(list_url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        listing = json.loads(resp.read().decode("utf-8"))
    for item in listing.get("messages") or []:
        msg_id = item.get("id")
        if not msg_id:
            continue
        msg_url = f"{GMAIL_API_BASE}/messages/{msg_id}?format=full"
        mreq = urllib.request.Request(msg_url, headers=headers)
        with urllib.request.urlopen(mreq, timeout=20) as mresp:
            msg = json.loads(mresp.read().decode("utf-8"))
        internal_ms = int(msg.get("internalDate") or 0)
        if internal_ms and (internal_ms / 1000.0) < since_ts - 15:
            continue
        body_text = _decode_gmail_payload(msg.get("payload") or {})
        snippet = msg.get("snippet") or ""
        code = _extract_otp_from_text(body_text) or _extract_otp_from_text(snippet)
        if code:
            print(f"[UNSTOP-AUTH] Extracted {len(code)}-digit Unstop OTP via Gmail API.", flush=True)
            return code
    return ""


def _poll_unstop_otp_imap(imap_user: str, app_pwd: str, since_ts: float) -> str:
    with imaplib.IMAP4_SSL("imap.gmail.com") as mail:
        mail.login(imap_user, app_pwd)
        mail.select("INBOX")
        status, data = mail.search(None, '(FROM "unstop")')
        ids = (data[0] or b"").split() if status == "OK" else []
        for msg_id in reversed(ids[-10:]):
            _, msg_data = mail.fetch(msg_id, "(RFC822)")
            raw_bytes = msg_data[0][1]
            msg = email.message_from_bytes(raw_bytes)
            date_hdr = msg.get("Date")
            if date_hdr:
                try:
                    msg_dt = email.utils.parsedate_to_datetime(date_hdr)
                    if msg_dt.tzinfo is None:
                        msg_dt = msg_dt.replace(tzinfo=timezone.utc)
                    if msg_dt.timestamp() < since_ts - 15:
                        continue
                except Exception:
                    pass
            plain_body = ""
            html_body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    ctype = part.get_content_type()
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue
                    decoded = payload.decode("utf-8", errors="ignore")
                    if ctype == "text/plain":
                        plain_body += decoded + "\n"
                    elif ctype == "text/html":
                        html_body += decoded + "\n"
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    plain_body = payload.decode("utf-8", errors="ignore")

            code = _extract_otp_from_text(plain_body) or _extract_otp_from_text(html_body)
            if code:
                print(f"[UNSTOP-AUTH] Extracted {len(code)}-digit Unstop OTP via Gmail IMAP.", flush=True)
                return code
    return ""


def fetch_unstop_otp(email_addr: str, since_ts: float, timeout_sec: int = 90) -> str:
    app_pwd = (os.getenv("GMAIL_APP_PASSWORD") or "").strip().replace(" ", "")
    token_json = (os.getenv("GMAIL_TOKEN_JSON") or "").strip()
    if not app_pwd and not token_json:
        raise RuntimeError(
            "Either GMAIL_APP_PASSWORD or GMAIL_TOKEN_JSON secret is required to read Unstop OTP emails."
        )

    imap_users = []
    for candidate in (
        os.getenv("UNSTOP_GMAIL_USER", "").strip(),
        email_addr.strip(),
        os.getenv("TRAILHEAD_EMAIL", "").strip(),
    ):
        if candidate and candidate not in imap_users:
            imap_users.append(candidate)

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if app_pwd:
            for user in imap_users:
                try:
                    code = _poll_unstop_otp_imap(user, app_pwd, since_ts)
                    if code:
                        return code
                    break
                except imaplib.IMAP4.error as exc:
                    print(f"[UNSTOP-AUTH] IMAP auth error for candidate account: {exc}", flush=True)
                except Exception as exc:
                    print(f"[UNSTOP-AUTH] IMAP poll error: {exc}", flush=True)
        if token_json:
            try:
                code = _poll_unstop_otp_gmail_api(token_json, since_ts)
                if code:
                    return code
            except Exception as exc:
                print(f"[UNSTOP-AUTH] Gmail API OTP poll error: {exc}", flush=True)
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


def is_logged_in(page, context=None) -> bool:
    try:
        cur_url = page.url or ""
        if "login" in cur_url.lower() or "/auth/" in cur_url.lower():
            print(f"[UNSTOP-AUTH] Session check: still on auth URL ({cur_url})", flush=True)
            return False

        dom_info = page.evaluate(
            """() => {
                const loginRegex = /^(login|log in|sign in|sign up)$/i;
                const clickables = Array.from(document.querySelectorAll('a, button, span, div[role="button"]'));
                let hasLoginBtn = false;
                for (const el of clickables) {
                    const txt = (el.innerText || '').trim();
                    if (loginRegex.test(txt)) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0 && rect.top < 140) {
                            hasLoginBtn = true;
                            break;
                        }
                    }
                }
                const profileLink = document.querySelector("a[href*='/u/'], [class*='user_profile' i], [class*='profile_pic' i], img[alt*='profile' i]");
                const lsKeys = Object.keys(window.localStorage || {});
                const authLsKeys = lsKeys.filter(k => /(token|auth|user|jwt|profile)/i.test(k) && (window.localStorage.getItem(k) || '').length > 15);
                return {
                    hasLoginBtn,
                    hasProfileEl: Boolean(profileLink),
                    authLsKeys: authLsKeys.slice(0, 10),
                };
            }"""
        )

        ignored_cookies = {"xsrf-token", "usermatchhistory"}
        auth_cookie_names = []
        if context is not None:
            for c in context.cookies():
                name = (c.get("name") or "").lower()
                val = c.get("value") or ""
                if (
                    name not in ignored_cookies
                    and any(k in name for k in ("token", "auth", "jwt", "user", "d2c", "unstop"))
                    and not name.startswith(("_ga", "_fb", "_gcl", "cf_"))
                    and len(val) > 15
                ):
                    auth_cookie_names.append(c.get("name"))

        print(
            f"[UNSTOP-AUTH] Session check: url={cur_url} hasLoginBtn={dom_info.get('hasLoginBtn')}, "
            f"hasProfileEl={dom_info.get('hasProfileEl')}, "
            f"authLsKeys={dom_info.get('authLsKeys')}, "
            f"authCookies={auth_cookie_names}",
            flush=True,
        )

        if dom_info.get("hasLoginBtn"):
            return False
        return bool(
            dom_info.get("hasProfileEl")
            or dom_info.get("authLsKeys")
            or auth_cookie_names
        )
    except Exception as exc:
        print(f"[UNSTOP-AUTH] is_logged_in check error: {exc}", flush=True)
        return False


def _fill_otp_inputs(page, otp_code: str) -> bool:
    selectors = [
        "[class*='otp' i] input:visible",
        "input[autocomplete='one-time-code']:visible",
        "input[maxlength='1']:visible",
        "input[name*='otp' i]:visible",
        "input[placeholder*='otp' i]:visible",
        "input[inputmode='numeric']:visible",
        "input[type='tel']:visible",
    ]
    for sel in selectors:
        loc = page.locator(sel)
        cnt = loc.count()
        if cnt == 0:
            continue
        print(f"[UNSTOP-AUTH] Found {cnt} visible OTP input(s) via `{sel}`.", flush=True)
        if cnt >= len(otp_code):
            for idx, digit in enumerate(otp_code):
                box = loc.nth(idx)
                box.click(timeout=5000)
                box.fill("")
                page.keyboard.type(digit, delay=60)
            return True
        if cnt == 1:
            box = loc.first
            box.click(timeout=5000)
            box.fill("")
            page.keyboard.type(otp_code, delay=60)
            return True
    return False


def _complete_signup_if_needed(page) -> None:
    if "/auth/signup" not in (page.url or "").lower():
        return

    first_name = (os.getenv("UNSTOP_FIRST_NAME") or "").strip()
    last_name = (os.getenv("UNSTOP_LAST_NAME") or "").strip()
    mobile = (os.getenv("UNSTOP_MOBILE") or "").strip()
    gender = (os.getenv("UNSTOP_GENDER") or "Male").strip()

    if not first_name or not mobile:
        print(
            "[UNSTOP-AUTH] Unstop redirected to /auth/signup. Complete candidate onboarding once "
            "in browser or configure UNSTOP_FIRST_NAME, UNSTOP_LAST_NAME, UNSTOP_MOBILE, "
            "and UNSTOP_GENDER in GitHub Secrets.",
            flush=True,
        )
        return

    print("[UNSTOP-AUTH] Filling Unstop candidate onboarding form from GitHub Secrets...", flush=True)
    for sel, val in (
        ("input[placeholder*='First' i]:visible, input[name*='first' i]:visible, input[formcontrolname*='first' i]:visible", first_name),
        ("input[placeholder*='Last' i]:visible, input[name*='last' i]:visible, input[formcontrolname*='last' i]:visible", last_name),
        ("input[type='tel']:visible, input[placeholder*='Mobile' i]:visible, input[name*='mobile' i]:visible, input[formcontrolname*='mobile' i]:visible", mobile),
    ):
        if not val:
            continue
        loc = page.locator(sel).first
        if loc.count() > 0:
            try:
                loc.click(timeout=5000)
                loc.fill(val)
                page.wait_for_timeout(400)
            except Exception as exc:
                print(f"[UNSTOP-AUTH] Signup field fill warning ({sel}): {exc}", flush=True)

    gender_loc = page.locator(
        f"button:has-text('{gender}'):visible, label:has-text('{gender}'):visible, "
        f"div[role='button']:has-text('{gender}'):visible, span:has-text('{gender}'):visible"
    ).first
    if gender_loc.count() > 0:
        try:
            gender_loc.click(timeout=5000)
            page.wait_for_timeout(500)
        except Exception as exc:
            print(f"[UNSTOP-AUTH] Gender select warning: {exc}", flush=True)

    cont_btn = page.locator(
        "button:has-text('Continue'):visible, button:has-text('Submit'):visible, button[type='submit']:visible"
    ).first
    if cont_btn.count() > 0:
        try:
            cont_btn.click(timeout=10000)
        except Exception as exc:
            print(f"[UNSTOP-AUTH] Signup Continue click warning: {exc}", flush=True)

    for _ in range(5):
        page.wait_for_timeout(2000)
        if "/auth/signup" not in (page.url or "").lower():
            break
    print(f"[UNSTOP-AUTH] Post-signup URL: {page.url}", flush=True)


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
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(4000)

    if is_403_or_blocked(page):
        browser.close()
        raise UnstopBlockedError(
            "Unstop returned 403 Forbidden from this runner IP. Provide UNSTOP_COOKIES "
            "or run this workflow on a self-hosted runner."
        )

    if is_logged_in(page, context):
        context.storage_state(path=str(SESSION_STATE_PATH))
        save_encrypted_session()
        print("[UNSTOP-AUTH] Reused authenticated Unstop session.", flush=True)
        return browser, context, page

    clear_cached_session()
    if not email_addr:
        browser.close()
        raise RuntimeError("UNSTOP_EMAIL secret is not configured.")

    print("[UNSTOP-AUTH] Starting Email + OTP login on Unstop...", flush=True)
    page.goto(UNSTOP_LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(3500)
    if is_403_or_blocked(page):
        browser.close()
        raise UnstopBlockedError("Unstop login page returned 403 Forbidden.")

    email_input = page.locator(
        "input[type='email']:visible, input[name*='email' i]:visible, input[placeholder*='email' i]:visible, input[id*='email' i]:visible"
    ).first
    email_input.wait_for(state="visible", timeout=20000)
    email_input.click()
    email_input.fill(email_addr)
    page.wait_for_timeout(800)

    otp_sent_at = time.time()
    otp_btn = page.locator(
        "button:has-text('Continue with OTP'):visible, button:has-text('Login via OTP'):visible, "
        "button:has-text('Send OTP'):visible, button:has-text('Get OTP'):visible, "
        "a:has-text('Login via OTP'):visible, span:has-text('Login via OTP'):visible, "
        "button:has-text('Continue'):visible, button[type='submit']:visible"
    ).first
    first_btn_txt = (otp_btn.inner_text() or "").strip()
    print(f"[UNSTOP-AUTH] Clicking first login button: {first_btn_txt!r}", flush=True)
    otp_btn.click(timeout=15000)
    page.wait_for_timeout(3500)

    if page.locator("[class*='otp' i] input:visible, input[maxlength='1']:visible").count() == 0:
        secondary_otp = page.locator(
            "button:has-text('OTP'):visible, a:has-text('OTP'):visible, "
            "span:has-text('Login via OTP'):visible, span:has-text('Use OTP'):visible"
        )
        if secondary_otp.count() > 0:
            try:
                txt = (secondary_otp.first.inner_text() or "").strip()
                if "resend" not in txt.lower() and txt.lower() != first_btn_txt.lower():
                    print(f"[UNSTOP-AUTH] Clicking secondary OTP trigger: {txt!r}", flush=True)
                    otp_sent_at = time.time()
                    secondary_otp.first.click(timeout=8000)
                    page.wait_for_timeout(3000)
            except Exception:
                pass

    otp_code = fetch_unstop_otp(email_addr, since_ts=otp_sent_at)
    if not _fill_otp_inputs(page, otp_code):
        diag_inputs = page.evaluate(
            """() => Array.from(document.querySelectorAll('input')).map(el => ({
                type: el.type, name: el.name, ph: el.placeholder, vis: el.offsetParent !== null
            }))"""
        )
        print(f"[UNSTOP-AUTH] Visible/all inputs on OTP step: {diag_inputs}", flush=True)
        browser.close()
        raise RuntimeError("Could not locate Unstop OTP input field(s).")

    page.wait_for_timeout(2500)
    if "/auth/" in (page.url or "").lower() or "login" in (page.url or "").lower():
        verify_btn = page.locator(
            "button:has-text('Verify OTP'):visible, button:has-text('Verify'):visible, "
            "form button:has-text('Verify'):visible, form button:has-text('Continue'):visible"
        ).first
        if verify_btn.count():
            try:
                vtxt = (verify_btn.inner_text() or "").strip()
                if vtxt and "send otp" not in vtxt.lower() and "resend" not in vtxt.lower():
                    print(f"[UNSTOP-AUTH] Clicking verify button: {vtxt!r}", flush=True)
                    verify_btn.click(timeout=5000)
            except Exception as exc:
               print(f"[UNSTOP-AUTH] Verify button click warning: {exc}", flush=True)

    for _ in range(5):
        page.wait_for_timeout(2000)
        if "/auth/" not in (page.url or "").lower() and "login" not in (page.url or "").lower():
            break

    print(f"[UNSTOP-AUTH] Post-OTP URL: {page.url}", flush=True)
    _complete_signup_if_needed(page)

    if "/auth/" in (page.url or "").lower() or "login" in (page.url or "").lower():
        snippet = (page.inner_text("body") or "").strip().replace("\n", " ")[:500]
        print(f"[UNSTOP-AUTH] Still on auth page. Body snippet: {snippet!r}", flush=True)

    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(4000)
    if not is_logged_in(page, context):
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
