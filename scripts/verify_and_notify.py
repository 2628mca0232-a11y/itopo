import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright
from recovery import parse_live_metrics, require_email_configuration

IST = timezone(timedelta(hours=5, minutes=30))
CHALLENGE_START = date(2026, 12, 24)
CHALLENGE_END = date(2027, 1, 16)
CHALLENGE_TOTAL_DAYS = 21
TARGET_HANDLE = "amandapki0"
FORBIDDEN_HANDLE = os.getenv("FORBIDDEN_HANDLE", "")
POTD_URL = "https://www.geeksforgeeks.org/problem-of-the-day"


def load_json(path_str: str) -> dict:
    p = Path(path_str)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def extract_solver_diagnostics(log_path: str = "/tmp/solver.log") -> str:
    p = Path(log_path)
    if not p.exists():
        return ""
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    highlights = []
    patterns = (
        "Submission Status:",
        "Login Status:",
        "[COMPILE]",
        "TimeoutError",
        "Error:",
        "Exception",
        "Traceback",
        "skipped",
        "Already solved",
    )
    for ln in lines:
        if any(pat.lower() in ln.lower() for pat in patterns):
            highlights.append(ln)
    picked = highlights[-4:] if highlights else lines[-4:]
    return "\n".join(picked)[:600]


def detect_handle(page) -> str:
    try:
        hrefs = page.eval_on_selector_all(
            "a[href*='/user/'], a[href*='/profile/']",
            "els => els.map(e => e.getAttribute('href') || '')",
        )
        for h in hrefs:
            m = re.search(r"/(?:user|profile)/([A-Za-z0-9_.-]+)", h)
            if m and m.group(1).lower() not in ("edit", "login", "settings"):
                return m.group(1)
    except Exception:
        pass
    return ""


def has_sign_in_button(page) -> bool:
    for sel in ("button:has-text('Sign In')", "a:has-text('Sign In')", "button:has-text('Sign in')"):
        try:
            locs = page.locator(sel)
            for i in range(min(locs.count(), 4)):
                if locs.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False

def detect_captcha(page) -> bool:
    try:
        for sel in (
            "iframe[src*='recaptcha']",
            "iframe[src*='hcaptcha']",
            "iframe[src*='turnstile']",
            ".g-recaptcha",
            ".h-captcha",
        ):
            if page.locator(sel).count() > 0:
                return True
        body_low = (page.inner_text("body") or "")[:3000].lower()
        return any(
            marker in body_low
            for marker in ("verify you are human", "complete the captcha", "i'm not a robot")
        )
    except Exception:
        return False


def is_authenticated_session(page, handle: str) -> bool:
    if handle.lower() == FORBIDDEN_HANDLE:
        return False
    if handle.lower() == TARGET_HANDLE:
        return True
    if has_sign_in_button(page) or detect_captcha(page):
        return False
    try:
        body_low = (page.inner_text("body") or "")[:3000].lower()
        return any(
            marker in body_low
            for marker in ("geekbits", "problem of the day", "current streak")
        )
    except Exception:
        return False



def find_visible(page, selectors):
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        for sel in selectors:
            try:
                locs = frame.locator(sel)
                for i in range(min(locs.count(), 6)):
                    loc = locs.nth(i)
                    if loc.is_visible():
                        ph = (loc.get_attribute("placeholder") or "").lower()
                        if "search" in ph:
                            continue
                        return frame, loc
            except Exception:
                continue
    return None, None


def clean_slug_title(url: str) -> str:
    m = re.search(r"/problems/([^/?#]+)", url or "")
    if not m:
        return ""
    slug = m.group(1)
    slug = re.sub(r"--\d+$", "", slug)
    slug = re.sub(r"-\d{4,}$", "", slug)
    return re.sub(r"\s+", " ", slug.replace("-", " ")).strip().title()


