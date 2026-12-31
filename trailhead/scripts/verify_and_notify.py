"""Independent Trailhead verification (reusing /tmp/trailhead_session.json) and GFG-style Resend alerts."""

from __future__ import annotations

import html
import json
import os
import re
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
    START_DATE,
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

TRAILHEAD_QUESTS_URL = "https:" + "//trailhead.salesforce.com/quests"
TOTAL_SCHEDULE_DAYS = max(1, (END_DATE - START_DATE).days + 1)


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
    markers = ("[SOLVED]", "[PACE]", "[QUEST]", "[ERROR]", "[AUTH]", "ONBOARDING_INCOMPLETE", "GMAIL_TOKEN_EXPIRED", "Traceback", "TimeoutError")
    picked = []
    for ln in lines:
        if any(m.lower() in ln.lower() for m in markers):
            cleaned = re.sub(r"URL=https?://\S+", "URL=[Trailhead OAuth]", ln)
            picked.append(cleaned)
    return "\n".join((picked or lines)[-6:])[:800]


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
    delta = max(0, units_today - before_units)

    if units_today >= target_units:
        if delta > 0:
            return "YES - DONE", f"Units increased {before_units} -> {units_today} (+{delta} this run) | Target {target_units} met | Live session verified"
        return "YES - DONE", f"{units_today}/{target_units} units completed today (already met earlier on {today_ist}) | Live session verified"
    if units_today >= min_units:
        return "YES - DONE", f"{units_today} units completed today (met daily minimum {min_units}; target {target_units}) | Live session verified"
    return "NO - NOT DONE", f"Only {units_today} of {min_units} minimum units completed today (target {target_units})."


