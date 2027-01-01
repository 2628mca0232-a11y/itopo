"""Independent Trailhead verification (live Badges/Points/Rank + Quest % + GFG-style Resend alerts)."""

from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import datetime, timezone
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
    TRAILHEAD_HOME_URL,
    CaptchaBlockedError,
    OnboardingIncompleteError,
    WrongAccountError,
    launch_stealth_context,
    open_authenticated_session,
)

TRAILHEAD_QUESTS_URL = "https:" + "//trailhead.salesforce.com/quests"
TOTAL_SCHEDULE_DAYS = max(1, (END_DATE - START_DATE).days + 1)

TRAILHEAD_RANKS = (
    "All Star Ranger",
    "Five Star Ranger",
    "Four Star Ranger",
    "Triple Star Ranger",
    "Double Star Ranger",
    "Ranger",
    "Expeditioner",
    "Mountaineer",
    "Adventurer",
    "Explorer",
    "Hiker",
    "Scout",
)

DEEP_TEXT_JS = """() => {
  const parts = [];
  const walk = (root) => {
    if (!root) return;
    if (root.nodeType === 3) {
      const t = (root.textContent || '').trim();
      if (t) parts.push(t);
      return;
    }
    if (root.nodeType === 1) {
      const tag = (root.tagName || '').toLowerCase();
      if (tag === 'script' || tag === 'style' || tag === 'noscript') return;
      if (root.shadowRoot) walk(root.shadowRoot);
    }
    for (const child of (root.childNodes || [])) walk(child);
  };
  walk(document.body);
  return parts.join('\\n');
}"""

PROFILE_LINK_JS = """() => {
  const urls = [];
  const walk = (root) => {
    if (!root) return;
    if (root.nodeType === 1) {
      if (root.tagName && root.tagName.toLowerCase() === 'a' && root.href) {
        urls.push(root.href);
      }
      if (root.shadowRoot) walk(root.shadowRoot);
    }
    for (const child of (root.childNodes || [])) walk(child);
  };
  walk(document.body);
  return urls;
}"""


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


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


def parse_profile_stats_text(text: str) -> dict:
    """Parse live Badges, Points, Trails, and Rank from Trailhead /today or Trailblazer profile text."""
    stats: dict = {}
    if not text:
        return stats
    compact = re.sub(r"\s+", " ", text)

    def _find_int(patterns: tuple[str, ...]) -> int | None:
        for pat in patterns:
            m = re.search(pat, compact, re.IGNORECASE)
            if m:
                try:
                    return int(m.group(1).replace(",", ""))
                except Exception:
                    continue
        return None

    badges = _find_int((r"(\d[\d,]*)\s+Badges?\b", r"\bBadges?\s*[:\-]?\s*(\d[\d,]*)\b"))
    points = _find_int((r"(\d[\d,]*)\s+Points?\b", r"\bPoints?\s*[:\-]?\s*(\d[\d,]*)\b"))
    trails = _find_int((r"(\d[\d,]*)\s+Trails?\b", r"\bTrails?\s*[:\-]?\s*(\d[\d,]*)\b"))

    if badges is not None:
        stats["badges"] = badges
    if points is not None:
        stats["points"] = points
    if trails is not None:
        stats["trails"] = trails

    low = re.sub(r"more\s+points\s+to\s+reach\s+[a-z\s]{3,30}", " ", compact.lower())
    for rank in TRAILHEAD_RANKS:
        if re.search(rf"\b{re.escape(rank.lower())}\b", low):
            stats["rank"] = rank
            break
    return stats


def parse_trailmix_progress(text: str) -> int:
    for m in re.finditer(r"(\d{1,3})\s*%\s*(?:complete|completed)", text or "", re.IGNORECASE):
        val = int(m.group(1))
        if 0 <= val <= 100:
            return val
    return 0


def _discover_profile_url(page) -> str:
    try:
        hrefs = page.evaluate(PROFILE_LINK_JS) or []
    except Exception:
        hrefs = []
    for href in hrefs:
        low = str(href).lower()
        if ("salesforce.com/trailblazer/" in low or "trailblazer.me/id/" in low) and "/profile" not in low:
            if not any(bad in low for bad in ("/login", "/signup", "help.salesforce", "trailblazer-community")):
                return str(href).split("?")[0].rstrip("/")
    return ""


def _scrape_public_profile_fallback(playwright, profile_url: str) -> dict:
    if not profile_url:
        return {}
    browser = None
    try:
        browser, context = launch_stealth_context(playwright)
        page = context.new_page()
        page.goto(profile_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4500)
        deep_txt = page.evaluate(DEEP_TEXT_JS) or ""
        stats = parse_profile_stats_text(deep_txt)
        if stats:
            stats["profile_url"] = profile_url
            stats["source"] = "Public Trailblazer Profile"
        return stats
    except Exception:
        return {}
    finally:
        if browser is not None:
            browser.close()


