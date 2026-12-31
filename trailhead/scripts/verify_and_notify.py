"""Independent Trailhead verification (reusing /tmp/trailhead_session.json) and Resend alerts."""

from __future__ import annotations

import html
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import (
    BEFORE_TRACKER_PATH,
    DAILY_MIN_UNITS,
    DAILY_TARGET_UNITS,
    END_DATE,
    IST,
    RUNNER_LOG_PATH,
    SESSION_STATE_PATH,
    TARGET_EMAIL,
    TRACKER_PATH,
    UTC,
    active_quests,
)
from gmail_otp import GmailTokenExpiredError
from recovery import send_resend_email
from trailhead_auth import (
    CaptchaBlockedError,
    OnboardingIncompleteError,
    WrongAccountError,
    open_authenticated_session,
)


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def extract_runner_diagnostics(log_path: Path = RUNNER_LOG_PATH) -> str:
    if not log_path.exists():
        return ""
    lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    markers = ("[ERROR]", "[AUTH]", "[PACE]", "ONBOARDING_INCOMPLETE", "GMAIL_TOKEN_EXPIRED", "Traceback", "TimeoutError")
    picked = [ln for ln in lines if any(m.lower() in ln.lower() for m in markers)]
    return "\n".join((picked or lines)[-5:])[:700]


def verify_session_live(email: str) -> tuple[str, str]:
    """Verify authenticated Trailhead session, reusing /tmp/trailhead_session.json when present."""
    if not SESSION_STATE_PATH.exists() and not (
        os.getenv("GMAIL_APP_PASSWORD", "").strip() or os.getenv("GMAIL_TOKEN_JSON", "").strip()
    ):
        return "GMAIL TOKEN EXPIRED", "Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set."
    with sync_playwright() as p:
        browser = None
        try:
            browser, _, _ = open_authenticated_session(p, email, prefer_saved_session=True)
            return "OK", "Trailhead session verified."
        except OnboardingIncompleteError as exc:
            return "ONBOARDING_INCOMPLETE", str(exc)
        except GmailTokenExpiredError as exc:
            return "GMAIL TOKEN EXPIRED", str(exc)
        except (CaptchaBlockedError, WrongAccountError) as exc:
            return "UNVERIFIED", str(exc)
        except Exception as exc:
            return "UNVERIFIED", f"{type(exc).__name__}: {exc}"
        finally:
            if browser is not None:
                browser.close()


def compute_verdict(
    auth_status: str,
    auth_note: str,
    before: dict,
    after: dict,
    today_ist: str,
    min_units: int,
    target_units: int,
) -> tuple[str, str]:
    if auth_status in {"ONBOARDING_INCOMPLETE", "GMAIL TOKEN EXPIRED", "UNVERIFIED"}:
        return auth_status, auth_note

    if after.get("last_status") == "ONBOARDING_INCOMPLETE":
        return "ONBOARDING_INCOMPLETE", after.get("last_error", "Trailhead onboarding incomplete.")
    if after.get("last_status") == "GMAIL_TOKEN_EXPIRED":
        return "GMAIL TOKEN EXPIRED", after.get("last_error", "Regenerate token.json with scripts/get_gmail_token.py.")

    units_today = int(after.get("units_completed_today", 0)) if after.get("last_run_date") == today_ist else 0
    before_units = int(before.get("units_completed_today", 0)) if before.get("last_run_date") == today_ist else 0
    delta = units_today - before_units

    if units_today >= target_units:
        return "TARGET MET", f"{units_today} units completed today (+{max(0, delta)} this run; target {target_units})."
    if units_today >= min_units:
        return "TARGET MET", f"{units_today} units completed today (met daily minimum {min_units}; target {target_units})."
    return "BELOW MIN", f"Only {units_today} units completed today (daily minimum is {min_units}, target {target_units})."


def main() -> None:
    now_ist = datetime.now(IST)
    today_ist = now_ist.date()
    now_utc = datetime.now(UTC)

    if today_ist > END_DATE:
        print(f"Past {END_DATE.isoformat()}; skipping verification and email.", flush=True)
        return

    email = os.getenv("TRAILHEAD_EMAIL", TARGET_EMAIL).strip()
    min_units = int(os.getenv("MIN_UNITS", str(DAILY_MIN_UNITS)))
    target_units = int(os.getenv("TARGET_UNITS", str(DAILY_TARGET_UNITS)))
    run_mode = os.getenv("RUN_MODE", "DAILY BATCH").strip().upper()
    run_url = os.getenv("RUN_URL", "").strip()
    runner_status = os.getenv("RUNNER_STATUS", "").strip().upper()
    runner_details = os.getenv("RUNNER_DETAILS", "").strip()
    retry_status = os.getenv("RETRY_STATUS", "").strip().upper()
    retry_details = os.getenv("RETRY_DETAILS", "").strip()

    before = load_json(BEFORE_TRACKER_PATH)
    after = load_json(TRACKER_PATH)
    diagnostics = extract_runner_diagnostics()

    auth_status, auth_note = verify_session_live(email)
    verdict, reason = compute_verdict(
        auth_status, auth_note, before, after, today_ist.isoformat(), min_units, target_units
    )
    runner_issue = bool(runner_status and runner_status != "SUCCESS")
    is_ok = verdict == "TARGET MET" and not runner_issue

    active_names = ", ".join(q.name for q in active_quests(now_utc)) or "None"
    checked_ts = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    e = html.escape

    html_body = (
        "<!DOCTYPE html><html><body style='font-family:Arial,sans-serif;padding:20px;'>"
        f"<h2>[{e(verdict)}] Trailhead Quests — {e(today_ist.isoformat())}</h2>"
        f"<p><strong>Mode:</strong> {e(run_mode)} | <strong>Account:</strong> {e(email)}</p>"
        f"<p><strong>Reason:</strong> {e(reason)}</p>"
        f"<p><strong>Active Quests:</strong> {e(active_names)}</p>"
        f"<p><strong>Runner Check:</strong> {e(runner_status or 'N/A')} {e(runner_details)}</p>"
        f"<p><strong>Fallback Retry:</strong> {e(retry_status or 'N/A')} {e(retry_details)}</p>"
        f"<p><strong>Checked At:</strong> {e(checked_ts)}</p>"
        + (f"<pre>{e(diagnostics)}</pre>" if diagnostics else "")
        + (f"<p><a href='{e(run_url)}'>Open Workflow Run</a></p>" if run_url else "")
        + "</body></html>"
    )
    text_body = (
        f"VERDICT: {verdict}\n"
        f"Mode: {run_mode} | Account: {email}\n"
        f"Reason: {reason}\n"
        f"Active Quests: {active_names}\n"
        f"Runner Check: {runner_status or 'N/A'} {runner_details}\n"
        f"Fallback Retry: {retry_status or 'N/A'} {retry_details}\n"
        f"Checked At: {checked_ts}\n"
        f"Run URL: {run_url}\n"
    )
    if diagnostics:
        text_body += f"\nDiagnostics:\n{diagnostics}\n"

    print(text_body, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(f"\n### Independent Trailhead Verification\n- **Verdict:** `{verdict}`\n- **Reason:** {reason}\n")

    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").strip().lower() in ("1", "true", "yes")
    if notify_only_if_not_done and is_ok:
        print("Target met and NOTIFY_ONLY_IF_NOT_DONE=true; skipping email.", flush=True)
        return

    subject = f"[{verdict}] Trailhead Quests ({today_ist.isoformat()})"
    send_resend_email(subject, html_body, text_body)

    if not is_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
