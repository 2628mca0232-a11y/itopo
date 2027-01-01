"""Independent takeUforward POTD verifier and Resend email notifier."""

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

from tuf_auth import TUF_POTD_URL, open_authenticated_session, parse_tuf_streak

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent
TRACKER_PATH = ROOT / "streak_tracker.json"


def send_resend_email(subject: str, html_body: str, text_body: str) -> None:
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    to_email = (os.getenv("RESEND_TO_EMAIL") or "rajshekharverma286@gmail.com").strip()
    if not api_key:
        print("[VERIFY] RESEND_API_KEY not set; skipping email.")
        return
    payload = {
        "from": "takeUforward POTD Bot <onboarding@resend.dev>",
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "tuf-daily-potd-bot/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(f"[VERIFY] Resend email sent: {resp.status} {resp.read().decode('utf-8')}")


def main() -> None:
    today = datetime.now(IST).strftime("%Y-%m-%d")
    email_addr = (os.getenv("TUF_EMAIL") or "aman.data499@gmail.com").strip()
    run_mode = os.getenv("RUN_MODE", "DAILY SOLVER")
    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").lower() == "true"
    run_url = os.getenv("RUN_URL", "")

    tracker = json.loads(TRACKER_PATH.read_text(encoding="utf-8")) if TRACKER_PATH.exists() else {}
    before_file = Path("/tmp/before_tracker.json")
    before = json.loads(before_file.read_text(encoding="utf-8")) if before_file.exists() else {}

    tracker_streak = int(tracker.get("streak_days", 0))
    tracker_solved_today = tracker.get("last_solved_date") == today and tracker_streak >= 1

    live_streak = -1
    reason = ""
    is_done = False

    if run_mode.upper() == "WATCHDOG" and tracker_solved_today:
        is_done = True
        live_streak = tracker_streak
        reason = (
            f"Verified solved today ({today}) via streak_tracker.json "
            f"(streak={live_streak} days); skipping redundant cold-runner OTP login."
        )
        print(f"[VERIFY] {reason}")
    else:
        try:
            with sync_playwright() as p:
                browser, _, page = open_authenticated_session(p, email_addr, prefer_saved=True)
                try:
                    page.goto(TUF_POTD_URL, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)
                    live_streak = parse_tuf_streak(page)
                    before_streak = int(before.get("streak_days", 0))
                    if tracker.get("last_solved_date") == today and live_streak >= max(1, before_streak):
                        is_done = True
                        reason = f"Live TUF streak verified ({live_streak} days) and solved today ({today})."
                    elif live_streak > before_streak:
                        is_done = True
                        reason = f"Live TUF streak increased {before_streak} -> {live_streak}."
                    else:
                        reason = f"Today ({today}) is not confirmed solved yet (live streak={live_streak})."
                finally:
                    browser.close()
        except Exception as exc:
            if tracker_solved_today:
                is_done = True
                live_streak = tracker_streak
                reason = (
                    f"Live check unavailable ({exc}), but streak_tracker.json confirms "
                    f"solved today ({today}, streak={live_streak} days)."
                )
                print(f"[VERIFY] {reason}")
            else:
                reason = f"Independent verification failed: {exc}"

    verdict = "YES - DONE" if is_done else ("UNVERIFIED" if "failed" in reason.lower() else "NO - NOT DONE")
    problem = (tracker.get("last_problem") or "takeUforward POTD").replace("\n", " ").strip()
    subject = f"[{verdict}] takeUforward POTD ({today})"
    text_body = (
        f"{verdict} | {run_mode} | {email_addr}\n"
        f"Problem: {problem}\n"
        f"Live Streak: {live_streak}\n"
        f"Reason: {reason}\n"
        f"Run URL: {run_url}\n"
    )
    run_link = f'<p><a href="{run_url}">View GitHub Actions Run</a></p>' if run_url else ""
    html_body = (
        f"<h3>[{verdict}] takeUforward POTD — {today}</h3>"
        f"<p><b>Mode:</b> {run_mode} | <b>Account:</b> {email_addr}</p>"
        f"<p><b>Problem:</b> {problem}</p>"
        f"<p><b>Live Streak:</b> {live_streak}</p>"
        f"<p><b>Details:</b> {reason}</p>"
        f"{run_link}"
    )

    if not (notify_only_if_not_done and is_done):
        send_resend_email(subject, html_body, text_body)
    else:
        print("[VERIFY] Solved today and NOTIFY_ONLY_IF_NOT_DONE=true; skipping email.")

    if not is_done:
        sys.exit(1)


if __name__ == "__main__":
    main()
