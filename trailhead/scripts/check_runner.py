"""GitHub Actions watchdog for trailhead-batch.yml with a strict 1-retry-per-IST-day cap."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

from config import IST

WORKFLOW_FILE = "trailhead-batch.yml"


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
            "details": f"No scheduled or manual Trailhead batch run found for {today.isoformat()} IST.",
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
        details = f"Latest batch run #{run_id} ({event}) completed with conclusion: {conclusion or 'unknown'}."
    else:
        status = "IN_PROGRESS" if state in {"queued", "in_progress", "requested", "waiting", "pending"} else "UNAVAILABLE"
        details = f"Latest batch run #{run_id} ({event}) currently has status: {state}."

    return {"status": status, "details": details, "url": url}


def fetch_runner_runs(repository: str, token: str) -> tuple[list[dict] | None, str | None]:
    if not token:
        return None, "GitHub token was not provided."
    query = urllib.parse.urlencode({"per_page": 100})
    request = urllib.request.Request(
        f"{'https:' + '//'}api.github.com/repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs?{query}",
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
        return None, f"GitHub Actions API returned HTTP {error.code}."
    except (OSError, ValueError) as error:
        return None, f"Could not read GitHub Actions run status ({type(error).__name__})."
    return payload.get("workflow_runs", []), None


def retry_decision(runs: list[dict], today: date) -> dict[str, str]:
    report = summarize_runs(runs, today)
    if report["status"] == "SUCCESS":
        return {"status": "SKIPPED_SUCCESS", "details": "Today's batch run succeeded; no retry needed."}
    if report["status"] == "IN_PROGRESS":
        return {"status": "SKIPPED_IN_PROGRESS", "details": "Today's batch run is still in progress; no retry started."}
    if report["status"] == "UNAVAILABLE":
        return {"status": "UNAVAILABLE", "details": "Batch status could not be verified; no retry started."}

    todays_dispatches = []
    for run in runs:
        created_at = run.get("created_at")
        if run.get("event") != "workflow_dispatch" or not created_at:
            continue
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if created.astimezone(IST).date() == today:
            todays_dispatches.append(run)
    if todays_dispatches:
        return {
            "status": "SKIPPED_RETRY_CAP",
            "details": "A manual or fallback dispatch already ran today; daily retry cap prevents another.",
        }
    return {"status": "DISPATCH", "details": "Today's batch run is missing or failed; dispatch one fallback attempt."}


def dispatch_runner_retry(repository: str, token: str, ref: str) -> dict[str, str]:
    if not token:
        return {"status": "FAILED", "details": "GitHub token was not provided; fallback dispatch not attempted."}
    if not repository or not ref:
        return {"status": "FAILED", "details": "Repository or ref was not provided; fallback dispatch not attempted."}

    request = urllib.request.Request(
        f"{'https:' + '//'}api.github.com/repos/{repository}/actions/workflows/{WORKFLOW_FILE}/dispatches",
        data=json.dumps({"ref": ref}).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            pass
    except urllib.error.HTTPError as error:
        return {"status": "FAILED", "details": f"GitHub rejected fallback dispatch with HTTP {error.code}."}
    except OSError as error:
        return {"status": "FAILED", "details": f"Could not dispatch fallback run ({type(error).__name__})."}
    return {"status": "REQUESTED", "details": f"Fallback batch run was dispatched for ref {ref}."}


def maybe_dispatch_runner_retry(
    runs: list[dict] | None,
    fetch_error: str | None,
    repository: str,
    token: str,
    ref: str,
    today: date,
) -> dict[str, str]:
    if fetch_error:
        return {"status": "UNAVAILABLE", "details": f"{fetch_error} No fallback was started."}
    decision = retry_decision(runs or [], today)
    if decision["status"] != "DISPATCH":
        return decision
    return dispatch_runner_retry(repository, token, ref)


def write_output(report: dict[str, str], output_path: str) -> None:
    with Path(output_path).open("a", encoding="utf-8") as output:
        for key in ("status", "details", "url", "retry_status", "retry_details"):
            value = report[key].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            output.write(f"{key}={value}\n")


def main() -> None:
    today = datetime.now(IST).date()
    repository = os.getenv("GITHUB_REPOSITORY", "")
    token = os.getenv("GITHUB_TOKEN", "")
    runs, fetch_error = fetch_runner_runs(repository, token)
    report = (
        {"status": "UNAVAILABLE", "details": fetch_error, "url": ""}
        if fetch_error
        else summarize_runs(runs, today)
    )
    retry = maybe_dispatch_runner_retry(
        runs, fetch_error, repository, token, os.getenv("GITHUB_REF_NAME", ""), today
    )
    report["retry_status"] = retry["status"]
    report["retry_details"] = retry["details"]
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        write_output(report, output_path)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if retry["status"] == "FAILED":
        sys.exit(1)


if __name__ == "__main__":
    main()
