"""F-382: the frontend (and the IR) must not depend on the backend at all, not even for annotations."""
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


def _all_imports(tree: ast.Module):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


def test_frontend_never_imports_backend():
    offenders = []
    for path in sorted(_FRONTEND.rglob("*.py")) + sorted(_FRONTEND.parent.joinpath("ir").rglob("*.py")):
        for module in _all_imports(ast.parse(path.read_text())):
            if module.startswith("hermes_decompiler.backend"):
                offenders.append(f"{path.relative_to(_FRONTEND.parent)}: {module}")
    assert not offenders, offenders


def test_retry_ladder_is_its_own_module():
    """The ladder (`generate_js`, rungs) lives in `RetryLadder`; the register state class only inherits it."""
    from hermes_decompiler.backend.runtime import HermesAnalysis
    from hermes_decompiler.backend.runtime.RetryLadder import RetryLadder

    assert issubclass(HermesAnalysis, RetryLadder)
    assert "generate_js" not in vars(HermesAnalysis) and "generate_js" in vars(RetryLadder)
    path = Path(HermesAnalysis.__module__.replace(".", "/") + ".py")
    ladder = Path(__file__).resolve().parent.parent / "hermes_decompiler/backend/runtime/RetryLadder.py"
    assert not any(m.endswith("HermesAnalysis") for m in _runtime_imports(ast.parse(ladder.read_text())))
    assert path.name == "HermesAnalysis.py"


def test_analysis_state_is_in_the_frontend():
    """The state the handlers read lives in `frontend.analysis`; `HermesAnalysis` only adds code generation."""
    from hermes_decompiler.backend.runtime import HermesAnalysis
    from hermes_decompiler.frontend.analysis import AnalysisState

    assert issubclass(HermesAnalysis, AnalysisState)
    assert "may_inline" in vars(AnalysisState) and "may_inline" not in vars(HermesAnalysis)
