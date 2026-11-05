"""What the end-to-end tests of the installed `ka-telemetry` command share.

Every test here drives the command from the scratch virtualenv the `installed` fixture builds
(`conftest.py`), never the checkout, and gives each child process its own `HOME`, so nothing a
test starts can read or write the real home directory.
"""

from __future__ import annotations

import difflib
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from conftest import InstalledProduct

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
BASELINES = PRODUCT_ROOT / "tests" / "baselines"
MANIFEST = "manifest.json"
README_BASELINE = "readme_base"
DATA_SET = PRODUCT_ROOT / "tests" / "stream_parity"
STARTUP_SECONDS = 30


class BaselineMissing(AssertionError):
    """A held baseline that cannot be read: its manifest, its entry in the manifest, or a file the
    entry lists is missing, unreadable or changed."""


def _verified_baseline(name: str, root: Path) -> dict[str, bytes]:
    """The bytes of every file baseline `name` lists in `root`'s manifest, by path relative to the
    baseline, once the entry and each file's sha256 have been checked. A comparison that cannot run
    proves nothing about what it was meant to protect, so anything amiss fails by name; it never
    skips and never asks git."""
    manifest_path = root / MANIFEST
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as reason:
        raise BaselineMissing(
            f"held baseline {name!r}: its manifest {manifest_path} cannot be read: {reason}"
        ) from reason
    entry = manifest.get(name) if isinstance(manifest, dict) else None
    listed = entry.get("files") if isinstance(entry, dict) else None
    if not isinstance(listed, dict) or not listed:
        raise BaselineMissing(
            f"held baseline {name!r}: the manifest has no entry listing files for it"
        )
    contents: dict[str, bytes] = {}
    for relative, digest in listed.items():
        try:
            content = (root / name / relative).read_bytes()
        except OSError as reason:
            raise BaselineMissing(
                f"held baseline {name!r}: {relative} cannot be read: {reason}"
            ) from reason
        if hashlib.sha256(content).hexdigest() != digest:
            raise BaselineMissing(
                f"held baseline {name!r}: {relative} does not match its recorded sha256"
            )
        contents[relative] = content
    return contents


def held_baseline(name: str, scratch: Path, root: Path = BASELINES) -> Path:
    """Baseline `name` as the manifest lists it, copied into `scratch` (which the caller makes), and
    `scratch` itself: the directory to put on `PYTHONPATH` for a package, or the one holding the
    file for a single program.

    The copy is the only thing a test runs. A held program is never run in place, because loading a
    module writes bytecode beside its source and the checkout must stay as it was."""
    for relative, content in _verified_baseline(name, root).items():
        target = scratch / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return scratch


def base_readme(root: Path = BASELINES) -> str:
    """The README the `readme_base` baseline holds, under the same check as `held_baseline` and
    read in place."""
    contents = _verified_baseline(README_BASELINE, root)
    if "README.md" not in contents:
        raise BaselineMissing(f"held baseline {README_BASELINE!r}: it lists no README.md")
    return contents["README.md"].decode("utf-8")


def child_env(home: Path) -> dict[str, str]:
    """The environment of a child process: this one's, with `HOME` replaced."""
    return {**os.environ, "HOME": str(home)}


