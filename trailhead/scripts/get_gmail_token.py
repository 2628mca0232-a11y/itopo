"""One-time local helper to generate token.json for Gmail API readonly OTP access."""

from __future__ import annotations

import glob
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def find_client_secret() -> Path:
    matches = sorted(glob.glob("client_secret*.json"))
    if not matches:
        raise FileNotFoundError(
            "No client_secret*.json found in the current directory. "
            "Download your 'Trailblazer OTP' Desktop OAuth client JSON from Google Cloud Console first."
        )
    return Path(matches[0])


def main() -> None:
    secret_path = find_client_secret()
    print(f"Using OAuth client file: {secret_path}")
    print("Sign in with your Trailhead Gmail account when the browser window opens...")

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    token_path = Path("token.json")
    token_path.write_text(creds.to_json() + "\n", encoding="utf-8")
    print(f"\nSaved {token_path} successfully (gitignored).")
    print("Next steps:")
    print("  1. Copy the entire contents of token.json.")
    print("  2. Open GitHub repo -> Settings -> Secrets and variables -> Actions.")
    print("  3. Create/update secret GMAIL_TOKEN_JSON with that exact JSON.")
    print("  4. Note: While the Google OAuth app is in Testing mode, re-run this script every 7 days.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
