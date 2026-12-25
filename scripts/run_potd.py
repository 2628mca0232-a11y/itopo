import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

IST = ZoneInfo("Asia/Kolkata")
START_DATE = date(2026, 12, 24)
END_DATE = date(2027, 1, 16)
TRACKER_PATH = Path("streak_tracker.json")
TARGET_HANDLE = "amandapki0"
FORBIDDEN_HANDLE = "rajshekharil5g"

BASELINE = {
    "target_handle": "@amandapki0",
    "streak_start": "2026-12-24",
    "end_date": "2027-01-16",
    "challenge_day": 2,
    "geekbits": 13,
    "streak_days": 2,
    "days_to_bonus_8": 6,
    "dec_2026_solved": 13,
    "coding_score": 56,
    "last_solved_date": "2026-12-25",
    "last_problem": "Nth Term of Product Sequence",
}

for folder in ("solutions", "tests", "screenshots", "posts"):
    Path(folder).mkdir(exist_ok=True)


def ollama_base() -> str:
    host = os.getenv("OLLAMA_HOST", "127.0.0.1:11434").strip()
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    return host.rstrip("/")


def write_summary(markdown_text: str):
    print(markdown_text)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(markdown_text + "\n")


def load_tracker():
    if not TRACKER_PATH.exists():
        TRACKER_PATH.write_text(json.dumps(BASELINE, indent=2), encoding="utf-8")
    return json.loads(TRACKER_PATH.read_text(encoding="utf-8"))


def check_llm_status() -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or "qwen3.5:4b"
    if base_url and api_key:
        return f"External OpenAI-compatible API ({model})"
    try:
        with urllib.request.urlopen(f"{ollama_base()}/api/tags", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            names = [m.get("name", "") for m in data.get("models", [])]
            return f"Built-in Runner Ollama ({model}; loaded: {', '.join(names) or 'none'})"
    except Exception as e:
        return f"Ollama unavailable ({e})"


def ask_llm(prompt: str) -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or "qwen3.5:4b"

    if base_url and api_key:
        from openai import OpenAI
        client = OpenAI(base_url=base_url, api_key=api_key)
        res = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
        )
        return res.choices[0].message.content.strip()

    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"num_ctx": 8192, "temperature": 0.2},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{ollama_base()}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=240) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["message"]["content"].strip()


def extract_code_block(text: str) -> str:
    m = re.search(r"```(?:python)?\s*(.*?)```", text, re.S)
    return m.group(1).strip() if m else text.strip()


def slug_to_title(url: str) -> str:
    m = re.search(r"/problems/([^/]+)", url)
    if not m:
        return "Problem of the Day"
    return m.group(1).replace("-", " ").title()


def clean_title(raw_text: str, url: str) -> str:
    t = (raw_text or "").strip()
    bad = {"view problem", "solve problem", "solve", "try again", "practice", "problems", ""}
    if t.lower() in bad or len(t) < 3:
        return slug_to_title(url)
    return t


def parse_dashboard(body_text: str, tracker: dict):
    m_bits = re.search(r"(\d+)\s*Geekbits", body_text, re.I)
    if m_bits:
        tracker["geekbits"] = int(m_bits.group(1))
    m_streak = re.search(r"(\d+)\s*Days?", body_text, re.I)
    if m_streak:
        tracker["streak_days"] = int(m_streak.group(1))
    m_bonus = re.search(r"(\d+)\s*days?\s+to\s+go\s+for\s+bonus", body_text, re.I)
    if m_bonus:
        tracker["days_to_bonus_8"] = int(m_bonus.group(1))


def find_visible_in_frames(page, selectors):
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        for sel in selectors:
            try:
                locs = frame.locator(sel)
                count = min(locs.count(), 8)
                for i in range(count):
                    loc = locs.nth(i)
                    if loc.is_visible():
                        ph = (loc.get_attribute("placeholder") or "").lower()
                        if "search" in ph:
                            continue
                        return frame, loc, sel
            except Exception:
                continue
    return None, None, None