def extract_live_problem(page) -> tuple[str, str]:
    try:
        links = page.eval_on_selector_all(
            "a[href*='/problems/']",
            "els => els.slice(0, 12).map(e => ({href: e.href || '', text: (e.innerText || '').trim()}))",
        )
        for item in links:
            href = item.get("href", "")
            if "/problems/" not in href:
                continue
            txt = re.sub(r"\s+", " ", item.get("text", "")).strip()
            bad = {"solve problem", "solve", "solve now", "solved", "view problem", "try again", "solve again", ""}
            if txt.lower() in bad or len(txt) < 3:
                title = clean_slug_title(href)
            else:
                title = txt
            if title:
                return title, href
    except Exception:
        pass
    return "", POTD_URL


def detect_potd_state(page, body: str, problem_url: str = "") -> str:
    try:
        slug_m = re.search(r"/problems/([^/?#]+)", problem_url or "")
        target_slug = slug_m.group(1) if slug_m else ""
        card_info = page.evaluate(
            """(targetSlug) => {
                const links = Array.from(document.querySelectorAll("a[href*='/problems/']"));
                const matched = links.filter(a => targetSlug ? (a.href || '').includes(targetSlug) : true);
                const anchors = matched.length ? matched : links.slice(0, 2);
                const texts = [];
                for (const a of anchors.slice(0, 3)) {
                    const t = (a.innerText || '').trim();
                    if (t) texts.push(t);
                    let p = a.parentElement;
                    for (let depth = 0; depth < 5 && p; depth++) {
                        const pt = (p.innerText || '').trim();
                        if (pt.length > 20 && pt.length < 1000) {
                            const btns = Array.from(p.querySelectorAll('a, button')).map(el => (el.innerText || '').trim()).filter(Boolean);
                            return { cardText: pt, buttons: btns, anchorTexts: texts };
                        }
                        p = p.parentElement;
                    }
                }
                return { cardText: '', buttons: texts, anchorTexts: texts };
            }""",
            target_slug,
        )
        btns = [re.sub(r"\s+", " ", b).strip().lower() for b in (card_info.get("buttons") or [])]
        card_low = (card_info.get("cardText") or "").lower()
        print(f"[VERIFY] Today POTD card buttons={btns[:8]}", flush=True)

        if any(b in ("solve problem", "solve now", "solve") or "solve problem" in b for b in btns):
            return "unsolved"
        if any(b in ("solved", "try again", "solve again", "view solution") or "try again" in b or "solve again" in b or "view solution" in b for b in btns):
            return "solved"
        if "solve problem" in card_low:
            return "unsolved"
        if re.search(r"(?m)^\s*solved\s*$|\btry\s+again\b|\bsolve\s+again\b|\byou\s+have\s+solved\b|\balready\s+solved\b", card_low):
            return "solved"
    except Exception as ex:
        print(f"[VERIFY] DOM card check note: {ex}", flush=True)

    top_section = re.split(r"previous\s+problems|past\s+problems|potd\s+archive|previous\s+potds?", body, maxsplit=1, flags=re.I)[0]
    top_low = top_section[:3500].lower()

    has_solve_text = bool(re.search(r"\bsolve\s+problem\b|\bsolve\s+now\b", top_low))
    sanitized = re.sub(r"\b\d[\d.,kKmM+]*\s*(?:problems?\s*)?solved\b", "", top_low)
    sanitized = re.sub(r"\bsolved\s+by\b", "", sanitized)
    has_solved_text = bool(
        re.search(
            r"(?m)^\s*solved\s*$|\btry\s+again\b|\bsolve\s+again\b|\bview\s+solution\b|you\s+have\s+solved|already\s+solved|solved\s+today|problem\s+solved",
            sanitized,
        )
    )

    if has_solve_text and not has_solved_text:
        return "unsolved"
    if has_solved_text and not has_solve_text:
        return "solved"
    return "unknown"


