"""The gate on where the device-confirmed workflow puts a changelog entry.

#196's entry was appended to v2026.12's bullet, three days after that release
was cut, because the bullet it should have extended did not exist yet.
"""

from pathlib import Path

import pytest

from tools.check_device_changelog import problems

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github/workflows/device-confirmed.yml").read_text(encoding="utf-8")

RELEASED = """## v2026.12 — A Tagline

### Added

- Mark additional tested devices: Laptop A
  ([#1](https://x/issues/1)).

## v2026.11

- older thing
"""
HEAD = "# Changelog\n\n## Unreleased\n\n"
ENTRY = ("### Added\n\n- Mark additional tested devices: Laptop B\n"
         "  ([#2](https://x/issues/2)).\n\n")
JUST_CUT = HEAD + RELEASED


def _append(text: str, issue: int) -> str:
    """Extend the first tested-devices bullet, as the workflow's Claude does."""
    return text.replace(").\n", f"),\n  Laptop N\n  ([#{issue}](https://x/issues/{issue})).\n", 1)


def test_new_bullet_under_unreleased_passes():
    assert problems(JUST_CUT, HEAD + ENTRY + RELEASED, "new", 2) == []


def test_extending_the_unreleased_bullet_passes():
    base = HEAD + ENTRY + RELEASED
    assert problems(base, _append(base, 3), "new", 3) == []


def test_entry_in_a_released_section_is_refused():
    """The #196 failure: the first bullet in the file was a released one."""
    found = problems(JUST_CUT, _append(JUST_CUT, 2), "new", 2)
    assert len(found) == 2
    assert "v2026.12" in found[0]
    assert "no new [#2]" in found[1]


def test_entry_in_both_places_is_refused():
    edited = HEAD + ENTRY + _append(RELEASED, 2)
    assert len(problems(JUST_CUT, edited, "new", 2)) == 1


@pytest.mark.parametrize("edited", [
    JUST_CUT.replace("# Changelog", "# Changes"),
    JUST_CUT.replace("## v2026.11\n", "## v2026.11.1\n"),
    JUST_CUT.replace("## Unreleased\n\n", ""),
])
def test_edits_outside_the_section_are_refused(edited):
    assert problems(JUST_CUT, edited, "new", 1)


def test_missing_entry_is_refused():
    assert problems(JUST_CUT, JUST_CUT, "new", 2)


def test_a_link_from_another_entry_does_not_count():
    """An issue can already be linked from a fix's own Unreleased entry."""
    fix = "- A fix\n  ([#2](https://x/issues/2)).\n\n"
    assert problems(HEAD + fix + RELEASED, HEAD + fix + RELEASED, "new", 2)
    assert problems(JUST_CUT, HEAD + fix + RELEASED, "new", 2)


def test_existing_row_wants_no_changelog_edit():
    assert problems(JUST_CUT, JUST_CUT, "existing", 2) == []
    assert problems(JUST_CUT, HEAD + ENTRY + RELEASED, "existing", 2)


def test_workflow_runs_the_gate_before_it_commits():
    gate = 'python3 tools/check_device_changelog.py "$row" "$ISSUE"'
    assert gate in WORKFLOW
    assert WORKFLOW.index(gate) < WORKFLOW.index("git commit -m")


@pytest.mark.parametrize("row", ["new", "existing"])
def test_workflow_allows_the_check_its_prompt_asks_for(row):
    """The allowlist matches exactly, so a drifted prompt gets a denial."""
    command = (f"python3 tools/check_device_changelog.py {row} "
               "${{ github.event.issue.number }}")
    assert f"\n                 {command}\n" in WORKFLOW
    assert f'"Bash({command})"' in WORKFLOW


def test_workflow_makes_its_allowlist_a_limit():
    """Without this the action passes auto mode, which can run unlisted
    commands and edits any file in the checkout."""
    args = WORKFLOW.split("claude_args: |\n", 1)[1].split("\n\n", 1)[0]
    assert "\n            --permission-mode default\n" in args
