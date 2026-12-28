# Security Policy

## Supported Versions

Only the latest commit on the `main` branch is actively maintained and supported.

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities or credential exposure.

Instead, report vulnerabilities privately through GitHub's **Private Vulnerability Reporting** feature under the repository's **Security → Advisories** tab.

## Credential & Secret Hygiene

- All GeeksforGeeks, LLM API, and Resend credentials are stored exclusively as encrypted GitHub Actions Secrets (`GFG_EMAIL`, `GFG_PASSWORD`, `GFG_COOKIES`, `LLM_API_KEY`, `RESEND_API_KEY`, `RESEND_TO_EMAIL`).
- Secret scanning and push protection are enabled to prevent accidental secret commits.
