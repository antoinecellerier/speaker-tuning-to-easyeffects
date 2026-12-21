"""Evidence about the smart amplifiers, keyed by driver rather than by bus.

HDA-attached Cirrus and TI parts load DSP firmware exactly as SoundWire ones
do, so "did the amplifier come up" is a smart-amp question and not a SoundWire
question. ``_AMP_FAMILIES`` is the single registry that answers it. It holds
one row per part family, carrying the driver-name tokens, the firmware globs
and the kernel-log strings those drivers really print. Everything around it is
a generic engine over that table, so adding a device is one row rather than a
new code path.

Nothing here renders a verdict, deliberately: no sysfs or debugfs attribute
exposes amp audio-state, so this collects *evidence* (which blobs are present,
which log lines matched, which of those are unambiguous failures) and leaves
the reading of it to the report.

Two boundary notes:

* ``_gather_amp_evidence`` annotates ``SpeakerInfo``, which lives next door in
  ``lib/hardware/speakers.py``. It is a forward reference and stays
  unresolved: ``from __future__ import annotations`` keeps annotations as
  strings, so the record type can own the amp fields this fills without this
  module importing the one that defines it, which would be a cycle. The body
  touches attributes only.
* Standard library only, so ``tests/test_layout.py``'s ``STDLIB_ONLY`` covers
  it. ``lib/hardware/speakers.py`` imports this module and not the other way
  round; keep that direction.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from lib import host, tool_env


# --- Smart-amp status: bus-agnostic evidence (issue #27) --------------------
#
# Whether the speaker amps are actually live is a smart-amp question, not a
# SoundWire one: HDA-attached Cirrus (cs35l41) and TI (TAS2781) amps load DSP
# firmware too. A cs35l56 with no firmware still plays, but as a quiet "mono
# mix" with no voicing/protection (cs35l56 kernel doc). No sysfs/debugfs
# exposes amp audio-state, so the authoritative signal is the kernel log. We
# gather *evidence* keyed by driver, so the engine is generic and adding a
# device is one registry row. An enumerated-but-unbound amp is the one hard
# verdict; firmware files + log markers are shown for a human.

# One row per smart-amp family: (driver/module name tokens, firmware globs,
# kernel-log keywords, kernel-log failure markers). Empty globs = the family
# ships no DSP blob. Tokens are matched as substrings of a driver/module name
# and double as the SoundWire amp-detection patterns, so adding a device is
# genuinely one row. The max98 tokens are the specific *smart*-amp parts, not a
# bare "max98". That would also catch the max98090 jack codec and the dumb
# max98357/360 I2S amps. "rt13" is narrow enough to skip rt711 for the same
# reason.
#
# The failure markers are firmware/tuning/DSP-bring-up error strings verified
# verbatim against the mainline driver source (file:line cited per family).
# They are NOT from the kernel doc, whose ".bin file required but not found"
# is prose the driver never prints. They classify which collected log lines
# are failures; "" = no honest tell. Absence of a marker is never a pass, so
# the no-error line tells the reader to eyeball the log. A real cs35l56 report
# (#27) printed FIRMWARE_MISSING / "Calibration disabled…" / "Can't read
# tuning IDs", which a boot/init-timeouts-only marker set reports as "no
# errors" (test_amp_log_is_error).
_AMP_FAMILIES = (
    # Cirrus cs35l41 (HDA) / cs35l56 / cs35l57 (SoundWire). Markers, lines as
    # of 7.3-rc3: cs35l56-shared.c "FIRMWARE_MISSING" (l.1378), "Can't read
    # tuning IDs" (l.1414), "Firmware boot timed out" (l.457); cs35l56.c
    # "init_completion timed out (SDW)" (l.872); cs-amp-lib.c "Calibration
    # disabled due to missing firmware controls" (l.143/175, shared lib, so it
    # also fires for cs35l41). 7.3 dropped the unsuffixed component-probe copy of
    # the init_completion line (1d80a4792f1d); older kernels still print it,
    # which is why the marker stops short of "(SDW)".
    (("cs35l",), ("cirrus/cs35l*",), ("cs35l", "cirrus"),
     r"firmware_missing|can't read tuning ids"
     r"|calibration disabled due to missing firmware controls"
     r"|firmware boot timed out|init_completion timed out"),
    # TI smart amps (issue #17 family). Markers from tas2781-fmwlib.c /
    # tas2781-i2c.c: "FW download failed", "Failed to read firmware",
    # "Request firmware … failed", "Firmware is NULL", "Bin file error".
    # The token also catches TAS2783, the SoundWire part, whose driver words
    # the same failures its own way. From tas2783-sdw.c as of 7.3-rc3: "Failed to
    # read fallback fw binary" (l.805), "firmware size mismatch with header"
    # (l.818), "fw with no files" (l.851), "error playback without fw
    # download" (l.968), "firmware request failed for uid" (l.1232), "fw
    # request, wait_event timeout" (l.1240); its "FW download failed" (l.843)
    # is already above. Not "Failed to read preferred fw binary" (l.801): that
    # one says it is falling back. 7.5 (9d28c97118d8) tries up to three names,
    # logs "Failed to read fw binary" for each miss, and only then "no firmware
    # binary found", so the last is the marker there. Its blobs are named per
    # machine, "<PCI subsystem device>-<link>-0x<unique id>.bin", from 7.5 also
    # with a speaker ID before the link, so no filename prefix finds them —
    # linux-firmware's ti/audio/tas2783/ directory is the handle.
    (("tas2",), ("TAS2*", "ti/tas2*", "tas2*", "ti/audio/tas2783/*"), ("tas2",),
     r"fw download failed|failed to read firmware|request firmware .* failed"
     r"|firmware is null|bin file error"
     r"|failed to read fallback fw binary|no firmware binary found"
     r"|firmware size mismatch with header"
     r"|fw with no files|error playback without fw download"
     r"|firmware request failed for uid|fw request, wait_event timeout"),
    # Realtek RT1320, the one Realtek SoundWire amp that loads firmware; its
    # driver also runs the RT1321. Ahead of the rt13 row, since the first
    # matching row wins. Device init requests an MCU patch-code blob from
    # realtek/rt1320/ on every part but the RT1321 VA2. linux-firmware ships
    # those generically, so "none found" there is a real gap. The same directory holds the per-machine DSP
    # program and RAE preset, rt1320_[RAE_]<vendor>_<product>_<sku>.dat (or
    # rt1320_<dspfw-name>.dat at the root when DMI is incomplete). Those load
    # only when user space sets the "DSP FW Update" / "RAE Update" controls,
    # and a missing one logs nothing of its own, so their absence is no tell.
    # The LG gram 16Z95U's still-silent RT1320 (sound-7.4-rc3, e92fb7ab0e38) is
    # a machine whose Windows driver loads both and Linux has neither.
    # Markers from rt1320-sdw.c as of sound-7.4-rc3: "Failed to load %s
    # firmware" (l.1822, the patch code), "FW file doesn't match to device"
    # (l.2257), "Can't find proper FW file name" (l.2154).
    (("rt1320",), ("realtek/rt1320/*", "rt1320_*.dat*"), ("rt13",),
     r"failed to load .* firmware|fw file doesn't match to device"
     r"|can't find proper fw file name"),
    # Realtek rt1316/rt1318 SoundWire amps: register-only, no request_firmware
    # call in either driver, so no blob and no firmware tell.
    (("rt13", "rt_amp"), (), ("rt13",), ""),
    # Awinic AW88399, the woofer amp on 2025 Lenovo Legion laptops (upstream
    # 7.3, ALC287 + AWDZ8399 over I2C). Its HDA side codec arrived with the
    # symptom this project knows from issue #53: "only the tweeters produce
    # sound", in the driver's own words. The cause is the missing driver, not
    # a hidden pin, so nothing in the speaker-pin table catches it.
    # The ASoC parts load one aw88NNN_acf.bin. The HDA side codec loads it
    # under 7.3 only: from 7.4 (3e3a0bdf6a64) it requests a per-machine
    # awinic/aw88399_acf_<ssid>.bin, so both names are matched. Markers from
    # aw88399-lib.c "request [%s] failed!" (no file) and "load [%s] failed!"
    # (bad ACF), the same pair the ASoC siblings print. Not "dev init failed":
    # too generic to attribute. Derived from upstream source; no device has
    # been reported on yet.
    (("aw88",), ("aw88*_acf.bin", "awinic/aw88*"), ("aw88",),
     r"request \[(?:awinic/)?aw88[0-9]*_acf[^\]/]*\.bin\] failed"
     r"|load \[(?:awinic/)?aw88[0-9]*_acf[^\]/]*\.bin\] failed"),
    # Maxim DSM smart amps, with no honest firmware-missing tell. Only max98390
    # loads a DSM calibration param, and a missing file falls through silently
    # (max98390.c err path), so we collect its log lines but flag nothing. Its
    # HDA side codec (7.5, b5c234bbfa23) is as quiet: a missing
    # maxim/max98390-hda-<ssid>-<n>.bin logs at debug level. No globs either,
    # because that commit says no such file exists yet, so "none found" would be
    # true of every machine.
    (("max98373", "max98390", "max98363", "max98396"),
     (), ("max98",), ""),
    # TI TAC5XX2, a SoundWire smart amp on recent Intel laptops. It sits in
    # the Meteor Lake ACPI match table (soc-acpi-intel-mtl-match.c) with real
    # ADR entries, though no named model has been reported here yet. Listed
    # anyway because `tac5` matches nothing else in the tree, so the row either
    # finds a real amp or stays silent. Firmware is named per machine,
    # "<part>-<pci-subsys>-<link>-<unique>.bin", else with a "tac5xx2"/"tas2883"
    # prefix. The glob catches the prefixed form only; the SSID form has no
    # distinguishing prefix to match on. Markers from tac5xx2-sdw.c: l.1547,
    # l.1555, l.1595, l.1661.
    (("tac5",), ("tac5*.bin", "tas2883*.bin"), ("tac5",),
     r"firmware size mismatch|firmware with no files"
     r"|fw file: .* is empty or invalid|firmware download failed"),
    # Qualcomm WSA smart speaker amps, the whole Snapdragon-laptop speaker
    # path. ThinkPad X13s ships a WSA8830 (wsa883x), while the T14s, Yoga Slim
    # 7x, ThinkBook 16, ASUS Zenbook A14 and HP OmniBook X14 ship WSA8845
    # (wsa884x), the Slim 7x driving separate woofers and tweeters. One token
    # covers wsa881x/883x/884x and the wsa885x that arrived in 7.3.
    # Register-configured with VISENSE feedback and on-chip temperature, so
    # there is no blob and no honest firmware tell: a failure here surfaces as
    # an unbound peripheral, which the enumerator already reports.
    # `wsa88` cannot reach the parts these sit beside — Qualcomm's jack codec
    # is wcd93xx and the DAI block is lpass_wsamacro, neither of which contains
    # it, and it does not overlap `aw88` in either direction.
    (("wsa88",), (), ("wsa88",), ""),
)

_AMP_DRIVER_TOKENS = tuple(tok for fam in _AMP_FAMILIES for tok in fam[0])


def _amp_firmware_profile(driver: str) -> tuple[list[str], list[str]] | None:
    """(firmware globs under /lib/firmware, kernel-log keywords) for a driver.

    Looks the driver up in ``_AMP_FAMILIES``, the single source of amp-family
    identity. None ⇒ not a recognised smart amp.
    """
    d = driver.lower()
    for tokens, globs, keywords, _markers in _AMP_FAMILIES:
        if any(t in d for t in tokens):
            return (list(globs), list(keywords))
    return None


def _loaded_amp_drivers() -> list[str]:
    """Loaded kernel modules that look like smart-amp drivers (any bus)."""
    moddir = host.path("/sys/module")
    if not moddir.is_dir():
        return []
    return sorted(m.name for m in moddir.iterdir()
                  if any(t in m.name.lower() for t in _AMP_DRIVER_TOKENS))


def _list_firmware_files(globs: list[str], roots=None) -> list[str]:
    """Existing firmware files matching globs under /lib/firmware (+ updates/)."""
    if roots is None:
        roots = (host.path("/lib/firmware"), host.path("/lib/firmware/updates"))
    found = set()
    for root in roots:
        for g in globs:
            for p in root.glob(g):
                if p.is_file():
                    found.add(str(p.relative_to(root)))
    return sorted(found)


def _read_kernel_log() -> str | None:
    """Current-boot kernel log via journalctl then dmesg; None if none readable.

    ``journalctl -o cat`` emits the message text only, with no hostname or
    wall-clock timestamp, so the lines stay safe to paste into a device-report
    issue. That is the same privacy posture as get_distro_pretty_name; dmesg
    carries no hostname either.
    ``errors="replace"`` keeps a stray non-UTF-8 byte from aborting the report,
    and the timeout is kept short since this runs on the default --doctor path.
    """
    for cmd in (["journalctl", "-k", "-b", "-o", "cat", "--no-pager"], ["dmesg"]):
        try:
            r = tool_env.run(cmd, capture_output=True, text=True,
                             errors="replace", timeout=4)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout
    return None


# Union of every family's source-verified failure markers (co-located in
# _AMP_FAMILIES above). We do NOT try to classify "healthy": no log line
# reliably proves firmware loaded (`patched=N` is nuanced; success strings are
# vendor-specific), so a green verdict would mislead. The marker list is
# deliberately not exhaustive, so the no-error path tells the reader to read the
# lines themselves. Every matched line is shown verbatim as evidence.
_AMP_LOG_ERROR_RE = re.compile(
    "|".join(markers for *_, markers in _AMP_FAMILIES if markers), re.I,
)


def _amp_log_is_error(line: str) -> bool:
    """True when a kernel-log line is an unambiguous amp firmware/init error."""
    return bool(_AMP_LOG_ERROR_RE.search(line))


def scan_amp_log(log_text: str, keywords: list[str]) -> list[tuple[bool, str]]:
    """(is_error, line) for kernel-log lines mentioning any amp keyword."""
    if not keywords:
        return []
    kw = re.compile("|".join(re.escape(k) for k in keywords), re.I)
    return [(_amp_log_is_error(line), line.strip())
            for line in log_text.splitlines() if kw.search(line)]


def _gather_amp_evidence(info: SpeakerInfo) -> None:
    """Populate driver-keyed firmware-presence and kernel-log evidence."""
    # Driver tokens from both loaded modules and bound SoundWire amps.
    drivers = _loaded_amp_drivers() + [a.driver for a in info.amp_status if a.driver]
    profiles = [p for p in (_amp_firmware_profile(d) for d in drivers) if p]
    if not profiles:
        return
    globs = sorted({g for pr in profiles for g in pr[0]})
    keywords = sorted({k for pr in profiles for k in pr[1]})
    # Self-check hint derived from the keywords we actually scan, so the printed
    # `grep` command can't contradict what the report found.
    info.amp_log_grep = "|".join(keywords)
    if globs:
        info.amp_firmware = _list_firmware_files(globs)
        # A blob-needing driver is loaded but none was found. Decided once here
        # (not at render) so the flag can't diverge from what we searched for.
        info.amp_firmware_missing = not info.amp_firmware
    log = _read_kernel_log()
    if log is None:
        info.amp_log_available = False
    else:
        info.amp_log = scan_amp_log(log, keywords)
