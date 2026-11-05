"""A held baseline is read through its manifest, and one that cannot be read fails by name.

`held_baseline` hands a test a copy of a baseline the product holds in `tests/baselines/`, and
`base_readme` hands it the README the baseline holds. Both check the manifest's entry and every
file it lists before they read a byte, and both raise `BaselineMissing` naming the baseline (and
the file, where there is one) when anything is missing, unreadable or changed. Neither skips.

Every test but the last builds its own baselines root in `tmp_path` and hands it in; the last
reads the baselines the product holds.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from e2e.support import BASELINES, BaselineMissing, base_readme, held_baseline

HELD_NAMES = (
    "check_base",
    "steps_base",
    "copy_commit_reader",
    "copy_commit_receiver",
    "readme_base",
)
PACKAGE = {
    "ka_telemetry/__init__.py": b'"""A package."""\n',
    "ka_telemetry/helper.py": b"VALUE = 2\n",
}


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def write_manifest(root: Path, manifest: object) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def make_root(tmp_path: Path, files: dict[str, bytes], name: str = "pkg") -> Path:
    """A baselines root holding `name`: every file of `files` on disk and in the manifest."""
    root = tmp_path / "baselines"
    for relative, content in files.items():
        path = root / name / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    write_manifest(root, {name: {"files": {r: digest(c) for r, c in files.items()}}})
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    found = sorted(path for path in root.rglob("*") if path.is_file())
    return {str(path.relative_to(root)): path.read_bytes() for path in found}


def test_a_baseline_with_a_listed_file_absent_fails_naming_the_baseline_and_the_file(tmp_path):
    root = make_root(tmp_path, PACKAGE)
    (root / "pkg" / "ka_telemetry" / "helper.py").unlink()

    with pytest.raises(BaselineMissing) as failure:
        held_baseline("pkg", tmp_path / "scratch", root=root)

    assert "pkg" in str(failure.value) and "ka_telemetry/helper.py" in str(failure.value)


def test_a_held_file_whose_bytes_differ_from_its_recorded_digest_fails_naming_it(tmp_path):
    root = make_root(tmp_path, PACKAGE)
    (root / "pkg" / "ka_telemetry" / "helper.py").write_bytes(b"VALUE = 3\n")

    with pytest.raises(BaselineMissing) as failure:
        held_baseline("pkg", tmp_path / "scratch", root=root)

    assert "pkg" in str(failure.value) and "ka_telemetry/helper.py" in str(failure.value)


@pytest.mark.parametrize("case", ["no manifest", "no entry for the name"])
def test_a_root_with_no_manifest_or_no_entry_for_the_name_fails_naming_the_baseline(
    tmp_path, case
):
    root = tmp_path / "baselines"
    root.mkdir()
    if case == "no entry for the name":
        write_manifest(root, {"another": {"files": {}}})

    with pytest.raises(BaselineMissing) as failure:
        held_baseline("pkg", tmp_path / "scratch", root=root)

    assert "pkg" in str(failure.value)


def test_a_manifest_entry_that_lists_no_file_fails_naming_the_baseline(tmp_path):
    # A baseline with nothing in it would hand a comparison an empty package, which proves
    # nothing; it is a baseline that cannot be read.
    root = tmp_path / "baselines"
    write_manifest(root, {"pkg": {"files": {}}})

    with pytest.raises(BaselineMissing) as failure:
        held_baseline("pkg", tmp_path / "scratch", root=root)

    assert "pkg" in str(failure.value)


def test_a_readme_baseline_that_holds_no_readme_fails_naming_the_baseline(tmp_path):
    root = make_root(tmp_path, {"NOTES.md": b"# Notes\n"}, name="readme_base")

    with pytest.raises(BaselineMissing) as failure:
        base_readme(root=root)

    assert "readme_base" in str(failure.value) and "README.md" in str(failure.value)


def test_a_manifest_that_is_not_valid_json_fails_naming_the_baseline(tmp_path):
    root = tmp_path / "baselines"
    root.mkdir()
    (root / "manifest.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(BaselineMissing) as failure:
        held_baseline("pkg", tmp_path / "scratch", root=root)

    assert "pkg" in str(failure.value)


def test_a_complete_baseline_is_copied_whole_into_the_scratch_directory(tmp_path):
    root = make_root(tmp_path, PACKAGE)
    held_before = snapshot(root)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    returned = held_baseline("pkg", scratch, root=root)

    assert returned == scratch
    assert snapshot(scratch) == PACKAGE
    assert snapshot(root) == held_before


def test_a_readme_whose_bytes_differ_from_its_recorded_digest_fails_naming_it(tmp_path):
    root = make_root(tmp_path, {"README.md": b"# A title\n"}, name="readme_base")
    (root / "readme_base" / "README.md").write_bytes(b"# Another title\n")

    with pytest.raises(BaselineMissing) as failure:
        base_readme(root=root)

    assert "readme_base" in str(failure.value) and "README.md" in str(failure.value)


def test_every_baseline_in_the_committed_manifest_is_complete_and_matches_its_digests(tmp_path):
    manifest = json.loads((BASELINES / "manifest.json").read_text(encoding="utf-8"))
    assert set(HELD_NAMES) <= set(manifest)

    for name in HELD_NAMES:
        scratch = tmp_path / name
        scratch.mkdir()
        held_baseline(name, scratch)
        assert snapshot(scratch), name

    assert base_readme().startswith("# ")
