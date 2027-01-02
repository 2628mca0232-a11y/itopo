"""Daily Unstop 30-Day POTD solver using shared Ollama/LLM + Playwright."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unstop_auth import (
    UNSTOP_CODING_URL,
    open_authenticated_session,
    parse_unstop_streak,
)

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent
TRACKER_PATH = ROOT / "streak_tracker.json"
SOLUTIONS_DIR = ROOT / "solutions"
SCREENSHOTS_DIR = ROOT / "screenshots"
CHALLENGE_DAYS = 30
OLLAMA_CLOUD_HOST = "https:" + "//" + "ollama" + ".com"
OLLAMA_LOCAL_HOST = "http:" + "//" + "127.0.0.1:11434"
UNSTOP_ORIGIN = "https:" + "//" + "unstop" + ".com/"
UNSTOP_API_MARKER = "unstop" + ".com/api/"


def today_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def load_tracker() -> dict:
    if TRACKER_PATH.exists():
        data = json.loads(TRACKER_PATH.read_text(encoding="utf-8"))
        data.setdefault("challenge_days", CHALLENGE_DAYS)
        data.setdefault("solved_dates", [])
        return data
    return {
        "challenge_days": CHALLENGE_DAYS,
        "streak_days": 0,
        "total_solved": 0,
        "last_solved_date": "",
        "last_problem": "",
        "last_problem_url": "",
        "solved_dates": [],
    }


def save_tracker(data: dict) -> None:
    TRACKER_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def sanitize_code(raw: str) -> str:
    m = re.search(r"```(?:[a-zA-Z0-9+#]*)\s*\n(.*?)```", raw, flags=re.DOTALL)
    code = m.group(1) if m else raw
    return code.strip() + "\n"


def ask_ollama(prompt: str, temperature: float = 0.15) -> str:
    explicit_host = (os.getenv("OLLAMA_HOST") or "").strip().rstrip("/")
    api_key = (os.getenv("OLLAMA_API_KEY") or os.getenv("LLM_API_KEY") or "").strip()
    explicit_model = (os.getenv("OLLAMA_MODEL") or os.getenv("LLM_MODEL") or "").strip()

    if explicit_host:
        targets = [(explicit_host, explicit_model or "qwen2.5-coder:7b")]
    elif api_key:
        cloud_models = [explicit_model] if explicit_model else [
            "qwen3-coder:480b",
            "deepseek-v3.1:671b",
            "gpt-oss:120b",
        ]
        targets = [(OLLAMA_CLOUD_HOST, m) for m in cloud_models]
        targets.append((OLLAMA_LOCAL_HOST, explicit_model or "qwen2.5-coder:7b"))
    else:
        targets = [(OLLAMA_LOCAL_HOST, explicit_model or "qwen2.5-coder:7b")]

    last_err = None
    for host, model in targets:
        url = f"{host}/api/chat"
        payload = {
            "model": model,
            "stream": False,
            "options": {"temperature": temperature},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a competitive programming expert. Return ONLY clean, runnable "
                        "code inside a single fenced code block that matches the exact starter "
                        "function/stdin signature and passes all edge cases within time limits."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if api_key and "127.0.0.1" not in host and "localhost" not in host:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = ((body.get("message") or {}).get("content") or "").strip()
            if content:
                print(f"[LLM] Received solution from {model} @ {host}", flush=True)
                return content
        except Exception as exc:
            last_err = exc
            print(f"[LLM] Target {model} @ {host} failed: {exc}", flush=True)
    raise RuntimeError(f"All Ollama/LLM targets failed: {last_err}")


def has_code_editor(page) -> bool:
    try:
        return bool(
            page.evaluate(
                """() => Boolean(
                    (window.monaco && window.monaco.editor && window.monaco.editor.getModels().length)
                    || document.querySelector('.monaco-editor')
                    || document.querySelector('.CodeMirror')
                    || document.querySelector('.ace_editor')
                    || document.querySelector('textarea[class*="code" i], textarea[class*="editor" i]')
                )"""
            )
        )
    except Exception:
        return False


def _extract_potd_url_from_json(obj) -> str:
    if isinstance(obj, dict):
        for key in ("seo_url", "public_url", "url", "question_url", "problem_url"):
            val = obj.get(key)
            if isinstance(val, str) and any(
                seg in val for seg in ("/code/practice/", "/practice/coding/", "coding-practice")
            ) and val.rstrip("/") != UNSTOP_CODING_URL.rstrip("/"):
                if val.startswith("http"):
                    return val
                return UNSTOP_ORIGIN + val.lstrip("/")
        for v in obj.values():
            found = _extract_potd_url_from_json(v)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj[:25]:
            found = _extract_potd_url_from_json(item)
            if found:
                return found
    return ""


def open_todays_potd(page, context) -> tuple[str, str, object]:
    captured_apis: list[str] = []
    discovered_api_urls: list[str] = []

    def on_response(resp):
        try:
            u = resp.url
            if UNSTOP_API_MARKER in u and resp.status == 200:
                captured_apis.append(u)
                if any(k in u.lower() for k in ("potd", "coding", "practice", "question", "challenge")):
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "json" in ct:
                        data = resp.json()
                        cand = _extract_potd_url_from_json(data)
                        if cand and cand not in discovered_api_urls:
                            discovered_api_urls.append(cand)
        except Exception:
            pass

    page.on("response", on_response)
    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(5000)

    page.evaluate("window.scrollBy(0, 600)")
    page.wait_for_timeout(2000)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(1500)

    active_page = page
    start_url = page.url.rstrip("/")

    # 0. Click the exact Solve button inside the "Problem of the day" banner card
    try:
        pages_before = len(context.pages)
        clicked_banner = active_page.evaluate(
            """() => {
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                let node;
                while ((node = walker.nextNode())) {
                    if (/problem of the day/i.test(node.textContent || '')) {
                        let el = node.parentElement;
                        for (let i = 0; i < 6 && el; i++) {
                            const btn = Array.from(el.querySelectorAll('button, a')).find(
                                b => /^solve/i.test((b.innerText || '').trim())
                            );
                            if (btn) {
                                btn.scrollIntoView({ block: 'center' });
                                btn.click();
                                return true;
                            }
                            el = el.parentElement;
                        }
                    }
                }
                return false;
            }"""
        )
        if clicked_banner:
            active_page.wait_for_timeout(4500)
            if len(context.pages) > pages_before:
                active_page = context.pages[-1]
                active_page.wait_for_load_state("domcontentloaded", timeout=30000)
                active_page.wait_for_timeout(3000)
            print(f"[UNSTOP] Clicked POTD banner Solve button -> {active_page.url}", flush=True)
    except Exception as exc:
        print(f"[UNSTOP] POTD banner click attempt failed: {exc}", flush=True)

    # 1. Fallback DOM locators if banner click did not navigate
    if active_page.url.rstrip("/") == start_url and not has_code_editor(active_page):
        potd_locators = [
            "a:has-text('Problem of the Day')",
            "a:has-text('POTD')",
            "button:has-text('Solve Now')",
            "button:has-text('Solve Problem')",
            "button:has-text('Solve')",
            "a:has-text('Solve Now')",
            "a:has-text('Solve')",
            "a[href*='/code/practice/']",
            "a[href*='/practice/coding/']",
            "[class*='potd' i] button, [class*='potd' i] a",
            "text=/Problem of the Day/i",
        ]
        for sel in potd_locators:
            loc = active_page.locator(sel)
            if loc.count() > 0:
                try:
                    pages_before = len(context.pages)
                    loc.first.scroll_into_view_if_needed(timeout=5000)
                    loc.first.click(timeout=10000)
                    active_page.wait_for_timeout(4500)
                    if len(context.pages) > pages_before:
                        active_page = context.pages[-1]
                        active_page.wait_for_load_state("domcontentloaded", timeout=30000)
                        active_page.wait_for_timeout(3000)
                    if active_page.url.rstrip("/") != start_url or has_code_editor(active_page):
                        print(f"[UNSTOP] Navigated via selector `{sel}` -> {active_page.url}", flush=True)
                        break
                except Exception:
                    continue

    # 2. Fallback: navigate to any problem URL discovered in XHR API responses
    if active_page.url.rstrip("/") == start_url and not has_code_editor(active_page):
        for cand_url in discovered_api_urls:
            print(f"[UNSTOP] Trying API-discovered problem URL: {cand_url}", flush=True)
            active_page.goto(cand_url, wait_until="domcontentloaded", timeout=60000)
            try:
                active_page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            active_page.wait_for_timeout(4000)
            if has_code_editor(active_page):
                break

    for _ in range(5):
        if has_code_editor(active_page):
            break
        active_page.wait_for_timeout(3000)

    if not has_code_editor(active_page):
        diag = active_page.evaluate(
            """() => {
                const links = Array.from(document.querySelectorAll('a[href], button'))
                    .map(el => ({
                        tag: el.tagName,
                        text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60),
                        href: el.getAttribute('href') || ''
                    }))
                    .filter(x => x.text || x.href)
                    .slice(0, 30);
                return {
                    url: location.href,
                    title: document.title,
                    bodyHead: (document.body ? document.body.innerText : '').slice(0, 1000),
                    links
                };
            }"""
        )
        print(f"[UNSTOP-DEBUG] Captured APIs ({len(captured_apis)}): {captured_apis[:15]}", flush=True)
        print(f"[UNSTOP-DEBUG] API candidate URLs: {discovered_api_urls[:5]}", flush=True)
        print(f"[UNSTOP-DEBUG] Page state: url={diag.get('url')} title={diag.get('title')}", flush=True)
        print(f"[UNSTOP-DEBUG] Links/Buttons: {json.dumps(diag.get('links', []), ensure_ascii=False)}", flush=True)
        print(f"[UNSTOP-DEBUG] Body head: {diag.get('bodyHead', '')!r}", flush=True)
        active_page.screenshot(path=str(ROOT / "debug_unstop_failure.png"), full_page=False)
        raise RuntimeError(
            f"Could not open an Unstop problem page with a code editor (stayed at {active_page.url})."
        )

    title = ""
    for h_sel in ("h1", "h2", "[class*='title' i]"):
        loc = active_page.locator(h_sel)
        if loc.count() > 0:
            txt = (loc.first.inner_text() or "").strip()
            if len(txt) >= 3:
                title = txt.splitlines()[0].strip()
                break
    return title or "Unstop POTD", active_page.url, active_page


def select_python_language(page) -> None:
    for sel in (
        "button:has-text('GCC')",
        "div:has-text('C (GCC')",
        "[class*='lang' i]",
        "button:has-text('Python')",
        "div[role='button']:has-text('C++')",
        "div[role='button']:has-text('Java')",
        "select",
    ):
        loc = page.locator(sel)
        if loc.count() > 0:
            try:
                tag = loc.first.evaluate("el => el.tagName")
                if tag == "SELECT":
                    for opt in ("Python 3", "Python3", "Python"):
                        try:
                            loc.first.select_option(label=opt)
                            return
                        except Exception:
                            pass
                else:
                    loc.first.click(timeout=4000)
                    page.wait_for_timeout(800)
                    py_opt = page.locator("text=/Python/i").first
                    if py_opt.count() > 0:
                        py_opt.click(timeout=4000)
                        page.wait_for_timeout(800)
                        return
            except Exception:
                continue


def read_editor_code(page) -> str:
    try:
        val = page.evaluate(
            """() => {
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models && models.length) return models[0].getValue();
                }
                const cm = document.querySelector('.CodeMirror');
                if (cm && cm.CodeMirror) return cm.CodeMirror.getValue();
                const aceEl = document.querySelector('.ace_editor');
                if (aceEl && window.ace) return window.ace.edit(aceEl).getValue();
                const monacoLines = document.querySelector('.monaco-editor .view-lines');
                if (monacoLines) return monacoLines.innerText;
                const ta = document.querySelector('textarea');
                return ta ? ta.value : '';
            }"""
        )
        return (val or "").strip()
    except Exception:
        return ""


def write_editor_code(page, code: str) -> bool:
    try:
        ok = page.evaluate(
            """(code) => {
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models && models.length) {
                        models[0].setValue(code);
                        return true;
                    }
                }
                const cm = document.querySelector('.CodeMirror');
                if (cm && cm.CodeMirror) {
                    cm.CodeMirror.setValue(code);
                    return true;
                }
                const aceEl = document.querySelector('.ace_editor');
                if (aceEl && window.ace) {
                    window.ace.edit(aceEl).setValue(code, -1);
                    return true;
                }
                return false;
            }""",
            code,
        )
        if ok:
            return True

        monaco_el = page.locator(".monaco-editor .view-lines, .monaco-editor").first
        if monaco_el.count() > 0:
            monaco_el.click(timeout=5000)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(code)
            return True

        ta = page.locator("textarea").first
        if ta.count() > 0:
            ta.fill(code)
            return True
        return False
    except Exception:
        return False


def submission_accepted(page_text: str) -> bool:
    low = page_text.lower()
    return any(
        marker in low
        for marker in (
            "accepted",
            "all test cases passed",
            "100% test cases passed",
            "submission successful",
            "congratulations",
        )
    )


def main() -> None:
    today = today_ist_str()
    tracker = load_tracker()
    if tracker.get("last_solved_date") == today:
        print(f"[UNSTOP] Already solved today ({today}).", flush=True)
        return

    if int(tracker.get("total_solved", 0)) >= int(tracker.get("challenge_days", CHALLENGE_DAYS)):
        print("[UNSTOP] 30-Day POTD challenge already completed (30/30).", flush=True)
        return

    email_addr = (os.getenv("UNSTOP_EMAIL") or os.getenv("TRAILHEAD_EMAIL") or "").strip()
    SOLUTIONS_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, context, page = open_authenticated_session(p, email_addr, prefer_saved=True)
        try:
            title, problem_url, active_page = open_todays_potd(page, context)
            print(f"[UNSTOP] Today's POTD: {title} -> {problem_url}", flush=True)
            select_python_language(active_page)

            statement = (active_page.inner_text("body") or "")[:9000]
            starter = read_editor_code(active_page)
            feedback = ""
            solved = False
            final_code = ""

            for attempt in range(1, 4):
                prompt = (
                    f"Solve this Unstop Problem of the Day in Python 3.\n\n"
                    f"Problem Title: {title}\n\n"
                    f"Problem Statement & Examples:\n{statement}\n\n"
                    f"Starter Code in Editor:\n```python\n{starter}\n```\n"
                )
                if feedback:
                    prompt += (
                        f"\nPrevious attempt failed with feedback:\n{feedback}\n"
                        f"Fix the bug and return the full corrected Python 3 code."
                    )

                raw = ask_ollama(prompt, temperature=0.1 if attempt == 1 else 0.25)
                final_code = sanitize_code(raw)
                if not write_editor_code(active_page, final_code):
                    raise RuntimeError("Could not inject code into Unstop code editor.")
                active_page.wait_for_timeout(1200)

                submit_btn = active_page.locator("button:has-text('Submit'), button:has-text('Submit Code')").first
                submit_btn.click(timeout=15000)
                active_page.wait_for_timeout(10000)

                body_after = active_page.inner_text("body") or ""
                if submission_accepted(body_after):
                    solved = True
                    print(f"[UNSTOP] Accepted on attempt {attempt}!", flush=True)
                    break
                feedback = body_after[-2000:]
                print(f"[UNSTOP] Attempt {attempt} not accepted yet; retrying...", flush=True)

            if not solved:
                active_page.screenshot(path=str(ROOT / "debug_unstop_failure.png"), full_page=False)
                raise RuntimeError(f"Unstop POTD '{title}' was not accepted after 3 attempts.")

            slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:50] or "potd"
            sol_file = SOLUTIONS_DIR / f"{today}_{slug}.py"
            sol_file.write_text(final_code, encoding="utf-8")
            active_page.screenshot(path=str(SCREENSHOTS_DIR / f"{today}_accepted.png"), full_page=False)

            live_streak = parse_unstop_streak(active_page)
            tracker["last_solved_date"] = today
            tracker["last_problem"] = title
            tracker["last_problem_url"] = problem_url
            if today not in tracker["solved_dates"]:
                tracker["solved_dates"].append(today)
            tracker["total_solved"] = len(tracker["solved_dates"])
            tracker["streak_days"] = max(live_streak, tracker["total_solved"])
            save_tracker(tracker)
            print(
                f"[UNSTOP] Updated tracker: Day {tracker['total_solved']}/{tracker['challenge_days']} "
                f"(streak={tracker['streak_days']})",
                flush=True,
            )
        finally:
            browser.close()


if __name__ == "__main__":
    main()
