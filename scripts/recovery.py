import ast
import re
import time
import urllib.error
from typing import Callable, TypeVar

T = TypeVar("T")

DISALLOWED_TEST_IMPORTS = {
    "os",
    "subprocess",
    "shutil",
    "socket",
    "urllib",
    "requests",
    "http",
    "ctypes",
    "pickle",
    "pathlib",
    "tempfile",
    "webbrowser",
}
DISALLOWED_TEST_CALLS = {"eval", "exec", "__import__", "open", "compile"}
SENSITIVE_ENV_PREFIXES = ("GFG_", "LLM_", "RESEND_", "OPENAI_", "GITHUB_")
SENSITIVE_ENV_SUFFIXES = ("_KEY", "_SECRET", "_PASSWORD", "_TOKEN", "_COOKIES")


class TransientOperationError(RuntimeError):
    pass


def extract_code_block(text: str) -> str:
    blocks = re.findall(r"```(?:python3?|py)?\s*(.*?)```", text, re.S | re.I)
    return blocks[-1].strip() if blocks else text.strip()


def validate_solution_code(source: str, expected_method: str | None = None) -> str | None:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return f"Generated solution has invalid Python syntax: {error}"

    solution_class = next(
        (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Solution"),
        None,
    )
    if solution_class is None:
        return "Generated solution must define class Solution."

    methods = {
        node.name
        for node in solution_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    if expected_method and expected_method not in methods:
        return f"class Solution must define the starter method {expected_method}."
    if not methods:
        return "class Solution must define a method."
    return None


def validate_test_code(source: str) -> str | None:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return f"Generated test script has invalid Python syntax: {error}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in DISALLOWED_TEST_IMPORTS:
                    return f"Generated test script uses disallowed import: {root}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in DISALLOWED_TEST_IMPORTS:
                return f"Generated test script uses disallowed import: {root}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in DISALLOWED_TEST_CALLS:
                return f"Generated test script uses disallowed call: {node.func.id}"
    return None


def sanitize_env_for_tests(env: dict[str, str]) -> dict[str, str]:
    sanitized = {}
    for key, value in env.items():
        upper = key.upper()
        if upper.startswith(SENSITIVE_ENV_PREFIXES) or upper.endswith(SENSITIVE_ENV_SUFFIXES):
            continue
        sanitized[key] = value
    return sanitized


def parse_live_metrics(body: str) -> tuple[int | None, int | None, int | None]:
    bits = None
    streak = None
    bonus = None

    m_bits = re.search(r"(\d+)\s*Geekbits", body, re.I)
    if m_bits:
        bits = int(m_bits.group(1))

    m_bonus = re.search(r"(\d+)\s*days?\s+to\s+go\s+for\s+bonus", body, re.I)
    if m_bonus:
        bonus = int(m_bonus.group(1))

    anchored_patterns = [
        r"(?:current\s+)?streak[^0-9]{0,35}(\d+)\s*Days?",
        r"(\d+)\s*Days?\s*(?:current\s+)?streak",
        r"(\d+)\s*Days?\s*(?:\n|\s){0,15}\d+\s*days?\s+to\s+go\s+for\s+bonus",
        r"Geekbits[\s\S]{0,160}?(\d+)\s*Days?",
        r"(\d+)\s*Days?[\s\S]{0,160}?Geekbits",
    ]
    for pat in anchored_patterns:
        m = re.search(pat, body, re.I)
        if m:
            streak = int(m.group(1))
            break

    if streak is None:
        top_part = re.split(
            r"previous\s+problems|past\s+problems|potd\s+archive",
            body,
            maxsplit=1,
            flags=re.I,
        )[0]
        for m in re.finditer(r"(\d+)\s*Days?", top_part, re.I):
            ctx = top_part[max(0, m.start() - 40):min(len(top_part), m.end() + 40)].lower()
            if any(w in ctx for w in ("refund", "trial", "offer", "validity", "bonus", "to go")):
                continue
            streak = int(m.group(1))
            break

    return streak, bits, bonus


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
