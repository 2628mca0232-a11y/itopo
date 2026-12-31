"""Shared Playwright stealth browser, passwordless Email + Gmail OTP login, and session reuse."""

from __future__ import annotations

import time
from pathlib import Path

from config import (
    FORBIDDEN_ACCOUNTS,
    SESSION_STATE_PATH,
    TARGET_EMAIL,
    TRAILHEAD_HOME_URL,
    TRAILHEAD_LOGIN_URL,
)
from gmail_otp import fetch_trailblazer_otp


class OnboardingIncompleteError(RuntimeError):
    """Raised when Trailhead redirects to complete-signup ('One last thing.')."""


class WrongAccountError(RuntimeError):
    """Raised when signed into a forbidden or non-target Trailhead account."""


class CaptchaBlockedError(RuntimeError):
    """Raised when CAPTCHA / bot challenge blocks automated login."""


def launch_stealth_context(playwright, *, storage_state: Path | None = None):
    browser = playwright.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    ctx_kwargs: dict = {
        "viewport": {"width": 1440, "height": 900},
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
    }
    if storage_state and storage_state.exists():
        ctx_kwargs["storage_state"] = str(storage_state)

    context = browser.new_context(**ctx_kwargs)
    context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    return browser, context


def detect_captcha(page) -> str:
    for frame in page.frames:
        f_url = (frame.url or "").lower()
        if any(k in f_url for k in ("recaptcha", "turnstile", "hcaptcha", "challenges.cloudflare")):
            return f"CAPTCHA iframe detected ({f_url[:60]})"
    try:
        txt = page.inner_text("body")[:2500].lower()
        if any(m in txt for m in ("verify you are human", "just a moment", "cloudflare", "captcha")):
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


def has_login_button(page) -> bool:
    for sel in ("a:has-text('Log In')", "button:has-text('Log In')", "a:has-text('Sign Up')"):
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
        for marker in ("badges", "points", "trails", "trailmix", "in progress", "favorites", *((TARGET_EMAIL.lower(),) if TARGET_EMAIL else ()))
    )


def _fill_otp_inputs(page, code: str) -> None:
    single_selectors = (
        "input[name*='code' i]",
        "input[id*='code' i]",
        "input[autocomplete='one-time-code']",
        "input[inputmode='numeric']",
        "input[type='tel']",
        "input[type='text']",
    )
    boxes = page.locator("input[maxlength='1']")
    if boxes.count() >= 6:
        for idx, digit in enumerate(code[:6]):
            boxes.nth(idx).fill(digit, timeout=5000)
        return

    for sel in single_selectors:
        locs = page.locator(sel)
        for i in range(min(locs.count(), 6)):
            loc = locs.nth(i)
            if loc.is_visible():
                loc.click(timeout=5000)
                loc.fill(code, timeout=8000)
                return
    raise RuntimeError("Could not locate 6-digit OTP input field on Trailhead login page.")


def _attempt_email_otp_login(page, email: str) -> None:
    page.goto(TRAILHEAD_LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)
    check_onboarding_wall(page)

    cap = detect_captcha(page)
    if cap:
        raise CaptchaBlockedError(cap)

    if is_authenticated_session(page):
        return

    for sel in (
        "button:has-text('Email')",
        "a:has-text('Email')",
        "button:has-text('Continue with Email')",
        "button:has-text('Log in with Email')",
    ):
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            loc.click(timeout=8000)
            page.wait_for_timeout(2500)
            break

    cap = detect_captcha(page)
    if cap:
        raise CaptchaBlockedError(cap)

    email_loc = None
    for sel in (
        "input[type='email']",
        "input[name*='email' i]",
        "input[placeholder*='email' i]",
        "input[autocomplete='email']",
        "input[type='text']",
    ):
        locs = page.locator(sel)
        for i in range(min(locs.count(), 6)):
            cand = locs.nth(i)
            if cand.is_visible():
                email_loc = cand
                break
        if email_loc:
            break

    if not email_loc:
        raise RuntimeError("Trailhead Email input field not found.")

    email_loc.click(timeout=5000)
    email_loc.fill(email, timeout=8000)
    page.wait_for_timeout(500)

    request_epoch = int(time.time())
    clicked = False
    for sel in (
        "button:has-text('Continue')",
        "button:has-text('Send Code')",
        "button:has-text('Next')",
        "button[type='submit']",
    ):
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            loc.click(timeout=8000)
            clicked = True
            break
    if not clicked:
        email_loc.press("Enter")

    page.wait_for_timeout(3000)
    cap = detect_captcha(page)
    if cap:
        raise CaptchaBlockedError(cap)

    otp_code = fetch_trailblazer_otp(after_epoch=request_epoch, timeout_s=90, poll_s=5)
    _fill_otp_inputs(page, otp_code)
    page.wait_for_timeout(600)

    submitted = False
    for sel in (
        "button:has-text('Verify')",
        "button:has-text('Continue')",
        "button:has-text('Log In')",
        "button[type='submit']",
    ):
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            loc.click(timeout=8000)
            submitted = True
            break
    if not submitted:
        page.keyboard.press("Enter")

    page.wait_for_timeout(7000)
    check_onboarding_wall(page)
    if not is_authenticated_session(page):
        page.goto(TRAILHEAD_HOME_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        check_onboarding_wall(page)

    if not is_authenticated_session(page):
        cap = detect_captcha(page)
        if cap:
            raise CaptchaBlockedError(cap)
        raise RuntimeError("Trailhead OTP sign-in did not produce an authenticated session.")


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
            print(f"[AUTH] Authenticated and saved session state to {SESSION_STATE_PATH}", flush=True)
            return
        except (CaptchaBlockedError, OnboardingIncompleteError, WrongAccountError):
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
    if prefer_saved_session and SESSION_STATE_PATH.exists():
        browser, context = launch_stealth_context(playwright, storage_state=SESSION_STATE_PATH)
        page = context.new_page()
        try:
            page.goto(TRAILHEAD_HOME_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)
            if is_authenticated_session(page):
                print("[AUTH] Reused saved session state without requesting a new OTP.", flush=True)
                return browser, context, page
        except (OnboardingIncompleteError, WrongAccountError):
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
