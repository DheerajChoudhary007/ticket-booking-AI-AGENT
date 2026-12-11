"""Shared translation of provider-specific exceptions into AppError subclasses."""
from collections.abc import Iterator

from app.errors import AppError, LLMError, LLMRateLimitError, LLMTimeoutError, LLMUnavailableError


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    for _ in range(6):  # follow the cause chain, bounded
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def translate_llm_exception(exc: Exception) -> AppError:
    """Provider SDKs raise many exception types; the API layer only ever sees AppError."""
    if isinstance(exc, AppError):
        return exc
    for current in _exception_chain(exc):
        codes = {str(getattr(current, attr, "")) for attr in ("status_code", "code", "http_status")}
        status = str(getattr(current, "status", "")).upper()
        name = type(current).__name__.lower()
        if (
            "429" in codes or status == "RESOURCE_EXHAUSTED" or "resource_exhausted" in str(current).lower()
            or any(token in name for token in ("ratelimit", "resourceexhausted", "toomanyrequests"))
        ):
            return LLMRateLimitError("The AI model’s usage limit has been reached. Please try again later.")
        if "504" in codes or status == "DEADLINE_EXCEEDED" or "timeout" in name or isinstance(current, TimeoutError):
            return LLMTimeoutError("The language model took too long to respond. Please try again.")
        if "503" in codes or status == "UNAVAILABLE":
            return LLMUnavailableError("The language model is temporarily unavailable. Please try again later.")
    return LLMError("The language model request failed. Please try again.")
