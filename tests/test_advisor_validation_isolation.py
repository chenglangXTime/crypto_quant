from __future__ import annotations

import ast
from pathlib import Path


PACKAGE_ROOT = Path("crypto_quant/advisor_validation")


def _imports_under(root: Path) -> set[str]:
    imported: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
    return imported


def _string_literals_under(root: Path) -> set[str]:
    literals: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        literals.update(
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    return literals


def test_validation_package_has_no_forbidden_imports() -> None:
    assert PACKAGE_ROOT.is_dir()
    forbidden = (
        "crypto_quant.execution",
        "crypto_quant.oms",
        "crypto_quant.advisor.notification",
        "crypto_quant.advisor.portfolio_tracker",
        "crypto_quant.workbench",
    )

    imported = _imports_under(PACKAGE_ROOT)

    assert not any(name.startswith(forbidden) for name in imported)


def test_validation_package_does_not_name_protected_live_state() -> None:
    protected = {
        "advisor_portfolio.json",
        "advisor_nav_history.json",
        "advisor-alert-state.json",
        "advisor-notifications.jsonl",
        "advisor-runs.jsonl",
    }

    literals = _string_literals_under(PACKAGE_ROOT)

    assert protected.isdisjoint(literals)
