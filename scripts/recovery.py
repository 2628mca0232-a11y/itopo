import ast
import re
import time
import urllib.error
from typing import Callable, TypeVar

T = TypeVar("T")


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
