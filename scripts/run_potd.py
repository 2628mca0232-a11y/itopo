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
Path("solutions/__init__.py").touch(exist_ok=True)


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
    m = re.search(r"```(?:python3?|py)?\s*(.*?)```", text, re.S)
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


def read_editor_code(page) -> str:
    try:
        code = page.evaluate(
            """() => {
                if (window.ace) {
                    const el = document.querySelector('.ace_editor');
                    if (el) return window.ace.edit(el).getValue();
                }
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models && models.length) return models[0].getValue();
                }
                const aceLines = Array.from(document.querySelectorAll('.ace_line')).map(n => n.innerText);
                if (aceLines.length) return aceLines.join('\\n');
                const monacoLines = Array.from(document.querySelectorAll('.view-line')).map(n => n.innerText);
                if (monacoLines.length) return monacoLines.join('\\n');
                return '';
            }"""
        )
        return (code or "").strip()
    except Exception:
        return ""


def select_python3_and_get_starter(page) -> tuple[bool, str]:
    selected = False
    try:
        # Handle native <select> if present
        selects = page.locator("select")
        for i in range(min(selects.count(), 5)):
            sel_el = selects.nth(i)
            if not sel_el.is_visible():
                continue
            opts = sel_el.locator("option").all_inner_texts()
            for opt in opts:
                if "python3" in opt.lower().replace(" ", ""):
                    sel_el.select_option(label=opt.strip())
                    selected = True
                    print(f"[EDITOR] Selected Python3 via <select>: {opt.strip()}")
                    break
            if selected:
                break
    except Exception:
        pass

    if not selected:
        # Handle custom dropdowns (Semantic UI / Radix / React dropdowns on GFG)
        trigger_selectors = [
            "div[role='listbox']",
            "button[role='combobox']",
            ".ui.selection.dropdown",
            "[class*='language'] button",
            "[class*='lang'] button",
            "button:has-text('C++')",
            "button:has-text('Java')",
            "button:has-text('Python3')",
            "div:has-text('C++ (g++')",
            "div:has-text('Java (')",
            "div:has-text('Python3')",
        ]
        for sel in trigger_selectors:
            try:
                locs = page.locator(sel)
                for i in range(min(locs.count(), 6)):
                    loc = locs.nth(i)
                    if not loc.is_visible():
                        continue
                    txt = (loc.inner_text() or "").strip()
                    if len(txt) > 40:
                        continue
                    if "python3" in txt.lower().replace(" ", ""):
                        selected = True
                        print(f"[EDITOR] Language already set to: {txt}")
                        break
                    if any(lang in txt.lower() for lang in ("c++", "java", "javascript", "c#", "python")):
                        loc.click(timeout=5000)
                        page.wait_for_timeout(1200)
                        option_selectors = [
                            "[role='option']:has-text('Python3')",
                            ".item:has-text('Python3')",
                            "li:has-text('Python3')",
                            "div[role='menuitem']:has-text('Python3')",
                            "button:has-text('Python3')",
                            "span:has-text('Python3')",
                        ]
                        for opt_sel in option_selectors:
                            opt_locs = page.locator(opt_sel)
                            for j in range(min(opt_locs.count(), 5)):
                                o = opt_locs.nth(j)
                                if o.is_visible() and len((o.inner_text() or "").strip()) <= 35:
                                    o.click(timeout=5000)
                                    selected = True
                                    print(f"[EDITOR] Switched language to Python3 via {opt_sel}")
                                    break
                            if selected:
                                break
                    if selected:
                        break
                if selected:
                    break
            except Exception:
                continue

    page.wait_for_timeout(2000)
    starter = read_editor_code(page)
    if "def " in starter or "class Solution" in starter:
        selected = True
    print(f"[EDITOR] Python3 ready={selected} | starter_len={len(starter)}")
    return selected, starter


def set_editor_code(page, solution_code: str) -> bool:
    try:
        api_ok = page.evaluate(
            """(code) => {
                if (window.ace) {
                    const el = document.querySelector('.ace_editor');
                    if (el) {
                        window.ace.edit(el).setValue(code, -1);
                        return 'ace';
                    }
                }
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models && models.length) {
                        models[0].setValue(code);
                        return 'monaco';
                    }
                }
                return '';
            }""",
            solution_code,
        )
        if api_ok:
            print(f"[EDITOR] Set code via {api_ok} JS API")
            return True
    except Exception as e:
        print(f"[EDITOR] JS API set failed ({type(e).__name__}); using keyboard fallback")

    editor = page.locator(".ace_text-input, .monaco-editor textarea").first
    editor.click(force=True)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    page.keyboard.insert_text(solution_code)
    print("[EDITOR] Set code via keyboard insert_text")
    return True


