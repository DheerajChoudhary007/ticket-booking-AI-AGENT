import pytest

from app.errors import AppError, LLMError, LLMRateLimitError, LLMTimeoutError, LLMUnavailableError
from app.llm.utils import translate_llm_exception


def make(name, **attrs):
    return type(name, (Exception,), {})(attrs.pop("msg", "boom")) if not attrs else _with_attrs(name, attrs)


def _with_attrs(name, attrs):
    exc = type(name, (Exception,), {})("boom")
    for k, v in attrs.items():
        setattr(exc, k, v)
    return exc


def chained(outer: Exception, inner: Exception) -> Exception:
    outer.__cause__ = inner
    return outer


@pytest.mark.parametrize(
    "exc",
    [
        make("RateLimitError"),
        make("ResourceExhausted"),
        make("TooManyRequestsError"),
        _with_attrs("ClientError", {"code": 429, "status": "RESOURCE_EXHAUSTED"}),  # google-genai style
        _with_attrs("APIStatusError", {"status_code": 429}),  # anthropic/openai style
        _with_attrs("SomeError", {"status": "resource_exhausted"}),
        RuntimeError("429 RESOURCE_EXHAUSTED. You exceeded your current quota"),
        chained(RuntimeError("Error calling model"), _with_attrs("ClientError", {"code": 429})),  # wrapped by LangChain
    ],
)
def test_rate_limits_are_recognised(exc):
    err = translate_llm_exception(exc)
    assert isinstance(err, LLMRateLimitError) and err.status_code == 429 and err.code == "llm_rate_limited"
    assert "usage limit" in err.message and "boom" not in err.message


@pytest.mark.parametrize("exc", [RuntimeError("boom"), ValueError("x"), _with_attrs("ClientError", {"code": 400}), _with_attrs("E", {"status_code": 500})])
def test_other_failures_stay_generic(exc):
    err = translate_llm_exception(exc)
    assert type(err) is LLMError and "request failed" in err.message


def test_timeouts_still_map_to_504():
    assert isinstance(translate_llm_exception(make("APITimeoutError")), LLMTimeoutError)
    assert isinstance(translate_llm_exception(TimeoutError()), LLMTimeoutError)


@pytest.mark.parametrize(("fields", "expected"), [
    ({"code": 504, "status": "DEADLINE_EXCEEDED"}, LLMTimeoutError),
    ({"status_code": 503}, LLMUnavailableError),
    ({"status": "UNAVAILABLE"}, LLMUnavailableError),
])
def test_wrapped_provider_outages_keep_their_http_meaning(fields, expected):
    outer = chained(RuntimeError("wrapper"), _with_attrs("ServerError", fields))
    assert type(translate_llm_exception(outer)) is expected


def test_existing_app_errors_pass_through_unchanged():
    original = LLMError("already translated")
    assert translate_llm_exception(original) is original


def test_cyclic_cause_chains_terminate():
    a, b = RuntimeError("a"), RuntimeError("b")
    a.__cause__, b.__cause__ = b, a
    assert type(translate_llm_exception(a)) is LLMError


def test_rate_limit_reaches_the_client_as_429(client, use_llm, fixed_clock):
    from app.agent.schemas import TravelExtraction
    from tests.conftest import StubLLM

    use_llm(StubLLM(exc=_with_attrs("ClientError", {"code": 429, "status": "RESOURCE_EXHAUSTED"})))
    r = client.post("/api/chat", json={"message": "hi"})
    assert r.status_code == 429 and r.json()["error"] == "llm_rate_limited"
    assert isinstance(AppError("x"), Exception) and TravelExtraction  # imports used
