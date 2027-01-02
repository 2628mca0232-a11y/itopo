"""Daily Trailhead Quest runner (assisted study/checklist mode + opt-in auto_quiz mode)."""

from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from config import (
    DAILY_MIN_UNITS,
    DAILY_TARGET_UNITS,
    END_DATE,
    IST,
    TARGET_EMAIL,
    TODO_HANDS_ON_PATH,
    TRACKER_PATH,
    UTC,
    VALID_MODES,
    Quest, QUESTS,
    active_quests,
    all_active_quests_complete,
    compute_daily_cap,
)
from gmail_otp import GmailTokenExpiredError
from recovery import ask_llm, check_llm_status
from trailhead_auth import (
    CaptchaBlockedError,
    OnboardingIncompleteError,
    WrongAccountError,
    check_onboarding_wall,
    detect_captcha,
    open_authenticated_session,
)

try:
    from verify_and_notify import DEEP_TEXT_JS, _discover_profile_url, parse_profile_stats_text
except Exception:
    DEEP_TEXT_JS = ""
    _discover_profile_url = None
    parse_profile_stats_text = None
HANDS_ON_MARKERS = (
    "hands-on challenge",
    "verify step to earn",
    "check challenge to earn",
    "this badge requires a new custom",
)

QUIZ_MARKERS = (
    "check the quiz",
    "quiz to earn",
    "take the quiz",
    "multiple-choice",
)

SHADOW_QUERY_HELPER = """
function queryAllDeep(selector, root = document) {
    const out = [];
    const visit = (node) => {
        if (!node) return;
        try {
            if (node.querySelectorAll) {
                for (const el of node.querySelectorAll(selector)) out.push(el);
            }
            const all = node.querySelectorAll ? node.querySelectorAll('*') : [];
            for (const el of all) {
                if (el.shadowRoot) visit(el.shadowRoot);
            }
        } catch (e) {}
    };
    visit(root);
    return out;
}

function getDeepText(root = document.body) {
    if (!root) return '';
    let parts = [];
    const walk = (node) => {
        if (!node) return;
        if (node.nodeType === 3) {
            const t = (node.nodeValue || '').trim();
            if (t) parts.push(t);
            return;
        }
        if (node.nodeType === 1) {
            const tag = node.tagName;
            if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') return;
            if (node.shadowRoot) {
                for (const c of node.shadowRoot.childNodes) walk(c);
            }
        }
        if (node.childNodes) {
            for (const c of node.childNodes) walk(c);
        }
    };
    walk(root);
    return parts.join(' ');
}
"""


def load_tracker() -> dict:
    if TRACKER_PATH.exists():
        data = json.loads(TRACKER_PATH.read_text(encoding="utf-8"))
        data.setdefault("processed_unit_urls", [])
        return data
    return {
        "last_run_date": "",
        "last_run_mode": "assisted",
        "last_status": "PENDING",
        "units_completed_today": 0,
        "total_units_completed": 0,
        "processed_unit_urls": [],
        "quests": {},
    }


def save_tracker(tracker: dict) -> None:
    TRACKER_PATH.write_text(json.dumps(tracker, indent=2) + "\n", encoding="utf-8")