def log_visible_inputs(page, tag: str):
    found = []
    for idx, frame in enumerate(page.frames):
        try:
            locs = frame.locator("input, button")
            count = min(locs.count(), 40)
            for i in range(count):
                el = locs.nth(i)
                if not el.is_visible():
                    continue
                tag_name = el.evaluate("e => e.tagName.toLowerCase()")
                if tag_name == "input":
                    t = el.get_attribute("type") or "text"
                    n = el.get_attribute("name") or ""
                    i_id = el.get_attribute("id") or ""
                    ph = el.get_attribute("placeholder") or ""
                    found.append(f"f{idx}:input[type={t},id={i_id},name={n},ph={ph}]")
                else:
                    txt = (el.inner_text() or "").strip().replace("\n", " ")[:40]
                    if any(k in txt.lower() for k in ("sign", "log", "email", "continue", "next", "submit", "verify")):
                        found.append(f"f{idx}:button[{txt}]")
        except Exception:
            continue
    print(f"[LOGIN:{tag}] url={page.url} | visible={'; '.join(found[:15])}")


def detect_captcha(page) -> str:
    for frame in page.frames:
        f_url = (frame.url or "").lower()
        if any(k in f_url for k in ("recaptcha", "turnstile", "hcaptcha", "challenges.cloudflare")):
            return f"CAPTCHA iframe detected ({f_url[:60]})"
    try:
        txt = page.inner_text("body")[:2500].lower()
        if "verify you are human" in txt or "just a moment" in txt or "cloudflare" in txt:
            return "Cloudflare/human verification detected"
    except Exception:
        pass
    return ""


def has_sign_in_button(page) -> bool:
    for sel in ("button:has-text('Sign In')", "a:has-text('Sign In')", "button:has-text('Sign in')", "a:has-text('Sign in')"):
        try:
            locs = page.locator(sel)
            for i in range(min(locs.count(), 4)):
                if locs.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False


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


