"""A missing dependency must produce one clear, actionable message instead of a bare ModuleNotFoundError."""
import os
import subprocess
import sys


def import_app_with_blocked(*blocked: str) -> subprocess.CompletedProcess:
    block = "".join(f"sys.modules[{name!r}] = None; " for name in blocked)  # None in sys.modules means "not installed"
    code = f"import sys; {block}import app"
    env = {**os.environ, "PYTHONPATH": os.getcwd()}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


def test_a_missing_package_gives_an_actionable_message():
    r = import_app_with_blocked("mcp")
    assert r.returncode != 0
    assert "Missing Python packages: mcp." in r.stderr
    assert 'python -m pip install -e ".[dev]"' in r.stderr and "SAME Python" in r.stderr


def test_every_missing_package_is_listed_at_once():
    r = import_app_with_blocked("mcp", "sqlalchemy", "anyio")
    assert "Missing Python packages: sqlalchemy, mcp, anyio." in r.stderr


def test_nothing_is_reported_when_everything_is_installed():
    r = import_app_with_blocked()
    assert r.returncode == 0, r.stderr


def test_the_check_covers_what_the_app_actually_imports():
    """Guards against a new third-party import being added without being added to the check."""
    import ast
    import pathlib

    import app

    stdlib = set(sys.stdlib_module_names)
    third_party = set()
    for f in pathlib.Path(app.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else [a.name for a in node.names] if isinstance(node, ast.Import) else []
            third_party |= {n.split(".")[0] for n in names} - stdlib - {"app"}
    optional = {"langchain_core", "langchain_google_genai"}  # langchain_core ships inside langchain; provider checked elsewhere
    uncovered = third_party - set(app._REQUIRED_MODULES) - optional
    assert not uncovered, f"imported by the app but missing from app._REQUIRED_MODULES: {sorted(uncovered)}"
