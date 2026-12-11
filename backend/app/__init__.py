"""Travel booking agent backend.

Importing this package first checks that the project's dependencies are installed. Without the check, a missing
package shows up as a bare "No module named 'x'" deep inside an unrelated file, which is a confusing way to find out
that a new phase added a dependency and `pip install` has not been re-run.
"""
import importlib.util
import sys

# Modules the app needs at import time. (The LLM provider package, e.g. langchain-google-genai, is deliberately not
# listed: app.llm.factory reports it with its own message, so other providers can be used without it.)
_REQUIRED_MODULES = (
    "fastapi", "uvicorn", "pydantic", "pydantic_settings", "langchain", "langgraph", "sqlalchemy", "mcp", "anyio", "tzdata",
)


def _check_environment() -> None:
    if sys.version_info < (3, 11):
        raise ImportError(f"This project needs Python 3.11 or newer, but this is Python {sys.version.split()[0]}.")
    missing = [name for name in _REQUIRED_MODULES if importlib.util.find_spec(name) is None]
    if missing:
        raise ImportError(
            f"Missing Python packages: {', '.join(missing)}.\n"
            "Install the project's dependencies with the SAME Python that runs the tests and the server. "
            "From the backend folder, with your virtual environment active:\n"
            '    python -m pip install -e ".[dev]"'
        )


_check_environment()
