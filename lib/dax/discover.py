"""Find the DAX3 tuning XML that matches this machine's audio hardware.

Discovery, not parsing: *where* Dolby's tunings are (a mounted Windows
partition, an extracted DriverStore, a pile of XMLs under the working
directory) and *which* file in there belongs to this laptop.
`lib/dax/parse.py` takes over once a path is picked.

One function per question. `autoprobe_dolby_source` answers the first with no
user input, walking the mounted partitions and then the working directory;
`find_tuning_xml` answers the second, matching the `DEV_` / `MAN_` / `FUNC_` /
`SUBSYS_` tokens in a filename against `lib/hardware/codecs.py`'s reading of
the hardware, and falling back to each XML's own `<security-key>` when no
filename matches. Everything else here is a helper to those two, bar
the four names `tools/fetch_driver` reuses so it locates and chooses
XMLs exactly as the converters do: `walk_for_dolby_xml_dirs`,
`xmls_directly_under`, `dirs_for_this_machine` and
`is_dolby_tuning_filename`.

`autoprobe_all_dolby_xmls` is the union form of the first question: every
XML the same probes can see, for the corpus tier and `tools/corpus_audit.py`.

`lib/tuning_source.py` reaches a third name, `is_soundwire_xml`, and it is
the thing to know before editing: the bus is recorded nowhere inside the XML,
only in its filename, and several emitted parameters key off that answer.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

from lib import console, doctor, host, tool_env
from lib.hardware import codecs


# Dolby tuning XML filename sentinel. All three Dolby filename styles
# (``DEV_..._SUBSYS_...``, ``SOUNDWIRE_..._SUBSYS_...``, ``SDW_..._SUBSYS_...``)
# include ``SUBSYS_`` followed by exactly eight alphanumeric characters.
# Most subsystem IDs are hex (e.g. ``17AA22E6``) but Lenovo IdeaPad
# installers use the marketing tag ``IDEA`` as a text vendor prefix
# (e.g. ``IDEA4002``), so we accept ``[0-9A-Za-z]`` rather than restricting
# to hex: see issue #4 (taprobane99). Companion files with suffixes that
# share the filename pattern but do *not* hold DAX3 playback tunings are
# filtered out at the call sites:
#   ``_settings.xml`` — per-device simplified settings
#   ``_dmic.xml`` / ``_amic.xml`` — Dolby Fusion (microphone AEC) tunings
#                                   under ``fusion_ext_*`` and related dirs
DOLBY_FILENAME_RE = re.compile(r"SUBSYS_[0-9A-Za-z]{8}.*\.xml$", re.IGNORECASE)

# Filename-suffix exclusions applied at probe candidate sites. All lowercase;
# compare against ``name.lower().endswith(...)``.
_NON_DAX3_FILENAME_SUFFIXES = ("_settings.xml", "_dmic.xml", "_amic.xml")


def is_dolby_tuning_filename(name: str) -> bool:
    """True if *name* is a DAX3 playback tuning, not a same-shaped companion.

    The single definition of "a corpus XML". The probes below,
    ``tests/corpus/`` and ``tools/corpus_audit.py`` all route through it, so
    what the converter accepts and what the cross-device sweep counts cannot
    drift apart. A separate filename-prefix check (``DEV_``/``SOUNDWIRE``/
    ``SDW``) would skip the ``HDAUDIO_``/``INTELAUDIO_``/``PCI_``/``AUCD_``
    DriverStore spellings of the same tunings, and count the
    ``_dmic``/``_amic`` microphone files as speaker ones.
    ``tests/test_corpus_audit.py::test_is_dax3_xml_name_filter`` traps it for
    all four spellings and both companions.
    """
    if name.lower().endswith(_NON_DAX3_FILENAME_SUFFIXES):
        return False
    return bool(DOLBY_FILENAME_RE.search(name))


# DriverStore wrapper directories. Windows renames each installed package's
# payload directory to ``<inf-stem>.inf_<arch>_<hash>``, so Dolby's DAX3
# extension packages land as ``dax3_ext_rtk.inf_amd64_<hash>`` and similar,
# with the tuning XMLs one level inside. Extractions that never went through
# Setup (``innoextract`` output, hand-organised collections) carry no wrapper,
# which is why the scans of a directory the user pointed at fall back to that
# directory itself: ``_resolve_driver_store``, ``_candidate_has_matching_xml``
# and ``find_tuning_xml``. ``autoprobe_dolby_source``'s mount probe is the one
# that must not. It is deciding whether an NTFS mount is a Windows install
# worth offering unprompted, and a wrapper hit is the whole of that test.
_INF_WRAPPER_GLOB = "dax3_ext_*.inf_*"


class TuningChoice(FileNotFoundError):
    """No tuning matches this machine outright, and the reader has to pick
    among those that might: said at once, not passed over for another
    kind of tuning (`lib/tuning_lookup.py`)."""


def _is_inf_wrapper(name: str) -> bool:
    """True if a directory *name* is a DriverStore wrapper for DAX3 tunings.

    The same pattern as ``_INF_WRAPPER_GLOB``, matched against a name already
    in hand instead of by globbing its parent. ``fnmatchcase`` rather than
    ``fnmatch`` so it keeps ``Path.glob``'s case sensitivity.
    """
    return fnmatch.fnmatchcase(name, _INF_WRAPPER_GLOB)


def is_soundwire_xml(filename: str) -> bool:
    """True if the tuning filename marks a SoundWire (not HD-Audio) codec.

    The bus is not recorded inside the XML. Only the filename carries it,
    in two forms Dolby ships interchangeably: ``SOUNDWIRE_MAN_*`` and the
    shorter ``SDW_*``. Several emitted parameters key off this, so the
    derivation lives here rather than inline at each caller.
    """
    upper = filename.upper()
    return "SOUNDWIRE" in upper or upper.startswith("SDW_")


def _has_dolby_xml(directory: Path) -> bool:
    """Return True if ``directory`` directly contains a Dolby-shaped XML."""
    try:
        for entry in directory.iterdir():
            if entry.is_file() and is_dolby_tuning_filename(entry.name):
                return True
    except OSError:
        pass
    return False


def _resolve_driver_store(windows_root: Path) -> Path | None:
    """Locate the driver-store-ish directory to scan for Dolby tuning XMLs.

    Accepts:

    1. A Windows system root (e.g. ``C:\\Windows``) whose ``System32/DriverStore/FileRepository``
       subdirectory exists.
    2. A drive-root mount (e.g. ``C:\\``) with a case-insensitive ``Windows/``
       child that satisfies (1).
    3. A pre-extracted DriverStore directory containing ``dax3_ext_*.inf_*``
       subdirectories directly.
    4. Any directory that directly contains one or more Dolby-shaped XML
       files (``DEV_*_SUBSYS_*.xml``, SoundWire variants, etc.) — covers the
       ``innoextract`` default output and arbitrary hand-organised XML
       collections.

    Returns the directory whose immediate children will be scanned by
    ``find_tuning_xml``, or ``None`` if no layout matches. I/O errors are
    swallowed and treated as "no match".
    """
    try:
        file_repo = windows_root / "System32" / "DriverStore" / "FileRepository"
        if file_repo.is_dir():
            return file_repo
        if not windows_root.is_dir():
            return None
        if any(windows_root.glob(_INF_WRAPPER_GLOB)):
            return windows_root
        if _has_dolby_xml(windows_root):
            return windows_root
        for child in windows_root.iterdir():
            if not child.is_dir() or child.name.lower() != "windows":
                continue
            nested = child / "System32" / "DriverStore" / "FileRepository"
            if nested.is_dir():
                return nested
    except OSError:
        return None
    return None


_NTFS_FAMILY_FSTYPES = frozenset({"ntfs", "ntfs3", "fuseblk"})


def _unescape_proc_mount(s: str) -> str:
    """Decode /proc/mounts octal escapes (\\040, \\011, \\012, \\134)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def _freebsd_fuse_mountpoints() -> list[Path]:
    """FreeBSD's disk partitions mounted through FUSE, the only way it mounts
    NTFS. `mount` doesn't say which are NTFS: ntfs-3g's is plain ``fusefs``.

    Only a mount with a disk behind it, because looking into a network one can
    hang: sshfs's device is ``user@host:path``. One mount can be listed twice.
    """
    try:
        listing = tool_env.run(["mount", "--libxo", "json"],
                               capture_output=True, text=True)
        mounted = json.loads(listing.stdout)["mount"]["mounted"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return list(dict.fromkeys(
        Path(m["node"]) for m in mounted
        if m.get("fstype", "").partition(".")[0] == "fusefs"
        and m.get("special", "").startswith("/dev/")))


def _ntfs_family_mountpoints() -> list[Path]:
    """Return the mountpoints whose fstype can hold Windows."""
    if host.live_freebsd():
        return _freebsd_fuse_mountpoints()
    try:
        data = host.path("/proc/mounts").read_text()
    except OSError:
        return []
    mounts: list[Path] = []
    for line in data.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        _device, mountpoint, fstype = parts[0], parts[1], parts[2]
        if fstype in _NTFS_FAMILY_FSTYPES:
            mounts.append(Path(_unescape_proc_mount(mountpoint)))
    return mounts


_CWD_PROBE_MAX_DEPTH = 10


def _pci_subsys_token(pci_subsys: tuple[str, str] | None) -> str | None:
    """Render ``codecs.get_pci_audio_subsystem()``'s pair as a filename token.

    Dolby's PCI-keyed filenames encode the subsystem **device-first**, the
    reverse of the ``(vendor, device)`` order the pair arrives in. They are
    SoundWire on newer Intel platforms, and Apple Boot Camp tunings on Intel
    Macs (issue #21). PCI subsystem 17AA:2339 -> ``SUBSYS_233917AA``, or
    Apple 106B:1880 -> ``SUBSYS_1880106B``. HDA codec filenames instead
    carry the codec's own subsystem, vendor-first: a different token, not
    this one.

    Returns ``None`` when no PCI subsystem was detected.
    """
    if not pci_subsys:
        return None
    vendor, device = pci_subsys
    return f"{device}{vendor}".upper()


def _detect_expected_subsys_ids() -> set[str]:
    """Return the SUBSYS filename tokens that match this machine's hardware.

    Each is 8 hex chars, uppercase. Combines HDA codec subsystem IDs from
    ``/proc/asound`` with the PCI audio subsystem token used by SoundWire
    and Apple filenames. May return an empty set if no hardware is detected.
    """
    ids: set[str] = set()
    # HDMI/DP codecs ride along here. That is harmless, since no Dolby tuning
    # filename carries a display SSID. So this stays a superset rather than
    # growing a filter the callers would have to agree on.
    for _vendor, subsys, _name in codecs.get_hda_codec_ids():
        ids.add(subsys.upper())
    pci_token = _pci_subsys_token(codecs.get_pci_audio_subsystem())
    if pci_token:
        ids.add(pci_token)
    return ids


def _candidate_has_matching_xml(candidate: Path, expected_subsys: set[str]) -> bool:
    """Return True iff ``candidate`` holds a Dolby XML for ``expected_subsys``.

    Matches when an XML filename encodes any of the ``expected_subsys``
    values. Resolves ``candidate`` to a driver-store the same way
    ``find_tuning_xml`` does, then scans XMLs under ``dax3_ext_*.inf_*``
    wrappers (if present) or directly under the resolved dir.
    """
    if not expected_subsys:
        return False
    driver_store = _resolve_driver_store(candidate)
    if driver_store is None:
        return False
    xml_dirs = tuning_dirs(driver_store)
    for xml_dir in xml_dirs:
        try:
            for entry in xml_dir.iterdir():
                if not entry.is_file():
                    continue
                if not is_dolby_tuning_filename(entry.name):
                    continue
                name = entry.name.upper()
                for subsys in expected_subsys:
                    if f"SUBSYS_{subsys}" in name:
                        return True
        except OSError:
            continue
    return False


def dirs_for_this_machine(dirs: list[Path]) -> list[Path]:
    """Narrow candidate directories to those holding this machine's tuning XML.

    Public so ``tools/fetch_driver`` picks the right directory out of a
    per-SKU fan-out the same way the autoprobe picks between extracted
    trees. One implementation means the two can't drift. Returns ``[]`` when
    no hardware is detected, which callers read as "can't narrow".
    """
    expected = _detect_expected_subsys_ids()
    return [d for d in dirs if _candidate_has_matching_xml(d, expected)]


def dirs_with_an_exact_match(dirs: list[Path]) -> list[Path]:
    """The candidate directories holding a tuning named for this machine's
    codec exactly: (DEV, SUBSYS) for HDA, (MAN, FUNC, PCI SUBSYS) for
    SoundWire.

    Stricter than `dirs_for_this_machine`, which goes by subsystem alone: a
    subsystem can belong to another codec in the same package (issue #33's
    ALC287 and ALC257), and that codec's tuning is the wrong one. These are
    `find_tuning_xml`'s first tier, read off the filenames.
    """
    hda = {(v.upper()[-4:], s.upper()) for v, s, _n in codecs.get_hda_codec_ids()}
    sdw = {(m.upper(), p.upper()) for m, p in codecs.get_soundwire_ids()}
    pci = _pci_subsys_token(codecs.get_pci_audio_subsystem()) if sdw else None
    out = []
    for d in dirs:
        for xml in xmls_directly_under(d):
            name = xml.name.upper()
            hit = re.search(r"DEV_([0-9A-F]{4})_SUBSYS_([0-9A-F]{8})", name)
            if hit and hit.groups() in hda:
                out.append(d)
                break
            hit = re.search(r"MAN_([0-9A-F]{4})_FUNC_([0-9A-F]{4})_SUBSYS_"
                            r"([0-9A-F]{8})", name)
            if (hit and pci and hit.group(3) == pci
                    and (hit.group(1), hit.group(2)) in sdw):
                out.append(d)
                break
    return out


def walk_for_dolby_xml_dirs(root: Path, max_depth: int = _CWD_PROBE_MAX_DEPTH) -> list[Path]:
    """Return directories under ``root`` that directly contain a Dolby XML.

    Walks with ``followlinks=False`` and a depth cap (depth 0 = ``root``
    itself). Hidden subdirectories (``.git``, ``.venv``, etc.) are pruned
    in-place so they never enter the walk.

    Public so ``tools/fetch_driver`` locates its freshly-extracted XMLs the
    same way the autoprobe does, rather than re-deriving the name filter.
    """
    root_parts_len = len(root.parts)
    results: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        current = Path(dirpath)
        depth = len(current.parts) - root_parts_len
        if depth >= max_depth:
            dirnames[:] = []
        for fn in filenames:
            if is_dolby_tuning_filename(fn):
                results.append(current)
                break
    return results


def holds_dolby_xmls(driver_store: Path) -> bool:
    """Whether *driver_store*, as `_resolve_driver_store` returns one, holds
    the Dolby files `find_tuning_xml` scans: a ``dax3_ext_*.inf_*`` package,
    or Dolby-shaped XMLs directly in it."""
    try:
        return (any(driver_store.glob(_INF_WRAPPER_GLOB))
                or _has_dolby_xml(driver_store))
    except OSError:
        return False


def xmls_directly_under(directory: Path) -> list[Path]:
    """Return the DAX3-shaped XML files directly under ``directory``.

    No recursion, and the same name filter as every other probe here.
    Public for the same reason as ``walk_for_dolby_xml_dirs``.
    """
    out: list[Path] = []
    try:
        for entry in sorted(directory.iterdir()):
            if entry.is_file() and is_dolby_tuning_filename(entry.name):
                out.append(entry)
    except OSError:
        pass
    return out


def autoprobe_all_dolby_xmls() -> list[Path]:
    """Return every Dolby tuning XML ``autoprobe_dolby_source``'s probes reach.

    A union, not a single winner. ``autoprobe_dolby_source`` answers "which
    one source is this machine's"; the corpus tier (``tests/corpus/``) and
    ``tools/corpus_audit.py`` want everything the same probes can see. They
    share this function so the two walks cannot drift apart:

    1. **Mount probe**: every NTFS-family mountpoint whose DriverStore
       resolves. It walks the ``dax3_ext_*.inf_*`` wrappers, then the store
       directory itself, since hand-extracted layouts keep the XMLs flat.
       ``find_tuning_xml`` reads the store directory only when it holds no
       wrappers; this walk always reads both.
    2. **CWD probe**: every directory under the current directory (bounded
       depth, hidden directories pruned) that directly contains a Dolby XML.

    Both probes always run: unlike the single-source pick, a mounted Windows
    partition does not hide a collection under the working directory.
    Resolved paths, de-duplicated, in probe order. Read-only.
    """
    seen: set[Path] = set()
    found: list[Path] = []

    def _add(xml: Path) -> None:
        resolved = xml.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(resolved)

    for mountpoint in _ntfs_family_mountpoints():
        driver_store = _resolve_driver_store(mountpoint)
        if driver_store is None:
            continue
        try:
            wrappers = sorted(driver_store.glob(_INF_WRAPPER_GLOB))
        except OSError:
            wrappers = []
        for wrapper in wrappers:
            for xml in xmls_directly_under(wrapper):
                _add(xml)
        for xml in xmls_directly_under(driver_store):
            _add(xml)

    for directory in walk_for_dolby_xml_dirs(Path.cwd()):
        for xml in xmls_directly_under(directory):
            _add(xml)

    return found


def autoprobe_dolby_source(
        also: Callable[[Path], bool] | None = None) -> Path:
    """Find a single Dolby tuning source without user input.

    Tries, in order:

    1. **Mount probe**: enumerate the mountpoints that can hold Windows
       and keep any whose DriverStore contains at least one
       ``dax3_ext_*.inf_*`` subdir, or for which *also* says the DriverStore
       holds another tuning the run reads, such as a Sonitude or DAX2
       package (`lib/tuning_lookup.py` `FINDERS`).
    2. **CWD probe**, only if the mount probe finds nothing: bounded walk
       of the current working directory for any directory that directly
       contains a Dolby-shaped XML. Covers the ``innoextract`` default
       layout (``./driver-cache/code$GetExtractPath$/Dolby/03_dax_ext/``)
       as well as ad-hoc XML collections.

    Returns a path suitable for ``find_tuning_xml``. Raises
    ``FileNotFoundError`` with a diagnostic if zero or multiple candidates
    match; the caller should surface the message to the user.
    """
    mount_candidates: list[Path] = []
    inspected_mounts = _ntfs_family_mountpoints()
    for mp in inspected_mounts:
        driver_store = _resolve_driver_store(mp)
        if driver_store is None:
            continue
        try:
            if (any(driver_store.glob(_INF_WRAPPER_GLOB))
                    or (also is not None and also(driver_store))):
                mount_candidates.append(mp)
        except OSError:
            continue

    cwd_candidates: list[Path] = []
    cwd = Path.cwd()
    if not mount_candidates:
        seen: set[Path] = set()
        for cand in walk_for_dolby_xml_dirs(cwd):
            # Cosmetic lift: a directly-matched ``dax3_ext_*.inf_*`` wrapper
            # is reported as its parent (the extraction root), matching the
            # path the user would otherwise pass as ``--windows DIR``.
            if _is_inf_wrapper(cand.name):
                cand = cand.parent
            if cand in seen:
                continue
            seen.add(cand)
            cwd_candidates.append(cand)

    candidates = mount_candidates + cwd_candidates

    def _announce(winner: Path) -> None:
        if winner in mount_candidates:
            console.cprint("ok", f"Auto-detected Windows mount: {doctor.tilde(winner)}")
        else:
            console.cprint("ok", "Auto-detected extracted DriverStore: "
                           f"{doctor.tilde(winner)}")

    if len(candidates) == 1:
        _announce(candidates[0])
        return candidates[0]

    # With multiple candidates, try to pick the one whose XMLs actually
    # match this machine's audio hardware. Avoids unnecessary ambiguity
    # when the user has multiple extracted driver trees on disk and
    # only one is for their device.
    hardware_matches: list[Path] = []
    if len(candidates) > 1:
        hardware_matches = dirs_for_this_machine(candidates)
        if len(hardware_matches) == 1:
            _announce(hardware_matches[0])
            return hardware_matches[0]

    if not candidates:
        freebsd = host.live_freebsd()
        if inspected_mounts:
            mount_desc = (
                "no Dolby DriverStore found on mounted "
                f"{'FUSE' if freebsd else 'NTFS'} filesystems "
                f"({', '.join(str(p) for p in inspected_mounts)})"
            )
        else:
            mount_desc = ("no NTFS partition mounted through FUSE" if freebsd
                          else "no NTFS-family filesystems mounted")
        cwd_desc = (
            f"no Dolby-shaped XMLs found under {cwd} "
            f"(searched up to {_CWD_PROBE_MAX_DEPTH} levels deep)"
        )
        raise FileNotFoundError(
            f"Auto-detection failed: {mount_desc}; {cwd_desc}. "
            "Pass --windows DIR (e.g. a mounted Windows partition or an "
            "extracted DriverStore), or the tuning file or the audio driver "
            "download as the positional path."
        )

    # Narrow the listing to whatever is most actionable: the
    # hardware-matching subset if more than one matched, else the full
    # candidate list if none matched.
    if len(hardware_matches) > 1:
        listing = "\n".join(f"  - {p}" for p in hardware_matches)
        header = (
            f"Auto-detection found {len(hardware_matches)} Dolby sources "
            "matching this machine's audio hardware:"
        )
    else:
        listing = "\n".join(f"  - {p}" for p in candidates)
        header = (
            f"Auto-detection found {len(candidates)} Dolby sources, "
            "none of which match this machine's audio hardware:"
        )
    raise FileNotFoundError(
        f"{header}\n{listing}\nPass --windows DIR to pick one explicitly."
    )


def tuning_dirs(driver_store: Path) -> list[Path]:
    """The folders `find_tuning_xml` reads tunings from in *driver_store*:
    its ``dax3_ext_*.inf_*`` packages, or itself when it holds none."""
    return sorted(driver_store.glob(_INF_WRAPPER_GLOB)) or [driver_store]


def _scan_speaker_tunings_by_manufacturer(xml_files, sdw_man_ids):
    """Content-validate DAX3 XMLs when no filename matched the hardware.

    Parses each candidate's ``<endpoint type>`` and ``<security-key>`` (the
    authoritative hardware binding, e.g.
    ``SOUNDWIRE\\SDCA_FUNCTION_10&MAN_01FA&FUNC_3556&…&SUBSYS_CA0A144D``) and
    keeps ``internal_speaker`` tunings whose ``MAN`` token is a manufacturer
    physically present on this machine. Returns a sorted list of
    ``(path, man, subsys)``; ``subsys`` is the security-key's PCI subsystem
    token (``"?"`` if absent), which the caller uses to pick the exact
    per-device match. Generic untuned tunings (empty security-key, hence no
    ``MAN`` token) are skipped, as are unreadable/malformed files.
    """
    guesses = []
    for xml_file in xml_files:
        try:
            root = ET.parse(xml_file).getroot()
        except (ET.ParseError, OSError):
            continue
        ep = root.find(".//endpoint")
        if ep is None or ep.get("type") != "internal_speaker":
            continue
        sk = root.find("./setting/security-key")
        key = (sk.get("value", "") if sk is not None else "").upper()
        man_m = re.search(r"MAN_([0-9A-F]{4})", key)
        if not man_m or man_m.group(1) not in sdw_man_ids:
            continue
        sub_m = re.search(r"SUBSYS_([0-9A-Z]{8})", key)
        guesses.append((xml_file, man_m.group(1), sub_m.group(1) if sub_m else "?"))
    return sorted(guesses)


def _rank_by_tuning_version(candidates):
    """Order candidate XMLs by tuning version, highest first.

    Prefer the highest tuning version from the XML metadata. Parse each
    candidate once, recording both the numeric version (sort key) and the
    raw value string (display). On a parse/decode failure both fall back to
    0 / "?", so the malformed candidate sorts last and prints without
    crashing the listing.

    Returns the `(path, version, raw)` triples in display order. The
    caller owns the printing, because the order and wording of those lines
    are what a user reads. `sorted` is stable, so candidates sharing a
    version keep the order they arrived in.
    """
    def parse_version(path):
        # ver is the raw value string for display; version is its int form
        # for sorting (0 when absent/non-numeric, so it sorts last).
        try:
            tv = ET.parse(path).getroot().find("tuning_version")
            ver = tv.get("value", "?") if tv is not None else "?"
        except (ET.ParseError, ValueError, AttributeError):
            return path, 0, "?"
        try:
            version = int(tv.get("value", "0")) if tv is not None else 0
        except (ValueError, AttributeError):
            version = 0
        return path, version, ver

    return sorted(
        (parse_version(c) for c in candidates),
        key=lambda pv: pv[1],
        reverse=True,
    )


def find_tuning_xml(windows_root: Path, best_guess: bool = False):
    """Find the DAX3 tuning XML matching this machine's audio hardware.

    Searches the Windows DriverStore for DAX3 tuning XMLs and matches
    against:
    - HDA codec subsystem IDs from /proc/asound (traditional HDA codecs)
    - SoundWire device IDs + PCI subsystem ID (newer Intel platforms)

    When no filename matches, a tuning whose security-key's PCI subsystem
    equals this machine's is selected automatically (authoritative). Failing
    that, with ``best_guess`` set, fall back to the only internal-speaker tuning
    whose security-key manufacturer matches a detected SoundWire manufacturer (a
    warned, unverified guess). With several such candidates the raised error
    lists them so the user can pass one as the positional XML path argument
    rather than waiting on a code fix.
    """
    hda_codecs = codecs.get_hda_codec_ids()
    sdw_devices = codecs.get_soundwire_ids()
    pci_subsys = codecs.get_pci_audio_subsystem()

    if not hda_codecs and not sdw_devices:
        raise FileNotFoundError(
            "No HDA codecs or SoundWire devices found. "
            "Cannot auto-detect audio hardware."
        )

    # HDA match tokens for DEV_*_SUBSYS_*.xml files. The subsystem alone is
    # NOT unique: Lenovo reuses codec subsystem ids across different Realtek
    # codecs. In issue #33, IdeaPad Pro 5 14APH8's ALC287 shares SUBSYS
    # 17AA38C5 with an ALC257 SKU, and both tunings ship in the same driver
    # store. The filename's DEV token is the codec device id (the low 16 bits
    # of the HDA vendor id, 10EC0287 → 0287), so the strong key is the
    # (DEV, SUBSYS) pair. A subsystem-only match is kept as a fallback tier
    # in case a filename's DEV token ever diverges from the codec id. That
    # mirrors the SoundWire FUNC-preferred-not-required tiering below.
    hda_subsys_ids = {s.upper() for _, s, _name in hda_codecs}
    hda_dev_subsys = {(v.upper()[-4:], s.upper()) for v, s, _name in hda_codecs}

    # PCI subsystem match token: the key Dolby's SoundWire and Apple Boot Camp
    # filenames are named by. ``_pci_subsys_token`` holds the byte order.
    # Every SoundWire tier below keys on it, so on a SoundWire machine a
    # missing PCI subsystem is fatal rather than a silent no-match.
    if sdw_devices and pci_subsys is None:
        raise RuntimeError(
            "SoundWire devices detected but could not determine PCI subsystem ID. "
            "Cannot safely select a tuning XML."
        )
    pci_subsys_id = _pci_subsys_token(pci_subsys)

    # SoundWire match tokens. The strong key is (manufacturer, part): Dolby's
    # filename FUNC token usually equals the Linux SoundWire part id (all 29
    # corpus Qualcomm MAN_025D tunings). But it need NOT. On Cirrus cs35l56
    # platforms (issue #26) the filename is FUNC_3556 while sysfs reports parts
    # 3557 (amps) / 4245 (codec). The XML's own security-key confirms 3556 is
    # a device id, and SUBSYS_<pci> the per-device key. So FUNC is *preferred,
    # not required*: we first match (man, part) exactly (sdw_man_func), and only
    # if nothing matches that way fall back to PCI-subsystem + manufacturer
    # (sdw_man_ids). Where FUNC equals a part, the exact tier decides. That
    # matters because some Lenovo SKUs ship two tunings sharing MAN+SUBSYS
    # but differing in FUNC (e.g. SUBSYS_383917AA: FUNC_0721 vs FUNC_1320),
    # and the exact (man, part) tier disambiguates those.
    sdw_man_func = {(m.upper(), p.upper()) for m, p in sdw_devices}
    sdw_man_ids = {m for m, _p in sdw_man_func}

    driver_store = _resolve_driver_store(windows_root)
    if driver_store is None:
        file_repo = windows_root / "System32" / "DriverStore" / "FileRepository"
        raise FileNotFoundError(
            f"DriverStore not found at {file_repo} and {windows_root} does not "
            f"contain dax3_ext_*.inf_* subdirectories or Dolby-shaped XMLs. "
            f"Pass either a Windows system root or an extracted DriverStore."
        )

    # Scan for XMLs inside dax3_ext_*.inf_* wrappers, falling back to the
    # driver_store root itself if no wrappers are present (layout 4).
    xml_dirs = tuning_dirs(driver_store)
    candidates = []
    # HDA files whose SUBSYS matches a codec subsystem but whose DEV token is
    # NOT that codec's device id (see the hda_dev_subsys note above).
    hda_subsys_only = []
    # SoundWire files matched by PCI subsystem + manufacturer but whose FUNC is
    # NOT a detected part id (FUNC preferred-not-required; see note above).
    sdw_pci_only = []
    # Every DAX3-eligible file enumerated, reused by the content scan on no-match.
    scanned_files = []
    for dax_dir in xml_dirs:
        for xml_file in sorted(dax_dir.glob("*.[xX][mM][lL]")):
            if xml_file.name.lower().endswith(_NON_DAX3_FILENAME_SUFFIXES):
                continue
            scanned_files.append(xml_file)
            name = xml_file.name.upper()

            # Match HDA-style: DEV_XXXX_SUBSYS_YYYYYYYY_...
            # Also matches INTELAUDIO_DEV_... variants
            if "DEV_" in name and "SUBSYS_" in name:
                match = re.search(r"SUBSYS_([0-9A-F]{8})", name)
                if match and match.group(1) in hda_subsys_ids:
                    dev = re.search(r"DEV_([0-9A-F]{4})", name)
                    if dev and (dev.group(1), match.group(1)) in hda_dev_subsys:
                        candidates.append(xml_file)
                    else:
                        hda_subsys_only.append(xml_file)
                    continue
                # PCI-keyed fallback for Apple Boot Camp tunings on Intel Macs
                # (issue #21), e.g. PCI_DEV_1803_SUBSYS_1880106B_PCI_SUBSYS_...,
                # whose first SUBSYS token is the audio function's PCI subsystem
                # in device-first order (106B = Apple), not an HDA codec
                # subsystem. Tentative: unverified on real T2-Mac Linux
                # hardware. Additive and safe: HDA/SoundWire filenames use the
                # opposite byte order, so this cannot mis-match them.
                if match and pci_subsys_id and match.group(1) == pci_subsys_id:
                    candidates.append(xml_file)
                    continue

            # Match SoundWire-style: SOUNDWIRE_MAN_XXXX_FUNC_YYYY_SUBSYS_ZZZZZZZZ
            # or SOUNDWIRE_SDCAFUNCTION_NN_MAN_XXXX_FUNC_YYYY_SUBSYS_ZZZZZZZZ.
            # ZZZZZZZZ is the PCI subsystem (device-first, unique per SKU).
            # Exact (man, part) is a strong match; a non-part FUNC drops to the
            # PCI-subsystem fallback (sdw_pci_only). See the token note above.
            sdw_match = re.search(
                r"MAN_([0-9A-F]{4})_FUNC_([0-9A-F]{4})_SUBSYS_([0-9A-F]{8})",
                name,
            )
            if sdw_match:
                man, func, subsys = sdw_match.group(1, 2, 3)
                if subsys == pci_subsys_id and man in sdw_man_ids:
                    if (man, func) in sdw_man_func:
                        candidates.append(xml_file)
                    else:
                        sdw_pci_only.append(xml_file)
                    continue

            # Match SDW_XXXX_SUBSYS_YYYYYYYY_... style
            sdw_alt = re.search(r"^SDW_[0-9A-F]+_SUBSYS_([0-9A-F]{8})", name)
            if sdw_alt and pci_subsys_id and sdw_alt.group(1) == pci_subsys_id:
                candidates.append(xml_file)
                continue

    # No (DEV, SUBSYS)-exact HDA match: accept the subsystem-only fallback.
    if not candidates and hda_subsys_only:
        candidates = hda_subsys_only
        if len(hda_subsys_only) > 1:
            console.warn(
                "Multiple tunings match the codec subsystem but none match its "
                "device id; selecting the highest tuning_version. Pass the XML "
                "path explicitly if the result sounds wrong."
            )

    # No exact (man, part) / HDA / Apple match: accept the PCI-subsystem fallback.
    if not candidates and sdw_pci_only:
        candidates = sdw_pci_only
        if len(sdw_pci_only) > 1:
            console.warn(
                "Multiple SoundWire tunings share this PCI subsystem with a "
                "non-part FUNC; selecting the highest tuning_version. Pass the "
                "XML path explicitly if the result sounds wrong."
            )

    if not candidates:
        hda_info = ", ".join(f"vendor={v} subsys={s}" for v, s, _name in hda_codecs)
        sdw_info = ", ".join(f"man={m} part={p}" for m, p in sdw_devices)
        pci_info = f"pci_subsys={pci_subsys}" if pci_subsys else "no PCI subsystem"
        detected = (
            f"Detected HDA codecs: {hda_info or 'none'}; "
            f"SoundWire devices: {sdw_info or 'none'}; {pci_info}"
        )

        # No filename matched. Fall back to *content*: parse each XML's
        # security-key and keep internal-speaker tunings whose manufacturer is
        # present (issue #26). Nothing to guess from on a pure-HDA machine.
        guesses = (
            _scan_speaker_tunings_by_manufacturer(scanned_files, sdw_man_ids)
            if sdw_man_ids
            else []
        )

        # Authoritative content match: the security-key's own PCI subsystem
        # equals this machine's. As specific as a filename SUBSYS match, so use
        # it automatically even without --best-guess. It covers a tuning whose
        # filename convention we don't parse but whose security-key we do.
        exact = [g for g in guesses if pci_subsys_id and g[2] == pci_subsys_id]
        if len(exact) == 1:
            path = exact[0][0]
            console.cprint("ok", "Matched tuning XML (by security-key PCI "
                           f"subsystem): {doctor.tilde(path)}")
            return path

        if best_guess and len(guesses) == 1:
            path, man, subsys = guesses[0]
            console.warn(
                f"--best-guess: no exact hardware match; using the only "
                f"internal-speaker tuning for manufacturer {man} — {path.name} "
                f"(SUBSYS_{subsys}). Unverified: matched by manufacturer only, "
                f"not by device id."
            )
            console.cprint("ok", f"Matched tuning XML (best-guess): {doctor.tilde(path)}")
            return path

        lines = [f"No matching DAX3 tuning XML found in {driver_store}. {detected}"]
        if guesses:
            if best_guess and len(guesses) > 1:
                lines.append(
                    f"\n--best-guess found {len(guesses)} internal-speaker tunings "
                    f"for your manufacturer and will not guess between them — pass "
                    f"one as the positional XML path argument:"
                )
            else:
                lines.append(
                    f"\n{len(guesses)} internal-speaker tuning(s) match your "
                    f"manufacturer — pass one as the positional XML path argument "
                    f"(or re-run with --best-guess if there is exactly one):"
                )
            lines += [f"  {p}   # MAN_{m} SUBSYS_{s}" for p, m, s in guesses]
            raise TuningChoice("\n".join(lines))
        raise FileNotFoundError("\n".join(lines))

    if len(candidates) > 1:
        ranked = _rank_by_tuning_version(candidates)
        candidates = [path for path, _version, _ver in ranked]
        console.cprint("head", "Multiple matching XMLs found, using highest tuning version:")
        for i, (c, _version, ver) in enumerate(ranked):
            if i == 0:
                console.cprint("ok", f"  → {doctor.tilde(c)} (tuning_version={ver})")
            else:
                print(f"    {doctor.tilde(c)} (tuning_version={ver})")
    else:
        console.cprint("ok", f"Matched tuning XML: {doctor.tilde(candidates[0])}")

    return candidates[0]