def persist_verified_profile(page, tracker: dict) -> None:
    if not (parse_profile_stats_text and _discover_profile_url and DEEP_TEXT_JS):
        return
    try:
        page.goto("https://trailhead.salesforce.com/today", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        deep_txt = page.evaluate(DEEP_TEXT_JS) or ""
        stats = parse_profile_stats_text(deep_txt) or {}
        profile_url = _discover_profile_url(page)
        existing = dict(tracker.get("verified_profile") or {})
        for key in ("badges", "points", "trails", "rank"):
            if stats.get(key) is not None:
                existing[key] = stats[key]
        if profile_url:
            existing["profile_url"] = profile_url
        existing["checked_at"] = datetime.now(UTC).isoformat()
        tracker["verified_profile"] = existing
        save_tracker(tracker)
    except Exception as exc:
        print(f"[PROFILE] Could not persist verified_profile: {exc}", flush=True)

def write_summary(markdown_text: str) -> None:
    print(markdown_text, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(markdown_text + "\n")


def get_page_deep_text(page) -> str:
    try:
        deep = page.evaluate(f"() => {{ {SHADOW_QUERY_HELPER} return getDeepText(document.body); }}") or ""
        if deep.strip():
            return deep
    except Exception:
        pass
    return page.inner_text("main") if page.locator("main").count() else page.inner_text("body")


def is_unit_already_completed(unit_body: str) -> bool:
    low = unit_body.lower()
    if any(
        m in low
        for m in (
            "points earned",
            "you've completed this unit",
            "you completed this unit",
            "completed this unit",
        )
    ):
        return True
    return bool(re.search(r"\bcompleted\s+\d{1,2}/\d{1,2}/\d{4}\b", low))


def classify_unit_type(unit_body: str, *, has_quiz_questions: bool = False) -> str:
    low = unit_body.lower()
    if any(m in low for m in ("verify step to earn", "check challenge to earn")):
        return "HANDS_ON_ORG"
    if has_quiz_questions:
        return "QUIZ"
    if any(marker in low for marker in QUIZ_MARKERS):
        return "QUIZ"
    if any(marker in low for marker in HANDS_ON_MARKERS):
        return "HANDS_ON_ORG"
    return "QUIZ"


def parse_trailmix_progress(page_text: str) -> int:
    match = re.search(r"(\d{1,3})\s*%\s*complet(?:e|ed)", page_text, re.I)
    if match:
        return min(100, int(match.group(1)))
    return 0


def click_trailmix_mark_complete(page) -> int:
    """Click visible 'Follow' and 'Mark as Complete' buttons on Trailmix task/link items."""
    try:
        clicked = page.evaluate(
            f"""() => {{
                {SHADOW_QUERY_HELPER}
                const btns = queryAllDeep("button, tds-button, lwc-button, lightning-button, [role='button']");
                let count = 0;
                for (const b of btns) {{
                    const txt = ((b.innerText || b.textContent || '') + ' ' + ((b.getAttribute && b.getAttribute('label')) || '')).trim().toLowerCase();
                    if (txt === 'follow' || txt === 'mark as complete') {{
                        const target = (b.shadowRoot && b.shadowRoot.querySelector('button')) || b;
                        target.scrollIntoView({{ block: 'center' }});
                        target.click();
                        count++;
                    }}
                }}
                return count;
            }}"""
        ) or 0
        if clicked:
            page.wait_for_timeout(1500)
            print(f"[TRAILMIX] Clicked {clicked} 'Follow'/'Mark as Complete' button(s).", flush=True)
        return int(clicked)
    except Exception:
        return 0


def discover_live_quests(page, known_quests: list[Quest], now_utc: datetime) -> list[Quest]:
    """Auto-discover newly published Trailblazer Quests/Trailmixes from /quests."""
    known_urls = {q.url.rstrip("/").lower() for q in known_quests}
    known_slugs = {q.slug.lower() for q in known_quests}
    discovered: list[Quest] = []
    try:
        page.goto("https://trailhead.salesforce.com/quests", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3500)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1500)
        links = page.evaluate(
            f"""() => {{
                {SHADOW_QUERY_HELPER}
                const out = [];
                const seen = new Set();
                for (const a of queryAllDeep("a[href*='/trailmixes/']")) {{
                    const href = (a.href || '').split('#')[0].split('?')[0].replace(/\\/+$/, '');
                    if (!href || seen.has(href)) continue;
                    const text = (a.innerText || a.textContent || '').trim().replace(/\\s+/g, ' ');
                    seen.add(href);
                    out.push({{ title: text.slice(0, 120), url: href }});
                }}
                return out;
            }}"""
        ) or []
        for item in links:
            href = (item.get("url") or "").rstrip("/")
            if not href or href.lower() in known_urls:
                continue
            slug = href.rstrip("/").split("/")[-1].lower()
            if not slug or slug in known_slugs:
                continue
            title = (item.get("title") or "").strip()
            if not title or title.lower() in {"learn more", "start now", "get started", "view quest"}:
                title = slug.replace("-", " ").title()
            known_urls.add(href.lower())
            known_slugs.add(slug)
            discovered.append(
                Quest(
                    slug=slug,
                    name=title,
                    prize="Auto-discovered Trailblazer Quest",
                    points=0,
                    deadline_utc=now_utc + timedelta(days=30),
                    url=href,
                    priority_tier="LATER",
                )
            )
        if discovered:
            print(f"[DISCOVER] Auto-discovered {len(discovered)} new quest(s) from /quests: {[q.slug for q in discovered]}", flush=True)
    except Exception as exc:
        print(f"[DISCOVER] Could not scan /quests: {exc}", flush=True)
    return discovered

def _is_unit_url(url: str) -> bool:
    parts = [p for p in urlparse(url).path.split("/") if p]
    # e.g. /content/learn/modules/<mod>/<unit> (5 segments) or /en/content/learn/modules/<mod>/<unit> (6 segments)
    if "learn" in parts:
        idx = parts.index("learn")
        tail = parts[idx + 1 :]
        return len(tail) >= 3 and tail[0] in {"modules", "projects"}
    return False


def extract_incomplete_units(page, *, units_only: bool = False) -> list[dict[str, str]]:
    """Extract incomplete Trailhead /content/learn/ links across normal DOM and Shadow DOM."""
    try:
        items = page.evaluate(
            f"""() => {{
                {SHADOW_QUERY_HELPER}
                const links = queryAllDeep("a[href*='/content/learn/']");
                const seen = new Set();
                const out = [];
                for (const a of links) {{
                    const href = (a.href || '').split('#')[0].split('?')[0];
                    if (!href || seen.has(href)) continue;
                    const text = (a.innerText || a.textContent || '').trim();
                    if (!text || text.length < 3) continue;
                    const container = a.closest('li, article, tr, [class*="item"], [class*="card"]') || a.parentElement;
                    const cardText = ((container && container.innerText) || '').toLowerCase();
                    const isDoneCard = (
                        /\\b100\\s*%/.test(cardText) ||
                        /(?:^|\\n)\\s*completed\\s*(?:$|\\n)/.test(cardText) ||
                        cardText.includes('you completed')
                    );
                    if (isDoneCard) continue;
                    seen.add(href);
                    out.push({{ title: text.slice(0, 120), url: href }});
                }}
                return out;
            }}"""
        )
        items = items or []
        if units_only:
            return [it for it in items if _is_unit_url(it["url"])]
        return items
    except Exception:
        return []


def _is_module_url(url: str) -> bool:
    parts = [p for p in urlparse(url).path.split("/") if p]
    if "learn" in parts:
        idx = parts.index("learn")
        tail = parts[idx + 1 :]
        return len(tail) == 2 and tail[0] in {"modules", "projects"}
    return False
    

def iter_item_units(page, item: dict[str, str], depth: int = 0):
    url = item["url"]
    if "maintain-your-salesforce-certifications" in url or "/superbadges/" in url:
        return
    if _is_unit_url(url):
        yield item
        return
    if depth >= 2:
        return
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3500)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1200)
        children = extract_incomplete_units(page, units_only=True)
        if children:
            print(f"[MODULE] Expanded '{item['title']}' -> {len(children)} incomplete units", flush=True)
            for child in children:
                yield child
            return
        if "/trails/" in url:
            click_trailmix_mark_complete(page)
            mods = [
                m for m in extract_incomplete_units(page, units_only=False)
                if _is_module_url(m["url"]) and m["url"] != url
            ]
            print(f"[TRAIL] Expanded '{item['title']}' -> {len(mods)} incomplete modules (completing all)", flush=True)
            for mod in mods:
                yield from iter_item_units(page, mod, depth=depth + 1)
    except Exception as exc:
        print(f"[MODULE] Could not expand {url}: {exc}", flush=True)
    