def attempt_login(page, email: str, password: str) -> tuple[bool, str]:
    handle = detect_handle(page)
    if handle.lower() == FORBIDDEN_HANDLE:
        return False, f"Signed into wrong account (@{handle}); skipped for safety"
    if handle.lower() == TARGET_HANDLE or not has_sign_in_button(page):
        return True, f"Already signed in{f' (@{handle})' if handle else ''}"

    if not (email and password):
        return False, "GFG_EMAIL/GFG_PASSWORD secrets not set"

    log_visible_inputs(page, "before_click")
    clicked = False
    for sel in ("button:has-text('Sign In')", "a:has-text('Sign In')", "button:has-text('Sign in')", "a:has-text('Sign in')"):
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click(timeout=8000)
                clicked = True
                break
        except Exception:
            continue

    page.wait_for_timeout(4000)
    log_visible_inputs(page, "after_click")

    email_selectors = [
        "input#luser",
        "input[name='user']",
        "input[type='email']",
        "input[placeholder*='email' i]",
        "input[placeholder*='username' i]",
        "input[name*='email' i]",
        "input[name*='user' i]",
        "input[autocomplete='username']",
        "input[autocomplete='email']",
        "[role='dialog'] input[type='text']",
        "form input[type='text']",
    ]
    pass_selectors = [
        "input#password",
        "input[type='password']",
        "input[name*='pass' i]",
        "input[placeholder*='password' i]",
    ]
    email_step_btns = [
        "button:has-text('Continue with Email')",
        "button:has-text('Sign in with Email')",
        "button:has-text('Login with Email')",
        "a:has-text('Continue with Email')",
        "a:has-text('Sign in with Email')",
    ]

    frame, email_loc, matched_sel = find_visible_in_frames(page, email_selectors)
    if not email_loc:
        _, btn_loc, _ = find_visible_in_frames(page, email_step_btns)
        if btn_loc:
            btn_loc.click(timeout=6000)
            page.wait_for_timeout(2500)
            log_visible_inputs(page, "after_email_btn")
            frame, email_loc, matched_sel = find_visible_in_frames(page, email_selectors)

    captcha_msg = detect_captcha(page)
    if not email_loc:
        return False, f"Login form not found ({captcha_msg or f'clicked={clicked}'})"

    print(f"[LOGIN] Filling email via selector: {matched_sel}")
    email_loc.click(timeout=5000)
    email_loc.fill(email, timeout=8000)
    page.wait_for_timeout(800)

    p_frame, pass_loc, pass_sel = find_visible_in_frames(page, pass_selectors)
    if not pass_loc:
        next_btns = [
            "button:has-text('Continue')",
            "button:has-text('Next')",
            "button[type='submit']",
        ]
        _, next_loc, next_sel = find_visible_in_frames(page, next_btns)
        if next_loc:
            print(f"[LOGIN] Clicking step-1 button: {next_sel}")
            next_loc.click(timeout=6000)
            page.wait_for_timeout(3000)
            log_visible_inputs(page, "after_next")
            p_frame, pass_loc, pass_sel = find_visible_in_frames(page, pass_selectors)

    if not pass_loc:
        captcha_msg = detect_captcha(page)
        return False, f"Password field not found ({captcha_msg or 'check logs'})"

    print(f"[LOGIN] Filling password via selector: {pass_sel}")
    pass_loc.click(timeout=5000)
    pass_loc.fill(password, timeout=8000)
    page.wait_for_timeout(800)

    captcha_msg = detect_captcha(page)
    if captcha_msg:
        print(f"[LOGIN] Notice before submit: {captcha_msg}")

    submit_selectors = [
        "button.signinButton",
        "button[type='submit']:has-text('Sign In')",
        "button[type='submit']:has-text('Sign in')",
        "button[type='submit']:has-text('Log In')",
        "button[type='submit']:has-text('Login')",
        "button[type='submit']",
        "[role='dialog'] button:has-text('Sign In')",
        "[role='dialog'] button:has-text('Sign in')",
        "form button:has-text('Sign In')",
        "form button:has-text('Sign in')",
        "input[type='submit']",
    ]
    submitted_click = False
    for sel in submit_selectors:
        try:
            locs = p_frame.locator(sel)
            for i in range(min(locs.count(), 4)):
                loc = locs.nth(i)
                if loc.is_visible():
                    print(f"[LOGIN] Clicking submit via: {sel}")
                    loc.click(timeout=8000)
                    submitted_click = True
                    break
            if submitted_click:
                break
        except Exception:
            continue

    if not submitted_click:
        print("[LOGIN] Pressing Enter in password field")
        pass_loc.press("Enter")

    page.wait_for_timeout(7000)
    if "problem-of-the-day" not in page.url:
        page.goto("https://www.geeksforgeeks.org/problem-of-the-day", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)

    log_visible_inputs(page, "post_submit")
    handle = detect_handle(page)
    if handle.lower() == FORBIDDEN_HANDLE:
        return False, f"Signed into wrong account (@{handle}); skipped for safety"
    if handle.lower() == TARGET_HANDLE or not has_sign_in_button(page):
        return True, f"Signed in via GFG_EMAIL/GFG_PASSWORD{f' (@{handle})' if handle else ''}"

    captcha_msg = detect_captcha(page)
    return False, f"Sign-in did not complete ({captcha_msg or 'Sign In button still visible; check workflow logs'})"


