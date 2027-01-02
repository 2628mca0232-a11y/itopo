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
CHALLENGE_DAYS = 30
OLLAMA_CLOUD_HOST = "https:" + "//" + "ollama" + ".com"
OLLAMA_LOCAL_HOST = "http:" + "//" + "127.0.0.1:11434"
UNSTOP_ORIGIN = "https:" + "//" + "unstop" + ".com/"
UNSTOP_API_MARKER = "unstop" + ".com/api/"

GENERIC_HEADINGS = {
    "problem statement",
    "input format",
    "output format",
    "constraints",
    "sample testcases",
    "sample test cases",
    "sample input",
    "sample output",
    "explanation",
    "test cases",
    "problem",
    "solution",
    "submissions",
}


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
    m = re.search(r"```(?:[a-zA-Z0-9+#_-]*)\s*\n(.*?)```", raw, flags=re.DOTALL)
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
                        "code inside a single fenced code block in the exact requested programming "
                        "language that matches the exact starter function/stdin signature and "
                        "passes all edge cases within time limits."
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


def extract_problem_title(page) -> str:
    try:
        doc_title = (page.title() or "").strip()
        if doc_title:
            head = re.split(r"\s*[|\-–]\s*", doc_title)[0].strip()
            if head and head.lower() not in GENERIC_HEADINGS and "unstop" not in head.lower():
                return head
    except Exception:
        pass
    try:
        for h_sel in ("header h1", "header h2", "h1", "h2", "[class*='title' i]"):
            loc = page.locator(h_sel)
            for idx in range(min(loc.count(), 6)):
                txt = (loc.nth(idx).inner_text() or "").strip()
                first_line = txt.splitlines()[0].strip() if txt else ""
                if len(first_line) >= 3 and first_line.lower() not in GENERIC_HEADINGS:
                    return first_line
    except Exception:
        pass
    return "Unstop POTD"