def build_assisted_guide(quest: Quest, unit_title: str, unit_type: str, unit_body: str) -> str:
    prompt = (
        f"You are creating concise study notes for a Salesforce Trailhead unit.\n"
        f"Quest: {quest.name} (Prize: {quest.prize})\n"
        f"Unit: {unit_title} | Type: {unit_type}\n"
        "If Type is HANDS_ON_ORG, write a numbered Playground step-by-step checklist (max 6 bullets).\n"
        "If Type is QUIZ, write 4 concise key facts to answer the unit quiz accurately.\n"
        "Keep it crisp and factual based only on the unit text below.\n\n"
        f"Unit Content:\n{unit_body[:3500]}"
    )
    try:
        return ask_llm(prompt)
    except Exception as exc:
        return f"- LLM note generation unavailable ({exc}); review unit directly."


def extract_quiz_questions(page) -> list[dict]:
    """Extract Trailhead quiz questions and radio/option labels across Shadow DOM."""
    return page.evaluate(
        f"""() => {{
            {SHADOW_QUERY_HELPER}
            let blocks = queryAllDeep("fieldset, .challenge-question, [data-test='quiz-question'], [class*='quiz-question'], [class*='Question']").filter(b => {{
                const txt = ((b.innerText || b.textContent || '') + ' ' + (b.className || '') + ' ' + (b.id || '')).toLowerCase();
                if (txt.includes('cookie') || txt.includes('onetrust') || txt.includes('privacy preference')) return false;
                return b.querySelectorAll("input[type='radio']").length >= 2;
            }});
            if (!blocks.length) {{
                // Fallback: group radio inputs by name
                const radios = queryAllDeep("input[type='radio']");
                const byName = new Map();
                for (const r of radios) {{
                    const key = r.name || 'q0';
                    if (!byName.has(key)) byName.set(key, []);
                    byName.get(key).push(r);
                }}
                const out = [];
                let idx = 0;
                for (const [name, list] of byName.entries()) {{
                    const parent = list[0].closest('div, section, form') || list[0].parentElement;
                    const opts = list.map((r) => {{
                        const lbl = (r.closest('label') || (r.id && r.getRootNode().querySelector(`label[for="${{r.id}}"]`)) || r.parentElement);
                        return ((lbl && lbl.innerText) || r.value || '').trim();
                    }});
                    out.push({{ index: idx++, name, prompt: ((parent && parent.innerText) || '').trim().slice(0, 600), options: opts }});
                }}
                return out;
            }}
            return blocks.map((b, idx) => {{
                const labels = Array.from(b.querySelectorAll('label'));
                const opts = labels.map(l => (l.innerText || l.textContent || '').trim()).filter(Boolean);
                return {{
                    index: idx,
                    prompt: (b.innerText || b.textContent || '').trim().slice(0, 600),
                    options: opts
                }};
            }}).filter(q => q.options.length > 0);
        }}"""
    ) or []


