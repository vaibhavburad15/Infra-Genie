
import httpx
import json
import asyncio
import logging
import re
import threading
import weakref
from typing import AsyncIterator, Callable, Optional

from core.config import settings

logger = logging.getLogger(__name__)


class LLMUnavailableError(Exception):
    """All LLM failures are wrapped in this. str(err) is user-facing."""
    pass


class LLMContextError(LLMUnavailableError):
    """The server works, but prompt + answer do not fit its context window."""

    def __init__(self, problem: str, window: Optional[int] = None):
        limit = f"{window} tokens" if window else "a limited number of tokens"
        super().__init__(
            f"{problem} The AI model's context window is too small: the server accepts {limit} "
            f"per request (prompt + answer). Restart vLLM with a larger --max-model-len "
            f"(for example 32768)."
        )


# Semaphore instances are bound to the event loop that first waits on them.
# The API and background workers may create multiple loops (for example, via
# separate asyncio.run() calls), so keep one semaphore per live loop.
_semaphores: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_semaphores_lock = threading.Lock()


def _get_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    with _semaphores_lock:
        semaphore = _semaphores.get(loop)
        if semaphore is None:
            semaphore = asyncio.Semaphore(settings.llm_max_concurrency)
            _semaphores[loop] = semaphore
        return semaphore


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        h["Authorization"] = f"Bearer {settings.llm_api_key}"
    return h


# An answer shorter than this is not worth requesting.
_MIN_ANSWER_TOKENS = 256
# Last window the server reported, for when it is too busy to answer.
_last_window: Optional[int] = None


async def prompt_size(messages) -> tuple[int, Optional[int]]:
    """(tokens in `messages`, context window of the server or None if unknown).

    vLLM's /tokenize gives both exactly. Other servers lack it: the count is
    then estimated and the window comes from LLM_CONTEXT_WINDOW.
    """
    global _last_window
    root = settings.llm_base_url.rstrip("/").removesuffix("/v1")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{root}/tokenize", headers=_headers(),
                                     json={"model": settings.llm_model, "messages": messages})
            resp.raise_for_status()
            data = resp.json()
        tokens = int(data["count"])
        _last_window = int(data.get("max_model_len") or 0) or _last_window
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        tokens = sum(len(str(m["content"]).encode("utf-8")) // 3 + 8 for m in messages)
    limits = [w for w in (settings.llm_context_window, _last_window) if w]
    return tokens, min(limits) if limits else None


async def _fit_answer(messages, max_tokens: int) -> int:
    """`max_tokens`, lowered to what the context window leaves for the answer.

    The server rejects the whole request (HTTP 400) when both do not fit.
    """
    tokens, window = await prompt_size(messages)
    if window is None:
        return max_tokens
    room = window - tokens - 8
    if room < min(max_tokens, _MIN_ANSWER_TOKENS):
        raise LLMContextError(f"The prompt is too long ({tokens} tokens).", window)
    return min(max_tokens, room)


def _context_error(body: str) -> Optional[LLMContextError]:
    """The server's own "too many tokens" rejection, if `body` is one."""
    if not re.search(r"maximum context length|max_model_len", body):
        return None
    limit = re.search(r"(?:maximum context length is |max_model_len=)(\d+)", body)
    return LLMContextError("The prompt is too long.", int(limit.group(1)) if limit else None)


def _friendly_llm_error(exc: Exception, timeout: float) -> LLMUnavailableError:
    base = settings.llm_base_url
    if isinstance(exc, httpx.ConnectError):
        return LLMUnavailableError(
            f"Could not connect to the LLM service at {base}. "
            f"Make sure vLLM is running and reachable from this machine."
        )
    if isinstance(exc, httpx.TimeoutException):
        return LLMUnavailableError(
            f"The LLM service at {base} did not respond within {timeout:g}s. "
            f"The server is overloaded (8 specialists call it in parallel; "
            f"InfraGenie caps concurrency at {settings.llm_max_concurrency}). "
            f"Re-running usually succeeds. Or raise LLM_TIMEOUT / lower LLM_MAX_CONCURRENCY."
        )
    if isinstance(exc, httpx.HTTPStatusError):
        c = exc.response.status_code
        if c in (401, 403):
            return LLMUnavailableError(
                f"LLM at {base} rejected the request (HTTP {c}). Check LLM_API_KEY."
            )
        if c == 404:
            return LLMUnavailableError(
                f"LLM at {base} returned 404. Check LLM_BASE_URL and LLM_MODEL."
            )
        too_long = _context_error(exc.response.text)
        if too_long:
            return too_long
        return LLMUnavailableError(f"LLM at {base} error (HTTP {c}): {exc.response.text[:180]}")
    if isinstance(exc, (KeyError, IndexError, TypeError, json.JSONDecodeError)):
        return LLMUnavailableError(
            f"LLM at {base} returned an unexpected response format. Check LLM_MODEL."
        )
    if isinstance(exc, httpx.RequestError):
        return LLMUnavailableError(f"Could not reach LLM at {base}: {exc}")
    return LLMUnavailableError(f"LLM request failed: {exc}")


async def chat(messages, temperature=0.3, max_tokens=4096, timeout=None) -> str:
    if timeout is None:
        timeout = settings.llm_timeout
    max_tokens = await _fit_answer(messages, max_tokens)
    payload = {"model": settings.llm_model, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens}
    async with _get_semaphore():
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{settings.llm_base_url}/chat/completions",
                    headers=_headers(), json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]
        except LLMUnavailableError:
            raise
        except Exception as exc:
            raise _friendly_llm_error(exc, timeout) from exc


