"""README and docs ↔ `lib/packages.py` sync trap.

The docs carry three hand-written per-distribution package lists — the
Python one in README.md, the LV2 and `lv2info` ones in
docs/dolby-to-pipewire.md — and the scripts print the same facts from
`lib/packages.py` at the moment a dependency turns up missing. The docs themselves promise they agree — "You shouldn't need
these lists on a run that fails. The converter prints whichever line matches
your `/etc/os-release`" — and nothing checked it.

Drift here is not a documentation nit. `.claude/rules/claims.md` records that a
*fabricated package-name expansion* is what prompted `lib/packages.py`, and the
pass that added these families found two live errors in these very lists: an
Alpine row naming `py3-rich-argparse`, which does not exist, so `apk add`
failed the whole transaction and left the reader with none of the packages it
did name. A reader who pastes a README line and a reader who pastes what the
tool printed have to end up in the same place.

Like `tests/test_docs_cli_sync.py`, this locks names, order and labels — not
the prose around them. A row's caveat prose is deliberately not compared;
what is compared is the command in the row's fenced block.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lib import packages

_REPO = Path(__file__).resolve().parent.parent
# One text, since each lead-in below is unique across the two files.
README = "\n\n".join(
    (_REPO / name).read_text(encoding="utf-8")
    for name in ("README.md", "docs/dolby-to-pipewire.md"))

# Each mirrored list, as (the lead-in that precedes it, the keys
# the scripts would ask `install_command` for). Keyed on the text immediately
# above the bullets rather than a line number, so the check survives edits
# elsewhere in the docs.
LISTS = (
    ("Install commands for your distro", packages.PYTHON_KEYS),
    ("Install the **LV2 builds**", (packages.LSP_LV2, packages.CALF_LV2)),
    ("Add your distribution's `lv2info`", (packages.LV2INFO,)),
)

# The plugins the README's list adds, only where installing the distribution's
# own easyeffects doesn't bring them in. Read from what each installs by
# default in a container on 2026-12-24 (Gentoo: its ebuild; FreeBSD: its port).
_NOT_WITH_EASYEFFECTS = {
    packages.DEBIAN: (packages.CALF_LV2,),
    packages.ARCH: (packages.LSP_LV2, packages.CALF_LV2),
    packages.ALPINE: (packages.LSP_LV2, packages.CALF_LV2),
    packages.GENTOO: (packages.LSP_LV2, packages.CALF_LV2),
}


def _keys(keys, fam: str):
    """The keys one row's command covers."""
    if keys is packages.PYTHON_KEYS:
        return (*keys, *_NOT_WITH_EASYEFFECTS.get(fam, ()))
    return keys


_BULLET = re.compile(r"^- \*\*(?P<label>[^*]+):\*\*", re.M)
# Each row carries its command in a fenced block, which GitHub renders with
# a copy button. An inline command reads here as a row with none.
_FENCE = re.compile(r"^[ \t]*```[^\n]*\n(?P<body>.*?)^[ \t]*```", re.M | re.S)
_FAMILY_OF_LABEL = {label: fam for fam, label in packages.LABELS.items()}


def _normalize_freebsd_python_names(command: str) -> str:
    """Compare the interpreter-specific tag without pinning the docs to it.

    The README uses ``py3XX-`` so it stays usable when the system Python moves;
    the scripts print ``py313-`` (or whatever interpreter ran them). Both are
    the same row, and the package suffix still has to match exactly.
    """
    return re.sub(r"\bpy(?:\d{3}|3XX)-", "pyXXX-", command)


# What makes a fenced line a *command*: the whole invocation prefix, derived
# from the module's own so a new family cannot be added on one side only.
_VERBS = tuple(f"{v} " for v in packages._INSTALL.values() if v) + (
    "nix-shell -p ",)


def _rows(lead_in: str) -> list[tuple[str, str]]:
    """The `(label, command)` of each bullet under `lead_in`.

    The first fenced line that begins with a package-manager verb, because
    a row's caveat may carry code too (`media-plugins/calf` needs `USE=lv2`)
    and the command is what this trap is about. An empty string
    means the row names no command at all, which is a real answer — NixOS has
    no install verb for the LV2 plugins.
    """
    start = README.index(lead_in)
    block = README[start:]
    # Stop at the blank line that ends the bullet list.
    end = block.index("\n\n", block.index("\n- "))
    block = block[:end]
    bullets = list(_BULLET.finditer(block))
    rows = []
    for m, nxt in zip(bullets, bullets[1:] + [None]):
        item = block[m.end():nxt.start() if nxt else len(block)]
        lines = [line.strip() for f in _FENCE.finditer(item)
                 for line in f.group("body").splitlines()]
        command = next((c for c in lines if c.startswith(_VERBS)), "")
        rows.append((m.group("label"), command))
    return rows


@pytest.mark.parametrize("lead_in,keys", LISTS, ids=lambda v: str(v)[:24])
def test_readme_lists_every_family_in_the_module_order(lead_in, keys):
    """A family the module can place but the README omits is a reader who is
    told to consult a table that does not mention them.

    Order too, and against `FAMILIES` rather than alphabetically: the module's
    own comment says the tuple is "ordered as the install docs list them",
    which is only a useful thing to say while it is true.
    """
    labels = [label for label, _ in _rows(lead_in)]
    assert labels == [packages.LABELS[f] for f in packages.FAMILIES], (
        f"the list under {lead_in!r} does not mirror packages.FAMILIES"
    )


@pytest.mark.parametrize("lead_in,keys", LISTS, ids=lambda v: str(v)[:24])
def test_readme_commands_are_the_ones_the_scripts_print(lead_in, keys):
    """The claim the README makes about itself, checked.

    A mismatch means two answers to one question, and no way for a reader to
    tell which of them their machine will act on.
    """
    for label, command in _rows(lead_in):
        fam = _FAMILY_OF_LABEL[label]
        expected = packages.install_command(_keys(keys, fam), fam)
        if fam == packages.FREEBSD:
            command = _normalize_freebsd_python_names(command)
            expected = _normalize_freebsd_python_names(expected)
        assert command == expected, (
            f"{label}: README says {command!r}, the scripts print "
            f"{expected!r}"
        )


def test_a_row_without_a_command_is_one_the_module_has_none_for():
    """The other direction of the same trap.

    NixOS's LV2 row is prose because `install_command` genuinely returns "" —
    a nix-shell cannot reach the PipeWire daemon. That is the only reason a
    bullet may carry no command, and without this a row whose command was
    accidentally deleted would read as the same deliberate case.
    """
    for lead_in, keys in LISTS:
        for label, command in _rows(lead_in):
            fam = _FAMILY_OF_LABEL[label]
            if not packages.install_command(_keys(keys, fam), fam):
                assert not command, (
                    f"{label} names a command under {lead_in!r} that the "
                    "module does not have"
                )


def test_every_label_in_the_readme_is_a_module_label():
    """Labels are the join key both traps above use, so a README that spells
    one differently ("Debian / Ubuntu / …") silently drops that row from the
    comparison rather than failing it. This is what stops that."""
    for lead_in, _keys in LISTS:
        for label, _command in _rows(lead_in):
            assert label in _FAMILY_OF_LABEL, (
                f"{label!r} matches no packages.LABELS entry"
            )
