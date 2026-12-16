"""The provider item and its neighbouring entries in the README."""

from __future__ import annotations

from e2e.test_documented_examples import sections, readme_section, OTHER_PROVIDERS_HEADING
from e2e.support import base_readme


def test_other_providers_replaces_only_the_joint_codex_and_gemini_item() -> None:
    before = sections(base_readme())[OTHER_PROVIDERS_HEADING].splitlines()
    after = readme_section(OTHER_PROVIDERS_HEADING).splitlines()
    (joint,) = [line for line in before if line.startswith("- Codex and Gemini:")]
    at = before.index(joint)
    assert after[:at] + after[at + 2 :] == before[:at] + before[at + 1 :]
    codex, gemini = after[at : at + 2]
    assert codex.startswith("- Codex:")
    assert "ka-telemetry context TRANSCRIPT --format codex" in codex
    assert "latest measured request input" in codex
    assert "input count of the latest accepted usage record" in codex
    assert "A recorded input of zero is zero" in codex
    assert "measurement is unavailable, even if an earlier record carried one" in codex
    assert "does not detect the format from the path or contents" in codex
    assert "No ka-telemetry command uses this reader" not in codex
    assert gemini.startswith("- Gemini:") and "has no reader" in gemini

