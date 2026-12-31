"""Daily takeUforward POTD solver using Ollama API + Playwright + Gmail OTP."""

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Tuple

from tuf_auth import (
    TUF_POTD_URL,
    open_authenticated_session,
    parse_tuf_streak,
)

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent
TRACKER_PATH = ROOT / "streak_tracker.json"
SOLUTIONS_DIR = ROOT / "solutions"
SCREENSHOTS_DIR = ROOT / "screenshots"


def today_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def load_tracker() -> dict:
    if TRACKER_PATH.exists():
        return json.loads(TRACKER_PATH.read_text(encoding="utf-8"))
    return {
        "target_email": os.getenv("TUF_EMAIL", "aman.data499@gmail.com"),
        "streak_days": 0,
        "total_solved": 0,
        "last_solved_date": "",
        "last_problem": "",
        "last_problem_url": "",
    }


def save_tracker(data: dict) -> None:
    TRACKER_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def sanitize_python_code(code: str) -> str:
    m = re.search(r"```(?:python3?|py)?\s*\n(.*?)```", code, flags=re.DOTALL | re.IGNORECASE)
    if m:
        code = m.group(1)
    code = re.split(r'\nif\s+__name__\s*==\s*["\']__main__["\']\s*:', code)[0].rstrip() + "\n"
    code = re.sub(r"(\bdef\s+\w+\([^)]*\))\s*->\s*[^:]+:", r"\1:", code)
    code = re.sub(r":\s*(?:list|dict|set|tuple)\[[^\]]+\]", "", code)
    return code.strip() + "\n"


def ask_ollama(prompt: str, temperature: float = 0.15) -> str:
    explicit_host = (os.getenv("OLLAMA_HOST") or "").strip().rstrip("/")
    api_key = (os.getenv("OLLAMA_API_KEY") or "").strip()
    explicit_model = (os.getenv("OLLAMA_MODEL") or "").strip()

    if explicit_host:
        targets = [(explicit_host, explicit_model or "qwen2.5-coder:7b")]
    elif api_key:
        cloud_models = [explicit_model] if explicit_model else [
            "qwen3-coder:480b",
            "deepseek-v3.1:671b",
            "gpt-oss:120b",
        ]
        targets = [("https://ollama.com", m) for m in cloud_models]
        targets.append(("http://127.0.0.1:11434", explicit_model or "qwen2.5-coder:7b"))
    else:
        targets = [("http://127.0.0.1:11434", explicit_model or "qwen2.5-coder:7b")]

    last_err = None
    for host, model in targets:
        url = f"{host}/api/chat"
        payload = {
            "model": model,
            "stream": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an expert competitive programmer. Return ONLY clean, optimal Python 3 "
                        "code inside a single ```python``` block. Avoid deep recursion and avoid Python 3.9+ "
                        "built-in generic type annotations."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "options": {"num_ctx": 8192, "num_predict": 2048, "temperature": temperature},
        }
        headers = {"Content-Type": "application/json", "User-Agent": "tuf-potd-bot/1.0"}
        if api_key and host != "http://127.0.0.1:11434":
            headers["Authorization"] = f"Bearer {api_key}"

        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
            )
            with urllib.request.urlopen(req, timeout=360) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data.get("message", {}).get("content", "")
            if content.strip():
                print(f"[OLLAMA] Got response from {host} ({model})")
                return content
        except Exception as exc:
            last_err = exc
            print(f"[OLLAMA] {host} ({model}) failed: {exc}")

    raise RuntimeError(f"All Ollama endpoints failed; last error: {last_err}")


def select_python_language(page) -> None:
    trigger = page.locator("button[aria-label='Programming language'], button:has-text('C++'), button:has-text('Java')")
    if trigger.count() == 0:
        print("[TUF] Language selector button not found.")
        return
    current = (trigger.first.inner_text() or "").strip()
    print(f"[TUF] Current language: {current}")
    if "python" in current.lower():
        return
    trigger.first.click()
    page.wait_for_timeout(1200)
    for opt in ("Python3", "Python 3", "Python"):
        loc = page.locator(
            f"[role='option']:has-text('{opt}'), li:has-text('{opt}'), "
            f"button:has-text('{opt}'), div[role='menuitem']:has-text('{opt}')"
        )
        if loc.count() > 0:
            for idx in range(loc.count()):
                el = loc.nth(idx)
                if el.is_visible():
                    el.click()
                    page.wait_for_timeout(1500)
                    print(f"[TUF] Switched language to: {opt}")
                    return
    print("[TUF] Warning: Could not find Python option in language dropdown.")


def get_monaco_code(page) -> str:
    try:
        code = page.evaluate(
            "() => (window.monaco && window.monaco.editor.getModels()[0]) "
            "? window.monaco.editor.getModels()[0].getValue() : ''"
        )
        return code or ""
    except Exception:
        return ""


def set_monaco_code(page, code: str) -> None:
    ok = page.evaluate(
        """(src) => {
            if (window.monaco && window.monaco.editor) {
                const models = window.monaco.editor.getModels();
                if (models && models.length > 0) {
                    models[0].setValue(src);
                    return true;
                }
            }
            return false;
        }""",
        code,
    )
    if not ok:
        editor = page.locator(".monaco-editor").first
        editor.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        page.keyboard.insert_text(code)


def check_local_syntax(solution_path: Path) -> Tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", str(solution_path)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        return False, proc.stderr or proc.stdout
    return True, "ok"


