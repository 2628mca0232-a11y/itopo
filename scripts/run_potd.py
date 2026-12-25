import json, os, re, subprocess, sys
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo
from openai import OpenAI
from playwright.sync_api import sync_playwright

IST = ZoneInfo("Asia/Kolkata")
START_DATE = date(2026, 12, 24)
END_DATE = date(2027, 1, 16)
TRACKER_PATH = Path("streak_tracker.json")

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


def ask_llm(prompt: str) -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not (base_url and api_key and model):
        raise RuntimeError("Missing LLM_BASE_URL, LLM_API_KEY, or LLM_MODEL repository secrets.")
    client = OpenAI(base_url=base_url, api_key=api_key)
    res = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.2,
    )
    return res.choices[0].message.content.strip()


def extract_code_block(text: str) -> str:
    m = re.search(r"```(?:python)?\s*(.*?)```", text, re.S)
    return m.group(1).strip() if m else text.strip()


def main():
    today = datetime.now(IST).date()
    streak_day = (today - START_DATE).days + 1
    tracker = load_tracker()

    if today > END_DATE:
        write_summary("## GFG POTD Schedule Complete\nPast `2027-01-16`. Please disable `.github/workflows/gfg-potd.yml`.")
        return

    email = os.getenv("GFG_EMAIL", "").strip()
    password = os.getenv("GFG_PASSWORD", "").strip()
    submitted = False
    already_solved = tracker.get("last_solved_date") == str(today)
    problem_title = tracker.get("last_problem", "Unknown Problem")
    problem_url = "https://www.geeksforgeeks.org/problem-of-the-day"
    verdict_note = "Already solved today per tracker." if already_solved else "Pending"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        page.goto("https://www.geeksforgeeks.org/problem-of-the-day", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)

        if email and password:
            sign_in_btn = page.locator("button:has-text('Sign In'), a:has-text('Sign In')").first
            if sign_in_btn.is_visible():
                sign_in_btn.click()
                page.wait_for_timeout(2000)
                try:
                    page.fill("input[type='email'], input[name='user'], input[placeholder*='email' i]", email)
                    page.fill("input[type='password']", password)
                    page.locator("button[type='submit'], button:has-text('Sign In')").last.click()
                    page.wait_for_timeout(5000)
                except Exception as e:
                    verdict_note = f"Login failed or blocked by CAPTCHA ({type(e).__name__}); skipped submission."
        elif not already_solved:
            verdict_note = "GFG_EMAIL/GFG_PASSWORD secrets not set; skipped browser login."

        solve_link = page.locator("a[href*='/problems/']").first
        if solve_link.is_visible():
            href = solve_link.get_attribute("href")
            if href:
                problem_url = href if href.startswith("http") else f"https://www.geeksforgeeks.org{href}"
            title_text = solve_link.inner_text().strip()
            if title_text:
                problem_title = title_text

        if not already_solved:
            page.goto(problem_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            problem_text = page.inner_text("main")[:6000] if page.locator("main").count() else page.inner_text("body")[:6000]

            try:
                sol_prompt = (
                    "Write an optimal Python 3 solution for this GeeksforGeeks POTD.\n"
                    "Rules: match exact `class Solution:` signature, NO Python 3.9+ generic types like `list[int]`, "
                    "NO deep recursion (use iterative BFS/DFS/UF), target O(n) or O(n log n).\n"
                    "Return ONLY a Python code block.\n\n"
                    f"{problem_text}"
                )
                solution_code = extract_code_block(ask_llm(sol_prompt))
                sol_path = Path(f"solutions/day_{streak_day}.py")
                sol_path.write_text(solution_code, encoding="utf-8")

                test_prompt = (
                    f"Write a self-contained Python test script importing `Solution` from `solutions.day_{streak_day}` "
                    "that tests all sample cases, edge cases (n=1, zeros, MOD), and a quick performance check (<0.5s). "
                    "Print `ALL_TESTS_PASSED` on success. Return ONLY code.\n\n"
                    f"Problem:\n{problem_text[:3000]}\n\nSolution:\n{solution_code}"
                )
                test_code = extract_code_block(ask_llm(test_prompt))
                test_path = Path(f"tests/test_day_{streak_day}.py")
                test_path.write_text(test_code, encoding="utf-8")

                run = subprocess.run([sys.executable, str(test_path)], capture_output=True, text=True, timeout=30)
                local_ok = run.returncode == 0
                verdict_note = "Local tests passed." if local_ok else f"Local test failed: {run.stderr[:200]}"

                if local_ok and email and password and not page.locator("button:has-text('Sign In')").first.is_visible():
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
                verdict_note = f"LLM/generation skipped: {e}"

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

    Path(f"posts/day_{streak_day}.md").write_text(post_text, encoding="utf-8")

    if submitted:
        tracker["challenge_day"] = streak_day
        tracker["streak_days"] = streak_day
        tracker["last_solved_date"] = str(today)
        tracker["last_problem"] = problem_title
        TRACKER_PATH.write_text(json.dumps(tracker, indent=2), encoding="utf-8")

    summary = (
        f"## Day {streak_day} of 21 ({today.strftime('%b %d, %Y')})\n"
        f"- **Problem:** [{problem_title}]({problem_url})\n"
        f"- **Status:** {verdict_note}\n"
        f"- **Saved Files:** `posts/day_{streak_day}.md`\n\n"
        f"### Ready-to-Copy Post\n```text\n{post_text}\n```\n"
    )
    write_summary(summary)


if __name__ == "__main__":
    main() Voice access turn off
