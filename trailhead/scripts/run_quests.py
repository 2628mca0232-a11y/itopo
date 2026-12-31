"""Daily Trailhead Quest runner (assisted study/checklist mode + opt-in auto_quiz mode)."""

from __future__ import annotations

import json
import os
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from config import (
    DAILY_MIN_UNITS,
    DAILY_TARGET_UNITS,
    END_DATE,
    IST,
    SCREENSHOTS_DIR,
    TARGET_EMAIL,
    TODO_HANDS_ON_PATH,
    TRACKER_PATH,
    UTC,
    VALID_MODES,
    Quest,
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

HANDS_ON_MARKERS = (
    "launch",
    "trailhead playground",
    "hands-on challenge",
    "verify step",
    "check challenge to earn",
    "create a playground",
    "agentforce playground",
)


def load_tracker() -> dict:
    if TRACKER_PATH.exists():
        return json.loads(TRACKER_PATH.read_text(encoding="utf-8"))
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


def write_summary(markdown_text: str) -> None:
    print(markdown_text, flush=True)
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(markdown_text + "\n")


def classify_unit_type(unit_body: str) -> str:
    low = unit_body.lower()
    if any(marker in low for marker in HANDS_ON_MARKERS):
        return "HANDS_ON_ORG"
    return "QUIZ"


def parse_trailmix_progress(page_text: str) -> int:
    match = re.search(r"(\d{1,3})\s*%\s*(?:complete|completed)?", page_text, re.I)
    if match:
        return min(100, int(match.group(1)))
    return 0


def extract_incomplete_units(page) -> list[dict[str, str]]:
    """Extract incomplete unit links from a Trailhead trailmix or module page."""
    try:
        items = page.evaluate(
            """() => {
                const links = Array.from(document.querySelectorAll("a[href*='/content/learn/']"));
                const seen = new Set();
                const out = [];
                for (const a of links) {
                    const href = a.href || '';
                    if (!href || seen.has(href)) continue;
                    const text = (a.innerText || '').trim();
                    if (!text || text.length < 3) continue;
                    const cardText = ((a.closest('li, article, div') || a.parentElement)?.innerText || '').toLowerCase();
                    if (cardText.includes('completed') || cardText.includes('100%')) continue;
                    seen.add(href);
                    out.push({ title: text, url: href });
                }
                return out;
            }"""
        )
        return items or []
    except Exception:
        return []


def _is_unit_url(url: str) -> bool:
    """Return True if a Trailhead /content/learn/ URL is a leaf unit (5+ path segments)."""
    parts = [p for p in urlparse(url).path.split("/") if p]
    try:
        idx = parts.index("content")
    except ValueError:
        return False
    return len(parts[idx:]) >= 5 and parts[idx + 1] == "learn"


def expand_to_units(page, item: dict[str, str]) -> list[dict[str, str]]:
    """Expand a module/project/trail container URL into its child leaf unit links."""
    if _is_unit_url(item["url"]):
        return [item]
    try:
        page.goto(item["url"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        children = extract_incomplete_units(page)
        leaf_units = [child for child in children if _is_unit_url(child["url"])]
        return leaf_units if leaf_units else [item]
    except Exception:
        return [item]


def build_assisted_guide(quest: Quest, unit_title: str, unit_type: str, unit_body: str) -> str:
    prompt = (
        f"You are creating concise study notes for a Salesforce Trailhead unit.\n"
        f"Quest: {quest.name} (Prize: {quest.prize})\n"
        f"Unit: {unit_title} | Type: {unit_type}\n"
        "If Type is HANDS_ON_ORG, write a numbered Playground step-by-step checklist (max 8 bullets).\n"
        "If Type is QUIZ, write 4-6 high-signal key facts to answer the unit quiz accurately.\n"
        "Keep it crisp and factual based only on the unit text below.\n\n"
        f"Unit Content:\n{unit_body[:4000]}"
    )
    try:
        return ask_llm(prompt)
    except Exception as exc:
        return f"- LLM note generation unavailable ({exc}); review unit directly."


def attempt_auto_quiz(page, unit_title: str, unit_body: str) -> bool:
    """Opt-in auto_quiz mode: aborts immediately on CAPTCHA or hands-on walls."""
    if detect_captcha(page):
        raise CaptchaBlockedError("CAPTCHA detected during auto_quiz.")
    if classify_unit_type(unit_body) == "HANDS_ON_ORG":
        return False

    questions = page.evaluate(
        """() => {
            const blocks = Array.from(document.querySelectorAll('fieldset, .challenge-question, [data-test="quiz-question"]'));
            return blocks.map((b, idx) => ({
                index: idx,
                prompt: (b.innerText || '').trim().slice(0, 600),
                options: Array.from(b.querySelectorAll('label')).map(l => (l.innerText || '').trim()).filter(Boolean)
            })).filter(q => q.options.length > 0);
        }"""
    )
    if not questions:
        return False

    llm_prompt = (
        "Answer these Salesforce Trailhead multiple-choice questions strictly from the unit text. "
        "Return ONLY a JSON array of 0-based option indices (one integer per question).\n\n"
        f"Unit: {unit_title}\nText:\n{unit_body[:3500]}\n\n"
        f"Questions:\n{json.dumps(questions, ensure_ascii=False)}"
    )
    raw = ask_llm(llm_prompt)
    match = re.search(r"\[[\d,\s]+\]", raw)
    if not match:
        return False
    indices = json.loads(match.group(0))

    fieldsets = page.locator("fieldset, .challenge-question, [data-test='quiz-question']")
    for q_idx, opt_idx in enumerate(indices):
        if q_idx >= fieldsets.count():
            break
        labels = fieldsets.nth(q_idx).locator("label")
        if 0 <= int(opt_idx) < labels.count():
            labels.nth(int(opt_idx)).click(timeout=5000)
            page.wait_for_timeout(random.randint(600, 1400))

    for sel in ("button:has-text('Check the Quiz')", "button:has-text('Submit')", "button:has-text('Verify')"):
        btn = page.locator(sel).first
        if btn.count() > 0 and btn.is_visible():
            btn.click(timeout=8000)
            page.wait_for_timeout(random.randint(3500, 5500))
            body = page.inner_text("body").lower()
            return any(ok in body for ok in ("+100 points", "+50 points", "+25 points", "quiz passed", "woohoo", "completed"))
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
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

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

    min_units = int(os.getenv("MIN_UNITS", str(DAILY_MIN_UNITS)))
    base_target = int(os.getenv("TARGET_UNITS", str(DAILY_TARGET_UNITS)))
    daily_cap = compute_daily_cap(tracker, now_utc, base_target=base_target)

    if tracker.get("last_run_date") != today_ist.isoformat():
        tracker["units_completed_today"] = 0
        tracker["last_run_date"] = today_ist.isoformat()
    tracker["last_run_mode"] = mode
    processed_urls = tracker.setdefault("processed_unit_urls", [])

    email = os.getenv("TRAILHEAD_EMAIL", TARGET_EMAIL).strip()
    llm_status = check_llm_status()
    todo_entries: list[str] = []
    status_label = "COMPLETED"

    if not (os.getenv("GMAIL_APP_PASSWORD", "").strip() or os.getenv("GMAIL_TOKEN_JSON", "").strip()):
        tracker["last_status"] = "GMAIL_TOKEN_EXPIRED"
        tracker["last_error"] = "Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set."
        save_tracker(tracker)
        print("[ERROR] GMAIL_TOKEN_EXPIRED: Neither GMAIL_APP_PASSWORD nor GMAIL_TOKEN_JSON secret is set.")
        sys.exit(3)

    with sync_playwright() as p:
        browser = None
        try:
            browser, context, page = open_authenticated_session(p, email, prefer_saved_session=False)
            quests_to_run = active_quests(now_utc)

            for quest in quests_to_run:
                if int(tracker.get("units_completed_today", 0)) >= daily_cap:
                    print(f"[PACE] Daily cap reached ({daily_cap} units); stopping batch.", flush=True)
                    break

                print(f"[QUEST] Visiting {quest.name} ({quest.priority_tier}) -> {quest.url}", flush=True)
                page.goto(quest.url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3500)
                check_onboarding_wall(page)
                if detect_captcha(page):
                    raise CaptchaBlockedError(f"CAPTCHA encountered on quest {quest.slug}")

                quest_body = page.inner_text("body")
                pct = parse_trailmix_progress(quest_body)
                q_state = tracker.setdefault("quests", {}).setdefault(quest.slug, {"name": quest.name})
                q_state["name"] = quest.name
                q_state["percent_complete"] = pct
                q_state["status"] = "complete" if pct >= 100 else "in_progress"
                save_tracker(tracker)

                if pct >= 100:
                    continue

                raw_items = extract_incomplete_units(page)
                hands_on_count = 0

                for item in raw_items:
                    if int(tracker.get("units_completed_today", 0)) >= daily_cap:
                        break

                    for unit in expand_to_units(page, item):
                        if int(tracker.get("units_completed_today", 0)) >= daily_cap:
                            break
                        if unit["url"] in processed_urls:
                            continue

                        page.goto(unit["url"], wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(random.randint(2500, 4000))
                        check_onboarding_wall(page)
                        if detect_captcha(page):
                            raise CaptchaBlockedError(f"CAPTCHA encountered on unit {unit['title']}")

                        unit_body = page.inner_text("main") if page.locator("main").count() else page.inner_text("body")
                        unit_type = classify_unit_type(unit_body)
                        if unit_type == "HANDS_ON_ORG":
                            hands_on_count += 1

                        if mode == "auto_quiz" and unit_type == "QUIZ":
                            passed = attempt_auto_quiz(page, unit["title"], unit_body)
                            if passed:
                                tracker["units_completed_today"] = int(tracker.get("units_completed_today", 0)) + 1
                                tracker["total_units_completed"] = int(tracker.get("total_units_completed", 0)) + 1
                                q_state["completed_units"] = int(q_state.get("completed_units", 0)) + 1
                                processed_urls.append(unit["url"])
                                save_tracker(tracker)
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
                            processed_urls.append(unit["url"])
                            save_tracker(tracker)

                q_state["hands_on_remaining"] = hands_on_count
                save_tracker(tracker)
                page.screenshot(path=str(SCREENSHOTS_DIR / f"{quest.slug}.png"), full_page=False)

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
            save_tracker(tracker)
            if todo_entries:
                write_todo_markdown(todo_entries, today_ist.isoformat())
            if browser is not None:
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
