"""Shared translation of provider-specific exceptions into AppError subclasses."""
from app.errors import AppError, LLMError, LLMRateLimitError, LLMTimeoutError


def _is_rate_limited(exc: BaseException) -> bool:
    """True if this exception, or anything it wraps, looks like an HTTP 429 / quota error. Provider SDKs and
    LangChain wrappers disagree on class names and attributes, so several signals are checked."""
    seen: set[int] = set()
    current: BaseException | None = exc
    for _ in range(6):  # follow the cause chain, bounded
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if any(getattr(current, attr, None) == 429 for attr in ("status_code", "code", "http_status")):
            return True
        if str(getattr(current, "status", "") or "").upper() == "RESOURCE_EXHAUSTED":
            return True
        name = type(current).__name__.lower()
        if any(token in name for token in ("ratelimit", "resourceexhausted", "toomanyrequests")):
            return True
        if "resource_exhausted" in str(current).lower():
            return True
        current = current.__cause__ or current.__context__
    return False


def translate_llm_exception(exc: Exception) -> AppError:
    """Provider SDKs raise many exception types; the API layer only ever sees AppError."""
    if isinstance(exc, AppError):
        return exc
    if _is_rate_limited(exc):
        return LLMRateLimitError("The AI model’s usage limit has been reached. Please try again later.")
    if "timeout" in type(exc).__name__.lower() or isinstance(exc, TimeoutError):
        return LLMTimeoutError("The language model took too long to respond. Please try again.")
    return LLMError("The language model request failed. Please try again.")