def format_units_cell(before_units: int, units_today: int, target_units: int, is_done: bool, min_units: int = 0) -> tuple[str, str]:
    delta = units_today - before_units
    if delta > 0:
        return f"{before_units} -> {units_today} / {target_units} (+{delta} this run)", "#166534"
    elif is_done:
        return f"{units_today} / {target_units} (target met)", "#111827"
    elif units_today >= min_units and min_units > 0:
        return f"{units_today} / {target_units} (min met; run unverified)", "#92400e"
    else:
    
        return f"{units_today} / {target_units} (below minimum)", "#991b1b"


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
    is_ok = verdict == "YES - DONE" and not runner_issue

    units_today = int(after.get("units_completed_today", 0)) if after.get("last_run_date") == today_ist.isoformat() else 0
    before_units = int(before.get("units_completed_today", 0)) if before.get("last_run_date") == today_ist.isoformat() else 0
    total_units = int(after.get("total_units_completed", units_today))
    before_total = int(before.get("total_units_completed", before_units))
    run_delta = max(0, total_units - before_total)
    if run_delta == 0 and units_today > before_units:
        run_delta = units_today - before_units
    last_mode = str(after.get("last_run_mode", "auto_quiz")).upper()
    day_num = max(1, (today_ist - START_DATE).days + 1)
    pct = min(100, int(round((units_today / max(1, target_units)) * 100)))
    checked_ts = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    if verdict == "YES - DONE":
        accent, badge_bg, badge_text = "#16a34a", "#dcfce7", "#166534"
    elif verdict == "UNVERIFIED":
        accent, badge_bg, badge_text = "#d97706", "#fef3c7", "#92400e"
    else:
        accent, badge_bg, badge_text = "#dc2626", "#fee2e2", "#991b1b"

    units_text, units_color = format_units_cell(before_units, units_today, target_units, is_ok, min_units=min_units)
    solved_this_run_text = f"+{run_delta} units" if run_delta > 0 else "0 units"
    solved_this_run_color = "#166534" if run_delta > 0 else "#6b7280"
    total_done_text = f"{before_total} -> {total_units}" if run_delta > 0 else f"{total_units} Units"
    quests_list = active_quests(now_utc)
    before_quests = before.get("quests", {}) if isinstance(before.get("quests"), dict) else {}
    quests_state = after.get("quests", {}) if isinstance(after.get("quests"), dict) else {}
    active_names = ", ".join(q.name for q in quests_list) or "None"

    e = html.escape
    done_q = 0
    in_prog_q = 0
    not_started_q = 0
    quest_rows_html = ""
    for q in quests_list:
        qs = quests_state.get(q.slug, {})
        q_pct = int(qs.get("percent_complete", 0))
        prev_done = int(before_quests.get(q.slug, {}).get("completed_units", 0))
        now_done = int(quests_state.get(q.slug, {}).get("completed_units", 0))
        q_delta = max(0, now_done - prev_done)
        if q_pct >= 100:
            done_q += 1
            q_status_text = f"100% · {now_done} units"
            q_status_color = "#166534"
        elif q_delta > 0:
            in_prog_q += 1
            prefix = f"{q_pct}% · " if q_pct > 0 else ""
            q_status_text = f"{prefix}{prev_done} -> {now_done} (+{q_delta})"
            q_status_color = "#166534"
        elif now_done > 0:
            in_prog_q += 1
            prefix = f"{q_pct}% · " if q_pct > 0 else ""
            q_status_text = f"{prefix}{now_done} units done"
            q_status_color = "#111827"
        else:
            not_started_q += 1
            q_status_text = "Not started"
            q_status_color = "#6b7280"
        tier_color = "#dc2626" if q.priority_tier == "URGENT" else "#4b5563"
        quest_rows_html += (
            f'<tr><td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;">'
            f'{e(q.name)} <span style="font-size:11px;font-weight:600;color:{tier_color};">({e(q.priority_tier)})</span></td>'
            f'<td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;text-align:right;color:{q_status_color};white-space:nowrap;">'
            f'{e(q_status_text)}</td></tr>'
        )

    quests_status_text = f"{done_q} Done · {in_prog_q} Active · {not_started_q} Not Started"

    runner_row_html = ""
    if runner_status:
        runner_row_html = (
            f'<tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Daily GitHub Runner</td>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(runner_status)} {e(runner_details)}</td></tr>'
        )
    retry_row_html = ""
    if retry_status:
        retry_row_html = (
            f'<tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Fallback Retry</td>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(retry_status)} {e(retry_details)}</td></tr>'
        )

    diag_html = ""
    if diagnostics:
        diag_html = f"""
      <div style="margin-bottom:18px;padding:12px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;">
        <div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;color:#475569;margin-bottom:6px;">Solver Log Highlights</div>
        <pre style="margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;line-height:1.45;color:#1e293b;white-space:pre-wrap;word-break:break-word;">{e(diagnostics)}</pre>
      </div>"""

    run_btn_html = (
        f'<a href="{e(run_url)}" style="display:inline-block;padding:10px 16px;background:#111827;color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;">Open Workflow Run</a>'
        if run_url
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e5e7eb;">
    <tr><td style="height:6px;background:{accent};"></td></tr>
    <tr><td style="padding:24px;">
      <div style="margin-bottom:14px;">
        <span style="display:inline-block;padding:5px 12px;border-radius:999px;font-size:12px;font-weight:700;background:{badge_bg};color:{badge_text};">{e(verdict)}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#f3f4f6;color:#374151;">{e(run_mode)}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#eff6ff;color:#1d4ed8;">{e(email)}</span>
      </div>

      <h2 style="margin:0 0 6px 0;font-size:20px;line-height:1.3;">Day {day_num} of {TOTAL_SCHEDULE_DAYS}: {units_today}/{target_units} Trailhead Units</h2>
      <p style="margin:0 0 16px 0;font-size:13px;color:#4b5563;">{e(reason)}</p>

      <div style="margin-bottom:18px;">
        <div style="font-size:11px;font-weight:600;color:#6b7280;margin-bottom:5px;">Daily Target Progress &middot; {pct}%</div>
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#e5e7eb;border-radius:999px;overflow:hidden;height:8px;">
          <tr><td style="width:{pct}%;background:{accent};height:8px;"></td><td style="height:8px;"></td></tr>
        </table>
      </div>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#f9fafb;border:1px solid #e5e7eb;margin-bottom:18px;">
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Previous Total</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;color:#4b5563;">{before_total} Units</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Solved This Run</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{solved_this_run_color};">{e(solved_this_run_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Total Done Till Now</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:#111827;">{e(total_done_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Units Today</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{units_color};">{e(units_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Quests Status</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;color:#111827;">{e(quests_status_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Execution Mode</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(last_mode)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Session Check</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(auth_status)}</td></tr>
        {runner_row_html}
        {retry_row_html}
        <tr><td style="padding:10px 14px;font-size:13px;color:#4b5563;">Checked At</td><td style="padding:10px 14px;font-size:13px;text-align:right;">{e(checked_ts)}</td></tr>
      </table>

      <div style="margin-bottom:18px;">
        <div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;color:#475569;margin-bottom:6px;">Active Quests ({len(quests_list)})</div>
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
          {quest_rows_html}
        </table>
      </div>
      {diag_html}
      <div>
        <a href="{e(TRAILHEAD_QUESTS_URL)}" style="display:inline-block;padding:10px 16px;background:{accent};color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;margin-right:8px;">Open Trailhead Quests</a>
        {run_btn_html}
      </div>
    </td></tr>
  </table>
</body>
</html>"""

    text_body = (
        f"VERDICT: {verdict}\n"
        f"Mode: {run_mode} ({last_mode}) | Account: {email}\n"
        f"Day {day_num}/{TOTAL_SCHEDULE_DAYS}: {units_today}/{target_units} Units ({pct}%)\n"
        f"Reason: {reason}\n"
        f"Previous Total: {before_total} Units\n"
        f"Solved This Run: {solved_this_run_text}\n"
        f"Total Done Till Now: {total_done_text}\n"
        f"Units Today: {units_text}\n"
        f"Quests Status: {quests_status_text}\n"
        f"Active Quests: {active_names}\n"
        f"Runner Check: {runner_status or 'N/A'} {runner_details}\n"
        f"Fallback Retry: {retry_status or 'N/A'} {retry_details}\n"
        f"Checked At: {checked_ts}\n"
        f"Run URL: {run_url}\n"
    )
    if diagnostics:
        text_body += f"\nSolver Log Highlights:\n{diagnostics}\n"

    print(text_body, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(
                f"\n### Independent Trailhead Verification\n"
                f"- **Verdict:** `{verdict}` ({run_mode})\n"
                f"- **Proof:** {reason}\n"
                f"- **Previous Total:** `{before_total} Units`\n"
                f"- **Solved This Run:** `{solved_this_run_text}`\n"
                f"- **Total Done Till Now:** `{total_done_text}`\n"
                f"- **Units Today:** `{units_text}`\n"
                f"- **Quests Status:** `{quests_status_text}`\n"
            )

    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").strip().lower() in ("1", "true", "yes")
    if notify_only_if_not_done and is_ok:
        print("Target met and NOTIFY_ONLY_IF_NOT_DONE=true; skipping email.", flush=True)
        return

    subject_status = f"{verdict} | RUNNER {runner_status}" if runner_issue else verdict
    subject = f"[{subject_status}] Trailhead Quests Day {day_num}: {units_today}/{target_units} Units ({today_ist.isoformat()})"
    send_resend_email(subject, html_body, text_body)

    if not is_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
