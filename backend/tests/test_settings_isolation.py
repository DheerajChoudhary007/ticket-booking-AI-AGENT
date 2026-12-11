"""Guards the test suite's hermeticity: a developer's real .env must never change test outcomes."""
from app.config import Settings


def test_settings_ignore_dotenv_file_during_tests(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        encoding="utf-8", data="LLM_TEMPERATURE=0.5\nLLM_TIMEOUT_SECONDS=99\nLLM_MODEL=something-else\nAPP_ENV=production\nAPP_TIMEZONE=UTC\n"
    )
    monkeypatch.chdir(tmp_path)
    s = Settings()
    assert s.llm_temperature is None
    assert s.llm_timeout_seconds == 30.0
    assert s.llm_model == "gemini-3.6-flash"
    assert s.app_env == "development" and s.app_timezone == "Asia/Kolkata"