def open_todays_potd(page, context) -> tuple[str, str, object]:
    captured_apis: list[str] = []
    discovered_potd_urls: list[str] = []

    def on_response(resp):
        try:
            u = resp.url
            if UNSTOP_API_MARKER in u and resp.status == 200:
                captured_apis.append(u)
                if any(k in u.lower() for k in ("potd", "problem-of-the-day", "daily")):
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "json" in ct:
                        data = resp.json()
                        cand = _extract_potd_url_from_json(data)
                        if cand and cand not in discovered_potd_urls:
                            discovered_potd_urls.append(cand)
        except Exception:
            pass

    page.on("response", on_response)
    page.goto(UNSTOP_CODING_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(4000)

    try:
        page.locator("text=/Problem of the day/i").first.wait_for(state="visible", timeout=12000)
        page.wait_for_timeout(1500)
    except Exception:
        pass

    active_page = page
    start_url = page.url.rstrip("/")

    # 0. Strictly click the Solve button inside the compact "Problem of the day" banner card
    try:
        pages_before = len(context.pages)
        banner_result = active_page.evaluate(
            """() => {
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                let node;
                while ((node = walker.nextNode())) {
                    if (/problem of the day/i.test(node.textContent || '')) {
                        let el = node.parentElement;
                        for (let i = 0; i < 6 && el; i++) {
                            const rect = el.getBoundingClientRect();
                            if (rect.height > 360) break;
                            const btns = Array.from(el.querySelectorAll('button, a, [role="button"]')).filter(
                                b => /^(solve(\\s+now|\\s+problem)?|continue|resume|try\\s+again|solved)$/i.test((b.innerText || '').trim())
                            );
                            if (btns.length === 1) {
                                const bannerText = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 160);
                                btns[0].scrollIntoView({ block: 'center' });
                                btns[0].click();
                                return { clicked: true, bannerText };
                            }
                            el = el.parentElement;
                        }
                    }
                }
                return { clicked: false, bannerText: '' };
            }"""
        )
        if banner_result and banner_result.get("clicked"):
            active_page.wait_for_timeout(4500)
            if len(context.pages) > pages_before:
                active_page = context.pages[-1]
                active_page.wait_for_load_state("domcontentloaded", timeout=30000)
                active_page.wait_for_timeout(3000)
            print(
                f"[UNSTOP] Clicked POTD banner ({banner_result.get('bannerText')!r}) -> {active_page.url}",
                flush=True,
            )
        else:
            print("[UNSTOP] Strict POTD banner card Solve button not found on first pass.", flush=True)
    except Exception as exc:
        print(f"[UNSTOP] POTD banner click attempt failed: {exc}", flush=True)

    # 1. Fallback: only POTD-specific DOM selectors (never generic table 'Solve' buttons)
    if active_page.url.rstrip("/") == start_url and not has_code_editor(active_page):
        potd_locators = [
            "[class*='potd' i] button:has-text('Solve'), [class*='potd' i] button:has-text('Continue'), [class*='potd' i] a:has-text('Solve'), [class*='potd' i] a:has-text('Continue')",
            "a:has-text('Problem of the Day')",
            "a:has-text('POTD')",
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
                        print(f"[UNSTOP] Navigated via POTD selector `{sel}` -> {active_page.url}", flush=True)
                        break
                except Exception:
                    continue

    # 2. Fallback: navigate to any POTD-specific URL discovered in XHR API responses
    if active_page.url.rstrip("/") == start_url and not has_code_editor(active_page):
        for cand_url in discovered_potd_urls:
            print(f"[UNSTOP] Trying API-discovered POTD URL: {cand_url}", flush=True)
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
        print(f"[UNSTOP-DEBUG] API POTD candidate URLs: {discovered_potd_urls[:5]}", flush=True)
        print(f"[UNSTOP-DEBUG] Page state: url={diag.get('url')} title={diag.get('title')}", flush=True)
        print(f"[UNSTOP-DEBUG] Links/Buttons: {json.dumps(diag.get('links', []), ensure_ascii=False)}", flush=True)
        print(f"[UNSTOP-DEBUG] Body head: {diag.get('bodyHead', '')!r}", flush=True)
        active_page.screenshot(path=str(ROOT / "debug_unstop_failure.png"), full_page=False)
        raise RuntimeError(
            f"Could not open today's Unstop POTD page with a code editor (stayed at {active_page.url})."
        )

    title = extract_problem_title(active_page)
    return title, active_page.url, active_page


def read_language_dropdown_label(page) -> str:
    try:
        return (
            page.evaluate(
                """() => {
                    const langRe = /^(C\\s*\\(|C\\+\\+|Python|Java\\b|JavaScript|TypeScript|Go\\b|Rust|Kotlin|Swift|C#|Ruby|PHP)/i;
                    let best = '';
                    let bestArea = Infinity;
                    for (const el of document.querySelectorAll('button, div, span, select, mat-select')) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width < 30 || rect.height < 16 || rect.top < 0 || rect.top > 180) continue;
                        const txt = (el.innerText || el.value || '').trim().replace(/\\s+/g, ' ');
                        if (!txt || txt.length > 45 || !langRe.test(txt)) continue;
                        const area = rect.width * rect.height;
                        if (area < bestArea) {
                            bestArea = area;
                            best = txt;
                        }
                    }
                    return best;
                }"""
            )
            or ""
        ).strip()
    except Exception:
        return ""


def select_python_language(page) -> str:
    before = read_language_dropdown_label(page)
    print(f"[UNSTOP] Initial language dropdown: {before!r}", flush=True)
    if re.search(r"python", before, re.I):
        return before

    # 1. Try native <select> first
    try:
        sel_loc = page.locator("select")
        if sel_loc.count() > 0:
            for opt in ("Python 3", "Python3", "Python (3.8.1)", "Python"):
                try:
                    sel_loc.first.select_option(label=opt)
                    page.wait_for_timeout(2000)
                    after = read_language_dropdown_label(page)
                    if re.search(r"python", after, re.I):
                        print(f"[UNSTOP] Switched language via <select> -> {after!r}", flush=True)
                        return after
                except Exception:
                    pass
    except Exception:
        pass

    # 2. Click the exact smallest visible language trigger in the top bar (top <= 180px)
    try:
        clicked_trigger = page.evaluate(
            """() => {
                const langRe = /^(C\\s*\\(|C\\+\\+|Python|Java\\b|JavaScript|TypeScript|Go\\b|Rust|Kotlin|Swift|C#|Ruby|PHP)/i;
                let bestEl = null;
                let bestArea = Infinity;
                for (const el of document.querySelectorAll('button, div, span, mat-select')) {
                    const rect = el.getBoundingClientRect();
                    if (rect.width < 30 || rect.height < 16 || rect.top < 0 || rect.top > 180) continue;
                    const txt = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!txt || txt.length > 45 || !langRe.test(txt)) continue;
                    const area = rect.width * rect.height;
                    if (area < bestArea) {
                        bestArea = area;
                        bestEl = el;
                    }
                }
                if (bestEl) {
                    const target = bestEl.closest('button, mat-select, [role="button"], [role="combobox"]') || bestEl;
                    target.click();
                    return (target.innerText || '').trim();
                }
                return '';
            }"""
        )
        if clicked_trigger:
            page.wait_for_timeout(1000)
            picked = page.evaluate(
                """() => {
                    const cands = [];
                    for (const el of document.querySelectorAll(
                        'mat-option, [role="option"], [role="menuitem"], li, button, div, span'
                    )) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width < 30 || rect.height < 14 || rect.top < 40) continue;
                        const txt = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                        if (!txt || txt.length > 45) continue;
                        if (/^python/i.test(txt)) {
                            cands.push({ el, txt, area: rect.width * rect.height, isPy3: /python\\s*3/i.test(txt) });
                        }
                    }
                    cands.sort((a, b) => (b.isPy3 - a.isPy3) || (a.area - b.area));
                    if (cands.length) {
                        cands[0].el.click();
                        return cands[0].txt;
                    }
                    return '';
                }"""
            )
            if picked:
                page.wait_for_timeout(2500)
                after = read_language_dropdown_label(page)
                print(f"[UNSTOP] Clicked language option {picked!r} -> dropdown now {after!r}", flush=True)
                return after or picked
    except Exception as exc:
        print(f"[UNSTOP] Language switch warning: {exc}", flush=True)

    return read_language_dropdown_label(page) or before


def detect_active_language(dropdown_label: str, starter_code: str) -> tuple[str, str, str]:
    """Return (display_lang, code_fence, file_ext) matching the actual editor language."""
    lbl = (dropdown_label or "").lower()
    code = starter_code or ""
    if "python" in lbl or re.search(r"^\s*def\s+\w+\s*\(", code, re.M):
        return "Python 3", "python", ".py"
    if "c++" in lbl or "cpp" in lbl or "#include <iostream>" in code or "bits/stdc++.h" in code:
        return "C++", "cpp", ".cpp"
    if "java" in lbl and "javascript" not in lbl or "public class " in code:
        return "Java", "java", ".java"
    if re.search(r"\bc\s*\(", lbl) or lbl.strip() == "c" or "#include <stdio.h>" in code:
        return "C (GCC)", "c", ".c"
    if "javascript" in lbl or "node" in lbl:
        return "JavaScript", "javascript", ".js"
    return "Python 3", "python", ".py"


def read_editor_code(page) -> str:
    try:
        val = page.evaluate(
            """() => {
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models && models.length) {
                        for (let i = models.length - 1; i >= 0; i--) {
                            const v = models[i].getValue();
                            if (v && v.trim()) return v;
                        }
                        return models[0].getValue();
                    }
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
                        for (const m of models) {
                            m.setValue(code);
                        }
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
    if any(
        marker in low
        for marker in (
            "accepted",
            "all test cases passed",
            "100% test cases passed",
            "submission successful",
            "successfully submitted",
            "congratulations",
            "correct answer",
            "score - 100/100",
        )
    ):
        return True
    if re.search(r"(?<!\d)100\s*/\s*100\b", low):
        return True
    return False


def click_confirm_if_present(page) -> None:
    for sel in (
        "button:has-text('Confirm')",
        "button:has-text('Yes, Submit')",
        "button:has-text('Yes')",
        "button:has-text('Proceed')",
    ):
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible(timeout=500):
                loc.first.click(timeout=3000)
                print(f"[UNSTOP] Clicked submit confirmation button via `{sel}`", flush=True)
                return
        except Exception:
            continue


def wait_for_judge_verdict(page, before_text: str, timeout_s: int = 36) -> tuple[bool, str]:
    pending_markers = ("compiling", "processing", "evaluating", "running test")
    verdict_markers = (
        "accepted",
        "wrong answer",
        "compilation error",
        "compile error",
        "runtime error",
        "time limit",
        "memory limit",
        "all test cases",
        "test cases passed",
        "failed",
        "congratulations",
        "score - 100/100",
        "error:",
    )
    last_body = ""
    saw_pending = False
    steps = max(1, timeout_s // 2)
    for step in range(steps):
        page.wait_for_timeout(2000)
        if step == 0:
            click_confirm_if_present(page)
        last_body = page.inner_text("body") or ""
        new_diff = extract_verdict_snippet(before_text, last_body).lower()
        if any(p in new_diff for p in pending_markers):
            saw_pending = True
            continue
        if submission_accepted(new_diff) or submission_accepted(last_body):
            return True, last_body
        if step >= 3 and (saw_pending or any(m in new_diff for m in verdict_markers)):
            if any(m in new_diff for m in verdict_markers):
                return False, last_body
    return submission_accepted(last_body), last_body


def extract_verdict_snippet(before_text: str, after_text: str) -> str:
    before_lines = {ln.strip() for ln in before_text.splitlines() if ln.strip()}
    new_lines = [ln.strip() for ln in after_text.splitlines() if ln.strip() and ln.strip() not in before_lines]
    if new_lines:
        return " | ".join(new_lines)[:1500]
    return after_text[-1500:]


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

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, context, page = open_authenticated_session(p, email_addr, prefer_saved=True)
        try:
            title, problem_url, active_page = open_todays_potd(page, context)
            print(f"[UNSTOP] Today's POTD: {title} -> {problem_url}", flush=True)
            lang_label = select_python_language(active_page)

            statement = (active_page.inner_text("body") or "")[:9000]
            starter = read_editor_code(active_page)
            active_lang, code_fence, file_ext = detect_active_language(lang_label, starter)
            print(
                f"[UNSTOP] Active language: {active_lang} (dropdown={lang_label!r}) | "
                f"starter_len={len(starter)} | starter_head={starter[:180]!r}",
                flush=True,
            )

            feedback = ""
            solved = False
            final_code = ""

            for attempt in range(1, 4):
                prompt = (
                    f"Solve this Unstop Problem of the Day in {active_lang}.\n"
                    f"IMPORTANT: Write valid {active_lang} code that matches the exact starter "
                    f"code structure, function signature, and input/output format shown below.\n\n"
                    f"Problem Title: {title}\n\n"
                    f"Problem Statement & Examples:\n{statement}\n\n"
                    f"Starter Code in Editor ({active_lang}):\n```{code_fence}\n{starter}\n```\n"
                )
                if feedback:
                    prompt += (
                        f"\nPrevious attempt failed with judge feedback:\n{feedback}\n"
                        f"Fix the bug and return the full corrected {active_lang} code."
                    )

                raw = ask_ollama(prompt, temperature=0.1 if attempt == 1 else 0.25)
                final_code = sanitize_code(raw)
                if not write_editor_code(active_page, final_code):
                    raise RuntimeError("Could not inject code into Unstop code editor.")
                active_page.wait_for_timeout(1200)
                verified_code = read_editor_code(active_page)
                print(
                    f"[UNSTOP] Attempt {attempt}: injected_len={len(final_code)} "
                    f"verified_editor_len={len(verified_code)}",
                    flush=True,
                )

                before_submit = active_page.inner_text("body") or ""
                submit_btn = active_page.locator("button:has-text('Submit Code'), button:has-text('Submit')").first
                submit_btn.click(timeout=15000)

                accepted, body_after = wait_for_judge_verdict(active_page, before_submit, timeout_s=36)
                if accepted:
                    solved = True
                    print(f"[UNSTOP] Accepted on attempt {attempt}!", flush=True)
                    break

                verdict_snippet = extract_verdict_snippet(before_submit, body_after)
                feedback = verdict_snippet
                print(
                    f"[UNSTOP] Attempt {attempt} not accepted yet. Verdict/diff: {verdict_snippet[:600]!r}",
                    flush=True,
                )

            if not solved:
                active_page.screenshot(path=str(ROOT / "debug_unstop_failure.png"), full_page=False)
                raise RuntimeError(f"Unstop POTD '{title}' was not accepted after 3 attempts.")

            slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:50] or "potd"
            sol_file = SOLUTIONS_DIR / f"{today}_{slug}{file_ext}"
            sol_file.write_text(final_code, encoding="utf-8")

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