def select_and_submit_quiz(page, indices: list[int]) -> tuple[bool, str]:
    """Select chosen 0-based options across Shadow DOM and click Check the Quiz."""
    selected = page.evaluate(
        f"""(indices) => {{
            {SHADOW_QUERY_HELPER}
            let blocks = queryAllDeep("fieldset, .challenge-question, [data-test='quiz-question'], [class*='quiz-question'], [class*='Question']")
                .filter(b => {{
                    const txt = ((b.innerText || b.textContent || '') + ' ' + (b.className || '') + ' ' + (b.id || '')).toLowerCase();
                    if (txt.includes('cookie') || txt.includes('onetrust') || txt.includes('privacy preference')) return false;
                    return b.querySelectorAll('input[type="radio"]').length >= 2;
                }});
            let clicked = 0;
            if (blocks.length) {{
                for (let i = 0; i < indices.length && i < blocks.length; i++) {{
                    const optIdx = Number(indices[i]);
                    const labels = Array.from(blocks[i].querySelectorAll('label'));
                    const radios = Array.from(blocks[i].querySelectorAll('input[type="radio"]'));
                    if (optIdx >= 0 && optIdx < labels.length) {{
                        const target = labels[optIdx];
                        target.scrollIntoView({{ block: 'center' }});
                        target.click();
                        const radio = target.querySelector('input[type="radio"]') || radios[optIdx];
                        if (radio) {{
                            radio.checked = true;
                            radio.dispatchEvent(new Event('input', {{ bubbles: true, composed: true }}));
                            radio.dispatchEvent(new Event('change', {{ bubbles: true, composed: true }}));
                        }}
                        clicked++;
                    }} else if (optIdx >= 0 && optIdx < radios.length) {{
                        const radio = radios[optIdx];
                        radio.scrollIntoView({{ block: 'center' }});
                        radio.checked = true;
                        radio.click();
                        radio.dispatchEvent(new Event('input', {{ bubbles: true, composed: true }}));
                        radio.dispatchEvent(new Event('change', {{ bubbles: true, composed: true }}));
                        clicked++;
                    }}
                }}
            }} else {{
                const radios = queryAllDeep("input[type='radio']");
                const byName = new Map();
                for (const r of radios) {{
                    const key = r.name || 'q0';
                    if (!byName.has(key)) byName.set(key, []);
                    byName.get(key).push(r);
                }}
                const groups = Array.from(byName.values());
                for (let i = 0; i < indices.length && i < groups.length; i++) {{
                    const optIdx = Number(indices[i]);
                    if (optIdx >= 0 && optIdx < groups[i].length) {{
                        const radio = groups[i][optIdx];
                        radio.scrollIntoView({{ block: 'center' }});
                        radio.checked = true;
                        radio.click();
                        radio.dispatchEvent(new Event('input', {{ bubbles: true, composed: true }}));
                        radio.dispatchEvent(new Event('change', {{ bubbles: true, composed: true }}));
                        clicked++;
                    }}
                }}
            }}
            return clicked;
        }}""",
        indices,
    )
    if not selected:
        return False, "no options clicked"

    page.wait_for_timeout(random.randint(700, 1300))

    submit_info = page.evaluate(
        f"""() => {{
            {SHADOW_QUERY_HELPER}
            const candidates = queryAllDeep("button, input[type='submit'], tds-button, lwc-button, lightning-button, [role='button'], [data-test*='quiz'], [data-test*='submit'], [data-test*='check']");
            const seenTexts = [];
            for (const b of candidates) {{
                const host = b.getRootNode && b.getRootNode().host;
                const rawParts = [
                    b.innerText, b.textContent, b.value,
                    b.getAttribute && b.getAttribute('aria-label'),
                    b.getAttribute && b.getAttribute('title'),
                    b.getAttribute && b.getAttribute('label'),
                    b.getAttribute && b.getAttribute('data-test'),
                    host && host.innerText, host && host.textContent,
                ].filter(Boolean);
                const txt = rawParts.join(' ').replace(/\\s+/g, ' ').trim().toLowerCase();
                if (txt && seenTexts.length < 20 && !seenTexts.includes(txt.slice(0, 60))) {{
                    seenTexts.push(txt.slice(0, 60));
                }}
                const isSubmit = (
                    txt.includes('check the quiz') || txt.includes('quiz to earn') ||
                    txt.includes('check quiz') || txt.includes('check challenge') ||
                    txt.includes('verify step') || txt === 'submit' ||
                    (txt.includes('earn') && txt.includes('point'))
                );
                if (isSubmit) {{
                    const target = (b.shadowRoot && b.shadowRoot.querySelector('button')) || b;
                    target.scrollIntoView({{ block: 'center' }});
                    target.click();
                    return {{ clicked: txt.slice(0, 80), debug: seenTexts }};
                }}
            }}
            return {{ clicked: '', debug: seenTexts }};
        }}"""
    )
    clicked_submit = (submit_info or {}).get("clicked", "")
    if not clicked_submit:
        debug_btns = (submit_info or {}).get("debug", [])
        return False, f"submit button not found (visible buttons: {debug_btns[:10]})"

    page.wait_for_timeout(random.randint(3000, 4500))
    deep_body = page.evaluate(f"() => {{ {SHADOW_QUERY_HELPER} return getDeepText(document.body).toLowerCase(); }}") or ""
    body = (page.inner_text("body") + " " + deep_body).lower()
    if any(ok in body for ok in ("+100 points", "+50 points", "+25 points", "quiz passed", "woohoo", "congratulations", "you've completed", "completed this unit", "tackle the next unit", "points earned")):
        return True, f"passed via '{clicked_submit}'"
    return False, f"submitted '{clicked_submit}' but not marked passed yet"


