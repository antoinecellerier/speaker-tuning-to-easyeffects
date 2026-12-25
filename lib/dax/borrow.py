"""Another model's DAX3 tuning: what a run says when this laptop has none.

A vendor can ship a tuning for one variant of a laptop and none for another
with the same body and speakers (issue #179). Nothing in the files says two
models share speakers, only that they share an audio chip, so a run never
picks another model's tuning. It lists the ones for the same chip behind the
conditions that make one worth trying (`steps`), and says so when the XML the
reader passed is named for other hardware (`mismatch`).

HDA only. A SoundWire machine's way to a near match is `--best-guess`.
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from lib import doctor, invocation
from lib.dax import discover
from lib.hardware import codecs

# A filename's codec device id and subsystem. Not an Intel Mac's PCI_DEV_,
# which is the audio controller's, nor a subsystem that isn't hex, such as
# Lenovo's IDEA4002: neither can be held against a codec's IDs.
_HDA_IDS_RE = re.compile(r"(?<!PCI_)DEV_([0-9A-F]{4})_SUBSYS_([0-9A-F]{8})")

# Past this many, a list is an invitation to guess. Framework's package holds
# 2 for one chip; Lenovo's largest holds hundreds.
_MOST_LISTED = 8


def _ids(name: str) -> tuple[str, str] | None:
    found = _HDA_IDS_RE.search(name.upper())
    return (found[1], found[2]) if found else None


def _own_ids() -> list[tuple[str, str]]:
    """This machine's (codec device id, subsystem) pairs a tuning could be
    named by; none on a SoundWire machine."""
    if codecs.get_soundwire_ids():
        return []
    return [(vendor.upper()[-4:], subsys.upper()) for vendor, subsys
            in codecs.get_hda_codec_ids_without_display()]


def _spelled(subsys: str) -> str:
    return f"{subsys[:4]}:{subsys[4:]}"


def this_laptop() -> str:
    """This machine's codec subsystem IDs, as `--speaker-info` users quote
    them: ``F111:000B``."""
    return ", ".join(dict.fromkeys(_spelled(s) for _dev, s in _own_ids()))


def _tunes_speakers(xml: Path) -> bool:
    try:
        root = ET.parse(xml).getroot()
    except (ET.ParseError, OSError):
        return False
    return any(e.get("type") == "internal_speaker"
               for e in root.iter("endpoint"))


def _candidates(dirs: list[Path]) -> dict[str, Path]:
    """Subsystem → speaker tuning, for each other model in *dirs* with this
    machine's codec and vendor. A model with several files keeps the one of
    the highest tuning version."""
    wanted = {(dev, subsys[:4]) for dev, subsys in _own_ids()}
    by_model: dict[str, list[Path]] = {}
    for folder in dirs:
        for xml in discover.xmls_directly_under(folder):
            ids = _ids(xml.name)
            if (ids and (ids[0], ids[1][:4]) in wanted
                    and _tunes_speakers(xml)):
                by_model.setdefault(ids[1], []).append(xml)
    return {subsys: discover._rank_by_tuning_version(xmls)[0][0]
            for subsys, xmls in sorted(by_model.items())}


def _command(download: Path | None) -> str:
    """This run's command line with PATH_TO_XML in place of what it was given
    to read: *download*, or a ``--windows`` folder, which an XML can't be
    passed beside. The path goes first, where no flag taking an optional
    value can claim it."""
    stem = invocation.typed().stem
    if stem not in {Path(s).stem for s in invocation.ENTRY_SCRIPTS}:
        # tools/fetch_driver: a converter takes the XML, not this script.
        return "python3 dolby_to_easyeffects.py PATH_TO_XML"
    argv = invocation.command()
    flags = len(argv) - len(sys.argv) + 1
    kept, rest = [], iter(argv[flags:])
    for word in rest:
        flag, equals, _value = word.partition("=")
        # argparse takes any unambiguous start of a flag.
        if len(flag) > 2 and "--windows".startswith(flag):
            if not equals:
                next(rest, None)
        elif download is None or Path(word) != download:
            kept.append(word)
    return " ".join([*map(doctor.shell_word, argv[:flags]), "PATH_TO_XML",
                     *map(doctor.shell_word, kept)])


def steps(dirs: list[Path], where: Path,
          download: Path | None = None) -> tuple[tuple[str, str], ...]:
    """What to print under "no tuning here is this laptop's", as the
    ``(style, text)`` lines `console.run_guarded` takes; none when *dirs*,
    all below *where*, hold no other model's tuning for the same chip.

    The conditions come before the list, and the command names no file, so
    that nobody runs the first one listed to see what happens. *download* is
    the file the run was given, if it was."""
    found = _candidates(dirs)
    if not found:
        return ()
    lines = [
        ("warn", "Don't use another model's tuning unless you know both of "
                 "these:"),
        ("warn", "  - your manufacturer ships no tuning for your exact "
                 "model"),
        ("warn", "  - the other model has the same body and the same "
                 "speakers"),
        ("", "A tuning corrects one set of speakers, and can sound wrong on "
             "others."),
        ("", "Having the same audio chip doesn't show that the speakers "
             "match."),
        ("", ""),
    ]
    if len(found) > _MOST_LISTED:
        lines += [
            ("", f"{len(found)} tunings here are for other models, or other "
                 "versions of yours, with"),
            ("", "the same audio chip. They are in"),
            ("", "  " + doctor.shell_word(where)),
            ("", 'The "Using another model\'s tuning" section of '
                 "docs/getting-the-xml.md"),
            ("", "says how to find one by its audio ID (SUBSYS_ in the "
                 "filename)."),
        ]
    else:
        lines += [
            ("", "These are for other models, or other versions of yours, "
                 "with the same audio"),
            ("", "chip. The files give only an audio ID, the \"Codec "
                 "subsystem\" that"),
            ("", "--speaker-info prints when run on that laptop:"),
            *(("", f"  {_spelled(subsys)}  {doctor.shell_word(xml)}")
              for subsys, xml in found.items()),
        ]
    return (*lines, ("", ""),
            ("", "If you know both, pass that model's file:"),
            ("", f"  {_command(download)}"))


def mismatch(xml: Path) -> tuple[str, str, bool] | None:
    """*xml*'s hardware and this laptop's, as a message names them, and
    whether the audio chip differs too; None when they match, or when either
    can't be read."""
    ids, own = _ids(Path(xml).name), _own_ids()
    if ids is None or not own or ids in own:
        return None
    if ids[0] not in {dev for dev, _subsys in own}:
        # Both tokens: the subsystem alone can be the same (issue #33).
        return (f"DEV_{ids[0]}, SUBSYS_{ids[1]}",
                ", ".join(f"DEV_{d}, SUBSYS_{s}" for d, s in own), True)
    return _spelled(ids[1]), this_laptop(), False
