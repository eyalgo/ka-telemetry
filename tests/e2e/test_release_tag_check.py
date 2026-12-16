"""Run the release step itself so changing its version source cannot disable releases."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import textwrap
from pathlib import Path

PRODUCT_ROOT = Path(__file__).resolve().parents[2]
STEP_NAME = "The tag names the version pyproject.toml declares"


def _stated_version():
    tree = ast.parse((PRODUCT_ROOT / "ka_telemetry" / "_version.py").read_text())
    return next(node.value.value for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "__version__"
                        for target in node.targets))


def _step_command():
    lines = (PRODUCT_ROOT / ".github" / "workflows" / "release.yml").read_text().splitlines()
    start = lines.index(f"      - name: {STEP_NAME}")
    assert lines[start + 1] == "        run: |"
    block = []
    for line in lines[start + 2:]:
        if line.strip() and not line.startswith("          "):
            break
        block.append(line)
    assert block
    return textwrap.dedent("\n".join(block))


def _run_tag(tag, tmp_path):
    (tmp_path / "python").symlink_to(sys.executable)
    environment = dict(os.environ, GITHUB_REF_NAME=tag)
    environment["PATH"] = str(tmp_path) + os.pathsep + environment.get("PATH", "")
    return subprocess.run(["bash", "-c", _step_command()], cwd=PRODUCT_ROOT,
                          env=environment, capture_output=True, text=True, check=False)


def test_a_tag_naming_the_stated_version_passes(tmp_path):
    result = _run_tag("v" + _stated_version(), tmp_path)
    assert result.returncode == 0, result.stderr


def test_a_tag_naming_another_version_fails_naming_both(tmp_path):
    version = _stated_version()
    tag = "v" + version + "-different"
    result = _run_tag(tag, tmp_path)
    assert result.returncode != 0
    assert any(tag in line and version in line.replace(tag, "")
               for line in result.stdout.splitlines()), result.stdout
