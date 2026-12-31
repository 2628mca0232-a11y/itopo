"""Shared retry, LLM (stdlib urllib), and Resend email helpers."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, TypeVar

from config import DEFAULT_LLM_MODEL, DEFAULT_OLLAMA_HOST

T = TypeVar("T")


class TransientOperationError(RuntimeError):
    """Error type explicitly flagged as retryable."""


def require_email_configuration(api_key: str, recipient: str) -> None:
    missing = []
    if not api_key:
        missing.append("RESEND_API_KEY")
    if not recipient:
        missing.append("RESEND_TO_EMAIL")
    if missing:
        raise RuntimeError(f"Email delivery configuration missing: {', '.join(missing)}")


def is_transient_failure(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError, TransientOperationError)):
        return True

    message = str(error).lower()
    transient_markers = (
        "timed out",
        "timeout",
        "net::err_",
        "connection reset",
        "connection refused",
        "connection aborted",
        "temporarily unavailable",
        "temporary failure",
        "network is unreachable",
        "name or service not known",
    )
    return any(marker in message for marker in transient_markers)


def retry_transient(
    operation: Callable[[], T],
    *,
    attempts: int = 3,
    delay: float = 1.0,
    on_retry: Callable[[int, Exception], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    if attempts < 1:
        raise ValueError("attempts must be at least 1")

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as error:
            if attempt == attempts or not is_transient_failure(error):
                raise
            if on_retry:
                on_retry(attempt, error)
            sleep(delay * attempt)

    raise RuntimeError("retry loop exited unexpectedly")


def ollama_base() -> str:
    host = os.getenv("OLLAMA_HOST", DEFAULT_OLLAMA_HOST).strip()
    if not host.startswith(("http:" + "//", "https:" + "//")):
        host = "http:" + "//" + host
    return host.rstrip("/")


def check_llm_status() -> str:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL
    if base_url and api_key:
        return f"External OpenAI-compatible API ({model})"
    try:
        with urllib.request.urlopen(f"{ollama_base()}/api/tags", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            names = [m.get("name", "") for m in data.get("models", [])]
            return f"Built-in Runner Ollama ({model}; loaded: {', '.join(names) or 'none'})"
    except Exception as exc:
        return f"Ollama unavailable ({exc})"


def ask_llm(prompt: str, *, timeout: int = 360, temperature: float = 0.15, num_ctx: int = 4096, num_predict: int = 220) -> str:
    """Call external OpenAI-compatible endpoint or built-in Ollama via stdlib urllib."""
    base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL

    if base_url and api_key:
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        payload = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
            }
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

        def call_external() -> str:
            req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()

        return retry_transient(call_external, attempts=2, delay=2.0)

    body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"num_ctx": num_ctx, "temperature": temperature, "num_predict": num_predict},
    }
    if "qwen3" in model.lower():
        body["think"] = False

    payload = json.dumps(body).encode("utf-8")
    endpoint = f"{ollama_base()}/api/chat"

    def call_ollama() -> str:
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["message"]["content"].strip()

    return retry_transient(call_ollama, attempts=2, delay=2.0)


def send_resend_email(subject: str, html_body: str, text_body: str) -> None:
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    to_email = os.getenv("RESEND_TO_EMAIL", "").strip()
    require_email_configuration(api_key, to_email)

    payload = json.dumps(
        {
            "from": "Trailhead Quest Bot <onboarding@resend.dev>",
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            "text": text_body,
        }
    ).encode("utf-8")

    def post_email() -> str:
        req = urllib.request.Request(
            "https:" + "//api.resend.com/emails",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Trailhead-Quest-Verifier/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return f"{resp.status} {resp.read().decode('utf-8', errors='replace')}"

    result = retry_transient(
        post_email,
        attempts=3,
        delay=2.0,
        on_retry=lambda attempt, err: print(f"[RESEND] Retry {attempt} after error: {err}", flush=True),
    )
    print(f"[RESEND] Email sent: {result}", flush=True)
