"""One outside check, and the rules that turn checks into a status."""
from __future__ import annotations

import asyncio
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx

from core.models import serialize_utc_datetime

UP, DOWN, UNKNOWN = "up", "down", "unknown"
CHECK_INTERVAL_SECONDS = 30
CHECK_TIMEOUT_SECONDS = 10
FAILURES_FOR_OUTAGE = 2
# Failures further apart than this are not "in a row" (monitoring was off).
MAX_GAP = timedelta(seconds=CHECK_INTERVAL_SECONDS * 4)
# Two independent, always-on hosts: if neither can be reached, the problem is
# this server's connection and nothing can be said about the client's app.
_REFERENCE_HOSTS = (("www.cloudflare.com", 443), ("aws.amazon.com", 443))


@dataclass(frozen=True)
class CheckResult:
    result: str
    status_code: Optional[int] = None
    response_ms: Optional[int] = None
    error: Optional[str] = None


def new_client() -> httpx.AsyncClient:
    # A new connection for every check, as a new visitor would make. Redirects
    # are an answer and are not followed, so an app cannot point us elsewhere.
    return httpx.AsyncClient(
        follow_redirects=False, timeout=None,
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=0),
        headers={"User-Agent": "InfraGenie-Monitor/1.0", "Cache-Control": "no-cache"},
    )


async def internet_works() -> bool:
    async def reach(host: str, port: int) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            return False
    return any(await asyncio.gather(*(reach(h, p) for h, p in _REFERENCE_HOSTS)))


def _connection_error(exc: Exception) -> str:
    cause: Optional[BaseException] = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "The security certificate (HTTPS) is not valid."
        cause = cause.__cause__ or cause.__context__
    text = str(exc).lower()
    if "getaddrinfo" in text or "name or service" in text or "name resolution" in text:
        return "The address could not be found (DNS)."
    if isinstance(exc, httpx.ConnectError):
        return "The connection was refused or could not be made."
    return "The connection was closed before an answer arrived."


_HTTP_MEANING = {
    401: "sign-in required", 403: "access denied", 404: "page not found", 500: "server error",
    502: "the app is not answering the load balancer", 503: "no healthy copy of the app is running",
    504: "the app took too long to answer",
}


async def check(client: httpx.AsyncClient, url: str, strict: bool) -> CheckResult:
    """Request `url` once. A connection failure is returned as DOWN; the caller
    decides with internet_works() whether it should be UNKNOWN instead."""
    started = time.perf_counter()

    async def status() -> int:
        async with client.stream("GET", url) as response:  # the body is not needed
            return response.status_code

    try:
        code = await asyncio.wait_for(status(), CHECK_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return CheckResult(DOWN, error=f"No answer within {CHECK_TIMEOUT_SECONDS} seconds.")
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        return CheckResult(DOWN, error=_connection_error(exc))
    elapsed = round((time.perf_counter() - started) * 1000)
    if code < (400 if strict else 500):
        return CheckResult(UP, code, elapsed)
    meaning = _HTTP_MEANING.get(code, "server error" if code >= 500 else "request rejected")
    return CheckResult(DOWN, code, elapsed, f"Answered with error {code} ({meaning}).")


def _parse(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value.rstrip("Z")) if value else None


def advance(state: Optional[dict[str, Any]], result: CheckResult, at: datetime, outage_open: bool) -> dict[str, Any]:
    """The state of a part after one more check.

    status         up | down | unknown | pending (nothing confirmed yet)
    since          when that status began
    failures       failed checks in a row; `failing_since` is the first of them
    """
    state = dict(state or {})
    before = state.get("status") or "pending"
    last = _parse(state.get("checked_at"))
    failures = int(state.get("failures") or 0)
    failing_since = _parse(state.get("failing_since"))
    if not outage_open and last and at - last > MAX_GAP:
        failures, failing_since = 0, None

    since = at
    if result.result == UP:
        status, failures, failing_since = UP, 0, None
    elif result.result == UNKNOWN:
        status = UNKNOWN
    else:
        failures += 1
        failing_since = failing_since or at
        status = before
        if failures >= FAILURES_FOR_OUTAGE or outage_open:
            status, since = DOWN, failing_since
    if status == before and state.get("since"):
        since = _parse(state["since"]) or at
    return {
        "status": status, "since": serialize_utc_datetime(since), "failures": failures,
        "failing_since": serialize_utc_datetime(failing_since), "checked_at": serialize_utc_datetime(at),
        "status_code": result.status_code, "response_ms": result.response_ms, "error": result.error,
    }
