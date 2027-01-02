"""Independent Unstop 30-Day POTD verifier and Resend email notifier."""

from __future__ import annotations

import html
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
LOG_CANDIDATES = (
    ROOT / "solver.log",
    Path("/tmp/unstop_solver.log"),
)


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


def collect_log_highlights(reason: str) -> str:
    for path in LOG_CANDIDATES:
        if path.exists():
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if lines:
                picked = [ln for ln in lines if any(tag in ln for tag in ("[AUTH]", "[UNSTOP]", "[LLM]", "[ERROR]", "ACCEPTED", "FAILED"))]
                tail = (picked or lines)[-8:]
                return "\n".join(tail)[:1200]
    return reason


def build_email_html(
    *,
    is_done: bool,
    verdict: str,
    run_mode: str,
    account_label: str,
    total_solved: int,
    challenge_days: int,
    live_streak: int,
    problem: str,
    reason: str,
    solver_step: str,
    checked_at: str,
    problem_url: str,
    run_url: str,
    log_highlights: str,
) -> str:
    accent = "#16a34a" if is_done else "#dc2626"
    badge_bg = "#dcfce7" if is_done else "#fee2e2"
    badge_fg = "#166534" if is_done else "#991b1b"
    pct = int(round(min(100.0, (total_solved / max(1, challenge_days)) * 100.0)))
    status_label = "SOLVED" if is_done else "NOT SOLVED"
    remaining = max(0, challenge_days - total_solved)

    e_verdict = html.escape(verdict)
    e_mode = html.escape(run_mode.upper())
    e_account = html.escape(account_label or "Unstop Account")
    e_problem = html.escape(problem)
    e_reason = html.escape(reason)
    e_solver_step = html.escape(solver_step)
    e_checked_at = html.escape(checked_at)
    e_problem_url = html.escape(problem_url or UNSTOP_CODING_URL, quote=True)
    e_run_url = html.escape(run_url, quote=True) if run_url else ""

    log_block = ""
    if log_highlights:
        e_logs = html.escape(log_highlights)
        log_block = (
            '<div style="margin-bottom:18px;padding:12px 14px;background:#f8fafc;'
            'border:1px solid #e2e8f0;border-radius:8px;">'
            '<div style="font-size:11px;font-weight:700;text-transform:uppercase;'
            'letter-spacing:0.5px;color:#475569;margin-bottom:6px;">Solver Log Highlights</div>'
            '<pre style="margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;'
            f'font-size:11px;line-height:1.45;color:#1e293b;white-space:pre-wrap;word-break:break-word;">{e_logs}</pre>'
            "</div>"
        )

    run_btn = (
        f'<a href="{e_run_url}" style="display:inline-block;padding:10px 16px;background:#111827;'
        'color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;">'
        "Open Workflow Run</a>"
        if e_run_url
        else ""
    )

    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e5e7eb;">
    <tr><td style="height:6px;background:{accent};"></td></tr>
    <tr><td style="padding:24px;">
      <div style="margin-bottom:14px;">
        <span style="display:inline-block;padding:5px 12px;border-radius:999px;font-size:12px;font-weight:700;background:{badge_bg};color:{badge_fg};">{e_verdict}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#f3f4f6;color:#374151;">{e_mode}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#eff6ff;color:#1d4ed8;">{e_account}</span>
      </div>

      <h2 style="margin:0 0 6px 0;font-size:20px;line-height:1.3;">Day {total_solved} of {challenge_days}: {e_problem}</h2>
      <p style="margin:0 0 16px 0;font-size:13px;color:#4b5563;">{e_reason}</p>

      <div style="margin-bottom:18px;">
        <div style="font-size:11px;font-weight:600;color:#6b7280;margin-bottom:5px;">{challenge_days}-Day Challenge Progress &middot; {pct}%</div>
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#e5e7eb;border-radius:999px;overflow:hidden;height:8px;">
          <tr><td style="width:{pct}%;background:{accent};height:8px;"></td><td style="height:8px;"></td></tr>
        </table>
      </div>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#f9fafb;border:1px solid #e5e7eb;margin-bottom:18px;">
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Streak</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{badge_fg};">{live_streak} days</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Challenge Progress</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:#111827;">Day {total_solved} / {challenge_days}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Days Remaining</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;">{remaining}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live POTD Status</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;color:{badge_fg};">{status_label}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Solver Step</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e_solver_step}</td></tr>
        <tr><td style="padding:10px 14px;font-size:13px;color:#4b5563;">Checked At</td><td style="padding:10px 14px;font-size:13px;text-align:right;">{e_checked_at}</td></tr>
      </table>

      {log_block}

      <div>
        <a href="{e_problem_url}" style="display:inline-block;padding:10px 16px;background:{accent};color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;margin-right:8px;">Open Problem on Unstop</a>
        {run_btn}
      </div>
    </td></tr>
  </table>
</body>
</html>"""


def main() -> None:
    now_ist = datetime.now(IST)
    today = now_ist.strftime("%Y-%m-%d")
    checked_at = now_ist.strftime("%d %b %Y, %I:%M %p IST")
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
    problem_url = (tracker.get("last_problem_url") or UNSTOP_CODING_URL).strip()
    solver_step = (os.getenv("SOLVER_OUTCOME") or ("SUCCESS" if is_done else "FAILED")).upper()
    log_highlights = collect_log_highlights(reason)
    subject = f"[{verdict}] Unstop POTD Day {total_solved}/{challenge_days} ({today})"

    text_body = (
        f"VERDICT: {verdict}\n"
        f"Mode: {run_mode} | Solver: {solver_step} | Account: {email_addr or 'Unstop Account'}\n"
        f"Problem: Day {total_solved}/{challenge_days} - {problem}\n"
        f"Reason: {reason}\n"
        f"Live Streak: {live_streak} days\n"
        f"Live POTD State: {'solved' if is_done else 'not solved'}\n"
        f"Checked At: {checked_at}\n"
        f"Problem URL: {problem_url}\n"
        f"Run URL: {run_url}\n\n"
        f"Solver Log Highlights:\n{log_highlights}\n"
    )
    html_body = build_email_html(
        is_done=is_done,
        verdict=verdict,
        run_mode=run_mode,
        account_label=email_addr or "Unstop Account",
        total_solved=total_solved,
        challenge_days=challenge_days,
        live_streak=live_streak,
        problem=problem,
        reason=reason,
        solver_step=solver_step,
        checked_at=checked_at,
        problem_url=problem_url,
        run_url=run_url,
        log_highlights=log_highlights,
    )

    if not (notify_only_if_not_done and is_done):
        send_resend_email(subject, html_body, text_body)
    if not is_done:
        sys.exit(1)


if __name__ == "__main__":
    main()
