"""F-382: the frontend must not depend on the backend at run time."""
import ast
from pathlib import Path

_FRONTEND = Path(__file__).resolve().parent.parent / "hermes_decompiler" / "frontend"


def _runtime_imports(tree: ast.Module):
    """Module-level imports that run, i.e. not under `if TYPE_CHECKING:`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
            for child in ast.walk(node):
                child._type_only = True  # type: ignore[attr-defined]
    for node in ast.walk(tree):
        if getattr(node, "_type_only", False):
            continue
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


def test_frontend_never_imports_backend_at_runtime():
    offenders = []
    for path in sorted(_FRONTEND.rglob("*.py")):
        for module in _runtime_imports(ast.parse(path.read_text())):
            if module.startswith("hermes_decompiler.backend"):
                offenders.append(f"{path.relative_to(_FRONTEND)}: {module}")
    assert not offenders, offenders
