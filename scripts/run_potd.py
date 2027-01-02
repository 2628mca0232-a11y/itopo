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
from recovery import (
    TransientOperationError,
    extract_code_block,
    retry_transient,
    validate_solution_code,
    parse_live_metrics,
    sanitize_env_for_tests,
    validate_test_code,
)

IST = ZoneInfo("Asia/Kolkata")
START_DATE = date(2026, 12, 24)
END_DATE = date(2027, 1, 16)
TRACKER_PATH = Path("streak_tracker.json")
TARGET_HANDLE = "amandapki0"
FORBIDDEN_HANDLE = os.getenv("FORBIDDEN_HANDLE", "")
DEFAULT_MODEL = "qwen2.5-coder:7b"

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
    print(markdown_text, flush=True)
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
    model = os.getenv("LLM_MODEL", "").strip() or DEFAULT_MODEL
    if base_url and api_key:
        return f"External OpenAI-compatible API ({model})"
    try:
        with urllib.request.urlopen(f"{ollama_base()}/api/tags", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            names = [m.get("name", "") for m in data.get("models", [])]
            return f"Built-in Runner Ollama ({model}; loaded: {', '.join(names) or 'none'})"
    except Exception as e:
        return f"Ollama unavailable ({e})"


def ask_llm(prompt: str, temperature: float = 0.15) -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or DEFAULT_MODEL

    if base_url and api_key:
        from openai import OpenAI
        client = OpenAI(base_url=base_url, api_key=api_key)
        res = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
        )
        return res.choices[0].message.content.strip()

    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"num_ctx": 8192, "temperature": temperature},
    }
    if "qwen3" in model.lower():
        body["think"] = False

    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{ollama_base()}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    def request_chat():
        with urllib.request.urlopen(req, timeout=360) as resp:
            return json.loads(resp.read().decode("utf-8"))

    data = retry_transient(
        request_chat,
        attempts=2,
        delay=2,
        on_retry=lambda attempt, error: print(
            f"[RECOVERY] LLM request attempt {attempt} failed transiently: {error}",
            flush=True,
        ),
    )
    return data["message"]["content"].strip()


def navigate_with_retry(page, url: str):
    def navigate():
        response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if response and response.status in {408, 429, 500, 502, 503, 504}:
            raise TransientOperationError(f"GeeksforGeeks returned HTTP {response.status}")
        return response

    return retry_transient(
        navigate,
        attempts=3,
        delay=2,
        on_retry=lambda attempt, error: print(
            f"[RECOVERY] Navigation attempt {attempt} failed transiently: {error}",
            flush=True,
        ),
    )


def login_with_retry(page, email: str, password: str) -> tuple[bool, str]:
    def retry_navigation(attempt: int, error: Exception):
        print(f"[RECOVERY] Login attempt {attempt} failed transiently: {error}", flush=True)
        navigate_with_retry(page, "https://www.geeksforgeeks.org/problem-of-the-day")
        page.wait_for_timeout(2000)

    def attempt():
        logged_in, status = attempt_login(page, email, password)
        lower_status = status.lower()
        if not logged_in and "captcha" not in lower_status and any(
            marker in lower_status
            for marker in ("login form not found", "password field not found")
        ):
            raise TransientOperationError(status)
        return logged_in, status

    return retry_transient(
        attempt,
        attempts=3,
        delay=2,
        on_retry=retry_navigation,
    )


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
    streak, bits, bonus = parse_live_metrics(body_text)
    if bits is not None:
        tracker["geekbits"] = bits
    if streak is not None:
        tracker["streak_days"] = streak
    if bonus is not None:
        tracker["days_to_bonus_8"] = bonus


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
    print(f"[LOGIN:{tag}] url={page.url} | visible={'; '.join(found[:15])}", flush=True)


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


def is_authenticated_session(page, handle: str) -> bool:
    if handle.lower() == FORBIDDEN_HANDLE:
        return False
    if handle.lower() == TARGET_HANDLE:
        return True
    if has_sign_in_button(page) or detect_captcha(page):
        return False
    try:
        body_low = page.inner_text("body")[:3000].lower()
    except Exception:
        return False
    return any(marker in body_low for marker in ("geekbits", "problem of the day", "current streak"))