def run(
    installed: InstalledProduct, *arguments: str, home: Path, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """One `ka-telemetry` invocation to completion, under its own `HOME`."""
    return subprocess.run(
        [str(installed.command), *arguments],
        capture_output=True,
        text=True,
        check=False,
        env=child_env(home),
        cwd=cwd,
    )


def api_request_body(session_id: str, cost: float) -> dict:
    """The smallest OTLP/JSON logs body the reader counts as one request: an `api_request`."""

    def attribute(key: str, value: dict) -> dict:
        return {"key": key, "value": value}

    return {
        "resourceLogs": [
            {
                "resource": {"attributes": []},
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "attributes": [
                                    attribute("session.id", {"stringValue": session_id}),
                                    attribute("event.name", {"stringValue": "api_request"}),
                                    attribute("model", {"stringValue": "claude-model"}),
                                    attribute("input_tokens", {"intValue": 3}),
                                    attribute("output_tokens", {"intValue": 4}),
                                    attribute("cache_read_tokens", {"intValue": 5}),
                                    attribute("cache_creation_tokens", {"intValue": 6}),
                                    attribute("cost_usd", {"doubleValue": cost}),
                                    attribute("duration_ms", {"intValue": 7}),
                                    attribute("query_source", {"stringValue": "sdk"}),
                                ]
                            }
                        ]
                    }
                ],
            }
        ]
    }


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Receiver:
    """The installed `ka-telemetry receive`, running as a child process until the block ends.

    With `publish=True` (the default) it is started on port 0 with `--publish-endpoint`, and the
    port is read back from the file it writes — the one way a person learns which port the system
    chose. With `publish=False` it is started on `port` with no endpoint file, and is ready once
    that port accepts a connection.
    """

    def __init__(
        self,
        installed: InstalledProduct,
        home: Path,
        *arguments: str,
        scratch: Path,
        publish: bool = True,
        port: int = 0,
    ) -> None:
        self._installed = installed
        self._home = home
        self._arguments = arguments
        self._publish = publish
        self.endpoint_file = scratch / "endpoint.txt"
        self.port = port
        self.process: subprocess.Popen[str] | None = None
        self.stdout = ""
        self.stderr = ""

    def __enter__(self) -> Receiver:
        # A receiver started earlier with the same scratch directory left its endpoint behind.
        self.endpoint_file.unlink(missing_ok=True)
        flags = ["--publish-endpoint", str(self.endpoint_file)] if self._publish else []
        self.process = subprocess.Popen(
            [
                str(self._installed.command), "receive", "--port", str(self.port),
                *flags, *self._arguments,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=child_env(self._home),
        )
        self._wait_until_listening()
        return self

    def __exit__(self, *exc_info) -> None:
        assert self.process is not None
        self.process.terminate()
        try:
            self.stdout, self.stderr = self.process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.stdout, self.stderr = self.process.communicate()

    def _wait_until_listening(self) -> None:
        assert self.process is not None
        deadline = time.monotonic() + STARTUP_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                _, stderr = self.process.communicate()
                raise AssertionError(f"the receiver exited at start: {stderr}")
            if self._publish:
                text = self.endpoint_file.read_text() if self.endpoint_file.exists() else ""
                if text.endswith("\n"):
                    self.port = int(text.rsplit(":", 1)[1])
                    return
            elif self._accepts_connections():
                return
            time.sleep(0.05)
        raise AssertionError("the receiver never started listening")

    def _accepts_connections(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                return True
        except OSError:
            return False

    def post(self, signal: str, body: dict) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(
                "POST", f"/v1/{signal}", json.dumps(body), {"Content-Type": "application/json"}
            )
            return connection.getresponse().status
        finally:
            connection.close()


def diff(expected: str, actual: str) -> str:
    """A unified diff that shows every changed character of every changed line — enough to expose
    a cost that differs in the sixth decimal."""
    return "".join(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile="stored oracle",
            tofile="installed command",
            n=0,
        )
    )


# ── `runs` and `steps` output as it was before the coverage statement ──────────

NO_COST_LINE = (
    "This report carries no cost, because ka-telemetry never computes a cost from tokens."
)
# The coverage members `runs --json` carries on every input. Before the statement it carried
# `unreadable_reasons`, `unreadable_directories` and `unreadable_lines` only when something was
# left out, so those three are taken out when empty or zero, and the four the statement adds are
# taken out whatever they hold.
_RUNS_ADDED_MEMBER_LINE = re.compile(
    r'^    "(?:files_read|records_read|listing_file)": .*\n'
    r'|^    "(?:unreadable_reasons|unreadable_directories)": \[\],?\n'
    r'|^    "unreadable_lines": 0,?\n'
    r'|^    "files_not_read": \[(?:\]|\n(?:      .*\n)+    \]),?\n',
    re.MULTILINE,
)
_NOTE_LINE = re.compile(rf"^(?:{re.escape(NO_COST_LINE)}|Run `ka-telemetry agents .*)$")


def without_runs_statement(text: str) -> str:
    """`runs` output with the coverage statement taken out and nothing else changed: the text
    form's lines under the last note line, or the JSON form's coverage members that were not
    there before, with the comma the last of them put on the line before it."""
    if text.startswith("{"):
        removed = _RUNS_ADDED_MEMBER_LINE.sub("", text)
        return re.sub(r',(\n  \},\n  "rows")', r"\1", removed)
    return _without_statement_lines(text)


def _without_statement_lines(text: str) -> str:
    """`text` up to and including its last note line (the no-cost line or a pointer line)."""
    lines = text.splitlines(keepends=True)
    notes = [n for n, line in enumerate(lines) if _NOTE_LINE.match(line.rstrip("\n"))]
    return "".join(lines[: notes[-1] + 1]) if notes else text


_STEPS_UNREADABLE_COUNTS = (
    "unreadable_lines",
    "unreadable_journal_lines",
    "unreadable_meta_files",
    "unreadable_agent_transcripts",
    "unreadable_journal_files",
)


def without_steps_statement(text: str) -> str:
    """`steps` output with the coverage statement taken out and nothing else changed: the text
    form's lines under the last note line, or the JSON form's members that were not there before.
    Before the statement a run's unreadable counts were there only when above zero and the top
    level carried `unreadable_directories` only when a place failed."""
    if not text.startswith("{"):
        return _without_statement_lines(text)
    document = json.loads(text)
    for run in document["runs"]:
        counted = run["coverage"]
        for member in ("files_read", "records_read", "files_not_read"):
            del counted[member]
        for member in _STEPS_UNREADABLE_COUNTS:
            if counted[member] == 0:
                del counted[member]
    del document["coverage"]
    if not document["unreadable_directories"]:
        del document["unreadable_directories"]
    return json.dumps(document, indent=2) + "\n"
