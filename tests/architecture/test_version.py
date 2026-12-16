"""The distribution version has one source, read independently of package imports."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

PRODUCT_ROOT = Path(__file__).resolve().parents[2]
VERSION_SOURCE = PRODUCT_ROOT / "ka_telemetry" / "_version.py"


def _version_assignments(path):
    return [
        node for node in ast.parse(path.read_text()).body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(isinstance(target, ast.Name) and target.id == "__version__"
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))
    ]


def _stated_version():
    assignments = _version_assignments(VERSION_SOURCE)
    assert len(assignments) == 1
    value = assignments[0].value
    assert isinstance(value, ast.Constant) and isinstance(value.value, str)
    return value.value


def test_the_version_module_states_the_version_once_as_a_literal():
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", _stated_version())
    statements = ast.parse(VERSION_SOURCE.read_text()).body
    assert len(statements) == 2
    assert isinstance(statements[0], ast.Expr)
    assert isinstance(statements[0].value, ast.Constant)
    assert isinstance(statements[0].value.value, str)
    assert isinstance(statements[1], ast.Assign)
    assert len(statements[1].targets) == 1


def test_the_version_module_imports_nothing():
    tree = ast.parse(VERSION_SOURCE.read_text())
    assert not any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(tree))


def test_the_installed_distribution_declares_and_reports_the_stated_version(installed, tmp_path):
    probe = (
        "from importlib.metadata import version; "
        "from ka_telemetry import stream_usage, transcript_notes; "
        "print(version('ka-telemetry'), stream_usage.__version__, transcript_notes.__version__)"
    )
    result = subprocess.run([str(installed.python), "-I", "-c", probe], cwd=tmp_path,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [_stated_version()] * 3


def test_pyproject_reads_the_version_from_the_version_module():
    configuration = tomllib.loads((PRODUCT_ROOT / "pyproject.toml").read_text())
    assert "version" not in configuration["project"]
    assert "version" in configuration["project"]["dynamic"]
    assert configuration["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "ka_telemetry._version.__version__"
    }


def test_stream_usage_version_is_the_distribution_version():
    from ka_telemetry import stream_usage

    assert stream_usage.__version__ == _stated_version()


def test_transcript_notes_version_is_the_distribution_version():
    from ka_telemetry import transcript_notes

    assert transcript_notes.__version__ == _stated_version()


def test_stream_usage_assigns_no_version_literal():
    source = PRODUCT_ROOT / "ka_telemetry" / "stream_usage.py"
    assert not any(isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                   for node in _version_assignments(source))


def test_transcript_notes_assigns_no_version_literal():
    source = PRODUCT_ROOT / "ka_telemetry" / "transcript_notes.py"
    assert not any(isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                   for node in _version_assignments(source))


VERSION_ASSIGNMENT = re.compile(
    r'^\s*(__version__|DISTRIBUTION_VERSION|version)\s*=\s*"[0-9][^"\n]*"',
    flags=re.MULTILINE,
)
VERSION_PROBE = (
    "from ka_telemetry import stream_usage, transcript_notes; "
    "print(stream_usage.__version__, transcript_notes.__version__)"
)


def _version_scope():
    yield PRODUCT_ROOT / "pyproject.toml"
    yield from sorted((PRODUCT_ROOT / "ka_telemetry").rglob("*.py"))
    yield PRODUCT_ROOT / "tools" / "measure_stream_cost.py"
    yield from sorted((PRODUCT_ROOT / "tests" / "architecture").rglob("*.py"))


def test_exactly_one_file_assigns_the_distribution_version():
    found = [(path, ast.literal_eval(match.group().split("=", 1)[1].strip()))
             for path in _version_scope()
             for match in VERSION_ASSIGNMENT.finditer(path.read_text())]
    assert found == [(VERSION_SOURCE, _stated_version())]


def test_the_stated_version_appears_in_no_other_file():
    found = [path for path in _version_scope() if _stated_version() in path.read_text()]
    assert found == [VERSION_SOURCE]


def test_the_two_modules_report_the_stated_version_from_a_checkout():
    result = subprocess.run([sys.executable, "-c", VERSION_PROBE], cwd=PRODUCT_ROOT,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [_stated_version()] * 2