async def check_llm_health() -> None:
    """Fast preflight: confirms endpoint is reachable AND returns usable output."""
    await chat([{"role": "user", "content": "Reply with the single word: ok"}],
               temperature=0, max_tokens=5, timeout=15)


async def chat_stream(
    messages,
    temperature=0.3,
    on_chunk: Optional[Callable[[str], None]] = None,
    max_tokens: int = 2048,
    timeout: Optional[float] = None,
    on_cut_off: Optional[Callable[[int], None]] = None,
) -> AsyncIterator[str]:
    """Stream completion; yields token chunks. Optionally calls `on_chunk(text)`
    for each chunk received — used to pipe tokens into the SSE log stream so
    the user sees the LLM's output live in the analysis terminal.
    `on_cut_off(limit)` is called when the answer stopped at its token limit.

    Falls back to non-streaming `chat()` if the endpoint doesn't support
    streaming or returns a non-SSE response (e.g. some vLLM versions).
    """
    if timeout is None:
        timeout = settings.llm_timeout
    max_tokens = await _fit_answer(messages, max_tokens)
    payload = {"model": settings.llm_model, "messages": messages,
               "temperature": temperature, "stream": True, "max_tokens": max_tokens}

    async def _consume_non_stream_fallback() -> AsyncIterator[str]:
        """Used when the endpoint rejects streaming — still gives caller bytes."""
        text = await chat(messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout)
        if on_chunk:
            # report in one shot
            try: on_chunk(text)
            except Exception: pass
        yield text

    async with _get_semaphore():
        async with httpx.AsyncClient(timeout=timeout) as client:
            try:
                async with client.stream(
                    "POST", f"{settings.llm_base_url}/chat/completions",
                    headers=_headers(), json=payload,
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", "ignore")
                        raise _context_error(body) or LLMUnavailableError(
                            f"LLM stream error (HTTP {resp.status_code}): {body[:200]}"
                        )
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        chunk = line[6:]
                        if chunk == "[DONE]":
                            return
                        try:
                            j = json.loads(chunk)
                            choice = (j.get("choices") or [{}])[0]
                            if choice.get("finish_reason") == "length":
                                logger.warning("[LLM] answer_cut_off | max_tokens=%d", max_tokens)
                                if on_cut_off:
                                    on_cut_off(max_tokens)
                            delta = choice.get("delta", {}).get("content", "")
                            if delta:
                                if on_chunk:
                                    try: on_chunk(delta)
                                    except Exception: pass
                                yield delta
                        except Exception:
                            continue
            except LLMUnavailableError:
                raise
            except Exception as exc:
                # Network/timeout errors: do NOT silently fall back to non-stream
                # (the caller sets on_chunk in a worker thread and would see
                # duplicated output); surface as a clear error instead.
                raise _friendly_llm_error(exc, timeout) from exc