def attempt_login(page, email: str, password: str) -> tuple[bool, str]:
    handle = detect_handle(page)
    if handle.lower() == FORBIDDEN_HANDLE:
        return False, f"Signed into wrong account (@{handle}); skipped for safety"
    if is_authenticated_session(page, handle):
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

    print(f"[LOGIN] Filling email via selector: {matched_sel}", flush=True)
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
            print(f"[LOGIN] Clicking step-1 button: {next_sel}", flush=True)
            next_loc.click(timeout=6000)
            page.wait_for_timeout(3000)
            log_visible_inputs(page, "after_next")
            p_frame, pass_loc, pass_sel = find_visible_in_frames(page, pass_selectors)

    if not pass_loc:
        captcha_msg = detect_captcha(page)
        return False, f"Password field not found ({captcha_msg or 'check logs'})"

    print(f"[LOGIN] Filling password via selector: {pass_sel}", flush=True)
    pass_loc.click(timeout=5000)
    pass_loc.fill(password, timeout=8000)
    page.wait_for_timeout(800)

    captcha_msg = detect_captcha(page)
    if captcha_msg:
        print(f"[LOGIN] Notice before submit: {captcha_msg}", flush=True)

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
                    print(f"[LOGIN] Clicking submit via: {sel}", flush=True)
                    loc.click(timeout=8000)
                    submitted_click = True
                    break
            if submitted_click:
                break
        except Exception:
            continue

    if not submitted_click:
        print("[LOGIN] Pressing Enter in password field", flush=True)
        pass_loc.press("Enter")

    page.wait_for_timeout(7000)
    if "problem-of-the-day" not in page.url:
        navigate_with_retry(page, "https://www.geeksforgeeks.org/problem-of-the-day")
        page.wait_for_timeout(4000)

    log_visible_inputs(page, "post_submit")
    handle = detect_handle(page)
    if handle.lower() == FORBIDDEN_HANDLE:
        return False, f"Signed into wrong account (@{handle}); skipped for safety"
    if is_authenticated_session(page, handle):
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
                    print(f"[EDITOR] Selected Python3 via <select>: {opt.strip()}", flush=True)
                    break
            if selected:
                break
    except Exception:
        pass

    if not selected:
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
                        print(f"[EDITOR] Language already set to: {txt}", flush=True)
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
                                    print(f"[EDITOR] Switched language to Python3 via {opt_sel}", flush=True)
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
    print(f"[EDITOR] Python3 ready={selected} | starter_len={len(starter)}", flush=True)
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
            print(f"[EDITOR] Set code via {api_ok} JS API", flush=True)
            return True
    except Exception as e:
        print(f"[EDITOR] JS API set failed ({type(e).__name__}); using keyboard fallback", flush=True)

    editor = page.locator(".ace_text-input, .monaco-editor textarea").first
    editor.click(force=True)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    page.keyboard.insert_text(solution_code)
    print("[EDITOR] Set code via keyboard insert_text", flush=True)
    return True


def wait_for_text(page, needles: tuple[str, ...], max_wait_s: int = 26) -> str:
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


def extract_judge_snippet(body: str) -> str:
    for anchor in ("Compilation Completed", "Compilation Error", "Runtime Error", "Wrong Answer", "Output Difference", "Your Output", "Problem Solved Successfully", "Test Cases Passed"):
        idx = body.lower().find(anchor.lower())
        if idx != -1:
            return body[idx:idx + 450].replace("\n", " | ")
    return body[-300:].replace("\n", " | ")


def compile_output_looks_clean(body: str) -> tuple[bool, str]:
    snippet = extract_judge_snippet(body)
    low = snippet.lower()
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
            return False, f"Compile & Run flagged {marker}: {snippet[:260]}"

    m_out = re.search(r"Your Output\s*[:\n]+(.*?)\n+\s*Expected Output\s*[:\n]+(.*?)(?:\n{2,}|$)", body, re.S | re.I)
    if m_out:
        zw = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060\xa0]")
        exp_s = re.split(r"\n\s*(?:Python|C\+\+|Java|Custom|Compile|Submit)", m_out.group(2), 1, re.I)[0]
        exp_s = re.split(r"\n\s*1\s*\n\s*2\s*\n\s*3\b", exp_s, 1)[0]
        yours = " ".join(zw.sub(" ", m_out.group(1)).split())
        expected = " ".join(zw.sub(" ", exp_s).split())
        if yours and expected and yours != expected:
            return False, f"Sample mismatch (Your Output='{yours[:60]}', Expected='{expected[:60]}')"

    if "compilation completed" in body.lower() or "your output" in body.lower():
        return True, f"Compile & Run passed ({snippet[:160]})"
    return False, f"Compile & Run output did not appear in time ({snippet[:160]})"


def sanitize_for_gfg(code: str) -> str:
    code = re.sub(r'\n+if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:.*', '', code, flags=re.S)
    code = re.sub(r'\s*->\s*[^:\n]+(?=\s*:)', '', code)
    code = re.sub(r':\s*(?:list|dict|set|tuple)\[[^\]]*\]', '', code)
    return code.rstrip()