def attempt_auto_quiz(page, unit_title: str, unit_body: str, *, pre_questions: list[dict] | None = None) -> bool:
    """Opt-in auto_quiz mode: solves multiple-choice quizzes across Shadow DOM with up to 3 attempts."""
    if detect_captcha(page):
        raise CaptchaBlockedError("CAPTCHA detected during auto_quiz.")

    questions = pre_questions if pre_questions is not None else extract_quiz_questions(page)
    if not questions:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1500)
        questions = extract_quiz_questions(page)
    if not questions:
        print(f"[QUIZ] No quiz questions found on '{unit_title}'", flush=True)
        return False

    print(f"[QUIZ] Found {len(questions)} questions on '{unit_title}'", flush=True)
    prev_note = ""
    tried_arrays: list[list[int]] = []
    for attempt in range(1, 4):
        llm_prompt = (
            "Answer these Salesforce Trailhead multiple-choice questions strictly using the unit text below. "
            "Return ONLY a JSON array of 0-based integer option indices (one integer per question, e.g. [1, 0, 2]).\n"
            f"{prev_note}\n"
            f"Unit: {unit_title}\nText:\n{unit_body[:4500]}\n\n"
            f"Questions:\n{json.dumps(questions, ensure_ascii=False)}"
        )
        raw = ask_llm(llm_prompt, temperature=0.15 if attempt == 1 else (0.35 if attempt == 2 else 0.55), num_ctx=4096, num_predict=64)
        match = re.search(r"\[[\d,\s]+\]", raw)
        if not match:
            print(f"[QUIZ] Attempt {attempt}: could not parse LLM JSON from: {raw[:120]}", flush=True)
            continue
        indices = json.loads(match.group(0))
        ok, detail = select_and_submit_quiz(page, indices)
        print(f"[QUIZ] Attempt {attempt}: answers={indices} -> {detail}", flush=True)
        if ok:
            return True
        if "submit button not found" in detail:
            return False
        tried_arrays.append(indices)
        prev_note = f"These previous answer arrays were WRONG and must NOT be repeated: {tried_arrays}. Re-read the unit text carefully and pick different, accurate options."

    return False