def fresh_gfg_verify() -> dict:
    email = os.getenv("GFG_EMAIL", "").strip()
    password = os.getenv("GFG_PASSWORD", "").strip()
    cookies_raw = os.getenv("GFG_COOKIES", "").strip()

    res = {
        "logged_in": False,
        "handle": "",
        "live_streak": None,
        "live_geekbits": None,
        "live_bonus_left": None,
        "live_problem": "",
        "live_problem_url": POTD_URL,
        "potd_state": "unknown",
        "note": "",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            locale="en-IN",
            timezone_id="Asia/Kolkata",
        )
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

        if cookies_raw:
            try:
                cookies = json.loads(cookies_raw)
                if isinstance(cookies, list):
                    context.add_cookies(cookies)
            except Exception:
                pass

        page = context.new_page()
        try:
            page.goto(POTD_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

            handle = detect_handle(page)
            if handle.lower() == FORBIDDEN_HANDLE:
                res["note"] = f"Wrong account detected (@{handle})"
                return res

            if not is_authenticated_session(page, handle):
                if not (email and password):
                    res["note"] = "Missing GFG_EMAIL or GFG_PASSWORD"
                    return res

                for sel in ("button:has-text('Sign In')", "a:has-text('Sign In')", "button:has-text('Sign in')"):
                    loc = page.locator(sel).first
                    if loc.count() > 0 and loc.is_visible():
                        loc.click(timeout=8000)
                        break

                page.wait_for_timeout(3500)
                _, email_loc = find_visible(
                    page,
                    [
                        "input#luser",
                        "input[name='user']",
                        "input[type='email']",
                        "input[placeholder*='email' i]",
                        "input[placeholder*='username' i]",
                    ],
                )
                if not email_loc:
                    _, email_btn = find_visible(
                        page,
                        ["button:has-text('Continue with Email')", "button:has-text('Sign in with Email')"],
                    )
                    if email_btn:
                        email_btn.click(timeout=6000)
                        page.wait_for_timeout(2500)
                        _, email_loc = find_visible(
                            page,
                            ["input#luser", "input[type='email']", "input[placeholder*='email' i]"],
                        )

                if not email_loc:
                    res["note"] = "Login form not found (possible CAPTCHA/Cloudflare)"
                    return res

                email_loc.fill(email, timeout=8000)
                page.wait_for_timeout(600)

                p_frame, pass_loc = find_visible(page, ["input#password", "input[type='password']"])
                if not pass_loc:
                    _, next_btn = find_visible(page, ["button:has-text('Continue')", "button:has-text('Next')"])
                    if next_btn:
                        next_btn.click(timeout=6000)
                        page.wait_for_timeout(3000)
                        p_frame, pass_loc = find_visible(page, ["input#password", "input[type='password']"])

                if not pass_loc:
                    res["note"] = "Password field not found during verification login"
                    return res

                pass_loc.fill(password, timeout=8000)
                page.wait_for_timeout(600)

                clicked = False
                for sel in (
                    "button.signinButton",
                    "button[type='submit']:has-text('Sign In')",
                    "button[type='submit']:has-text('Sign in')",
                    "button[type='submit']",
                    "[role='dialog'] button:has-text('Sign In')",
                    "form button:has-text('Sign In')",
                ):
                    try:
                        loc = p_frame.locator(sel).first
                        if loc.count() > 0 and loc.is_visible():
                            loc.click(timeout=8000)
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    pass_loc.press("Enter")

                page.wait_for_timeout(7000)
                if "problem-of-the-day" not in page.url:
                    page.goto(POTD_URL, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(4000)

            handle = detect_handle(page)
            if handle.lower() == FORBIDDEN_HANDLE:
                res["note"] = f"Wrong account detected (@{handle})"
                return res

            if not is_authenticated_session(page, handle):
                cap = detect_captcha(page)
                res["note"] = f"Verification sign-in did not complete{f' ({cap})' if cap else ''}"
                return res

            res["logged_in"] = True
            res["handle"] = handle or TARGET_HANDLE

            body = page.inner_text("body")
            streak, bits, bonus = parse_live_metrics(body)
            res["live_streak"] = streak
            res["live_geekbits"] = bits
            res["live_bonus_left"] = bonus

            live_title, live_url = extract_live_problem(page)
            res["live_problem"] = live_title
            res["live_problem_url"] = live_url
            res["potd_state"] = detect_potd_state(page, body, live_url)
            if res["potd_state"] == "unknown" and live_url and live_url != POTD_URL:
                try:
                    page.goto(live_url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(4000)
                    prob_body = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
                    prob_head = re.sub(r"\b\d[\d.,kKmM+]*\s*(?:problems?\s*)?solved\b|\bsolved\s+by\b", "", prob_body[:800], flags=re.I)
                    res["potd_state"] = "solved" if re.search(r"(?<!Un)\bSolved\b", prob_head) else "unsolved"
                    print(f"[VERIFY] Problem page fallback state={res['potd_state']}", flush=True)
                except Exception as ex:
                    print(f"[VERIFY] Problem page fallback note: {ex}", flush=True)
            res["note"] = "Fresh GFG login verified"
            return res
        except Exception as e:
            res["note"] = f"Verification error: {type(e).__name__}: {e}"
            return res
        finally:
            browser.close()


def send_resend_email(subject: str, html_body: str, text_body: str):
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    to_email = os.getenv("RESEND_TO_EMAIL", "").strip()
    require_email_configuration(api_key, to_email)

    payload = json.dumps({
        "from": "GFG POTD Bot <onboarding@resend.dev>",
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }).encode("utf-8")

    last_err = None
    for attempt in range(1, 4):
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "GFG-POTD-Verifier/2.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                print(f"Resend email sent (attempt {attempt}):", resp.status, resp.read().decode("utf-8", errors="replace"), flush=True)
                return
        except urllib.error.HTTPError as e:
            body_err = e.read().decode("utf-8", errors="replace")
            print(f"Resend HTTP error (attempt {attempt}):", e.code, body_err, flush=True)
            last_err = e
            if e.code < 500 and e.code != 429:
                raise
        except Exception as e:
            print(f"Resend network error (attempt {attempt}):", e, flush=True)
            last_err = e
        time.sleep(attempt * 2)

    if last_err:
        raise last_err


def format_metric_cell(before_val, live_val, unit: str, is_done: bool, already_done_before_run: bool) -> tuple[str, str]:
    if live_val is None:
        return "Unavailable", "#6b7280"
    if isinstance(before_val, int) and not already_done_before_run and live_val > before_val:
        diff = live_val - before_val
        return f"{before_val} -> {live_val} (+{diff} today)", "#166534"
    if is_done:
        suffix = " (already counted today)" if already_done_before_run else ""
        return f"{live_val}{unit}{suffix}", "#111827"
    return f"{live_val}{unit} (no change yet)", "#991b1b"


def main():
    now_ist = datetime.now(IST)
    if now_ist.date() > CHALLENGE_END:
        print(f"Past {CHALLENGE_END.isoformat()}; skipping verification and email.", flush=True)
        return
    today_ist = now_ist.strftime("%Y-%m-%d")
    checked_ts = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    solver_outcome = os.getenv("SOLVER_OUTCOME", "unknown").strip().lower()
    potd_run_status = os.getenv("POTD_RUN_STATUS", "").strip().upper()
    potd_run_details = os.getenv("POTD_RUN_DETAILS", "").strip()
    potd_run_url = os.getenv("POTD_RUN_URL", "").strip()
    potd_retry_status = os.getenv("POTD_RETRY_STATUS", "").strip().upper()
    potd_retry_details = os.getenv("POTD_RETRY_DETAILS", "").strip()
    solver_run_issue = bool(potd_run_status and potd_run_status != "SUCCESS")
    run_mode = os.getenv("RUN_MODE", "WATCHDOG" if solver_outcome == "watchdog" else "DAILY SOLVER").strip().upper()
    run_url = os.getenv("RUN_URL", "").strip()

    before = load_json("/tmp/before_tracker.json")
    after = load_json("streak_tracker.json")
    solver_diag = extract_solver_diagnostics()

    before_streak = before.get("streak_days")
    before_bits = before.get("geekbits")
    already_done_before_run = before.get("last_solved_date") == today_ist

    live = fresh_gfg_verify()
    live_streak = live["live_streak"]
    live_bits = live["live_geekbits"]

    streak_inc = (
        not already_done_before_run
        and isinstance(live_streak, int)
        and isinstance(before_streak, int)
        and live_streak > before_streak
    )
    bits_inc = (
        not already_done_before_run
        and isinstance(live_bits, int)
        and isinstance(before_bits, int)
        and live_bits > before_bits
    )
    tracker_marked_today = (
        after.get("last_solved_date") == today_ist
        and isinstance(live_streak, int)
        and isinstance(after.get("streak_days"), int)
        and live_streak >= after["streak_days"]
    )

    if not live["logged_in"]:
        verdict = "UNVERIFIED"
        is_done = False
        reason = f"Independent login failed: {live['note']}"
    elif live["potd_state"] == "unsolved" and not (streak_inc or bits_inc):
        verdict = "NO - NOT DONE"
        is_done = False
        reason = "Live GFG POTD page still shows 'Solve Problem' and streak/Geekbits did not increment."
    elif streak_inc or bits_inc or live["potd_state"] == "solved" or (tracker_marked_today and live["potd_state"] != "unsolved"):
        verdict = "YES - DONE"
        is_done = True
        proofs = []
        if streak_inc:
            proofs.append(f"Streak increased {before_streak} -> {live_streak}")
        if bits_inc:
            proofs.append(f"Geekbits increased {before_bits} -> {live_bits}")
        if live["potd_state"] == "solved":
            proofs.append("Live GFG POTD button shows Solved")
        if already_done_before_run and not (streak_inc or bits_inc):
            proofs.append(f"Already completed earlier on {today_ist}")
        if not proofs:
            proofs.append(f"Confirmed completed for {today_ist}")
        reason = " | ".join(proofs)
    else:
        verdict = "NO - NOT DONE"
        is_done = False
        reason = f"Live GFG check could not confirm today's solve (streak={live_streak}, geekbits={live_bits}, state={live['potd_state']})."

    day_num = max(1, (now_ist.date() - CHALLENGE_START).days + 1)
    pct = min(100, int(round((day_num / CHALLENGE_TOTAL_DAYS) * 100)))
    problem = live["live_problem"] or str(after.get("last_problem") or before.get("last_problem") or "Today's POTD")
    problem_url = live["live_problem_url"] or POTD_URL
    bonus_left = str(live["live_bonus_left"] if live["live_bonus_left"] is not None else after.get("days_to_bonus_8", "N/A"))
    handle_disp = f"@{live['handle'] or TARGET_HANDLE}"

    if verdict == "YES - DONE":
        accent, badge_bg, badge_text = "#16a34a", "#dcfce7", "#166534"
    elif verdict == "UNVERIFIED":
        accent, badge_bg, badge_text = "#d97706", "#fef3c7", "#92400e"
    else:
        accent, badge_bg, badge_text = "#dc2626", "#fee2e2", "#991b1b"

    streak_text, streak_color = format_metric_cell(before_streak, live_streak, " Days", is_done, already_done_before_run)
    bits_text, bits_color = format_metric_cell(before_bits, live_bits, "", is_done, already_done_before_run)

    e = html.escape
    diag_html = ""
    if solver_diag:
        diag_html = f"""
      <div style="margin-bottom:18px;padding:12px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;">
        <div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;color:#475569;margin-bottom:6px;">Solver Log Highlights</div>
        <pre style="margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;line-height:1.45;color:#1e293b;white-space:pre-wrap;word-break:break-word;">{e(solver_diag)}</pre>
      </div>"""

    solver_run_html = ""
    if potd_run_status:
        run_details_html = e(potd_run_details)
        if potd_run_url:
            run_details_html = f'<a href="{e(potd_run_url)}" style="color:#1d4ed8;">{run_details_html}</a>'
        solver_run_html = f"""
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Daily GitHub Solver Run</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(potd_run_status)}</td></tr>
        <tr><td colspan="2" style="padding:8px 14px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#4b5563;">{run_details_html}</td></tr>"""
    retry_html = ""
    if potd_retry_status:
        retry_html = f"""
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Fallback Retry</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(potd_retry_status)}</td></tr>
        <tr><td colspan="2" style="padding:8px 14px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#4b5563;">{e(potd_retry_details)}</td></tr>"""

    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e5e7eb;">
    <tr><td style="height:6px;background:{accent};"></td></tr>
    <tr><td style="padding:24px;">
      <div style="margin-bottom:14px;">
        <span style="display:inline-block;padding:5px 12px;border-radius:999px;font-size:12px;font-weight:700;background:{badge_bg};color:{badge_text};">{e(verdict)}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#f3f4f6;color:#374151;">{e(run_mode)}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#eff6ff;color:#1d4ed8;">{e(handle_disp)}</span>
      </div>

      <h2 style="margin:0 0 6px 0;font-size:20px;line-height:1.3;">Day {day_num} of {CHALLENGE_TOTAL_DAYS}: {e(problem)}</h2>
      <p style="margin:0 0 16px 0;font-size:13px;color:#4b5563;">{e(reason)}</p>

      <div style="margin-bottom:18px;">
        <div style="font-size:11px;font-weight:600;color:#6b7280;margin-bottom:5px;">21-Day Challenge Progress &middot; {pct}%</div>
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#e5e7eb;border-radius:999px;overflow:hidden;height:8px;">
          <tr><td style="width:{pct}%;background:{accent};height:8px;"></td><td style="height:8px;"></td></tr>
        </table>
      </div>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#f9fafb;border:1px solid #e5e7eb;margin-bottom:18px;">
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Streak</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{streak_color};">{e(streak_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Geekbits</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;color:{bits_color};">{e(bits_text)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Days to +8 Bonus</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;">{e(bonus_left)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live POTD Status</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;">{e(live['potd_state'].upper())}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Solver Step</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;font-weight:600;text-align:right;">{e(solver_outcome.upper())}</td></tr>
        {solver_run_html}
        {retry_html}
        <tr><td style="padding:10px 14px;font-size:13px;color:#4b5563;">Checked At</td><td style="padding:10px 14px;font-size:13px;text-align:right;">{e(checked_ts)}</td></tr>
      </table>
      {diag_html}
      <div>
        <a href="{e(problem_url)}" style="display:inline-block;padding:10px 16px;background:{accent};color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;margin-right:8px;">Open Problem on GFG</a>
        <a href="{e(run_url)}" style="display:inline-block;padding:10px 16px;background:#111827;color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;">Open Workflow Run</a>
      </div>
    </td></tr>
  </table>
</body>
</html>"""

    text_body = (
        f"VERDICT: {verdict}\n"
        f"Mode: {run_mode} | Solver: {solver_outcome.upper()} | Account: {handle_disp}\n"
        f"Problem: Day {day_num}/{CHALLENGE_TOTAL_DAYS} - {problem}\n"
        f"Reason: {reason}\n"
        f"Live Streak: {streak_text}\n"
        f"Live Geekbits: {bits_text}\n"
        f"Days to +8 Bonus: {bonus_left}\n"
        f"Live POTD State: {live['potd_state']}\n"
        f"Daily GitHub Solver Run: {potd_run_status or 'not checked'}"
        f"{f' — {potd_run_details}' if potd_run_details else ''}\n"
        f"Fallback Retry: {potd_retry_status or 'not attempted'}"
        f"{f' — {potd_retry_details}' if potd_retry_details else ''}\n"
        f"Checked At: {checked_ts}\n"
        f"Problem URL: {problem_url}\n"
        f"Run URL: {run_url}\n"
    )
    if solver_diag:
        text_body += f"\nSolver Log Highlights:\n{solver_diag}\n"

    print(text_body, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(
                f"\n### Independent GFG Verification\n"
                f"- **Verdict:** `{verdict}` ({run_mode})\n"
                f"- **Proof:** {reason}\n"
                f"- **Live Streak:** `{streak_text}` | **Live Geekbits:** `{bits_text}` | **POTD State:** `{live['potd_state']}`\n"
                f"- **Daily GitHub Solver Run:** `{potd_run_status or 'not checked'}` {potd_run_details}\n"
                f"- **Fallback Retry:** `{potd_retry_status or 'not attempted'}` {potd_retry_details}\n"
            )

    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").strip().lower() in ("1", "true", "yes")
    if notify_only_if_not_done and is_done and not solver_run_issue:
        print("Already verified DONE today and NOTIFY_ONLY_IF_NOT_DONE=true; skipping email.", flush=True)
        return

    subject_status = f"{verdict} | SOLVER RUN {potd_run_status}" if solver_run_issue else verdict
    subject = f"[{subject_status}] GFG POTD Day {day_num}: {problem} ({today_ist})"
    send_resend_email(subject, html_body, text_body)

    if not is_done or solver_run_issue:
        sys.exit(1)


if __name__ == "__main__":
    main()