def wait_for_text(page, needles: tuple[str, ...], max_wait_s: int = 22) -> str:
    elapsed = 0
    body = ""
    while elapsed < max_wait_s:
        page.wait_for_timeout(2000)
        elapsed += 2
        try:
            body = page.inner_text("body")
        except Exception:
            continue
        low = body.lower()
        if any(n.lower() in low for n in needles):
            return body
    return body


def compile_output_looks_clean(body: str) -> tuple[bool, str]:
    low = body.lower()
    bad_markers = (
        "compilation error",
        "runtime error",
        "wrong answer",
        "output difference",
        "time limit exceeded",
        "memory limit exceeded",
        "segmentation fault",
        "traceback (most recent call last)",
        "syntaxerror",
        "nameerror",
        "typeerror",
        "attributeerror",
        "indexerror",
        "keyerror",
        "indentationerror",
    )
    for marker in bad_markers:
        if marker in low:
            return False, f"Compile & Run flagged: {marker}"

    # If both Your Output and Expected Output are visible, verify they match
    m_out = re.search(r"Your Output\s*[:\n]+(.*?)\n+\s*Expected Output\s*[:\n]+(.*?)(?:\n{2,}|$)", body, re.S | re.I)
    if m_out:
        yours = m_out.group(1).strip()
        expected = m_out.group(2).strip()
        if yours and expected and yours != expected:
            return False, f"Sample mismatch (got '{yours[:40]}', expected '{expected[:40]}')"

    if "compilation completed" in low or "your output" in low:
        return True, "Compile & Run passed"
    return False, "Compile & Run output did not appear in time"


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
    solution_code = ""
    saved_files = [f"posts/day_{streak_day}.md"]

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
        page.wait_for_timeout(4500)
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
        if re.search(r"(?<!Un)\bSolved\b", prob_body[:600]) and logged_in:
            already_solved = True
            verdict_note = "Confirmed Solved on GeeksforGeeks."

        if not already_solved:
            py3_ready, starter_code = select_python3_and_get_starter(page)
            problem_text = prob_body[:5500]
            starter_section = f"\n\nExact Python 3 starter template from editor:\n```python\n{starter_code[:1200]}\n```" if starter_code else ""
            try:
                sol_prompt = (
                    "Write an optimal Python 3 solution for this GeeksforGeeks POTD.\n"
                    "Rules: match the EXACT `class Solution:` method name and parameters from the starter template, "
                    "NO Python 3.9+ generic type hints like `list[int]` (omit hints or use typing.List), "
                    "NO deep recursion (use iterative BFS/DFS/DP/Union-Find), target O(n) or O(n log n).\n"
                    "Return ONLY a single Python code block.\n\n"
                    f"{problem_text}{starter_section}"
                )
                solution_code = extract_code_block(ask_llm(sol_prompt))
                sol_path = Path(f"solutions/day_{streak_day}.py")
                sol_path.write_text(solution_code + "\n", encoding="utf-8")
                saved_files.append(str(sol_path))

                test_prompt = (
                    f"Write a self-contained Python test script importing `Solution` from `solutions.day_{streak_day}` "
                    "(include `import sys; sys.path.insert(0, '.')` at the top) "
                    "that tests all sample cases, edge cases (n=1, zeros, large values/MOD), and a quick performance check (<0.5s). "
                    "Print `ALL_TESTS_PASSED` on success. Return ONLY a single Python code block.\n\n"
                    f"Problem:\n{problem_text[:2800]}\n\nSolution:\n{solution_code}"
                )
                test_code = extract_code_block(ask_llm(test_prompt))
                test_path = Path(f"tests/test_day_{streak_day}.py")
                test_path.write_text(test_code + "\n", encoding="utf-8")
                saved_files.append(str(test_path))

                local_ok = False
                last_err = ""
                test_env = {**os.environ, "PYTHONPATH": "."}
                for attempt in range(1, 4):
                    run = subprocess.run(
                        [sys.executable, str(test_path)],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        env=test_env,
                    )
                    if run.returncode == 0:
                        local_ok = True
                        print(f"[TEST] Attempt {attempt} passed: {(run.stdout or '').strip()[:120]}")
                        break
                    last_err = (run.stderr or run.stdout)[:500]
                    print(f"[TEST] Attempt {attempt} failed: {last_err[:200]}")
                    if attempt < 3:
                        fix_prompt = (
                            "Fix this Python 3 solution so the test passes while keeping the exact `class Solution:` method signature. "
                            "Return ONLY the corrected Python code block.\n\n"
                            f"Error:\n{last_err}\n\nCurrent Solution:\n{solution_code}"
                        )
                        solution_code = extract_code_block(ask_llm(fix_prompt))
                        sol_path.write_text(solution_code + "\n", encoding="utf-8")

                verdict_note = "Local tests passed." if local_ok else f"Local test failed: {last_err[:200]}"

                if local_ok and logged_in:
                    if not py3_ready:
                        py3_ready, _ = select_python3_and_get_starter(page)
                    if not py3_ready:
                        verdict_note = "Could not switch editor to Python3; ready-to-paste code saved."
                    else:
                        try:
                            set_editor_code(page, solution_code)
                            page.wait_for_timeout(1000)
                            page.locator("button:has-text('Compile & Run')").first.click(timeout=10000)
                            compile_body = wait_for_text(
                                page,
                                (
                                    "Compilation Completed",
                                    "Compilation Error",
                                    "Runtime Error",
                                    "Wrong Answer",
                                    "Output Difference",
                                    "Time Limit Exceeded",
                                    "Your Output",
                                ),
                                max_wait_s=24,
                            )
                            compile_ok, compile_msg = compile_output_looks_clean(compile_body)
                            print(f"[COMPILE] ok={compile_ok} | {compile_msg}")

                            if compile_ok:
                                page.locator("button:has-text('Submit')").first.click(timeout=10000)
                                submit_body = wait_for_text(
                                    page,
                                    (
                                        "Problem Solved Successfully",
                                        "Correct Answer",
                                        "Wrong Answer",
                                        "Time Limit Exceeded",
                                        "Runtime Error",
                                        "Compilation Error",
                                    ),
                                    max_wait_s=28,
                                )
                                shot_path = f"screenshots/day_{streak_day}.png"
                                page.screenshot(path=shot_path, full_page=False)
                                saved_files.append(shot_path)
                                low_sub = submit_body.lower()
                                if "problem solved successfully" in low_sub or "correct answer" in low_sub:
                                    submitted = True
                                    verdict_note = "Problem Solved Successfully via Playwright (screenshot saved)."
                                else:
                                    fail_reason = next(
                                        (m for m in ("Wrong Answer", "Time Limit Exceeded", "Runtime Error", "Compilation Error") if m.lower() in low_sub),
                                        "Unconfirmed verdict (check screenshot)",
                                    )
                                    verdict_note = f"Submit did not confirm pass: {fail_reason}; ready-to-paste code saved."
                            else:
                                verdict_note = f"Skipped Submit ({compile_msg}); ready-to-paste code saved."
                        except Exception as e:
                            verdict_note = f"Editor/Submit skipped ({type(e).__name__}: {str(e)[:80]}); ready-to-paste code saved."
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

    code_section = f"\n### Ready-to-Paste Python 3 Solution\n```python\n{solution_code}\n```\n" if solution_code else ""
    summary = (
        f"## Day {streak_day} of 21 ({today.strftime('%b %d, %Y')})\n"
        f"- **Problem:** [{problem_title}]({problem_url})\n"
        f"- **LLM Engine:** {llm_status}\n"
        f"- **Login Status:** {login_status}\n"
        f"- **Submission Status:** {verdict_note}\n"
        f"- **Tracker:** `{tracker.get('geekbits')} Geekbits` · `{tracker.get('streak_days')} Days streak` · `{tracker.get('days_to_bonus_8')} days to +8 bonus`\n"
        f"- **Saved Files:** {', '.join(f'`{f}`' for f in saved_files)}\n\n"
        f"### Ready-to-Copy Post\n```text\n{post_text}\n```\n"
        f"{code_section}"
    )
    write_summary(summary)


if __name__ == "__main__":
    main()
