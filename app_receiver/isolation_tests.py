"""ADR-5 guard: the demo receiver is an "external system" and must stay movable,
so nothing under app_receiver/ imports the core clinical apps."""

import ast
from pathlib import Path

FORBIDDEN = {"app_ris", "app_imaging", "app_report", "app_exchange"}
APP_DIR = Path(__file__).resolve().parent


def importedModules(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", ""))
            in ("import_module", "__import__")
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            yield str(node.args[0].value)


def test_receiver_imports_no_core_app():
    offenders = [
        f"{path.relative_to(APP_DIR)}: {module}"
        for path in APP_DIR.rglob("*.py")
        for module in importedModules(path)
        if module.split(".")[0] in FORBIDDEN
    ]
    assert offenders == [], "app_receiver must not import:\n" + "\n".join(offenders)


def test_guard_sees_python_files():
    # an empty walk would pass the guard vacuously
    assert len(list(APP_DIR.rglob("*.py"))) >= 10
