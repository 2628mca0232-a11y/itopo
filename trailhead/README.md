# Trailhead Quest Automation & Tracker

Zero-cost GitHub Actions + Playwright + Built-in Ollama (`qwen2.5:3b`) + Gmail API OTP automation and tracker for all 7 prize-eligible Salesforce Trailhead Quests (Dec 31, 2026 – Mar 31, 2027), integrated inside `2628mca0232-a11y/itopo` under `trailhead/`.

## Architecture
- **Daily Batch (`.github/workflows/trailhead-batch.yml`)**: Runs 3x daily IST (`8:47 AM`, `2:00 PM`, `8:30 PM` IST) on `ubuntu-latest` (30m timeout). Uses built-in Ollama (`qwen2.5:3b`) when `LLM_API_KEY` is unset, or optional external OpenAI-compatible API via stdlib `urllib.request` (zero `openai` SDK). Scheduled runs default strictly to `MODE=assisted`; `MODE=auto_quiz` is opt-in via manual `workflow_dispatch`.
- **Watchdog (`.github/workflows/trailhead-watchdog.yml`)**: Runs at `10:00 PM IST`, checks today's batch status via GitHub Actions REST API, dispatches at most 1 fallback retry per IST day, and verifies live status via Resend.
- **CI (`.github/workflows/tests.yml`)**: Compiles all Python modules and runs unit tests for both GFG POTD and Trailhead on every push/PR.
- **Interactive Desktop (`.devcontainer/devcontainer.json`)**: Shared Ubuntu devcontainer with `desktop-lite` on port `6080` (4 CPUs) for hands-on Playground/Agentforce orgs and onboarding.

## Step-by-Step Setup

### 1. Generate `token.json` locally (one-time)
1. Place your downloaded `Trailblazer OTP` Desktop OAuth file (`client_secret_*.json`) in `trailhead/` (gitignored — never commit it).
2. Install dependencies and run the helper:
   ```bash
   cd trailhead
   pip install -r requirements.txt
   python scripts/get_gmail_token.py
   ```
3. Sign in with **`aman.data499@gmail.com`** and grant `gmail.readonly`. This writes a local gitignored `token.json`.

### 2. Configure GitHub Repository Secrets
Open **Settings -> Secrets and variables -> Actions** and add:

| Secret | Required | Value |
| :--- | :--- | :--- |
| `TRAILHEAD_EMAIL` | Recommended (defaults to `aman.data499@gmail.com`) | `aman.data499@gmail.com` |
| `GMAIL_TOKEN_JSON` | Yes | Entire contents of `token.json` |
| `RESEND_API_KEY` | Already set in `itopo` | Resend API key for status/alert emails |
| `RESEND_TO_EMAIL` | Already set in `itopo` | Recipient email for alerts |
| `LLM_API_KEY` | Optional | Leave empty to use free built-in Ollama |
| `LLM_BASE_URL` | Optional | OpenAI-compatible base URL (if overriding Ollama) |
| `LLM_MODEL` | Optional | Default `qwen2.5:3b` (e.g. `qwen2.5-coder:7b`) |

### 3. Refreshing OAuth Token Every 7 Days (Testing Mode)
While your Google Cloud OAuth consent screen is in **Testing** mode, Google expires refresh tokens every **7 days**. When `verify_and_notify.py` sends a **`[GMAIL TOKEN EXPIRED]`** Resend alert, re-run `python trailhead/scripts/get_gmail_token.py` locally and paste the refreshed `token.json` into `GMAIL_TOKEN_JSON`.
