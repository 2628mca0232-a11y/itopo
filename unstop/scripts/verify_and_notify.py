"""Independent Unstop 30-Day POTD verifier and Resend email notifier."""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unstop_auth import UNSTOP_CODING_URL, open_authenticated_session, parse_unstop_streak

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent
TRACKER_PATH = ROOT / "streak_tracker.json"


def send_resend_email(subject: str, html_body: str, text_body: str) -> None:
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    to_email = (os.getenv("RESEND_TO_EMAIL") or "").strip()
    if not api_key or not to_email:
        print("[VERIFY] RESEND_API_KEY or RESEND_TO_EMAIL not set; skipping email.", flush=True)
        return
    payload = {
        "from": "Unstop POTD Bot <onboarding@resend.dev>",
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
            "User-Agent": "unstop-daily-potd-bot/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(f"[VERIFY] Resend email sent: {resp.status}", flush=True)


def main() -> None:
    today = datetime.now(IST).strftime("%Y-%m-%d")
    email_addr = (os.getenv("UNSTOP_EMAIL") or os.getenv("TRAILHEAD_EMAIL") or "").strip()
    run_mode = os.getenv("RUN_MODE", "DAILY SOLVER")
    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").lower() == "true"
    run_url = os.getenv("RUN_URL", "")

    tracker = json.loads(TRACKER_PATH.read_text(encoding="utf-8")) if TRACKER_PATH.exists() else {}
    total_solved = int(tracker.get("total_solved", 0))
    challenge_days = int(tracker.get("challenge_days", 30))
    tracker_streak = int(tracker.get("streak_days", 0))
    tracker_solved_today = tracker.get("last_solved_date") == today

    live_streak = tracker_streak
    is_done = tracker_solved_today
    reason = (
        f"Solved today ({today}) — Day {total_solved}/{challenge_days} (streak={tracker_streak})."
        if tracker_solved_today
        else f"Today ({today}) is not marked solved yet."
    )

    if not (run_mode.upper() == "WATCHDOG" and tracker_solved_today):
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser, _, page = open_authenticated_session(p, email_addr, prefer_saved=True)
                try:
                    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)
                    parsed = parse_unstop_streak(page)
                    if parsed >= 0:
                        live_streak = parsed
                finally:
                    browser.close()
        except Exception as exc:
            if not tracker_solved_today:
                reason = f"Verification failed: {exc}"

    verdict = "YES - DONE" if is_done else "NO - NOT DONE"
    problem = (tracker.get("last_problem") or "Unstop 30-Day POTD").replace("\n", " ").strip()
    subject = f"[{verdict}] Unstop POTD Day {total_solved}/{challenge_days} ({today})"
    text_body = (
        f"{verdict} | {run_mode}\n"
        f"Problem: {problem}\n"
        f"Progress: Day {total_solved}/{challenge_days} | Streak: {live_streak}\n"
        f"Details: {reason}\n"
        f"Run URL: {run_url}\n"
    )
    run_link = f'<p><a href="{run_url}">View GitHub Actions Run</a></p>' if run_url else ""
    html_body = (
        f"<h3>[{verdict}] Unstop 30-Day POTD — {today}</h3>"
        f"<p><b>Mode:</b> {run_mode}</p>"
        f"<p><b>Problem:</b> {problem}</p>"
        f"<p><b>Progress:</b> Day {total_solved}/{challenge_days} | <b>Streak:</b> {live_streak}</p>"
        f"<p><b>Details:</b> {reason}</p>"
        f"{run_link}"
    )

    if not (notify_only_if_not_done and is_done):
        send_resend_email(subject, html_body, text_body)
    if not is_done:
        sys.exit(1)


if __name__ == "__main__":
    main()
