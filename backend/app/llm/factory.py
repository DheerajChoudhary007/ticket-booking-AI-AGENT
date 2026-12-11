"""Single place where an LLM is created. Nothing else imports provider-specific classes.

Default: Google Gemini via langchain-google-genai. Switching providers = changing LLM_PROVIDER /
LLM_MODEL / LLM_API_KEY in the environment (plus installing that provider's langchain package).
"""
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.config import Settings, get_settings
from app.errors import LLMNotConfiguredError

# Friendly names -> LangChain provider ids.
_PROVIDER_ALIASES = {"gemini": "google_genai", "google": "google_genai", "claude": "anthropic"}

# Provider -> kwarg name its LangChain integration uses for the API key.
_API_KEY_KWARG = {
    "google_genai": "google_api_key",
    "anthropic": "api_key",
    "openai": "api_key",
}


# Provider -> pip package that supplies its LangChain integration (used in error messages).
_PROVIDER_PACKAGE = {
    "google_genai": "langchain-google-genai",
    "anthropic": "langchain-anthropic",
    "openai": "langchain-openai",
}


def normalize_provider(name: str) -> str:
    key = name.strip().lower()
    return _PROVIDER_ALIASES.get(key, key)


def get_llm(settings: Settings | None = None) -> BaseChatModel:
    """Build a chat model from settings. Lazy: only called when a request needs it."""
    settings = settings or get_settings()
    if not settings.llm_configured:
        raise LLMNotConfiguredError("LLM_API_KEY is not set. Configure it in backend/.env.")

    provider = normalize_provider(settings.llm_provider)
    kwargs: dict[str, Any] = {
        "timeout": settings.llm_timeout_seconds,
        "max_retries": settings.llm_max_retries,
        _API_KEY_KWARG.get(provider, "api_key"): settings.llm_api_key.get_secret_value(),  # type: ignore[union-attr]
    }
    # Only sent when explicitly configured: Gemini 3.x ignores sampling parameters (future models
    # will reject them), and the Gemini integration only drops its own temperature default when none is
    # passed explicitly.
    if settings.llm_temperature is not None:
        kwargs["temperature"] = settings.llm_temperature

    try:
        return init_chat_model(settings.llm_model, model_provider=provider, **kwargs)
    except ImportError as exc:
        package = _PROVIDER_PACKAGE.get(provider, f"the LangChain package for '{provider}'")
        raise LLMNotConfiguredError(
            f"LLM provider '{provider}' needs {package}, which is not installed. "
            f"Run: pip install -e \".[dev]\" (from the backend folder) and restart the server."
        ) from exc
    except ValueError as exc:
        # Deliberately not echoing the exception text: it can contain the constructor arguments.
        raise LLMNotConfiguredError(
            f"LLM settings are invalid for provider '{provider}', model '{settings.llm_model}'. "
            "Check LLM_PROVIDER and LLM_MODEL in backend/.env."
        ) from exc