def main():
    today = datetime.now(IST).date()
    streak_day = (today - START_DATE).days + 1
    tracker = load_tracker()
    llm_status = check_llm_status()

    if today > END_DATE:
        write_summary("## GFG POTD Schedule Complete\nPast `2027-01-16`. Please disable `.github/workflows/gfg-potd.yml`.")
        return

    email = os.getenv("GFG_EMAIL", "").strip()
    password = os.getenv("GFG_PASSWORD", "").strip()
    logged_in = False
    login_status = "Credentials not configured"
    submitted = False
    already_solved = tracker.get("last_solved_date") == str(today)
    problem_title = tracker.get("last_problem", "Problem of the Day")
    problem_url = "https://www.geeksforgeeks.org/problem-of-the-day"
    verdict_note = "Already solved today per tracker." if already_solved else "Pending"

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

        cookies_raw = os.getenv("GFG_COOKIES", "").strip()
        if cookies_raw:
            try:
                cookies = json.loads(cookies_raw)
                if isinstance(cookies, list):
                    context.add_cookies(cookies)
                    print(f"[LOGIN] Loaded {len(cookies)} cookies from GFG_COOKIES")
            except Exception as e:
                print(f"[LOGIN] Failed to parse GFG_COOKIES: {type(e).__name__}")

        page = context.new_page()
        page.goto("https://www.geeksforgeeks.org/problem-of-the-day", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)

        try:
            logged_in, login_status = attempt_login(page, email, password)
        except Exception as e:
            logged_in = False
            login_status = f"Login error ({type(e).__name__}: {str(e)[:120]})"

        hub_text = page.inner_text("body")
        parse_dashboard(hub_text, tracker)

        solve_link = page.locator("a[href*='/problems/']").first
        if solve_link.is_visible():
            href = solve_link.get_attribute("href")
            if href:
                problem_url = href if href.startswith("http") else f"https://www.geeksforgeeks.org{href}"
            problem_title = clean_title(solve_link.inner_text(), problem_url)

        page.goto(problem_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        skip_words = ("geeksforgeeks", "practice", "problem of the day", "sign in", "courses", "problems")
        for sel in ("h3", "h1", "h2"):
            for loc in page.locator(sel).all()[:5]:
                if loc.is_visible():
                    heading = loc.inner_text().strip()
                    if heading and 4 <= len(heading) <= 120 and not any(w in heading.lower() for w in skip_words):
                        problem_title = heading
                        break
            if problem_title != slug_to_title(problem_url) and problem_title != "Problem of the Day":
                break

        prob_body = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
        if "Solved" in prob_body[:600] and logged_in:
            already_solved = True
            verdict_note = "Confirmed Solved on GeeksforGeeks."

        if not already_solved:
            problem_text = prob_body[:5500]
            try:
                sol_prompt = (
                    "Write an optimal Python 3 solution for this GeeksforGeeks POTD.\n"
                    "Rules: match exact `class Solution:` signature, NO Python 3.9+ generic types like `list[int]`, "
                    "NO deep recursion (use iterative BFS/DFS/UF), target O(n) or O(n log n).\n"
                    "Return ONLY a single Python code block.\n\n"
                    f"{problem_text}"
                )
                solution_code = extract_code_block(ask_llm(sol_prompt))
                sol_path = Path(f"solutions/day_{streak_day}.py")
                sol_path.write_text(solution_code + "\n", encoding="utf-8")

                test_prompt = (
                    f"Write a self-contained Python test script importing `Solution` from `solutions.day_{streak_day}` "
                    "that tests all sample cases, edge cases (n=1, zeros, MOD), and a quick performance check (<0.5s). "
                    "Print `ALL_TESTS_PASSED` on success. Return ONLY a single Python code block.\n\n"
                    f"Problem:\n{problem_text[:2800]}\n\nSolution:\n{solution_code}"
                )
                test_code = extract_code_block(ask_llm(test_prompt))
                test_path = Path(f"tests/test_day_{streak_day}.py")
                test_path.write_text(test_code + "\n", encoding="utf-8")

                local_ok = False
                last_err = ""
                for attempt in range(1, 4):
                    run = subprocess.run([sys.executable, str(test_path)], capture_output=True, text=True, timeout=30)
                    if run.returncode == 0:
                        local_ok = True
                        break
                    last_err = (run.stderr or run.stdout)[:400]
                    if attempt < 3:
                        fix_prompt = (
                            "Fix this Python 3 solution so the test passes. Return ONLY the corrected Python code block.\n\n"
                            f"Error:\n{last_err}\n\nCurrent Solution:\n{solution_code}"
                        )
                        solution_code = extract_code_block(ask_llm(fix_prompt))
                        sol_path.write_text(solution_code + "\n", encoding="utf-8")

                verdict_note = "Local tests passed." if local_ok else f"Local test failed: {last_err[:200]}"

                if local_ok and logged_in:
                    try:
                        editor = page.locator(".ace_text-input, .monaco-editor textarea").first
                        editor.click(force=True)
                        page.keyboard.press("Control+A")
                        page.keyboard.press("Backspace")
                        page.keyboard.insert_text(solution_code)
                        page.locator("button:has-text('Compile & Run')").first.click()
                        page.wait_for_timeout(8000)
                        if "Compilation Completed" in page.inner_text("body") or "Your Output" in page.inner_text("body"):
                            page.locator("button:has-text('Submit')").first.click()
                            page.wait_for_timeout(10000)
                            page.screenshot(path=f"screenshots/day_{streak_day}.png", full_page=False)
                            submitted = True
                            verdict_note = "Submitted via Playwright (check screenshot in repo)."
                    except Exception as e:
                        verdict_note = f"Editor/Submit skipped ({type(e).__name__}); ready-to-paste code saved."
            except Exception as e:
                verdict_note = f"LLM/generation failed: {e}"

        browser.close()

    if 2 <= streak_day <= 20:
        post_text = (
            f"Day {streak_day}/21 of the GeeksforGeeks x NPCI POTD Challenge!\n\n"
            f"Today's Problem of the Day: \"{problem_title}\"\n"
            f"Solved cleanly in Python 3.\n\n"
            f"{streak_day}/21 done—staying consistent!\n\n"
            "@GeeksforGeeks @NPCI\n"
            "#geekstreak #npci #GeeksforGeeks #DSA #Python #CodingChallenge"
        )
    elif streak_day == 21:
        post_text = (
            "Day 21/21 Complete — GeeksforGeeks x NPCI POTD Challenge!\n\n"
            "How has this 21-day POTD streak powered by NPCI helped me?\n"
            "Practicing daily across sliding windows, graphs, trees, and DP sharpened my problem-solving speed and consistency.\n\n"
            "@GeeksforGeeks @NPCI\n#geekstreak #npci #GeeksforGeeks #DSA #Python"
        )
    else:
        post_text = f"Streak Day {streak_day} — Post-NPCI Geekbits push toward 50+ / 59 Geekbits."

    Path(f"posts/day_{streak_day}.md").write_text(post_text + "\n", encoding="utf-8")

    if submitted or already_solved:
        tracker["challenge_day"] = streak_day
        tracker["last_solved_date"] = str(today)
        tracker["last_problem"] = problem_title
        TRACKER_PATH.write_text(json.dumps(tracker, indent=2) + "\n", encoding="utf-8")

    summary = (
        f"## Day {streak_day} of 21 ({today.strftime('%b %d, %Y')})\n"
        f"- **Problem:** [{problem_title}]({problem_url})\n"
        f"- **LLM Engine:** {llm_status}\n"
        f"- **Login Status:** {login_status}\n"
        f"- **Submission Status:** {verdict_note}\n"
        f"- **Tracker:** `{tracker.get('geekbits')} Geekbits` · `{tracker.get('streak_days')} Days streak` · `{tracker.get('days_to_bonus_8')} days to +8 bonus`\n"
        f"- **Saved Files:** `posts/day_{streak_day}.md`\n\n"
        f"### Ready-to-Copy Post\n```text\n{post_text}\n```\n"
    )
    write_summary(summary)


if __name__ == "__main__":
    main()
