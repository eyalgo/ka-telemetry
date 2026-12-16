"""Import Linter owns the cycle verdict; Grimp supplies every closing import's location.

Graph APIs: https://grimp.readthedocs.io/en/stable/usage.html#get-import-details
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_ENTRY = """
from importlib.metadata import distribution
entry = next(e for e in distribution("import-linter").entry_points if e.name == "lint-imports")
entry.load()()
"""


def _cycle_details():
    import grimp

    graph = grimp.build_graph(
        "ka_telemetry", include_external_packages=False,
        exclude_type_checking_imports=False, cache_dir=None,
    )
    lines = []
    for importer in sorted(graph.modules):
        for imported in sorted(graph.find_modules_directly_imported_by(importer)):
            if importer != imported and graph.find_shortest_chain(imported, importer) is None:
                continue
            lines.append(f"{importer} -> {imported}")
            for site in graph.get_import_details(importer=importer, imported=imported):
                path = importer.replace(".", "/")
                path += "/__init__.py" if (ROOT / path).is_dir() else ".py"
                lines.append(f"  {path}:{site['line_number']}: {site['line_contents']}")
    return "\n".join(lines)


def test_package_imports_are_acyclic():
    environment = dict(os.environ, PYTHONPATH=str(ROOT))
    done = subprocess.run(
        [sys.executable, "-c", _ENTRY, "--no-cache", "pyproject.toml"],
        cwd=ROOT, env=environment, capture_output=True, text=True,
    )
    output = done.stdout + done.stderr
    if done.returncode == 0:
        return
    if "PackageNotFoundError" in output or "ModuleNotFoundError" in output:
        pytest.fail(f"Architecture tool unavailable; install requirements-test.txt.\n{output}")
    if "BROKEN" not in output:
        pytest.fail(f"Architecture checker configuration or execution failed.\n{output}")
    pytest.fail(f"Package import contract failed.\n{output}\n{_cycle_details()}")