def main() -> None:
    today = today_ist_str()
    email_addr = (os.getenv("TUF_EMAIL") or "aman.data499@gmail.com").strip()
    tracker = load_tracker()
    SOLUTIONS_DIR.mkdir(exist_ok=True)
    SCREENSHOTS_DIR.mkdir(exist_ok=True)

    slug_date = today.replace("-", "_")
    sol_path = SOLUTIONS_DIR / f"tuf_{slug_date}.py"
    shot_path = SCREENSHOTS_DIR / f"tuf_{slug_date}.png"

    submitted = False
    already_solved = False
    verdict_note = "Not started"
    problem_title = "Unknown"
    problem_url = TUF_POTD_URL

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, _, page = open_authenticated_session(p, email_addr, prefer_saved=True)
        try:
            streak_before = parse_tuf_streak(page)
            print(f"[TUF] Initial streak={streak_before}")

            solve_btn = page.locator("button:has-text('Solve Problem')").first
            solve_btn.click()
            page.wait_for_load_state("domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

            problem_url = page.url
            h1 = page.locator("h1").first
            raw_title = h1.inner_text().strip() if h1.count() > 0 else ""
            if not raw_title or "CHALLENGE" in raw_title.upper() or "COMMIT" in raw_title.upper():
                raw_title = problem_url.rstrip("/").split("/")[-1].replace("-", " ").title()
            problem_title = raw_title or "takeUforward POTD"
            print(f"[TUF] Problem: {problem_title} ({problem_url})")

            select_python_language(page)
            starter = get_monaco_code(page)
            problem_text = page.inner_text("body")[:6000]

            if sol_path.exists() and "# VERIFIED_SOLUTION" in sol_path.read_text(encoding="utf-8"):
                code = sol_path.read_text(encoding="utf-8")
                max_attempts = 1
            else:
                code = ""
                max_attempts = 4

            retry_temps = (0.15, 0.35, 0.55, 0.65)
            last_error = ""

            for attempt in range(1, max_attempts + 1):
                if not code or attempt > 1:
                    temp = retry_temps[min(attempt - 1, len(retry_temps) - 1)]
                    rethink = (
                        "Rethink the algorithm from scratch rather than repeating the same failing logic.\n\n"
                        if attempt >= 2
                        else ""
                    )
                    err_section = f"Previous failure:\n{last_error}\n" if last_error else ""
                    prompt = (
                        "Solve this takeUforward Problem of the Day in optimal Python 3.\n"
                        "Keep the exact class and method signature from the starter code.\n\n"
                        f"Starter code:\n```python\n{starter}\n```\n\n"
                        f"Problem statement:\n{problem_text}\n\n"
                        f"{rethink}{err_section}"
                    )
                    raw = ask_ollama(prompt, temperature=temp)
                    code = sanitize_python_code(raw)
                    sol_path.write_text(code, encoding="utf-8")

                ok_syn, syn_err = check_local_syntax(sol_path)
                if not ok_syn:
                    last_error = f"Syntax error: {syn_err}"
                    print(f"[TUF] Attempt {attempt} syntax error: {syn_err}")
                    continue

                set_monaco_code(page, code)
                page.wait_for_timeout(1000)

                run_btn = page.locator("button[aria-label='Run Code']").first
                run_btn.click()
                page.wait_for_timeout(8000)
                run_body = page.inner_text("body")
                if any(err in run_body for err in ("Runtime Error", "SyntaxError", "Compile Error", "Compilation Error", "Wrong Answer", "Time Limit Exceeded")):
                    last_error = run_body[-1200:]
                    print(f"[TUF] Attempt {attempt} Run Code failed: {last_error[-300:]!r}")
                    continue

                submit_btn = page.locator("button[aria-label='Submit Code']").first
                submit_btn.click()
                sub_body = ""
                failed_early = False
                for _ in range(10):
                    page.wait_for_timeout(2000)
                    sub_body = page.inner_text("body")
                    if any(ok_m in sub_body for ok_m in ("Accepted", "All Test Cases Passed", "Congratulations", "Successfully Submitted")):
                        submitted = True
                        verdict_note = f"Accepted on attempt {attempt} via Playwright + Ollama."
                        page.screenshot(path=str(shot_path), full_page=False)
                        break
                    if any(err_m in sub_body for err_m in ("Wrong Answer", "Runtime Error", "Compilation Error", "Compile Error", "Time Limit Exceeded", "Your code stopped unexpectedly", "Execution ended with a runtime error")):
                        failed_early = True
                        print(f"[TUF] Attempt {attempt} Submit failed: {sub_body[-300:]!r}")
                        break
                if submitted:
                    break
                last_error = sub_body[-1200:]
                if not failed_early:
                    print(f"[TUF] Attempt {attempt} Submit did not confirm Accepted: {sub_body[-300:]!r}")

            if submitted:
                page.goto(TUF_POTD_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                streak_after = parse_tuf_streak(page)
                tracker["target_email"] = email_addr
                if streak_after >= 0:
                    tracker["streak_days"] = streak_after
                else:
                    tracker["streak_days"] = int(tracker.get("streak_days", 0)) + 1
                tracker["total_solved"] = int(tracker.get("total_solved", 0)) + 1
                tracker["last_solved_date"] = today
                tracker["last_problem"] = problem_title
                tracker["last_problem_url"] = problem_url
                save_tracker(tracker)
        except Exception as exc:
            verdict_note = f"Solver exception: {exc}"
            print(f"[TUF] {verdict_note}")
            try:
                page.screenshot(path=str(ROOT / f"debug_tuf_{slug_date}.png"))
            except Exception:
                pass
        finally:
            browser.close()

    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(f"## takeUforward POTD ({today})\n")
            fh.write(f"- **Problem:** [{problem_title}]({problem_url})\n")
            fh.write(f"- **Status:** {verdict_note}\n")
            fh.write(f"- **Streak:** {tracker.get('streak_days', 0)} days\n")

    if not (submitted or already_solved):
        sys.exit(1)


if __name__ == "__main__":
    main()
