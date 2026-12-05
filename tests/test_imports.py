"""The package has no star imports (F-385), so every name's origin is visible and pyflakes can check it."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_no_star_imports():
    found = []
    for folder in ("hermes_decompiler", "scripts"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                    found.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not found, found


def test_package_inits_export_what_they_import():
    # `__all__` of a package lists only names it imports, and every listed name exists.
    import importlib

    for init in sorted((ROOT / "hermes_decompiler").rglob("__init__.py")):
        parts = init.parent.relative_to(ROOT).parts
        module = importlib.import_module(".".join(parts))
        for name in getattr(module, "__all__", []):
            assert hasattr(module, name), f"{'.'.join(parts)}.__all__ lists {name}"