def run_compile_and_submit(page, solution_code: str, streak_day: int, problem_text: str, starter_section: str, allow_llm_fix: bool = True, expected_method: str | None = None) -> tuple[bool, str, str, str]:
    shot_path = ""
    current_code = solution_code
    max_attempts = 4 if allow_llm_fix else 1
    waf_403_urls = []
    def _on_response(resp):
        try:
            if resp.status == 403 and ("compile-sub-id" in resp.url or "submit" in resp.url):
                waf_403_urls.append(resp.url)
        except Exception:
            pass
    page.on("response", _on_response)
    for c_attempt in range(1, max_attempts + 1):
        set_editor_code(page, sanitize_for_gfg(current_code))
        page.wait_for_timeout(1200)
        compile_btn = page.locator("button:has-text('Compile & Run')").first
        compile_btn.scroll_into_view_if_needed()
        compile_btn.click(timeout=10000)
        page.wait_for_timeout(3000)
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
            max_wait_s=28,
        )
        compile_ok, compile_msg = compile_output_looks_clean(compile_body)
        print(f"[COMPILE] Attempt {c_attempt}: ok={compile_ok} | {compile_msg}", flush=True)
        if waf_403_urls:
            break
        if compile_ok:
            vis_exact = page.locator("button:text-is('Submit'):visible")
            vis_any = page.locator("button:has-text('Submit'):visible")
            submit_btn = vis_exact.first if vis_exact.count() > 0 else (vis_any.first if vis_any.count() > 0 else page.locator("button:has-text('Submit')").last)
            try:
                submit_btn.scroll_into_view_if_needed(timeout=8000)
                submit_btn.click(timeout=10000)
            except Exception:
                submit_btn.evaluate("el => { el.scrollIntoView({block: 'center'}); el.click(); }")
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
                max_wait_s=34,
            )
            shot_path = f"screenshots/day_{streak_day}.png"
            page.screenshot(path=shot_path, full_page=False)
            sub_snippet = extract_judge_snippet(submit_body)
            print(f"[SUBMIT] Result snippet: {sub_snippet[:260]}", flush=True)
            low_sub = submit_body.lower()
            if "problem solved successfully" in low_sub or "correct answer" in low_sub:
                return True, "Problem Solved Successfully via Playwright (screenshot saved).", current_code, shot_path
            fail_reason = next(
                (m for m in ("Wrong Answer", "Time Limit Exceeded", "Runtime Error", "Compilation Error") if m.lower() in low_sub),
                f"Unconfirmed verdict ({sub_snippet[:100]})",
            )
            if c_attempt < max_attempts:
                fix_prompt = (
                    "The GeeksforGeeks Submit verdict failed on hidden test cases.\n"
                    "Re-analyze the algorithm and time/edge-case requirements, fix the Python 3 solution while keeping the exact starter signature, "
                    "and end with ONE ```python``` code block.\n\n"
                    f"Problem:\n{problem_text[:3000]}{starter_section}\n\n"
                    f"GFG Submit Feedback:\n{fail_reason} | {sub_snippet[:220]}\n\n"
                    f"Current Solution:\n```python\n{current_code}\n```"
                )
                candidate = extract_code_block(ask_llm(fix_prompt))
                val_err = validate_solution_code(candidate, expected_method)
                if val_err:
                    print(f"[SUBMIT] Fix rejected: {val_err}", flush=True)
                    return False, f"Fix invalid ({val_err}); ready-to-paste code saved.", current_code, shot_path
                current_code = candidate
                Path(f"solutions/day_{streak_day}.py").write_text(current_code + "\n", encoding="utf-8")
                continue
            return False, f"Submit did not confirm pass: {fail_reason}; ready-to-paste code saved.", current_code, shot_path

        if c_attempt < max_attempts:
            fix_prompt = (
                "The GeeksforGeeks online judge Compile & Run failed for this Python 3 solution.\n"
                "Analyze the problem and judge output step-by-step, fix the logic or syntax, keep the exact starter signature, "
                "and end with ONE ```python``` code block.\n\n"
                f"Problem:\n{problem_text[:3000]}{starter_section}\n\n"
                f"GFG Compile & Run Feedback:\n{compile_msg}\n\n"
                f"Current Solution:\n```python\n{current_code}\n```"
            )
            candidate = extract_code_block(ask_llm(fix_prompt))
            val_err = validate_solution_code(candidate, expected_method)
            if val_err:
                print(f"[SUBMIT] Fix rejected: {val_err}", flush=True)
                return False, f"Fix invalid ({val_err}); ready-to-paste code saved.", current_code, shot_path
            current_code = candidate
            Path(f"solutions/day_{streak_day}.py").write_text(current_code + "\n", encoding="utf-8")
        else:
            return False, f"Skipped Submit ({compile_msg[:180]}); ready-to-paste code saved.", current_code, shot_path
    if waf_403_urls:
        return False, f"CloudFront WAF HTTP 403 blocked compile/submit ({waf_403_urls[0][:120]}); ready-to-paste code saved.", current_code, shot_path

    return False, "Skipped Submit; ready-to-paste code saved.", current_code, shot_path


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
                    print(f"[LOGIN] Loaded {len(cookies)} cookies from GFG_COOKIES", flush=True)
            except Exception as e:
                print(f"[LOGIN] Failed to parse GFG_COOKIES: {type(e).__name__}", flush=True)

        page = context.new_page()
        navigate_with_retry(page, "https://www.geeksforgeeks.org/problem-of-the-day")
        page.wait_for_timeout(4000)

        try:
            logged_in, login_status = login_with_retry(page, email, password)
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

        navigate_with_retry(page, problem_url)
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
        prob_head = re.sub(r"\b\d[\d.,kKmM+]*\s*(?:problems?\s*)?solved\b|\bsolved\s+by\b", "", prob_body[:600], flags=re.I)
        if re.search(r"(?<!Un)\bSolved\b", prob_head) and logged_in:
            already_solved = True
            verdict_note = "Confirmed Solved on GeeksforGeeks."

        if not already_solved:
            py3_ready, starter_code = select_python3_and_get_starter(page)
            problem_text = prob_body[:5500]
            starter_section = (
                f"\n\nExact Python 3 starter template from editor:\n```python\n{starter_code[:1200]}\n```"
                if starter_code
                else ""
            )
            method_match = re.search(r"\bdef\s+([A-Za-z_]\w*)\s*\(", starter_code)
            expected_method = method_match.group(1) if method_match else None
            sol_path = Path(f"solutions/day_{streak_day}.py")
            test_path = Path(f"tests/test_day_{streak_day}.py")
            using_verified = False

            if sol_path.exists():
                existing = sol_path.read_text(encoding="utf-8").strip()
                if "# VERIFIED_SOLUTION" in existing:
                    solution_code = existing
                    using_verified = True
                    saved_files.append(str(sol_path))
                    print(f"[SOLVE] Using pre-verified solution from {sol_path}", flush=True)

            try:
                if not using_verified:
                    sol_prompt = (
                        "You are an expert competitive programmer solving today's GeeksforGeeks POTD in Python 3.\n"
                        "Step 1: Briefly analyze the exact problem rules, edge cases (including duplicates, ties, and constraints), "
                        "and hand-trace EVERY example from the problem statement to confirm your algorithm produces the exact expected outputs.\n"
                        "Step 2: Output ONE final ```python``` code block implementing `class Solution:` with the EXACT method name and parameters "
                        "from the starter template. Avoid Python 3.9+ generic hints like `list[int]`, avoid deep recursion, and target optimal complexity.\n\n"
                        f"{problem_text}{starter_section}"
                    )
                    solution_code = extract_code_block(ask_llm(sol_prompt))
                    sol_path.write_text(solution_code + "\n", encoding="utf-8")
                    saved_files.append(str(sol_path))
                generated_test = False
                if test_path.exists():
                    test_code = test_path.read_text(encoding="utf-8")
                    print(f"[TEST] Reusing existing tests from {test_path}", flush=True)
                else:
                    test_prompt = (
                        f"Write a clean Python test script importing `Solution` from `solutions.day_{streak_day}` "
                        "(start with `import sys; sys.path.insert(0, '.')`).\n"
                        "Rules:\n"
                        "1. Test ALL exact sample Input/Output examples given in the problem statement.\n"
                        "2. Add only trivial, 100%-certain edge cases (like single element n=1). Do NOT invent uncertain expected outputs.\n"
                        "3. On failure, print the exact input, expected output, and actual output, then exit with code 1.\n"
                        "4. On success, print `ALL_TESTS_PASSED`.\n"
                        "Return ONLY a single ```python``` code block.\n\n"
                        f"Problem:\n{problem_text[:3200]}{starter_section}\n\nSolution:\n```python\n{solution_code}\n```"
                    )
                    test_code = extract_code_block(ask_llm(test_prompt))
                    test_path.write_text(test_code + "\n", encoding="utf-8")
                    saved_files.append(str(test_path))
                    generated_test = True

                local_ok = False
                last_err = ""
                test_env = sanitize_env_for_tests({**os.environ, "PYTHONPATH": "."})
                test_error = validate_test_code(test_code)
                max_local_attempts = 0 if test_error else (1 if using_verified else 4)
                if test_error:
                    last_err = test_error
                    print(f"[TEST] Test script rejected before execution: {last_err}", flush=True)
                for attempt in range(1, max_local_attempts + 1):
                    source_error = validate_solution_code(solution_code, expected_method)
                    if source_error:
                        last_err = source_error
                        print(f"[TEST] Candidate rejected before execution: {last_err}", flush=True)
                    else:
                        run = retry_transient(
                            lambda: subprocess.run(
                                [sys.executable, str(test_path)],
                                capture_output=True,
                                text=True,
                                timeout=30,
                                env=test_env,
                            ),
                            attempts=2,
                            delay=1,
                            on_retry=lambda retry, error: print(
                                f"[RECOVERY] Local test timed out; retry {retry}: {error}",
                                flush=True,
                            ),
                        )
                    if not source_error and run.returncode == 0:
                        local_ok = True
                        print(f"[TEST] Attempt {attempt} passed: {(run.stdout or '').strip()[:120]}", flush=True)
                        break
                    if not source_error:
                        combined = ((run.stderr or "") + "\n" + (run.stdout or "")).strip()
                        last_err = combined[-700:]
                        print(f"[TEST] Attempt {attempt} failed: {last_err}", flush=True)

                    if attempt < max_local_attempts and not using_verified:
                        retry_temps = (0.15, 0.35, 0.55, 0.65)
                        retry_temp = retry_temps[min(attempt - 1, len(retry_temps) - 1)]
                        rethink_note = (
                            "Rethink the algorithm from scratch rather than repeating the same failing logic.\n\n"
                            if attempt >= 2
                            else ""
                        )
                        fix_prompt = (
                            "Your Python 3 solution failed local validation. Carefully re-read the problem statement, "
                            "trace the failing input, fix the algorithm, and preserve the exact `class Solution` "
                            "and starter method signature. Return one complete, syntactically valid Python solution "
                            "in a single ```python``` code block.\n\n"
                            f"{rethink_note}"
                            f"Problem:\n{problem_text[:3000]}{starter_section}\n\n"
                            f"Test Script:\n```python\n{test_code[:1800]}\n```\n\n"
                            f"Failure Output:\n{last_err}\n\n"
                            f"Current Solution:\n```python\n{solution_code}\n```"
                        )
                        solution_code = extract_code_block(ask_llm(fix_prompt, temperature=retry_temp))
                        sol_path.write_text(solution_code + "\n", encoding="utf-8")

                if not local_ok:
                    verdict_note = (
                        f"Local validation failed; skipped judge submission. {last_err[:220]}"
                    )
                    if generated_test:
                        test_path.unlink(missing_ok=True)
                        if str(test_path) in saved_files:
                            saved_files.remove(str(test_path))

                if logged_in and solution_code and local_ok:
                    if not py3_ready:
                        py3_ready, _ = select_python3_and_get_starter(page)
                    if not py3_ready:
                        verdict_note = "Could not switch editor to Python3; ready-to-paste code saved."
                    else:
                        try:
                            submitted, verdict_note, solution_code, shot_path = run_compile_and_submit(
                                page,
                                solution_code,
                                streak_day,
                                problem_text,
                                starter_section,
                                allow_llm_fix=not using_verified,
                                expected_method=expected_method,
                            )
                            if shot_path:
                                saved_files.append(shot_path)
                            if submitted:
                                navigate_with_retry(page, "https://www.geeksforgeeks.org/problem-of-the-day")
                                page.wait_for_timeout(4000)
                                parse_dashboard(page.inner_text("body"), tracker)
                        except Exception as e:
                            verdict_note = f"Editor/Submit skipped ({type(e).__name__}: {str(e)[:100]}); ready-to-paste code saved."
                elif not logged_in:
                    verdict_note = f"Not logged in ({login_status}); ready-to-paste code saved."
            except Exception as e:
                verdict_note = f"LLM/generation failed: {e}"

        browser.close()

    if submitted or already_solved:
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
    else:
        post_text = (
            f"[DRAFT — NOT SUBMITTED YET] Day {streak_day}/21: \"{problem_title}\"\n"
            f"Status: {verdict_note}\n"
            "Paste/verify the solution on GeeksforGeeks before posting."
        )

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
    if not (submitted or already_solved):
        sys.exit(1)

if __name__ == "__main__":
    main()
