"""Shared Playwright stealth browser, passwordless Email + Gmail OTP login, and session reuse."""

from __future__ import annotations

import os
import random
import subprocess
import time
from pathlib import Path

from config import (
    FORBIDDEN_ACCOUNTS,
    SESSION_STATE_PATH,
    TARGET_EMAIL,
    TRAILHEAD_HOME_URL,
    TRAILHEAD_LOGIN_URL,
)
from gmail_otp import GmailTokenExpiredError, fetch_trailblazer_otp


class OnboardingIncompleteError(RuntimeError):
    """Raised when Trailhead redirects to complete-signup ('One last thing.')."""


class WrongAccountError(RuntimeError):
    """Raised when signed into a forbidden or non-target Trailhead account."""


class CaptchaBlockedError(RuntimeError):
    """Raised when CAPTCHA / bot challenge blocks automated login."""

SESSION_ENC_PATH = Path("/tmp/trailhead_session.enc")


def _session_enc_key() -> str:
    return (
        os.getenv("GMAIL_APP_PASSWORD", "").strip()
        or os.getenv("GMAIL_TOKEN_JSON", "").strip()
    )


def _restore_encrypted_session() -> None:
    if SESSION_STATE_PATH.exists() or not SESSION_ENC_PATH.exists():
        return
    key = _session_enc_key()
    if not key or SESSION_ENC_PATH.stat().st_size == 0:
        return
    try:
        env = dict(os.environ, _TH_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                "-in", str(SESSION_ENC_PATH),
                "-out", str(SESSION_STATE_PATH),
                "-pass", "env:_TH_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print(f"[AUTH] Restored encrypted session cache to {SESSION_STATE_PATH}", flush=True)
    except Exception:
        SESSION_STATE_PATH.unlink(missing_ok=True)


def _save_encrypted_session() -> None:
    if not SESSION_STATE_PATH.exists() or SESSION_STATE_PATH.stat().st_size == 0:
        return
    key = _session_enc_key()
    if not key:
        return
    try:
        env = dict(os.environ, _TH_SESS_KEY=key)
        subprocess.run(
            [
                "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                "-in", str(SESSION_STATE_PATH),
                "-out", str(SESSION_ENC_PATH),
                "-pass", "env:_TH_SESS_KEY",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        print(f"[AUTH] Saved encrypted session cache to {SESSION_ENC_PATH}", flush=True)
    except Exception as exc:
        print(f"[AUTH] Warning: could not encrypt session cache ({exc})", flush=True)


CHROME_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _human_pause(page, min_ms: int = 350, max_ms: int = 900) -> None:
    page.wait_for_timeout(random.randint(min_ms, max_ms))


def launch_stealth_context(playwright, *, storage_state: Path | None = None):
    browser = playwright.chromium.launch(
        headless=not bool(os.getenv("DISPLAY")),
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    ctx_kwargs: dict = {
        "user_agent": CHROME_USER_AGENT,
        "viewport": {"width": 1440, "height": 900},
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
        "extra_http_headers": {
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        },
    }
    if storage_state and storage_state.exists():
        ctx_kwargs["storage_state"] = str(storage_state)

    context = browser.new_context(**ctx_kwargs)
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        "Object.defineProperty(navigator, 'languages', {get: () => ['en-IN', 'en-US', 'en']});"
    )
    return browser, context


def detect_captcha(page) -> str:
    for frame in page.frames:
        f_url = (frame.url or "").lower()
        is_recaptcha_bframe = "recaptcha" in f_url and "bframe" in f_url
        is_other_captcha = any(k in f_url for k in ("turnstile", "hcaptcha", "challenges.cloudflare"))
        if not (is_recaptcha_bframe or is_other_captcha):
            continue
        try:
            el = frame.frame_element()
            if not el:
                continue
            truly_blocking = el.evaluate(
                """(iframe) => {
                  const r = iframe.getBoundingClientRect();
                  if (!r || r.width < 120 || r.height < 120) return false;
                  if (r.right <= 0 || r.bottom <= 0 || r.left >= window.innerWidth || r.top >= window.innerHeight) return false;
                  let cur = iframe;
                  while (cur && cur.nodeType === 1) {
                    const st = window.getComputedStyle(cur);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.pointerEvents === 'none') return false;
                    if (parseFloat(st.opacity || '1') <= 0.1) return false;
                    cur = cur.parentElement;
                  }
                  const cx = Math.min(window.innerWidth - 1, Math.max(0, r.left + r.width / 2));
                  const cy = Math.min(window.innerHeight - 1, Math.max(0, r.top + r.height / 2));
                  const topEl = document.elementFromPoint(cx, cy);
                  if (!topEl) return true;
                  return topEl === iframe || iframe.contains(topEl) || (iframe.parentElement && iframe.parentElement.contains(topEl));
                }"""
            )
            if truly_blocking:
                label = "Visible reCAPTCHA challenge detected" if is_recaptcha_bframe else "Visible CAPTCHA challenge detected"
                return f"{label} ({f_url[:60]})"
        except Exception:
            pass
    try:
        txt = page.inner_text("body")[:2500].lower()
        if any(m in txt for m in ("verify you are human", "just a moment", "complete the captcha")):
            return "Human verification / CAPTCHA detected"
    except Exception:
        pass
    return ""


def check_onboarding_wall(page) -> None:
    url_low = (page.url or "").lower()
    if "complete-signup" in url_low:
        raise OnboardingIncompleteError(f"Trailhead redirected to onboarding wall: {page.url}")
    try:
        body_head = page.inner_text("body")[:1200].lower()
        if "one last thing." in body_head and "complete" in body_head:
            raise OnboardingIncompleteError("Trailhead onboarding screen ('One last thing.') detected.")
    except OnboardingIncompleteError:
        raise
    except Exception:
        pass


def check_account_safety(page) -> None:
    try:
        body_low = page.inner_text("body")[:3000].lower()
    except Exception:
        return
    for forbidden in FORBIDDEN_ACCOUNTS:
        if forbidden.lower() in body_low:
            raise WrongAccountError(f"Forbidden account marker detected: {forbidden}")


def dismiss_personalize_modal(page) -> None:
    for sel in (
        "button[aria-label='Close']",
        "button:has-text('Skip')",
        "button:has-text('Maybe Later')",
        "button[title='Close']",
    ):
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=3000)
                page.wait_for_timeout(500)
                return
        except Exception:
            continue


def has_login_button(page) -> bool:
    for sel in (
        "button:has-text('Login to Trailhead')",
        "a:has-text('Login to Trailhead')",
        "a:has-text('Log In')",
        "button:has-text('Log In')",
        "a:has-text('Sign Up')",
    ):
        try:
            locs = page.locator(sel)
            for i in range(min(locs.count(), 4)):
                if locs.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False


def is_authenticated_session(page) -> bool:
    check_onboarding_wall(page)
    check_account_safety(page)
    if detect_captcha(page):
        return False
    url_low = (page.url or "").lower()
    if "/login" in url_low or "tbid.digital.salesforce.com" in url_low:
        return False
    if has_login_button(page):
        return False
    try:
        body_low = page.inner_text("body")[:3500].lower()
    except Exception:
        return False
    return any(
        marker in body_low
        for marker in (
            "badges",
            "points",
            "trails",
            "trailmix",
            "in progress",
            "favorites",
            *((TARGET_EMAIL.lower(),) if TARGET_EMAIL else ()),
        )
    )


def _find_visible_across_frames(page, selectors: tuple[str, ...]):
    for target in (page, *page.frames):
        for sel in selectors:
            try:
                locs = target.locator(sel)
                for i in range(min(locs.count(), 6)):
                    cand = locs.nth(i)
                    if cand.is_visible():
                        return cand
            except Exception:
                continue
    return None


def _click_first_visible(page, selectors: tuple[str, ...], *, wait_ms: int = 2500) -> bool:
    loc = _find_visible_across_frames(page, selectors)
    if loc is not None:
        loc.click(timeout=10000)
        page.wait_for_timeout(wait_ms)
        return True
    return False


def _fill_otp_inputs(page, code: str) -> None:
    single_selectors = (
        "input[name*='code' i]",
        "input[id*='code' i]",
        "input[autocomplete='one-time-code']",
        "input[inputmode='numeric']",
        "input[type='tel']",
        "input[type='text']",
    )
    for target in (page, *page.frames):
        try:
            boxes = target.locator("input[maxlength='1']")
            if boxes.count() >= 6:
                for idx, digit in enumerate(code[:6]):
                    boxes.nth(idx).fill(digit, timeout=5000)
                    _human_pause(page, 60, 140)
                return
        except Exception:
            continue

    loc = _find_visible_across_frames(page, single_selectors)
    if loc is not None:
        loc.click(timeout=5000)
        loc.fill("", timeout=5000)
        loc.type(code, delay=random.randint(60, 130), timeout=10000)
        return
    raise RuntimeError("Could not locate 6-digit OTP input field on Trailhead login page.")


def _attempt_email_otp_login(page, email: str) -> None:
    page.goto(TRAILHEAD_LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    check_onboarding_wall(page)

    cap = detect_captcha(page)
    if cap:
        raise CaptchaBlockedError(cap)

    if is_authenticated_session(page):
        dismiss_personalize_modal(page)
        return

    if _click_first_visible(
        page,
        (
            "button:has-text('Login to Trailhead')",
            "a:has-text('Login to Trailhead')",
            "button:has-text('Log In')",
            "a:has-text('Log In')",
        ),
        wait_ms=4500,
    ):
        print(f"[AUTH] Clicked Trailhead login entry button; URL={page.url}", flush=True)

    check_onboarding_wall(page)

    email_btn_selectors = (
        "button:has-text('Email')",
        "a:has-text('Email')",
        "button:has-text('Continue with Email')",
        "button:has-text('Log in with Email')",
        "button:has-text('Sign in with Email')",
        "a:has-text('Sign in with Email')",
        "[data-se='email-button']",
    )
    email_input_selectors = (
        "input[name='identifier']",
        "input[autocomplete='username']",
        "input[type='email']",
        "input[name*='email' i]",
        "input[id*='email' i]",
        "input[placeholder*='email' i]",
        "input[autocomplete='email']",
        "input[aria-label*='email' i]",
        "input[type='text']",
        "input:not([type='hidden']):not([type='checkbox']):not([type='radio']):not([type='submit']):not([type='button']):not([type='password'])",
    )

    email_loc = None
    deadline = time.time() + 15
    while time.time() < deadline:
        email_loc = _find_visible_across_frames(page, email_input_selectors)
        if email_loc is not None:
            break
        if _click_first_visible(page, email_btn_selectors, wait_ms=2500):
            print(f"[AUTH] Clicked Email login option; URL={page.url}", flush=True)
            email_loc = _find_visible_across_frames(page, email_input_selectors)
            if email_loc is not None:
                break
        page.wait_for_timeout(1000)

    if email_loc is None:
        cap = detect_captcha(page)
        if cap:
            raise CaptchaBlockedError(cap)
        print(f"[AUTH] Debug URL when email field missing: {page.url}", flush=True)
        try:
            _dbg_btns = page.eval_on_selector_all("button, a, input", "els => els.filter(e => e.offsetParent).slice(0, 20).map(e => ({tag: e.tagName, type: e.type || '', name: e.name || '', id: e.id || '', text: (e.innerText || e.value || '').trim().slice(0, 40)}))")
            print(f"[AUTH] Debug title={page.title()!r} body={page.inner_text('body')[:400]!r} controls={_dbg_btns}", flush=True)
        except Exception as _dbg_exc:
            print(f"[AUTH] Debug inspect failed: {_dbg_exc}", flush=True)
        raise RuntimeError(f"Trailhead Email input field not found (URL: {page.url}).")

    email_loc.click(timeout=5000)
    _human_pause(page, 250, 550)
    email_loc.fill("", timeout=5000)
    email_loc.type(email, delay=random.randint(45, 95), timeout=15000)
    _human_pause(page, 450, 950)
    

    request_epoch = int(time.time())
    clicked = _click_first_visible(
        page,
        (
            "button:has-text('Continue')",
            "button:has-text('Send Code')",
            "button:has-text('Next')",
            "button[type='submit']",
            "input[type='submit']",
        ),
        wait_ms=3000,
    )
    if not clicked:
        email_loc.press("Enter")
        page.wait_for_timeout(3000)

    cap = detect_captcha(page)
    if cap:
        raise CaptchaBlockedError(cap)

    otp_input_selectors = (
        "input[maxlength='1']",
        "input[name*='code' i]",
        "input[id*='code' i]",
        "input[autocomplete='one-time-code']",
        "input[inputmode='numeric']",
    )
    if _find_visible_across_frames(page, otp_input_selectors) is None:
        if _click_first_visible(
            page,
            (
                "button:has-text('Send me an email')",
                "button:has-text('Send Code')",
                "a:has-text('Select')",
            ),
            wait_ms=2500,
        ):
            print(f"[AUTH] Clicked Okta email authenticator step; URL={page.url}", flush=True)

    otp_code = fetch_trailblazer_otp(after_epoch=request_epoch, timeout_s=90, poll_s=5)
    _fill_otp_inputs(page, otp_code)
    _human_pause(page, 450, 950)

    submitted = _click_first_visible(
        page,
        (
            "button:has-text('Verify')",
            "button:has-text('Continue')",
            "button:has-text('Log In')",
            "button[type='submit']",
            "input[type='submit']",
        ),
        wait_ms=7000,
    )
    if not submitted:
        page.keyboard.press("Enter")
        page.wait_for_timeout(7000)

    dismiss_personalize_modal(page)
    check_onboarding_wall(page)
    if not is_authenticated_session(page):
        page.goto(TRAILHEAD_HOME_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        dismiss_personalize_modal(page)
        check_onboarding_wall(page)

    if not is_authenticated_session(page):
        cap = detect_captcha(page)
        if cap:
            raise CaptchaBlockedError(cap)
        raise RuntimeError(f"Trailhead OTP sign-in did not produce an authenticated session (URL: {page.url}).")


def login_with_retry(page, context, email: str, max_attempts: int = 2) -> None:
    if not email.strip():
        raise WrongAccountError("TRAILHEAD_EMAIL secret is not set.")
    if TARGET_EMAIL and email.strip().lower() != TARGET_EMAIL.lower():
        raise WrongAccountError("TRAILHEAD_EMAIL does not match configured TARGET_EMAIL.")

    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            _attempt_email_otp_login(page, email)
            context.storage_state(path=str(SESSION_STATE_PATH))
            _save_encrypted_session()
            print(f"[AUTH] Authenticated and saved session state to {SESSION_STATE_PATH}", flush=True)
            return
        except (CaptchaBlockedError, OnboardingIncompleteError, WrongAccountError, GmailTokenExpiredError):
            raise
        except Exception as exc:
            last_err = exc
            print(f"[AUTH] Login attempt {attempt}/{max_attempts} failed: {exc}", flush=True)
            if attempt < max_attempts:
                page.wait_for_timeout(3000)

    if last_err:
        raise last_err


def open_authenticated_session(playwright, email: str, *, prefer_saved_session: bool = True):
    """Return (browser, context, page), reusing /tmp/trailhead_session.json when valid."""
    if prefer_saved_session:
        _restore_encrypted_session()
    if prefer_saved_session and SESSION_STATE_PATH.exists():
        browser, context = launch_stealth_context(playwright, storage_state=SESSION_STATE_PATH)
        page = context.new_page()
        try:
            page.goto(TRAILHEAD_HOME_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)
            dismiss_personalize_modal(page)
            if is_authenticated_session(page):
                context.storage_state(path=str(SESSION_STATE_PATH))
                _save_encrypted_session()
                print("[AUTH] Reused saved session state without requesting a new OTP.", flush=True)
                return browser, context, page
        except (OnboardingIncompleteError, WrongAccountError, GmailTokenExpiredError):
            browser.close()
            raise
        except Exception as exc:
            print(f"[AUTH] Saved session expired/unusable ({exc}); falling back to fresh OTP login.", flush=True)
        browser.close()

    browser, context = launch_stealth_context(playwright)
    page = context.new_page()
    try:
        login_with_retry(page, context, email, max_attempts=2)
        return browser, context, page
    except Exception:
        browser.close()
        raise
