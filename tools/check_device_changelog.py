#!/usr/bin/env python3
"""Check that a device report's changelog edit landed under ``## Unreleased``.

Compares the working tree's CHANGELOG.md with the one at HEAD. Run by
.github/workflows/device-confirmed.yml, first by Claude on its own edit and
then as the gate that decides whether the pull request opens. Right after a
release cut the newest "Mark additional tested devices" bullet sits in a
released section, so an entry appended to the first one found rewrites
release notes that already shipped.

    python3 tools/check_device_changelog.py new 196
    python3 tools/check_device_changelog.py existing 196

``new`` wants the device appended to that bullet under Unreleased, with every
other entry there kept and nothing changed outside the section. ``existing`` wants the file untouched, because
a second report for a listed device gets no entry.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNRELEASED = "## Unreleased"
DEVICES_BULLET = "- Mark additional tested devices:"
ADDED = "### Added"


def _sections(text: str) -> list[tuple[str, str]]:
    """Split into (``## `` heading, body) pairs; the preamble's heading is ''."""
    parts = re.split(r"^(## .*)$", text, flags=re.MULTILINE)
    return [("", parts[0]), *zip(parts[1::2], parts[2::2])]


def _unreleased(text: str) -> tuple[list[str], list[str]]:
    """Split Unreleased into its tested-devices bullets, unwrapped, and the
    other non-blank lines."""
    body = "".join(b for heading, b in _sections(text) if heading == UNRELEASED)
    devices, rest = [], []
    # A bullet runs until the next flush-left line, a heading or another bullet.
    for block in re.split(r"^(?=\S)", body, flags=re.MULTILINE):
        if block.startswith(DEVICES_BULLET):
            devices.append(" ".join(block.split()))
        else:
            rest += [line for line in block.splitlines() if line.strip()]
    return devices, rest


def _unreleased_problems(base: str, edited: str, issue: int) -> list[str]:
    """What is wrong inside Unreleased, where only the device may be added."""
    old_devices, old_rest = _unreleased(base)
    new_devices, new_rest = _unreleased(edited)
    found = []
    if ADDED not in old_rest and ADDED in new_rest:
        new_rest.remove(ADDED)
    if new_rest != old_rest:
        found.append(f"another entry under '{UNRELEASED}' was changed, added "
                     "or removed: restore them all")
    if old_devices and not (
            len(new_devices) == len(old_devices)
            and all(new == old or new.startswith(old.removesuffix(".") + ",")
                    for old, new in zip(old_devices, new_devices))):
        found.append(f"the '{DEVICES_BULLET}' bullet lost or changed a device: "
                     "keep its text, turn its closing '.' into ',' and append")
    link = f"[#{issue}]("
    if "".join(new_devices).count(link) <= "".join(old_devices).count(link):
        found.append(f"no new [#{issue}](…) link in a '{DEVICES_BULLET}' bullet "
                     f"under '{UNRELEASED}': add the device there")
    return found


def problems(base: str, edited: str, row: str, issue: int) -> list[str]:
    """What is wrong with the edit from ``base`` to ``edited``; [] if nothing."""
    if row == "existing":
        return [] if edited == base else [
            "CHANGELOG.md changed, but a device already in the README table "
            "gets no entry: undo the edit"]
    before, after = _sections(base), _sections(edited)
    if [heading for heading, _ in before] != [heading for heading, _ in after]:
        return ["a '## ' heading was added, removed or changed: restore them all"]
    found = [f"text changed outside '{UNRELEASED}', in "
             f"'{heading or 'the text above the first heading'}': restore it"
             for (heading, old), (_, new) in zip(before, after)
             if heading != UNRELEASED and old != new]
    return found + _unreleased_problems(base, edited, issue)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("row", choices=("new", "existing"),
                        help="whether the README row is new or was already there")
    parser.add_argument("issue", type=int, help="the device report's issue number")
    args = parser.parse_args(argv)

    base = subprocess.run(["git", "show", "HEAD:CHANGELOG.md"], cwd=ROOT,
                          check=True, capture_output=True, encoding="utf-8").stdout
    edited = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = problems(base, edited, args.row, args.issue)
    for problem in found:
        print(f"error: {problem}", file=sys.stderr)
    if not found:
        print("CHANGELOG.md: ok")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