def verify_trailhead_live(email: str, quests_list: list, tracker: dict) -> tuple[str, str, dict, dict[str, int]]:
    """Independently verify live Trailhead session, Badges/Points/Rank, and active quest %."""
    cached_profile_url = str((tracker.get("verified_profile") or {}).get("profile_url", "")).strip()
    if not SESSION_STATE_PATH.exists() and not (
        os.getenv("GMAIL_APP_PASSWORD", "").strip() or os.getenv("GMAIL_TOKEN_JSON", "").strip()
    ):
        return "GMAIL TOKEN EXPIRED", "Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set.", {}, {}

    # Avoid hammering Salesforce login a second time within seconds if the batch step just hit reCAPTCHA.
    last_err = str(tracker.get("last_error") or "")
    if (
        not SESSION_STATE_PATH.exists()
        and os.getenv("RUN_MODE", "").strip().upper() == "DAILY BATCH"
        and str(tracker.get("last_status") or "").upper() == "BLOCKED"
        and "captcha" in last_err.lower()
    ):
        cached_prof = tracker.get("verified_profile") if isinstance(tracker.get("verified_profile"), dict) else {}
        checked_at = cached_prof.get("checked_at")
        if checked_at and (cached_prof.get("points") is not None or cached_prof.get("badges") is not None):
            try:
                checked_dt = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
                if checked_dt.tzinfo is None:
                    checked_dt = checked_dt.replace(tzinfo=timezone.utc)
                age_sec = (datetime.now(timezone.utc) - checked_dt).total_seconds()
                if 0 <= age_sec <= 28800:
                    return "CACHED_OK", f"Skipped duplicate login after batch reCAPTCHA ({last_err}); using same-day live verification ({int(age_sec // 60)}m ago).", dict(cached_prof), {}
            except Exception:
                pass
        return "UNVERIFIED", f"Skipped duplicate login after batch reCAPTCHA ({last_err}).", {}, {}

    live_stats: dict = {}
    live_quest_pct: dict[str, int] = {}
    with sync_playwright() as p:
        browser = None
        try:
            browser, _, page = open_authenticated_session(p, email, prefer_saved_session=True)
            try:
                if "/today" not in (page.url or "").lower():
                    page.goto(TRAILHEAD_HOME_URL, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(3500)
                deep_txt = page.evaluate(DEEP_TEXT_JS) or ""
                live_stats = parse_profile_stats_text(deep_txt)
                discovered_url = _discover_profile_url(page) or cached_profile_url
                if discovered_url:
                    live_stats["profile_url"] = discovered_url
                if (not live_stats.get("badges") and not live_stats.get("points")) and discovered_url:
                    try:
                        page.goto(discovered_url, wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(4000)
                        prof_txt = page.evaluate(DEEP_TEXT_JS) or ""
                        live_stats.update({k: v for k, v in parse_profile_stats_text(prof_txt).items() if v is not None})
                    except Exception:
                        pass
                live_stats["source"] = "Live Authenticated Trailhead"

                q_state_map = tracker.get("quests", {}) if isinstance(tracker.get("quests"), dict) else {}
                to_check = [
                    q for q in quests_list
                    if int(q_state_map.get(q.slug, {}).get("completed_units", 0)) > 0 or q.priority_tier == "URGENT"
                ][:3]
                for q in to_check:
                    try:
                        page.goto(q.url, wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(2500)
                        deep_q_txt = page.evaluate(DEEP_TEXT_JS) or ""
                        pct = parse_trailmix_progress(deep_q_txt)
                        if pct > 0:
                            live_quest_pct[q.slug] = pct
                    except Exception:
                        continue
            except Exception:
                pass
            return "OK", "Trailhead session & live stats verified.", live_stats, live_quest_pct
        except OnboardingIncompleteError as exc:
            return "ONBOARDING_INCOMPLETE", str(exc), {}, {}
        except GmailTokenExpiredError as exc:
            return "GMAIL TOKEN EXPIRED", str(exc), {}, {}
        except CaptchaBlockedError as exc:
            if browser is not None:
                browser.close()
                browser = None
            pub_stats = _scrape_public_profile_fallback(p, cached_profile_url)
            if pub_stats.get("points") is not None or pub_stats.get("badges") is not None:
                return "PUBLIC_OK", f"Login blocked ({exc}); verified independently via public Trailblazer profile.", pub_stats, {}
            cached_prof = tracker.get("verified_profile") if isinstance(tracker.get("verified_profile"), dict) else {}
            checked_at = cached_prof.get("checked_at")
            if checked_at and (cached_prof.get("points") is not None or cached_prof.get("badges") is not None):
                try:
                    checked_dt = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
                    if checked_dt.tzinfo is None:
                        checked_dt = checked_dt.replace(tzinfo=timezone.utc)
                    age_sec = (datetime.now(timezone.utc) - checked_dt).total_seconds()
                    if 0 <= age_sec <= 28800:
                        return "CACHED_OK", f"Login cooldown reCAPTCHA ({exc}); using recent live verification ({int(age_sec // 60)}m ago).", dict(cached_prof), {}
                except Exception:
                    pass
            return "UNVERIFIED", str(exc), {}, {}
        except WrongAccountError as exc:
            if browser is not None:
                browser.close()
                browser = None
            return "UNVERIFIED", str(exc), {}, {}
        except Exception as exc:
            if browser is not None:
                browser.close()
                browser = None
            pub_stats = _scrape_public_profile_fallback(p, cached_profile_url)
            if pub_stats.get("points") is not None or pub_stats.get("badges") is not None:
                return "PUBLIC_OK", f"Session error ({type(exc).__name__}); verified independently via public Trailblazer profile.", pub_stats, {}
            return "UNVERIFIED", f"{type(exc).__name__}: {exc}", {}, {}
        finally:
            if browser is not None:
                browser.close()


def format_live_stats_summary(before_prof: dict, live_stats: dict) -> tuple[str, str]:
    """Return (display_text, hex_color) for live Trailhead Badges/Points/Rank."""
    if not live_stats or (live_stats.get("badges") is None and live_stats.get("points") is None and not live_stats.get("rank")):
        cached_parts = []
        if before_prof:
            if before_prof.get("badges") is not None:
                cached_parts.append(f"{int(before_prof['badges']):,} Badges")
            if before_prof.get("points") is not None:
                cached_parts.append(f"{int(before_prof['points']):,} Points")
            if before_prof.get("rank"):
                cached_parts.append(str(before_prof["rank"]))
        if cached_parts:
            return "Last verified: " + " · ".join(cached_parts), "#4b5563"
        return "Unavailable (login required)", "#6b7280"
    parts = []
    increased = False
    if live_stats.get("badges") is not None:
        b_now = int(live_stats["badges"])
        b_prev = before_prof.get("badges")
        if b_prev is not None and b_now > int(b_prev):
            parts.append(f"{b_now:,} Badges (+{b_now - int(b_prev)})")
            increased = True
        else:
            parts.append(f"{b_now:,} Badges")
    if live_stats.get("points") is not None:
        p_now = int(live_stats["points"])
        p_prev = before_prof.get("points")
        if p_prev is not None and p_now > int(p_prev):
            parts.append(f"{p_now:,} Points (+{p_now - int(p_prev):,})")
            increased = True
        else:
            parts.append(f"{p_now:,} Points")
    if live_stats.get("rank"):
        parts.append(str(live_stats["rank"]))
    return " · ".join(parts), ("#166534" if increased else "#111827")


def compute_verdict(
    auth_status: str,
    auth_note: str,
    before: dict,
    after: dict,
    today_ist: str,
    min_units: int,
    target_units: int,
    live_stats: dict | None = None,
) -> tuple[str, str]:
    if auth_status in {"ONBOARDING_INCOMPLETE", "GMAIL TOKEN EXPIRED", "UNVERIFIED"}:
        return auth_status, auth_note

    if after.get("last_status") == "ONBOARDING_INCOMPLETE":
        return "ONBOARDING_INCOMPLETE", after.get("last_error", "Trailhead onboarding incomplete.")
    if after.get("last_status") == "GMAIL_TOKEN_EXPIRED":
        return "GMAIL TOKEN EXPIRED", after.get("last_error", "Regenerate token.json with scripts/get_gmail_token.py.")

    units_today = int(after.get("units_completed_today", 0)) if after.get("last_run_date") == today_ist else 0
    before_units = int(before.get("units_completed_today", 0)) if before.get("last_run_date") == today_ist else 0
    total_delta = max(0, int(after.get("total_units_completed", 0)) - int(before.get("total_units_completed", 0)))
    if after.get("last_run_date") != today_ist and total_delta > 0:
        units_today = total_delta
        before_units = 0
    delta = max(0, units_today - before_units)

    live_suffix = ""
    if live_stats:
        bits = []
        if live_stats.get("badges") is not None:
            bits.append(f"{int(live_stats['badges']):,} Badges")
        if live_stats.get("points") is not None:
            bits.append(f"{int(live_stats['points']):,} Points")
        if live_stats.get("rank"):
            bits.append(str(live_stats["rank"]))
        if bits:
            live_suffix = f" | Live Trailhead: {', '.join(bits)}"
    if not live_suffix:
        live_suffix = " | Live session verified"

    if units_today >= target_units:
        if delta > 0:
            return "YES - DONE", f"Units increased {before_units} -> {units_today} (+{delta} this run) | Target {target_units} met{live_suffix}"
        return "YES - DONE", f"{units_today}/{target_units} units completed today (already met earlier on {today_ist}){live_suffix}"
    if units_today >= min_units:
        return "YES - DONE", f"{units_today} units completed today (met daily minimum {min_units}; target {target_units}){live_suffix}"
    return "NO - NOT DONE", f"Only {units_today} of {min_units} minimum units completed today (target {target_units}){live_suffix}."


def format_units_cell(before_units: int, units_today: int, min_units: int, target_units: int, is_done: bool) -> tuple[str, str]:
    delta = units_today - before_units
    if delta > 0:
        return f"{before_units} -> {units_today} / {target_units} (+{delta} this run)", "#166534"
    if is_done:
        return f"{units_today} / {target_units} (target met)", "#111827"
    if units_today >= min_units:
        return f"{units_today} / {target_units} (min met; run unverified)", "#92400e"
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
    quests_list = active_quests(now_utc)

    auth_status, auth_note, live_stats, live_quest_pct = verify_trailhead_live(email, quests_list, after)

    if live_stats or live_quest_pct:
        if live_stats:
            prev_prof = after.get("verified_profile") if isinstance(after.get("verified_profile"), dict) else {}
            merged_prof = dict(prev_prof)
            for k in ("badges", "points", "trails", "rank", "profile_url", "source"):
                if live_stats.get(k) is not None and live_stats.get(k) != "":
                    merged_prof[k] = live_stats[k]
            merged_prof["checked_at"] = now_ist.isoformat()
            after["verified_profile"] = merged_prof
        if live_quest_pct:
            q_map = after.setdefault("quests", {})
            for slug, pct_val in live_quest_pct.items():
                q_map.setdefault(slug, {})["percent_complete"] = max(int(q_map.get(slug, {}).get("percent_complete", 0)), pct_val)
        save_json(TRACKER_PATH, after)

    verdict, reason = compute_verdict(
        auth_status, auth_note, before, after, today_ist.isoformat(), min_units, target_units, live_stats=live_stats
    )
    runner_issue = bool(runner_status and runner_status != "SUCCESS")
    is_ok = verdict == "YES - DONE" and not runner_issue

    units_today = int(after.get("units_completed_today", 0)) if after.get("last_run_date") == today_ist.isoformat() else 0
    before_units = int(before.get("units_completed_today", 0)) if before.get("last_run_date") == today_ist.isoformat() else 0
    total_units = int(after.get("total_units_completed", units_today))
    before_total = int(before.get("total_units_completed", before_units))
    run_delta = max(0, total_units - before_total)
    if after.get("last_run_date") != today_ist.isoformat() and run_delta > 0:
        units_today = run_delta
        before_units = 0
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

    units_text, units_color = format_units_cell(before_units, units_today, min_units, target_units, is_ok)
    solved_this_run_text = f"+{run_delta} units" if run_delta > 0 else "0 units"
    solved_this_run_color = "#166534" if run_delta > 0 else "#6b7280"
    total_done_text = f"{before_total} -> {total_units}" if run_delta > 0 else f"{total_units} Units"

    before_prof = before.get("verified_profile") if isinstance(before.get("verified_profile"), dict) else {}
    live_stats_text, live_stats_color = format_live_stats_summary(before_prof, live_stats)
    if auth_status == "OK":
        indep_label, indep_color = "VERIFIED LIVE", "#166534"
    elif auth_status == "PUBLIC_OK":
        indep_label, indep_color = "VERIFIED (PUBLIC PROFILE)", "#166534"
    else:
        indep_label, indep_color = auth_status, "#92400e" if auth_status == "UNVERIFIED" else "#991b1b"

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
        q_pct = max(int(qs.get("percent_complete", 0)), int(live_quest_pct.get(q.slug, 0)))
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
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Independent Check</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:700;text-align:right;color:{indep_color};">{e(indep_label)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Trailhead Stats</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:700;text-align:right;color:{live_stats_color};">{e(live_stats_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Previous Total</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;color:#4b5563;">{before_total} Units</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Solved This Run</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{solved_this_run_color};">{e(solved_this_run_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Total Done Till Now</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:#111827;">{e(total_done_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Units Today</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{units_color};">{e(units_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Quests Status</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;color:#111827;">{e(quests_status_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Execution Mode</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(last_mode)}</td></tr>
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
        f"Independent Check: {indep_label}\n"
        f"Live Trailhead Stats: {live_stats_text}\n"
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
                f"- **Independent Check:** `{indep_label}` ({live_stats_text})\n"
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
