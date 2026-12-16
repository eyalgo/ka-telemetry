"""The package export declaration remains exactly the established public list."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "ka_telemetry"
ORIGINAL_EXPORTS = ["run_usage", "flow_usage", "context_gauge"]


def test_public_exports_are_unchanged():
    tree = ast.parse((PACKAGE_DIR / "__init__.py").read_text())
    exported = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
    )

    assert sorted(exported) == sorted(ORIGINAL_EXPORTS)
