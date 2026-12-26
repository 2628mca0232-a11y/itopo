import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def summarize_runs(runs: list[dict], today: date) -> dict[str, str]:
    todays_runs = []
    for run in runs:
        if run.get("event") not in {"schedule", "workflow_dispatch"}:
            continue
        created_at = run.get("created_at")
        if not created_at:
            continue
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if created.astimezone(IST).date() == today:
            todays_runs.append((created, run))

    if not todays_runs:
        return {
            "status": "MISSING",
            "details": f"No scheduled or manual solver run found for {today.isoformat()} IST.",
            "url": "",
        }

    _, latest = max(todays_runs, key=lambda item: item[0])
    state = latest.get("status", "unknown")
    conclusion = latest.get("conclusion") or ""
    run_id = latest.get("id", "unknown")
    event = latest.get("event", "unknown")
    url = latest.get("html_url", "")

    if state == "completed":
        status = "SUCCESS" if conclusion == "success" else "FAILED"
        details = f"Latest solver run #{run_id} ({event}) completed with conclusion: {conclusion or 'unknown'}."
    else:
        status = "IN_PROGRESS" if state in {"queued", "in_progress", "requested", "waiting", "pending"} else "UNAVAILABLE"
        details = f"Latest solver run #{run_id} ({event}) currently has status: {state}."

    return {"status": status, "details": details, "url": url}


def check_solver_run(repository: str, token: str, today: date) -> dict[str, str]:
    if not token:
        return {"status": "UNAVAILABLE", "details": "GitHub token was not provided.", "url": ""}

    query = urllib.parse.urlencode({"per_page": 100})
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/actions/workflows/gfg-potd.yml/runs?{query}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return {
            "status": "UNAVAILABLE",
            "details": f"GitHub Actions API returned HTTP {error.code}.",
            "url": "",
        }
    except (OSError, ValueError) as error:
        return {
            "status": "UNAVAILABLE",
            "details": f"Could not read GitHub Actions run status ({type(error).__name__}).",
            "url": "",
        }

    return summarize_runs(payload.get("workflow_runs", []), today)


def write_output(report: dict[str, str], output_path: str):
    with Path(output_path).open("a", encoding="utf-8") as output:
        for key in ("status", "details", "url"):
            value = report[key].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            output.write(f"{key}={value}\n")


def main():
    today = datetime.now(IST).date()
    report = check_solver_run(
        os.getenv("GITHUB_REPOSITORY", ""),
        os.getenv("GITHUB_TOKEN", ""),
        today,
    )
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        write_output(report, output_path)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
