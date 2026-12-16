"""The provider item and its neighbouring entries in the README."""

from __future__ import annotations

from e2e.test_documented_examples import sections, readme_section, OTHER_PROVIDERS_HEADING
from e2e.support import base_readme

CODEX_LINES = (
    (
        "- Codex: Run `ka-telemetry context TRANSCRIPT --format codex`, replacing "
        "`TRANSCRIPT` with the path to your Codex transcript. Add `--json` for JSON instead "
        "of text."
    ),
    (
        "  - The command reports the latest measured request input. It also states whether "
        "the transcript was read, how many records were read and how many lines were "
        "unreadable."
    ),
    (
        "  - The latest measured request input is the input count of the latest accepted "
        "usage record, exactly as Codex wrote it. Nothing is added to it: not cached input, "
        "not output, and not the input of an earlier record. It is not a running total, and a"
        " later record can give a smaller number than an earlier one."
    ),
    (
        "  - When the latest accepted usage record carries no usable input count, the "
        "measurement is unavailable, even if an earlier record carried one. It is also "
        "unavailable when no usage was accepted or the transcript could not be read. The "
        "report explains why."
    ),
    (
        "  - A recorded input of zero is zero. An unreadable line, such as a half-written "
        "last line, leaves the latest accepted usage record in place."
    ),
    (
        "  - This measures a request Codex already recorded. It does not give a live token "
        "count or a context-window percentage."
    ),
    (
        "  - Omitting `--format` selects Claude Code. The command does not detect the format "
        "from the path or contents."
    ),
    (
        "  - The library also reads Codex usage from transcript lines supplied by the caller."
        " It keeps accepted usage records in order, including repeats, and leaves out Codex's"
        " running totals. A missing count stays unknown, and each unreadable line is counted."
    ),
)


def codex_lines() -> list[str]:
    lines = readme_section(OTHER_PROVIDERS_HEADING).splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("- Codex:"))
    end = next(i for i, line in enumerate(lines) if line.startswith("- Gemini:"))
    return lines[start:end]


def test_other_providers_replaces_only_the_joint_codex_and_gemini_item():
    before = sections(base_readme())[OTHER_PROVIDERS_HEADING].splitlines()
    after = readme_section(OTHER_PROVIDERS_HEADING).splitlines()
    (joint,) = [line for line in before if line.startswith("- Codex and Gemini:")]
    at = before.index(joint)
    gemini_at = next(i for i, line in enumerate(after) if line.startswith("- Gemini:"))
    assert after[:at] == before[:at]
    assert after[gemini_at + 1 :] == before[at + 1 :]
    assert after[at:gemini_at] == list(CODEX_LINES)
    codex = "\n".join(codex_lines())
    assert "ka-telemetry context TRANSCRIPT --format codex" in codex
    assert "latest measured request input" in codex
    assert "input count of the latest accepted usage record" in codex
    assert "A recorded input of zero is zero" in codex
    assert "measurement is unavailable, even if an earlier record carried one" in codex
    assert "does not detect the format from the path or contents" in codex
    assert "No ka-telemetry command uses this reader" not in codex
    assert after[gemini_at] == (
        "- Gemini: ka-telemetry has no reader for it, so it reports nothing Gemini uses."
    )


def test_codex_item_keeps_every_claim():
    codex = "\n".join(codex_lines())
    for claim in (
        "replacing `TRANSCRIPT` with the path to your Codex transcript",
        "Add `--json` for JSON instead of text",
        "The command reports the latest measured request input",
        "It also states whether the transcript was read",
        "how many records were read and how many lines were unreadable",
        "input count of the latest accepted usage record, exactly as Codex wrote it",
        "Nothing is added to it: not cached input, not output, "
        "and not the input of an earlier record",
        "It is not a running total, and a later record can give "
        "a smaller number than an earlier one",
        "When the latest accepted usage record carries no usable input count",
        "the measurement is unavailable, even if an earlier record carried one",
        "It is also unavailable when no usage was accepted or the transcript could not be read",
        "The report explains why",
        "A recorded input of zero is zero",
        "An unreadable line, such as a half-written last line, leaves the latest accepted usage "
        "record in place",
        "This measures a request Codex already recorded",
        "It does not give a live token count or a context-window percentage",
        "Omitting `--format` selects Claude Code",
        "The command does not detect the format from the path or contents",
        "The library also reads Codex usage from transcript lines supplied by the caller",
        "It keeps accepted usage records in order, including repeats",
        "and leaves out Codex's running totals",
        "A missing count stays unknown, and each unreadable line is counted",
    ):
        assert claim in codex, claim


def test_codex_item_adds_no_code_block():
    assert "```" not in readme_section(OTHER_PROVIDERS_HEADING)
