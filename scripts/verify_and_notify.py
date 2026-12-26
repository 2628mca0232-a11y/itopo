import html
import json
import os
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright

IST = timezone(timedelta(hours=5, minutes=30))
TARGET_HANDLE = "amandapki0"
FORBIDDEN_HANDLE = "rajshekharil5g"
POTD_URL = "https://www.geeksforgeeks.org/problem-of-the-day"


def load_json(path_str: str) -> dict:
    p = Path(path_str)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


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
        "potd_state": "unknown",
        "note": "",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1366, "height": 900})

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

            if not (handle.lower() == TARGET_HANDLE or not has_sign_in_button(page)):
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
                for sel in ("button.signinButton", "button[type='submit']", "button:has-text('Sign In')"):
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

            if not (handle.lower() == TARGET_HANDLE or not has_sign_in_button(page)):
                res["note"] = "Verification sign-in did not complete"
                return res

            res["logged_in"] = True
            res["handle"] = handle or TARGET_HANDLE

            body = page.inner_text("body")
            m_bits = re.search(r"(\d+)\s*Geekbits", body, re.I)
            if m_bits:
                res["live_geekbits"] = int(m_bits.group(1))
            m_streak = re.search(r"(\d+)\s*Days?", body, re.I)
            if m_streak:
                res["live_streak"] = int(m_streak.group(1))
            m_bonus = re.search(r"(\d+)\s*days?\s+to\s+go\s+for\s+bonus", body, re.I)
            if m_bonus:
                res["live_bonus_left"] = int(m_bonus.group(1))

            top_section = re.split(r"previous\s+problems|past\s+problems|potd\s+archive", body, maxsplit=1, flags=re.I)[0]
            top_low = top_section[:3000].lower()
            has_solve = "solve problem" in top_low
            has_solved = bool(re.search(r"\bsolved\b|you have solved|already solved|view solution", top_low))

            if has_solved and not has_solve:
                res["potd_state"] = "solved"
            elif has_solve:
                res["potd_state"] = "unsolved"
            else:
                res["potd_state"] = "unknown"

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
    if not api_key or not to_email:
        print("RESEND_API_KEY or RESEND_TO_EMAIL not set; skipping email.", flush=True)
        return

    payload = json.dumps({
        "from": "GFG POTD Bot <onboarding@resend.dev>",
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "GFG-POTD-Verifier/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print("Resend email sent:", resp.status, resp.read().decode("utf-8", errors="replace"), flush=True)
    except urllib.error.HTTPError as e:
        print("Resend HTTP error:", e.code, e.read().decode("utf-8", errors="replace"), flush=True)
        raise


def main():
    now_ist = datetime.now(IST)
    today_ist = now_ist.strftime("%Y-%m-%d")
    solver_outcome = os.getenv("SOLVER_OUTCOME", "unknown").strip().lower()
    run_url = os.getenv("RUN_URL", "").strip()

    before = load_json("/tmp/before_tracker.json")
    after = load_json("streak_tracker.json")

    before_streak = before.get("streak_days")
    before_bits = before.get("geekbits")

    live = fresh_gfg_verify()
    live_streak = live["live_streak"]
    live_bits = live["live_geekbits"]

    streak_inc = isinstance(live_streak, int) and isinstance(before_streak, int) and live_streak > before_streak
    bits_inc = isinstance(live_bits, int) and isinstance(before_bits, int) and live_bits > before_bits

    expected_streak = None
    streak_start = after.get("streak_start") or before.get("streak_start")
    if streak_start:
        try:
            expected_streak = (now_ist.date() - date.fromisoformat(streak_start)).days + 1
        except Exception:
            expected_streak = None

    streak_matches_today = isinstance(live_streak, int) and isinstance(expected_streak, int) and live_streak >= expected_streak
    tracker_today_matches_live = (
        after.get("last_solved_date") == today_ist
        and isinstance(live_streak, int) and isinstance(after.get("streak_days"), int)
        and live_streak >= after["streak_days"]
    )

    if not live["logged_in"]:
        verdict = "UNVERIFIED"
        is_done = False
        reason = f"Independent login failed ({live['note']})"
    elif live["potd_state"] == "unsolved" and not (streak_inc or bits_inc):
        verdict = "NO - NOT DONE"
        is_done = False
        reason = "Live GFG POTD banner still shows 'Solve Problem' and streak/Geekbits did not increment."
    elif streak_inc or bits_inc or live["potd_state"] == "solved" or (streak_matches_today and live["potd_state"] != "unsolved") or (tracker_today_matches_live and live["potd_state"] != "unsolved"):
        verdict = "YES - DONE"
        is_done = True
        proofs = []
        if streak_inc:
            proofs.append(f"Streak {before_streak} -> {live_streak}")
        if bits_inc:
            proofs.append(f"Geekbits {before_bits} -> {live_bits}")
        if live["potd_state"] == "solved":
            proofs.append("Live POTD page shows Solved")
        if streak_matches_today:
            proofs.append(f"Live streak ({live_streak}d) matches Day {expected_streak}")
        if not proofs:
            proofs.append(f"Confirmed completed for {today_ist}")
        reason = " | ".join(proofs)
    else:
        verdict = "NO - NOT DONE"
        is_done = False
        reason = f"Live streak ({live_streak}) / Geekbits ({live_bits}) did not confirm today's solve."

    problem = str(after.get("last_problem") or before.get("last_problem") or "Today's POTD")
    day_num = str(after.get("challenge_day") or expected_streak or "?")
    bonus_left = str(live["live_bonus_left"] if live["live_bonus_left"] is not None else after.get("days_to_bonus_8", "N/A"))

    accent = "#16a34a" if is_done else "#dc2626"
    badge_bg = "#dcfce7" if is_done else "#fee2e2"
    badge_text = "#166534" if is_done else "#991b1b"

    streak_disp = f"{before_streak if before_streak is not None else '?'} -> {live_streak if live_streak is not None else '?'}"
    bits_disp = f"{before_bits if before_bits is not None else '?'} -> {live_bits if live_bits is not None else '?'}"

    e = html.escape
    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e5e7eb;">
    <tr><td style="height:6px;background:{accent};"></td></tr>
    <tr><td style="padding:24px;">
      <div style="margin-bottom:14px;">
        <span style="display:inline-block;padding:5px 12px;border-radius:999px;font-size:12px;font-weight:700;background:{badge_bg};color:{badge_text};">{e(verdict)}</span>
        <span style="display:inline-block;margin-left:6px;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#f3f4f6;color:#374151;">SOLVER: {e(solver_outcome.upper())}</span>
      </div>
      <h2 style="margin:0 0 6px 0;font-size:19px;">Day {e(day_num)}: {e(problem)}</h2>
      <p style="margin:0 0 18px 0;font-size:13px;color:#4b5563;">{e(reason)}</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#f9fafb;border:1px solid #e5e7eb;margin-bottom:18px;">
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Streak (Before -> Now)</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;">{e(streak_disp)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live Geekbits (Before -> Now)</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:700;text-align:right;">{e(bits_disp)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Days to +8 Bonus</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;">{e(bonus_left)}</td></tr>
        <tr><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;color:#4b5563;">Live POTD Page State</td><td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;text-align:right;">{e(live['potd_state'].upper())}</td></tr>
        <tr><td style="padding:10px 14px;font-size:13px;color:#4b5563;">Checked Date (IST)</td><td style="padding:10px 14px;font-size:13px;text-align:right;">{e(today_ist)}</td></tr>
      </table>
      <a href="{e(run_url)}" style="display:inline-block;padding:10px 16px;background:#111827;color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600;">Open Workflow Run</a>
    </td></tr>
  </table>
</body>
</html>"""

    text_body = (
        f"VERDICT: {verdict}\n"
        f"Reason: {reason}\n"
        f"Solver Step: {solver_outcome.upper()}\n"
        f"Problem: Day {day_num} - {problem}\n"
        f"Live Streak: {streak_disp}\n"
        f"Live Geekbits: {bits_disp}\n"
        f"Days to +8 Bonus: {bonus_left}\n"
        f"Live POTD State: {live['potd_state']}\n"
        f"Run URL: {run_url}\n"
    )

    print(text_body, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(
                f"\n### Independent GFG Verification\n"
                f"- **Verdict:** `{verdict}`\n"
                f"- **Proof:** {reason}\n"
                f"- **Live Streak:** `{streak_disp}` | **Live Geekbits:** `{bits_disp}` | **POTD State:** `{live['potd_state']}`\n"
            )
    notify_only_if_not_done = os.getenv("NOTIFY_ONLY_IF_NOT_DONE", "false").strip().lower() in ("1", "true", "yes")
    if notify_only_if_not_done and is_done:
    print("Already verified DONE today and NOTIFY_ONLY_IF_NOT_DONE=true; skipping watchdog email.", flush=True)
    return
    
    subject = f"[{verdict}] GFG POTD ({today_ist}) - Streak {live_streak if live_streak is not None else '?'}d"
    send_resend_email(subject, html_body, text_body)


if __name__ == "__main__":
    main()