def write_todo_markdown(entries: list[str], today_ist_str: str) -> None:
    header = (
        f"# Trailhead Assisted & Hands-On Checklist ({today_ist_str})\n\n"
        "Generated automatically by `scripts/run_quests.py`. "
        "Use GitHub Codespaces desktop (`desktop-lite` on port `6080`) for `HANDS_ON_ORG` steps.\n\n"
    )
    body = "\n\n".join(entries) if entries else "_No incomplete units recorded in this run._\n"
    TODO_HANDS_ON_PATH.write_text(header + body + "\n", encoding="utf-8")


def main() -> None:
    run_started_at = time.time()
    max_run_seconds = int(os.getenv("MAX_RUN_SECONDS", "1920"))
    now_ist = datetime.now(IST)
    today_ist = now_ist.date()
    now_utc = datetime.now(UTC)
    tracker = load_tracker()

    if today_ist > END_DATE:
        write_summary(f"## Trailhead Quest Schedule Complete\nPast `{END_DATE.isoformat()}`. Disable workflows.")
        return

    if all_active_quests_complete(tracker, now_utc):
        write_summary("## All Active Trailhead Quests Complete\nEvery non-expired quest is at 100%.")
        return

    mode = os.getenv("MODE", "assisted").strip().lower()
    if mode not in VALID_MODES:
        mode = "assisted"
    if os.getenv("GITHUB_EVENT_NAME", "").strip().lower() == "schedule":
        mode = "auto_quiz"
        
    min_units = int(os.getenv("MIN_UNITS", str(DAILY_MIN_UNITS)))
    base_target = int(os.getenv("TARGET_UNITS", str(DAILY_TARGET_UNITS)))
    daily_cap = base_target if mode == "auto_quiz" else compute_daily_cap(tracker, now_utc, base_target=base_target)

    if tracker.get("last_run_date") != today_ist.isoformat():
        tracker["units_completed_today"] = 0
        tracker["last_run_date"] = today_ist.isoformat()
    tracker["last_run_mode"] = mode

    email = os.getenv("TRAILHEAD_EMAIL", TARGET_EMAIL).strip()
    llm_status = check_llm_status()
    todo_entries: list[str] = []
    status_label = "COMPLETED"
    processed_urls: list[str] = tracker.setdefault("processed_unit_urls", [])
    processed_set = set(processed_urls)
    assisted_urls: list[str] = tracker.setdefault("assisted_unit_urls", [])
    assisted_set = set(assisted_urls)
    hands_on_set = set(tracker.get("hands_on_unit_urls", []))
    
    print(f"[START] mode={mode} min_units={min_units} daily_cap={daily_cap} llm={llm_status}", flush=True)

    if not (os.getenv("GMAIL_APP_PASSWORD", "").strip() or os.getenv("GMAIL_TOKEN_JSON", "").strip()):
        tracker["last_status"] = "GMAIL_TOKEN_EXPIRED"
        tracker["last_error"] = "Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set."
        save_tracker(tracker)
        print("[ERROR] GMAIL_TOKEN_EXPIRED: Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set.", flush=True)
        sys.exit(3)

    with sync_playwright() as p:
        browser = None
        try:
            browser, context, page = open_authenticated_session(p, email, prefer_saved_session=True)
            quests_to_run = active_quests(now_utc)
            new_live_quests = discover_live_quests(page, list(QUESTS), now_utc)
            quests_to_run.extend(new_live_quests)
            
            tier_order = {"URGENT": 0, "JANUARY": 1, "LATER": 2}
            quests_map = tracker.get("quests", {})
            quests_to_run.sort(
                key=lambda q: (
                    tier_order.get(q.priority_tier, 9),
                    0 if (quests_map.get(q.slug, {}).get("completed_units", 0) > 0 and quests_map.get(q.slug, {}).get("percent_complete", 0) < 100) else 1,
                )
            )

            for quest in quests_to_run:
                if (time.time() - run_started_at) >= max_run_seconds:
                    print("[PACE] Reached graceful time budget; saving progress for verify and email.", flush=True)
                    break
                must_finish = (mode == "auto_quiz") or (quest.priority_tier == "URGENT") or (int(quests_map.get(quest.slug, {}).get("completed_units", 0)) > 0)
                if not must_finish and int(tracker.get("units_completed_today", 0)) >= daily_cap:
                    print(f"[PACE] Daily cap reached ({daily_cap} units); stopping batch.", flush=True)
                    break

                prev_q = quests_map.get(quest.slug, {})
                if prev_q.get("status") == "complete" and int(prev_q.get("percent_complete", 0)) >= 100:
                    print(f"[QUEST] Skipping already 100% complete quest: {quest.name}", flush=True)
                    continue
                try:
                    print(f"[QUEST] Visiting {quest.name} ({quest.priority_tier}) -> {quest.url}", flush=True)
                    page.goto(quest.url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(4000)
                    check_onboarding_wall(page)
                    if detect_captcha(page):
                        raise CaptchaBlockedError(f"CAPTCHA encountered on quest {quest.slug}")
                except (CaptchaBlockedError, OnboardingIncompleteError, GmailTokenExpiredError, WrongAccountError):
                    raise
                except Exception as q_exc:
                    print(f"[QUEST SKIP] Error opening {quest.name} ({quest.slug}): {q_exc} — skipping to next quest.", flush=True)
                    continue

                if mode == "auto_quiz":
                    click_trailmix_mark_complete(page)
                quest_body = get_page_deep_text(page)
                pct = parse_trailmix_progress(quest_body)
                q_state = tracker.setdefault("quests", {}).setdefault(quest.slug, {"name": quest.name})
                q_state["name"] = quest.name
                q_state["percent_complete"] = pct
                q_state["status"] = "complete" if pct >= 100 else "in_progress"
                save_tracker(tracker)

                if pct >= 100:
                    print(f"[QUEST] {quest.name} already 100% complete.", flush=True)
                    continue

                top_items = extract_incomplete_units(page, units_only=False)
                print(f"[QUEST] {quest.name}: {pct}% complete, {len(top_items)} incomplete items found", flush=True)
                hands_on_count = 0
                quest_units_processed = False

                for item in top_items:
                    if (time.time() - run_started_at) >= max_run_seconds:
                        break
                    if (not must_finish) and (not quest_units_processed) and int(tracker.get("units_completed_today", 0)) >= daily_cap:
                        break
                    for unit in iter_item_units(page, item):
                        if (time.time() - run_started_at) >= max_run_seconds:
                            break
                        if (not must_finish) and (not quest_units_processed) and int(tracker.get("units_completed_today", 0)) >= daily_cap:
                            break
                        if (
                            unit["url"] in processed_set
                            or (mode == "auto_quiz" and unit["url"] in hands_on_set)
                            or (mode == "assisted" and unit["url"] in assisted_set)
                        ):
                            continue
                        quest_units_processed = True

                        try:
                            page.goto(unit["url"], wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(random.randint(2000, 3500))
                            check_onboarding_wall(page)
                            if detect_captcha(page):
                                raise CaptchaBlockedError(f"CAPTCHA encountered on unit {unit['title']}")
                        except (CaptchaBlockedError, OnboardingIncompleteError, GmailTokenExpiredError, WrongAccountError):
                            raise
                        except Exception as u_exc:
                            print(f"[UNIT SKIP] Error loading {unit['title']} ({unit['url']}): {u_exc} — continuing autopilot.", flush=True)
                            continue

                        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        page.wait_for_timeout(1200)
                        unit_body = get_page_deep_text(page)
                        live_questions = extract_quiz_questions(page)
                        if is_unit_already_completed(unit_body):
                            print(f"[SKIP] Already completed on Trailhead: {unit['title']} -> {unit['url']}", flush=True)
                            processed_urls.append(unit["url"])
                            processed_set.add(unit["url"])
                            save_tracker(tracker)
                            continue
                        unit_type = classify_unit_type(unit_body, has_quiz_questions=bool(live_questions))
                        done_now = int(tracker.get("units_completed_today", 0))
                        print(f"[UNIT {done_now + 1}/{daily_cap}] [{unit_type}] {unit['title']} -> {unit['url']}", flush=True)

                        if unit_type == "HANDS_ON_ORG":
                            hands_on_count += 1
                            if mode == "auto_quiz":
                                todo_entries.append(
                                    f"## [HANDS_ON_ORG] {unit['title']}\n- **Quest:** {quest.name}\n- **URL:** {unit['url']}\n- Complete manually in Trailhead Playground."
                                )
                                hands_on_urls = tracker.setdefault("hands_on_unit_urls", [])
                                if unit["url"] not in hands_on_urls:
                                    hands_on_urls.append(unit["url"])
                                hands_on_set.add(unit["url"])
                                save_tracker(tracker)
                                continue

                        if mode == "auto_quiz" and unit_type == "QUIZ":
                            try:
                                passed = attempt_auto_quiz(page, unit["title"], unit_body, pre_questions=live_questions)
                            except (CaptchaBlockedError, OnboardingIncompleteError, GmailTokenExpiredError, WrongAccountError):
                                raise
                            except Exception as quiz_exc:
                                print(f"[UNIT SKIP] Quiz error on {unit['title']}: {quiz_exc} — continuing autopilot.", flush=True)
                                passed = False
                            if passed:
                                tracker["units_completed_today"] = int(tracker.get("units_completed_today", 0)) + 1
                                tracker["total_units_completed"] = int(tracker.get("total_units_completed", 0)) + 1
                                q_state["completed_units"] = int(q_state.get("completed_units", 0)) + 1
                                processed_urls.append(unit["url"])
                                processed_set.add(unit["url"])
                                save_tracker(tracker)
                                print(f"[SOLVED] Total solved today: {tracker['units_completed_today']}/{daily_cap}", flush=True)
                                continue
                            todo_entries.append(
                                f"## [QUIZ_REVIEW] {unit['title']}\n- **Quest:** {quest.name}\n- **URL:** {unit['url']}\n- Auto-quiz did not confirm pass; review manually."
                            )
                            continue

                        guide = build_assisted_guide(quest, unit["title"], unit_type, unit_body)
                        todo_entries.append(
                            f"## [{unit_type}] {unit['title']}\n"
                            f"- **Quest:** {quest.name} ({quest.prize})\n"
                            f"- **URL:** {unit['url']}\n\n{guide}"
                        )
                        if mode == "assisted":
                            tracker["units_completed_today"] = int(tracker.get("units_completed_today", 0)) + 1
                            tracker["total_units_completed"] = int(tracker.get("total_units_completed", 0)) + 1
                            q_state["completed_units"] = int(q_state.get("completed_units", 0)) + 1
                            assisted_urls.append(unit["url"])
                            assisted_set.add(unit["url"])
                            save_tracker(tracker)

                if quest_units_processed:
                    try:
                        page.goto(quest.url, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(2500)
                        quest_body = get_page_deep_text(page)
                        q_state["percent_complete"] = parse_trailmix_progress(quest_body)
                        q_state["status"] = "complete" if q_state["percent_complete"] >= 100 else "in_progress"
                    except Exception as exc:
                        print(f"[QUEST] Could not refresh progress for {quest.name}: {exc}", flush=True)
                q_state["hands_on_remaining"] = hands_on_count
                save_tracker(tracker)

        except OnboardingIncompleteError as exc:
            status_label = "ONBOARDING_INCOMPLETE"
            tracker["last_error"] = str(exc)
            print(f"[ERROR] {status_label}: {exc}", flush=True)
            sys.exit(2)
        except GmailTokenExpiredError as exc:
            status_label = "GMAIL_TOKEN_EXPIRED"
            tracker["last_error"] = str(exc)
            print(f"[ERROR] {status_label}: {exc}", flush=True)
            sys.exit(3)
        except (CaptchaBlockedError, WrongAccountError) as exc:
            status_label = "BLOCKED"
            tracker["last_error"] = str(exc)
            print(f"[ERROR] {status_label}: {exc}", flush=True)
            sys.exit(1)
        except Exception as exc:
            status_label = "ERROR"
            tracker["last_error"] = f"{type(exc).__name__}: {exc}"
            if browser is not None:
                try:
                    page.screenshot(path="debug_run_failure.png", full_page=False)
                except Exception:
                    pass
            print(f"[ERROR] {tracker['last_error']}", flush=True)
            raise
        finally:
            tracker["last_status"] = status_label
            if status_label == "COMPLETED":
                tracker["last_error"] = ""
            save_tracker(tracker)
            if todo_entries:
                write_todo_markdown(todo_entries, today_ist.isoformat())
            if browser is not None:
                persist_verified_profile(page, tracker)
                browser.close()

    summary = (
        f"## Trailhead Quest Batch ({today_ist.isoformat()})\n"
        f"- **Mode:** `{mode}` | **LLM:** {llm_status}\n"
        f"- **Units Today:** `{tracker.get('units_completed_today', 0)}` (min `{min_units}`, cap `{daily_cap}`)\n"
        f"- **Status:** `{status_label}`\n"
    )
    write_summary(summary)


if __name__ == "__main__":
    main()
