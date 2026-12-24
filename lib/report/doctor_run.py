"""``--doctor`` for the EasyEffects path: run the probes, assemble, print.

A generated preset can be flawless yet inaudible because of the *environment*
it lands in: EasyEffects 7 (which can't read the v8 preset format), presets
written to the Flatpak path while EE runs native (or vice-versa), a missing
impulse file so the speaker-correction convolver loads nothing, no Dolby
preset selected, or a kernel series so old it mis-configures the speaker path
itself (issue #33). ``--doctor`` surfaces those deterministically (#22), and
``warn_ee_environment`` reuses the same probes to warn at the end of a normal
run.

This is the I/O half of that: everything here reads the system. Its
counterpart `lib/report/environment.py` holds the verdicts, one pure
`*_status` function per check taking plain inputs, so the states this machine
cannot produce are still unit-testable.

The two halves are a strict stack, and that is why this is a module of its own
rather than more of `environment.py`. `lib/report/speaker.py` imports
`environment` (`upgrade_prospect` reads `parse_kernel_series`,
`_print_speaker_info` reads `_kernel_series_age`), and the report assembled
here folds in *both*: `_gather_doctor_report` calls `_gather_speaker_info`
and `speaker_pin_status`, `_print_doctor_report` calls `_print_speaker_info`.
So it sits above them, and putting it back in `environment.py` would close a
loop: environment → speaker → environment.

The EasyEffects-side counterpart of `lib/pipewire/checks.py`, whose
`report_pw_doctor` the converter calls the same way `dolby_to_easyeffects.py`
calls `report_doctor` here. The two doctors share their report vocabulary
through `lib/doctor.py`, so they read as one tool: PASS/WARN/FAIL/UNKNOWN,
`CheckResult`, the summary counter, the check printer and the `~`-collapsing
path renderer. The constants and `CheckResult` arrive under bare names because
string constants and a record type hold no state a patch would have to reach.

`speaker` keeps the alias the generator gave it (`report_speaker`), because
the moved lines read through that name. In the generator that name is one
letter from `lib.hardware.speakers`. That hazard does not exist here, but
renaming it would cost the provenance of every line that uses it.

The report's frame, the order of its sections and the text around them, is
`lib/report/doctor_layout.py`, shared with the PipeWire doctor so the two cannot
drift. What is left here is this side's own two builders and its probes.
"""

from __future__ import annotations

import json
import re
import subprocess
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from lib import (console, doctor, ee_autostart, ee_paths, ee_plugins,
                 ee_socket, host, invocation, packages, tool_env, version)
from lib.doctor import (
    DOCTOR_FAIL,
    DOCTOR_PASS,
    DOCTOR_UNKNOWN,
    DOCTOR_WARN,
    CheckResult,
)
from lib.hardware import sinks
from lib.pipewire import session
from lib.preset import autoload
from lib.report import doctor_layout as layout
from lib.report import environment
from lib.report import findings as report_findings
from lib.report import speaker as report_speaker


def parse_ee_version(text: str) -> tuple[int, int, int] | None:
    """Extract (major, minor, patch) from an EasyEffects version string.

    Keys ONLY on the first ``N.N[.N]`` numeric token, so it's robust to the
    ``easyeffects ``/``EasyEffects ``/``Version: `` prefix and to case. Patch
    defaults to 0 when absent. Returns None when there's no version-like token.
    """
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _flatpak_version_text(info_output: str) -> str:
    """Pull just the ``Version:`` line out of `flatpak info` output. The full
    blob has other numeric tokens (sizes, refs) that would mis-parse, so we
    isolate the one line; absent → "" (→ UNKNOWN, never a wrong version)."""
    for line in info_output.splitlines():
        if line.strip().lower().startswith("version:"):
            return line
    return ""


# EasyEffects' daemon listens on a QLocalServer of this name and answers
# newline-terminated ASCII requests: its documented "Local Server"
# (https://wwmm.github.io/easyeffects/user_interface/local_server.html, since
# EE 8.0.7; the tags are upstream's src/tags_local_server.hpp). Of our two
# requests get_last_loaded_preset is on that page. get_global_bypass is
# source-only: it is what `easyeffects -b 3` itself sends. Only these two are
# ever sent: the same socket also takes quit_app, hide_window, show_window,
# load_preset, global_bypass, toggle_global_bypass and set_property, none of
# which a diagnostic may send. Naming the allowed set means a later edit
# cannot reach a mutating request by passing a different string. Why the
# socket and not the CLI, and the version history: `r-ee-cli-live-state`.
_EE_READ_REQUESTS = frozenset({ee_socket.PRESET_REQUEST, ee_socket.BYPASS_REQUEST})


def _ee_query(request: str) -> ee_socket.EEReply:
    """Ask the running EasyEffects daemon over its local socket.

    The allowlist is the point of this wrapper: the transport itself is
    `lib/ee_socket.py`, and this is the one place a diagnostic reaches it.

    Deliberately NOT the `easyeffects` CLI, which looks like the obvious way
    to ask and has two side effects a diagnostic must not have:

    * It **hides the running instance's window.** Through EE 8.2.8 its
      argument parser emits `onHideWindow()` for these very queries, which
      the secondary instance forwards to the daemon as a `hide_window`
      message. Asking what preset is loaded would close the window out from
      under whoever is reading it. Upstream 8942fbc39 (after 8.2.8) keeps
      that to `-a`'s failure branch, but `-b 3` still hides unconditionally.
    * With no daemon it becomes the *primary* instance and starts a whole
      second EasyEffects. Upstream picks that branch purely on whether a lock
      file is held, and under Flatpak that lock lives in the sandbox's temp
      dir where a host-side client cannot see it.

    Talking to the socket ourselves avoids both: the daemon acts only on the
    request we send, and connecting to a socket cannot start anything. When
    EasyEffects isn't running the socket isn't there and we fall back to its
    config file, as we do for a Flatpak install whose socket sits inside the
    sandbox.
    """
    if request not in _EE_READ_REQUESTS:
        raise ValueError(f"refusing to send a non-read-only request: {request!r}")
    if request == ee_socket.PRESET_REQUEST:
        return ee_socket.last_loaded_output_preset()
    return ee_socket.global_bypass()


@dataclass
class LiveState:
    """EasyEffects state resolved from the best source available per value.

    Each value carries where it came from, because the report has to say so:
    a config-file reading can be arbitrarily old (see `read_ee_rc`). One
    presented as current can make --doctor report the silent 'Nothing'
    preset while a Dolby one is loaded.
    """
    preset: str = ""
    preset_is_live: bool = False
    sink: str = ""
    sink_source: str = "saved"   # "live" | "pinned" | "saved"
    bypass: bool = False
    bypass_is_live: bool = False
    # What PipeWire's description of `sink` settles about where its audio
    # comes out: "speaker", "other" or "unknown" (lib.hardware.sinks.sink_kind).
    # Three states, not a bool, because two checks act on it in opposite
    # directions: the closing block drops a bullet on "speaker", and the
    # selected-preset check softens only on a confident "other". Folding
    # "unknown" into either would make one of them wrong.
    sink_kind: str = "unknown"
    # A human name for `sink`: the sink's own description, except on
    # Bluetooth, which renders under one fixed label (lib.hardware.sinks).
    # Empty when the probe settled nothing, and the report then shows the
    # node name alone.
    sink_label: str = ""
    # Why `sink` is empty, when it is: the graph couldn't be read, or the rc
    # pins an output without naming one. Empty with an empty `sink` means
    # both sources answered and there is genuinely no default.
    sink_reason: str = ""
    # Requests a listening daemon did not answer. Non-empty means EasyEffects'
    # socket protocol changed, not that it is absent. It is reported rather
    # than absorbed, so the report stops passing stale values off as current
    # the moment that happens, not whenever someone next reads the source.
    unanswered: list[str] = field(default_factory=list)
    # WirePlumber's version as the graph reports it, off the same pw-dump the
    # sink came from; None when it wasn't there to read.
    wireplumber: "session.Version | None" = None
    # `sink`'s slider and mute, off that same dump. None for a `saved` sink
    # (EasyEffects' cache of an old default) and for one not in the graph.
    sink_level: "sinks.SinkLevel | None" = None
    # EasyEffects' own sink's, which apply only with its monitor channel
    # volumes on (rc `monitor_channel_volumes`).
    ee_sink_level: "sinks.SinkLevel | None" = None

    @property
    def system_output_is_speaker(self) -> bool:
        """Is the *system's* output one of this machine's own speakers?

        Live readings only. A pinned sink answers a different question:
        EasyEffects' own device. The one caller asks the reader to confirm
        the system output. Someone pinned to the speakers while the
        system default is HDMI needs that prompt most: nothing they are
        listening to goes through the chain. Spending a pinned "speaker" on
        it would drop the line exactly there.
        """
        return self.sink_kind == "speaker" and self.sink_source == "live"


# The node.name EasyEffects gives the sink it captures from
# (`tags::pipewire::ee_sink_name` in its source).
EE_SINK = "easyeffects_sink"


def _resolve_live_state(rc: dict) -> LiveState:
    """Prefer the running daemon and the live graph; fall back to the rc."""
    state = LiveState()

    # An answered request wins even when the name is empty: that is EasyEffects
    # saying nothing is loaded, which its config file cannot distinguish from
    # never-written.
    reply = _ee_query(ee_socket.PRESET_REQUEST)
    if reply.answered:
        state.preset, state.preset_is_live = reply.value, True
    else:
        state.preset = rc.get("last_output_preset", "")
        if reply.reached:
            state.unanswered.append("loaded preset")

    # One pw-dump answers three rows of the report: which sink PipeWire is
    # sending to, its level, and which WirePlumber is running. So it is read
    # even for a pinned output, whose sink comes from the rc.
    d, state.wireplumber, levels = sinks.live_session()
    state.ee_sink_level = levels.get(EE_SINK)
    # useDefaultOutputDevice defaults ON, in which case EE just follows the
    # system default sink and the rc holds a stale copy of it. Pinned is the
    # opposite: only the GUI writes that key, so the rc is then the truth and
    # the live default sink is the wrong answer.
    if rc.get("use_default_output_device", True):
        if d.effective:
            state.sink, state.sink_source = d.effective, "live"
            state.sink_kind, state.sink_label = \
                sinks.sink_kind_and_label(d.effective)
        else:
            state.sink, state.sink_source = rc.get("output_device", ""), "saved"
            if not state.sink:
                # Keep the live probe's why (or its "" = genuinely none):
                # with the rc empty too, this is all the row has to print.
                state.sink_reason = d.reason
    else:
        state.sink, state.sink_source = rc.get("output_device", ""), "pinned"
        # Classified too: the pinned name is the truth (only the GUI writes
        # that key), so it earns an answer the same way the live one does. A
        # sink that has since left the graph isn't found and comes back
        # "unknown", which is the right answer rather than a stale one. The
        # `saved` arm above gets no classification on purpose: that name is
        # EasyEffects' cache of a default it may have followed hours ago.
        if state.sink:
            state.sink_kind, state.sink_label = \
                sinks.sink_kind_and_label(state.sink)

    if state.sink_source in ("live", "pinned"):
        state.sink_level = levels.get(state.sink)

    # The daemon answers exactly 1 (on) or 2 (off). Parsing strictly means a
    # changed reply format degrades to the config copy instead of being read
    # as a confident "off". Since we got *an* answer, it also counts as drift.
    # The rc copy is only ever a display fallback, never a verdict.
    bypass_reply = _ee_query(ee_socket.BYPASS_REQUEST)
    if bypass_reply.value in ("1", "2"):
        state.bypass, state.bypass_is_live = bypass_reply.value == "1", True
    else:
        state.bypass = rc.get("bypass", False)
        if bypass_reply.reached:
            state.unanswered.append("global bypass")

    return state


@dataclass
class EEProbe:
    """Outcome of looking for an EasyEffects install.

    ``found`` means a binary *answered*; ``silent`` is set instead when one is
    demonstrably installed but couldn't answer, and carries the short reason.
    All three states are distinct: found, silent and neither. Collapsing the
    middle one into "not installed" is what misled issue #46.
    """
    version: tuple[int, int, int] | None = None
    found: bool = False
    source: str = ""
    is_flatpak: bool | None = None
    silent: str | None = None
    # Which install stayed silent, for the explanation. Deliberately not
    # ``is_flatpak``, which means "which install *answered*" and drives the
    # end-of-run install-mismatch warning. That warning must not assert a
    # detection made from an install that never said anything. Appended last so
    # the positional construction in the tests still reads.
    silent_is_flatpak: bool | None = None


# A version anywhere on a package manager's answer, and the labels that mark
# the line worth reading. `apt-cache policy` prints Installed *and* Candidate
# and only the second says what an install would get; `pacman -Si` and
# `zypper info` label theirs "Version". A `dnf repoquery --qf` prints the bare
# number with no label at all, which is why an unlabelled line still counts.
_VERSION_TOKEN = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_CANDIDATE_LABELS = ("candidate", "version")
# A whole line that *is* a version, allowing a packaging suffix: `apk policy`
# lists each available version as its own heading, so "8.2.8-r0:" arrives
# looking like a label whose name happens to be the answer. Anchored, not
# searched, so a line merely mentioning a number is not mistaken for one.
_VERSION_LINE = re.compile(r"[\d.]+(?:[-_+~][\w.]+)*")


def _distro_easyeffects_major(fam: str) -> int | None:
    """The major version this distribution would install, or None.

    None for every way of not knowing: no query for this family, the tool
    absent, a non-zero exit, a timeout, an answer we can't read. Callers treat
    all of them the same way, because the remedy that doesn't depend on the
    distribution is right in every one of them.

    Asked rather than tabulated: which release ships EasyEffects 8 changes
    every few months, and a stale table here names a package that installs
    7.x, loads the preset and silently does almost nothing. That is exactly
    what the check that calls this exists to catch.
    """
    out = packages.available_version_output(packages.EASYEFFECTS, fam)
    if out is None:
        return None
    # dnf lists every available version, one bare number per line, and an
    # install gets the newest. A labelled answer below is already the one an
    # install gets, and apt's version table after it is unlabelled too, so
    # the first labelled answer wins and bare lines only count without one.
    bare: list[int] = []
    for line in out.splitlines():
        label, sep, rest = line.partition(":")
        if not sep:
            m = _VERSION_TOKEN.search(line)
            if m:
                bare.append(int(m.group(1)))
            continue
        if label.strip().lower() in _CANDIDATE_LABELS:
            # apt's "Candidate", pacman's and zypper's "Version": the label
            # that means "what an install would get". apt prints "Installed"
            # too, and taking that one would read a 7.x already on the machine
            # as what the distribution ships.
            answer = rest
        elif _VERSION_LINE.fullmatch(label.strip()):
            # apk's own heading for an available version.
            answer = label
        else:
            continue
        m = _VERSION_TOKEN.search(answer)
        if m:
            return int(m.group(1))
    return max(bare) if bare else None


def easyeffects_install_steps() -> tuple[tuple[str, str], ...]:
    """How to get EasyEffects 8 on this machine: the distro's own package
    when the distro actually ships 8, and the Flatpak otherwise.

    Both, never one: the Flatpak works everywhere and is the answer when we
    cannot place the machine or cannot ask it. A distro package that ships
    7.x is worse than no suggestion at all: it installs cleanly, loads the
    preset, and leaves the speaker-correction filter doing nothing.
    """
    fam = packages.family()
    major = _distro_easyeffects_major(fam) if fam else None
    steps: list[tuple[str, str]] = []
    if (major or 0) >= 8:
        command = packages.install_command([packages.EASYEFFECTS], fam)
        # NixOS answers with a configuration edit and a rebuild rather than a
        # command, so the bullet takes whichever of the two that family has.
        native = ([("cta", f"      {command}")] if command
                  else list(packages.install_steps([packages.EASYEFFECTS],
                                                   indent="      ")))
        if native:
            # The version, because this bullet is the one that could be
            # wrong: a reader whose distribution shipped 7 needs to see that
            # this run actually asked, not that it guessed.
            steps.append(("cta", "  • from your distribution, which has "
                                 f"EasyEffects {major}:"))
            steps.extend(native)
    # Labelled rather than listed, so two commands read as a choice instead of
    # a procedure. A bulleted caption above each keeps the command alone on
    # its line, which is what makes it pasteable.
    steps.append(("cta", "  • or the Flathub Flatpak, which works anywhere:"
                         if steps else "  • the Flathub Flatpak:"))
    steps.append(("cta", "      flatpak install flathub "
                         "com.github.wwmm.easyeffects"))
    # The Flatpak is only "works anywhere" once Flatpak itself is set up, and
    # on a plain install of most distributions the Flathub remote is not
    # there. Named, not linked: the one-link rule keeps URLs out of message
    # bodies (.claude/rules/user-messages.md). A reader who hits
    # "remote flathub not found" still knows it isn't this tool's fault.
    steps.append(("dim", "        (needs Flatpak installed and the Flathub "
                         "remote added)"))
    if len(steps) == 3:
        # Which of the two it was, rather than both at once: "older than 8, or
        # couldn't be checked" leaves a reader unable to tell whether an
        # upgrade of their own distribution would fix it.
        steps.append(("dim", f"    (your distribution ships EasyEffects "
                             f"{major}, which these presets can't use)"
                             if major else
                             "    (couldn't ask your package manager what it "
                             "would install)"))
    return tuple(steps)


def _probe_ee_version(deep: bool = False) -> EEProbe:
    """Probe the installed EasyEffects version. Read-only, time-bounded, never
    raises.

    ``deep`` allows one extra, slower probe that starts the Flatpak sandbox to
    ask the binary itself, and is for --doctor only. Every generation run
    calls this too (``warn_ee_environment``), and a bubblewrap start does not
    belong on that path.

    Probes the install the script writes to (per ee_paths.USE_FLATPAK) first,
    then the other. It prefers a *parseable* version over a found-but-unreadable
    answer, so a stale/shim binary on one install can't mask a healthy version
    on the other (issue #22 review). ``found`` means an EE binary actually
    answered, so version=None with found=True means 'installed but version
    unreadable'."""
    def run(cmd, timeout=5):
        """Run *cmd* and return (output, failure).

        Exactly one is meaningful, and a command that produced no answer
        always says why. A bare ``(None, None)`` for a missing binary would be
        read as "the app isn't installed", which is only ever true of the
        binary, never of the app it would have reported on. It would make "no
        flatpak command here", "app not installed" and "timed out"
        indistinguishable, and put `easyeffects --version` on the version line
        of a machine that has no such binary (issue #93). Whether an install
        exists is the caller's to decide, from evidence that isn't an exit
        code."""
        try:
            r = tool_env.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            return None, f"there is no {cmd[0]} command here"
        except subprocess.TimeoutExpired:
            return None, f"timed out after {timeout:g}s"
        except (subprocess.SubprocessError, OSError) as exc:
            return None, str(exc) or type(exc).__name__
        if r.returncode != 0:
            first = next((ln.strip() for ln in (r.stderr or "").splitlines()
                          if ln.strip()), "")
            return None, first or f"exited with status {r.returncode}"
        return (r.stdout or "") + "\n" + (r.stderr or ""), None

    # Settled once, from the filesystem, so both probes agree however they are
    # ordered: whether a command answers says nothing about what is installed.
    flatpak_installed = ee_paths.flatpak_app_installed()

    def native():
        out, failure = run(["easyeffects", "--version"])
        if out is not None:
            return parse_ee_version(out), True, None
        # A binary that's on PATH (or already running) but couldn't answer is
        # installed, not absent. EE 8's Qt build needs a display to handle
        # --version, so from a headless shell (ssh, tmux) it exits non-zero.
        # That is indistinguishable from "not installed" if we only read the
        # exit code (issue #46, where a healthy 8.2.8 was reported missing).
        #
        # `pgrep -x easyeffects` matches a *Flatpak* EasyEffects too, which has
        # the same executable name inside the sandbox. So a running process is
        # evidence of a *native* install only where no Flatpak is deployed.
        # Ungated, it would claim "installed but silent" about a binary that
        # does not exist on Flatpak-only machines, and that claim would take
        # over the version line's source label (issue #93,
        # test_probe_ee_version_a_running_flatpak_is_not_a_native_install).
        # issue #46's case rides on `which`.
        installed = bool(tool_env.which("easyeffects")) or (
            not flatpak_installed and bool(ee_socket.easyeffects_running()))
        return None, False, (failure or "no output") if installed else None

    def flatpak():
        out, failure = run(["flatpak", "info", ee_paths.FLATPAK_APP_ID])
        if out is not None:
            version = parse_ee_version(_flatpak_version_text(out))
            # It can answer without a version: a sideloaded or locally built
            # ref whose metadata carries no `Version:` line. It still answered,
            # so that is "installed, version unreadable", not silence.
            return (version if version is not None
                    else _flatpak_version_fallback()), True, None
        if not flatpak_installed:
            return None, False, None
        # Symmetrically with native(): a command that didn't answer says
        # nothing about whether the app is there, so ask the filesystem. This
        # is the "no flatpak command here" case (a container or toolbox shell)
        # and the timeout case, both of which would otherwise read as absence.
        version = _flatpak_version_fallback()
        if version is not None:
            return version, True, None
        return None, False, failure

    def _flatpak_version_fallback():
        """What to report when `flatpak info` gave no version: the deploy
        metadata first because it costs two stats, then, only under --doctor,
        the sandboxed binary itself."""
        version = _flatpak_deployed_version()
        if version is not None or not deep:
            return version
        # Strictly more demanding than `flatpak info`: same binary, same ref,
        # and EE 8 builds its QApplication before parsing --version
        # (upstream src/main.cpp), so this needs a display exactly as the
        # native probe does (issue #46). It is a last resort, not a backstop:
        # reached only when the metadata read above found nothing either, so
        # it never costs a sandbox start on a healthy machine.
        out, _failure = run(["flatpak", "run", "--command=easyeffects",
                             ee_paths.FLATPAK_APP_ID, "--version"], timeout=10)
        return parse_ee_version(out) if out is not None else None

    def _flatpak_deployed_version():
        """The installed Flatpak's version off its deploy metadata.

        It is the same field `flatpak info` prints, read without the
        subprocess, so it still answers where `flatpak` itself can't be run
        and where no display is available. None when nothing on disk says."""
        for root in ee_paths.flatpak_install_roots():
            base = root / ee_paths.FLATPAK_APP_ID / "current" / "active" / "files" / "share"
            for sub in ("metainfo", "appdata"):
                try:
                    files = sorted((base / sub).glob("*.xml"))
                except OSError:
                    continue
                for path in files:
                    try:
                        text = path.read_text(errors="replace")
                    except OSError:
                        continue
                    # First <release> wins: the file lists them newest-first,
                    # which is the one `flatpak info` reports.
                    m = re.search(r"<release[^>]*\bversion=\"([^\"]+)\"", text)
                    if m:
                        version = parse_ee_version(m.group(1))
                        if version is not None:
                            return version
        return None

    probes = ([(True, flatpak), (False, native)] if ee_paths.USE_FLATPAK
              else [(False, native), (True, flatpak)])
    fallback = EEProbe()                 # best found-but-unparseable, in order
    for is_flatpak, probe in probes:
        ee_version, found, silent = probe()
        src = "flatpak info" if is_flatpak else "easyeffects --version"
        if not found:
            if silent and fallback.silent is None:
                fallback.silent = silent
                fallback.silent_is_flatpak = is_flatpak
                # `source` names what *answered*. A silent probe may claim it
                # only while nothing has answered at all. Otherwise a silent
                # native probe would relabel a Flatpak's own answer as coming
                # "via easyeffects --version" (issue #93).
                if not fallback.found:
                    fallback.source = src
            continue
        if ee_version is not None:
            return EEProbe(ee_version, True, src, is_flatpak)
        if not fallback.found:           # remember the first install that answered
            fallback = EEProbe(None, True, src, is_flatpak, fallback.silent,
                               fallback.silent_is_flatpak)
    return fallback


def _speaker_autoload_preset(autoload_dir: Path | None) -> str:
    """The preset EasyEffects would autoload on this machine's own speakers.

    Answers the question behind "the bypass preset is selected" once the
    output is something else: not "is a tuning loaded now?" (it correctly
    isn't) but "will the speakers still be right?". Empty when nothing
    settles it: no directory, no entry for a speaker sink, or no speaker
    sink to match against. The caller then reports a check it couldn't
    make rather than a pass.
    """
    if autoload_dir is None:
        return ""
    entries = autoload.read_autoload_entries(autoload_dir)
    if not entries:
        return ""
    try:
        selected = sinks.select_speaker_sinks()["selected"]
    except (OSError, KeyError, TypeError):
        return ""
    # Matched on node.name *and* the active output route, because that pair is
    # what EasyEffects keys an autoload file on, not the name alone (issue
    # #18, and `write_autoload`'s filename convention). An entry left behind
    # when the route changed still names the right device, and matching on the
    # name would report a mapping EasyEffects will never act on as the preset
    # the speakers autoload: a green line for a machine that has none.
    wanted = {(s.get("name"), s.get("route")) for s in selected
              if s.get("name") and s.get("route")}
    for entry in entries:
        # Past an entry that names no preset, not stopping at it: one speaker
        # sink mapped to nothing must not hide another's real mapping.
        if ((entry.get("device"), entry.get("device-profile")) in wanted
                and entry.get("preset-name")):
            return entry["preset-name"]
    return ""


def _read_presets(output_dir: Path
                  ) -> tuple[list[tuple[Path, dict | None]], int, list[Path]]:
    """The preset files in *output_dir*: ours, how many are someone else's,
    and the ones that couldn't be read.

    Each of ours comes back with its parsed JSON, or ``None`` for the bypass
    preset, which is ours by name and carries nothing to check. The folder is
    EasyEffects' own, so the user's other presets sit beside ours. Judged by
    this tool's standards every one of them "lacks a speaker-correction
    filter", and that verdict sent issue #84's reporter to fix two files
    this tool never wrote. They are counted on the folded preset line and
    otherwise left alone. A file that won't parse is neither: nothing says
    whose it is, so it gets its own line rather than a verdict about
    authorship in either direction.
    """
    try:
        paths = sorted(output_dir.glob("*.json"))
    except OSError:
        return [], 0, []
    ours: list[tuple[Path, dict | None]] = []
    foreign = 0
    unreadable: list[Path] = []
    for p in paths:
        if p.stem == autoload.BYPASS_PRESET_NAME:
            ours.append((p, None))
            continue
        try:
            data = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            unreadable.append(p)
            continue
        if environment.is_generated_preset(data, p.stem):
            ours.append((p, data))
        else:
            foreign += 1
    return ours, foreign, unreadable


def _no_presets_found(where: str, foreign: int, bypass_present: bool,
                      unreadable: int = 0) -> str:
    """The `Generated presets` WARN for a folder with nothing of ours to check.

    Four folders look empty to the checks and must not read alike: one that
    is empty, one holding only the bypass preset (ours, so "no presets found"
    reads as the doctor missing a file it can see), one holding only the
    user's own presets (where "no presets found" beside two visible files
    reads as the doctor failing to count), and one whose files couldn't be
    read (each of which gets its own line above). "Other" whenever the
    bypass preset is there too, so the count matches the folder's.
    """
    others = foreign + unreadable
    if others:
        one = others == 1
        what = ("wasn't" if one else "weren't") + " written by it" if not unreadable \
            else ("couldn't be read" if not foreign
                  else ("wasn't" if one else "weren't")
                  + " written by it or couldn't be read")
        found = (f"no speaker presets from this tool found in {where} (the "
                 f"{others}{' other' if bypass_present else ''} preset "
                 f"file{'' if one else 's'} there {what})")
    elif bypass_present:
        found = f"no presets other than the bypass preset found in {where}"
    else:
        found = f"no presets found in {where}"
    return (f"{found} — run the script on your tuning file or driver "
            "download first.")


def _gather_doctor_report(output_dir: Path, irs_dir: Path, rc_path: Path,
                          custom_dirs: bool = False,
                          autoload_dir: Path | None = None
                          ) -> environment.DoctorReport:
    """Run every probe and assemble a DoctorReport. All I/O is wrapped so a
    missing binary / unreadable file degrades to a soft line, never a crash."""
    report = environment.DoctorReport()

    # 1. EasyEffects version / compatibility
    probe = _probe_ee_version(deep=True)
    # `ee_version`, not `version`: this module imports `lib.version`, and
    # `_print_doctor_report` below calls `version.get_version()` for the tool's
    # own version. A local of that name reads identically and means the other
    # thing entirely.
    ee_version, found, source, ee_is_flatpak = (
        probe.version, probe.found, probe.source, probe.is_flatpak)
    report.checks.append(
        # Built only for the branch that prints it: the offer costs a
        # package-manager query, and the version this run already read is
        # enough to know whether anyone will read the answer.
        environment.ee_version_status(
            ee_version, found, probe.silent,
            easyeffects_install_steps()
            if ee_version and ee_version[0] < 8 else (),
            probe.silent_is_flatpak))

    # 2. Install location (skip the EE-location verdict for custom dirs)
    if custom_dirs:
        # UNKNOWN, not PASS: the run skipped the location checks, and a green
        # box would say the location was fine when nothing had looked at it.
        report.checks.append(CheckResult(DOCTOR_UNKNOWN, "Install location",
            f"custom output dir ({doctor.tilde(output_dir)}) — skipping EasyEffects "
            "location checks."))
    else:
        # Either Flatpak XDG root counts as "a Flatpak has run here": a
        # pre-8 install only ever wrote under config/, and asking about the
        # data tree alone would report "no EasyEffects data dir found yet"
        # beside a config/easyeffects/output full of presets.
        report.checks.append(environment.install_status(
            ee_paths.flatpak_tree_exists(), ee_paths.NATIVE_BASE.exists(), ee_paths.USE_FLATPAK,
            doctor.tilde(ee_paths.EASYEFFECTS_BASE), ee_is_flatpak))

    # 3. Preset + impulse-file integrity — for the presets this tool wrote
    try:
        irs_stems = {p.stem for p in irs_dir.glob("*.irs")}
    except OSError:
        irs_stems = set()
    ours, foreign, unreadable = _read_presets(output_dir)
    generated_names = [p.stem for p, _ in ours]
    dolby_presets = [(p, data) for p, data in ours if data is not None]
    bypass_present = any(data is None for _, data in ours)
    for p in unreadable:
        # UNKNOWN, not FAIL: whose file it is can't be told from a file that
        # won't parse, and the two remedies differ. Not silent either: at
        # 3e86c5e this was a FAIL, and dropping it would turn a truncated
        # preset of ours into "no problems detected".
        report.checks.append(CheckResult(DOCTOR_UNKNOWN, f"Preset {p.stem}",
            "couldn't be read (not valid JSON), so it wasn't checked — if this "
            "tool wrote it, re-run the script; if it's yours, EasyEffects "
            "can't load it either."))
    if not dolby_presets:
        report.checks.append(CheckResult(DOCTOR_WARN, "Generated presets",
            _no_presets_found(doctor.tilde(output_dir), foreign, bypass_present,
                              len(unreadable))))
    else:
        for p, data in dolby_presets:
            report.checks.append(environment.check_preset_kernel(data, irs_stems, p.stem))
    # 3a. The plugin packages those presets' effects run on (issue #194)
    effects = set().union(*(ee_plugins.effects_in(data)
                            for _p, data in dolby_presets
                            if isinstance(data, dict)))
    plugins_flatpak = _plays_presets_flatpak(lambda: ee_is_flatpak)
    plugin_check = environment.missing_plugins_status(
        ee_plugins.missing(effects, plugins_flatpak), plugins_flatpak)
    if plugin_check is not None:
        report.checks.append(plugin_check)
    # 3b. Presets written by an older build: the same artefact class the
    #     PipeWire doctor's conf check covers, in the same sentence
    #     (lib.doctor). A preset without a stamp (an EasyEffects GUI re-save
    #     drops it) reads as unknown, never stale. The bypass preset stays
    #     out by construction (`data is None` above): a re-run keeps an
    #     existing bypass file, so the remedy could never clear it. The
    #     label must not start with "Preset " or the per-preset fold in
    #     `_collapse_preset_checks` would sweep it up.
    stale = doctor.another_version_check(
        "Presets from another version", "preset",
        [autoload.generator_version(data) for _p, data in dolby_presets],
        version.get_version(),
        f"re-run {invocation.script('dolby_to_easyeffects.py')} on your "
        "tuning file or driver download, the way you last ran it")
    if stale is not None:
        report.checks.append(stale)

    # 4. EasyEffects runtime state (loaded preset, sink, chain)
    try:
        rc_text = rc_path.read_text(encoding="utf-8")
    except OSError:
        rc_text = ""
    rc = autoload.read_ee_rc(rc_text)
    live = _resolve_live_state(rc)
    # The selected-preset check compares against presets in output_dir; that's
    # only meaningful when output_dir is where EE actually loads from (default
    # dirs). Under custom dirs, surface the loaded preset as a fact instead.
    # A live answer runs the check even with no rc at all: the daemon knows
    # what it loaded whether or not it has got round to writing it down.
    if (rc_text or live.preset_is_live) and not custom_dirs:
        # Resolved only when the check is about to soften: this costs a
        # pw-dump and a directory read, and on the common path (output *is*
        # the speakers) the answer is never looked at.
        speaker_preset = (_speaker_autoload_preset(autoload_dir)
                          if live.sink_kind == "other" else "")
        report.checks.append(environment.loaded_preset_status(
            rc, generated_names,
            live_preset=live.preset if live.preset_is_live else None,
            output_kind=live.sink_kind, speaker_preset=speaker_preset))
    # Global bypass silences the whole chain, and it is the first thing to
    # suspect behind "I hear no difference". Only a live reading may raise it:
    # the rc copy predates any GUI toggle since EE last saved.
    if live.bypass_is_live and live.bypass:
        report.checks.append(environment.global_bypass_status())
    # A muted output is the first thing to rule out behind "no sound", and
    # the one reading here that has a fix. The level alone is the Volume row's.
    # EasyEffects' own sink selected as the output is the next check's: its
    # mute reaches the audio only with the preference that check reads.
    output_muted = (live.sink_level is not None and live.sink_level.muted
                    and live.sink != EE_SINK)
    if output_muted:
        live_default = live.sink_source == "live"
        report.checks.append(doctor.muted_output_check(
            "Your selected output" if live_default
            else "The output EasyEffects is pinned to",
            sinks.level_reading(live.sink_level),
            "@DEFAULT_SINK@" if live_default
            else live.sink if doctor.runnable(live.sink) else ""))
    # EasyEffects' own sink mutes what it processes only with its monitor
    # channel volumes on: off (the default), it creates the sink with
    # monitor.channel-volumes=false and captures the monitor ahead of the
    # sink's own mute (pw_node_manager.cpp in its source). So a muted one is
    # raised only with the preference on.
    if (rc.get("monitor_channel_volumes") and live.ee_sink_level is not None
            and live.ee_sink_level.muted):
        report.checks.append(doctor.muted_output_check(
            f"EasyEffects' own sink, {EE_SINK},",
            sinks.level_reading(live.ee_sink_level), EE_SINK,
            "Its \"Activate monitor channel volumes\" preference is on, so "
            "that mute applies to everything EasyEffects processes."))
    # A listening daemon that ignored our request means its protocol moved,
    # not that it is absent. It is surfaced so the fallback below can't
    # quietly become permanent.
    if live.unanswered:
        report.checks.append(environment.ee_unanswered_status(live.unanswered))
    # Background-service / autostart is install-global, not output-dir-specific,
    # so it runs even under custom dirs (unlike the selected-preset check).
    if rc_text:
        try:
            report.checks.append(autostart_check(rc))
        except (OSError, RuntimeError) as exc:
            # An unreadable or looping config: say so rather than end the
            # report in a traceback.
            report.checks.append(CheckResult(DOCTOR_UNKNOWN, "Background service",
                "Whether EasyEffects starts at login couldn't be checked: "
                f"reading the startup settings failed ({exc})."))

    # 5. Hardware / codec context (folds in --speaker-info)
    report.speaker_info = report_speaker._gather_speaker_info()

    # 5b. The PipeWire clock the chain runs at, and whether the graph is
    #     dropping buffers. The *dropout* numbers stay facts, not checks: no
    #     quantum is known to be too small (docs/ee-to-pipewire.md keeps that
    #     regime on the unvalidated list), a client can legitimately pull the
    #     session down to min-quantum, and the xrun counter is cumulative,
    #     non-zero on healthy machines. So a WARN on those would fire with no
    #     fault and send the reader to change a session setting. What issue
    #     #84's paste lacked was the numbers, and a remote reader can weigh
    #     them.
    #
    #     The clock *rate* is the one carve-out, and it is a different kind of
    #     claim: not a heuristic about load but a measured, deterministic error
    #     in what we emit. Above 48 kHz EasyEffects resamples the convolver
    #     kernel without compensating its gain, so the preset is hot by the
    #     rate ratio (+11.8 dB at 192 kHz, isolated to the convolver;
    #     `r-convolver-resample-gain`). It still infers, because two of its
    #     three rate sources are settings rather than what ran. But it infers a
    #     configuration, not a fault, and the error it reports is arithmetic
    #     from that rate rather than a judgement about load. What it cannot do
    #     is fire on a graph at the rate we build for, which is the objection
    #     above. It reads the driver of whatever sink is current, so a machine
    #     playing to a high-rate external DAC raises it with the speaker path
    #     untouched. That is correct, since that is the graph the preset would
    #     run in, but it is why the copy never says "your speakers".
    pw_clock = session.read_settings()
    pw_xruns = session.read_xruns(sink=live.sink or "")
    pw_age = session.process_age("pipewire")
    # pgrep -x takes the name as a pattern: the Nix-wrapped name too.
    ee_age = session.process_age(ee_socket.PROCESS_PATTERN)
    # Which server those numbers describe, probed once here beside them.
    pw_version = session.pipewire_version()
    # The running daemon when the graph named it, the installed binary
    # otherwise: same order as the filter-chain doctor, same probe.
    wp_version = live.wireplumber or session.wireplumber_version()
    unread = _pipewire_unread_check(pw_clock, pw_xruns)
    if unread is not None:
        report.checks.append(unread)
    # Prefer the rate the driver actually ran at, falling back to the session
    # default when nothing played during the probe; both can be absent, and
    # the check returns None rather than reading either as zero.
    rate_check = environment.graph_rate_status(pw_xruns.running_rate,
                                               pw_clock.rate,
                                               pw_clock.force_rate)
    if rate_check is not None:
        report.checks.append(rate_check)

    # 6. Smart-amp firmware gate — upstream of the whole preset (issue #17)
    gate_check = environment.firmware_gate_status(
        report.speaker_info.firmware_gates,
        report.speaker_info.firmware_gates_checked)
    if gate_check is not None:
        report.checks.append(gate_check)

    # 7. A woofer pin the firmware hides, so half the speakers go unused
    #    upstream of the whole preset (issue #53)
    pin_check = report_speaker.speaker_pin_status(report.speaker_info)
    if pin_check is not None:
        report.checks.append(pin_check)

    # 7b. The neighbouring class: a speaker pin routed through a widget with
    #     no volume amp, observed in the codec dump this report prints below
    route_check = report_speaker.speaker_route_status(report.speaker_info)
    if route_check is not None:
        report.checks.append(route_check)

    # 7c. The same fault with no table row behind it (issue #95)
    level_check = report_speaker.fixed_level_status(report.speaker_info)
    if level_check is not None:
        report.checks.append(level_check)

    # 8. Kernel age — speaker-amp fixes land kernel-side (issue #33). The
    # table is Linux's series, so FreeBSD's 15.1 would read as a new kernel.
    if not host.live_freebsd():
        report.checks.append(
            environment.kernel_age_status(report.speaker_info.kernel))

    report.facts = {
        "ee_version": (".".join(map(str, ee_version)) if ee_version
                       else "unknown")
                      + (f" (via {source})" if source else ""),
        "ee_running": _ee_running_fact(live),
        "install": "Flatpak" if ee_paths.USE_FLATPAK else "native",
        "output_dir": doctor.tilde(output_dir),
        "irs_dir": doctor.tilde(irs_dir),
        # Every file in the folder, ours or not: the `Install:` row of
        # `=== EasyEffects setup ===` counts folder contents, and the folded
        # preset line explains the difference.
        "preset_count": len(generated_names) + foreign + len(unreadable),
        "foreign_preset_count": foreign,
        "bypass_preset_present": bypass_present,
        "irs_count": len(irs_stems),
        "rc_path": doctor.tilde(rc_path),
        "rc_present": bool(rc_text),
        "selected_preset": live.preset or (""  if live.preset_is_live
                                           else rc.get("fallback_preset", "")),
        "selected_is_live": live.preset_is_live,
        "autostart_on_login": rc.get("autostart_on_login", False),
        "service_mode": rc.get("service_mode", True),
        "output_device": live.sink,
        "output_reason": live.sink_reason,
        "output_device_source": live.sink_source,
        "output_is_speaker": live.system_output_is_speaker,
        "output_label": live.sink_label,
        "output_volume": (sinks.level_reading(live.sink_level)
                          if live.sink_level is not None else ""),
        "output_muted": output_muted,
        "output_plugins": rc.get("output_plugins", []),
        "bypass": live.bypass,
        "bypass_is_live": live.bypass_is_live,
        "pw_clock": pw_clock,
        "pipewire_version": pw_version,
        "wireplumber_version": wp_version,
        "pw_xruns": pw_xruns,
        "pw_age": pw_age,
        "ee_age": ee_age,
    }
    return report


_NO_SINK_TAIL = ", and EasyEffects has no saved output to fall back on"


def _ee_running_fact(live) -> bool | None:
    """The `running:` value: pgrep's answer, outranked by live proof.

    A socket reply only a running daemon can give must not sit three rows
    below "running: no" or "unknown" (/copy-audit 2026-08-30). pgrep -x can
    also genuinely miss a wrapped binary the socket still answers for."""
    if live.preset_is_live or live.bypass_is_live:
        return True
    return ee_socket.easyeffects_running()


def autostart_check(rc: dict) -> CheckResult:
    """`environment.autostart_status` fed with what this session shows.

    EasyEffects' own autostart entry is its toggle, so finding it reads as the
    toggle being on, whatever the rc last saved."""
    processes = ee_autostart.own_processes()
    launch = ee_autostart.background_launch_source(processes)
    toggle_unsaved = launch.is_toggle and not rc.get("autostart_on_login")
    if launch.is_toggle:
        rc = {**rc, "autostart_on_login": True}
    return environment.autostart_status(
        rc, launched_by=launch.source, toggle_unsaved=toggle_unsaved,
        service_argv=ee_autostart.service_mode_launch(processes),
        launch_service_mode=launch.service_mode,
        launch_autostart_entry=launch.autostart_entry,
        compositor=launch.compositor, startup_hint=launch.startup_hint)


def background_service_tip(rc: dict) -> CheckResult | None:
    """The Background service result a normal run repeats, or None.

    The WARN and the UNKNOWN both: the UNKNOWN's own sentence hedges what the
    check can't see, so repeating it is safe, and staying silent there let a
    preset that won't survive a reboot pass unremarked. The run prints the
    check's own sentence and steps, so what it names is what the check found.
    With both toggles on, the session is probed unless the desktop is known
    not to be a compositor's: on a compositor session the toggle alone is no
    PASS."""
    # A Tip is never worth a failed run: an unreadable or looping config
    # skips it rather than end the run in a traceback.
    try:
        if (rc.get("autostart_on_login") and rc.get("service_mode")
                and ee_autostart.desktop_runs_autostart_entries()):
            return None
        check = autostart_check(rc)
    except (OSError, RuntimeError):
        return None
    return check if check.status in (DOCTOR_WARN, DOCTOR_UNKNOWN) else None


def _pipewire_unread_check(clock_settings, xruns) -> CheckResult | None:
    """UNKNOWN when nothing PipeWire-side could be read.

    It mirrors the filter-chain doctor's `PipeWire` check, so this report's
    verdict can't say "nothing failed" while the whole `=== PipeWire ===`
    section above reads "not read" (/user-review 2026-08-30). Fires only when
    *both* probes came back empty: one tool missing is a package, not a dead
    server."""
    if not (clock_settings and clock_settings.reason
            and xruns and xruns.reason):
        return None
    return CheckResult(
        DOCTOR_UNKNOWN, "PipeWire",
        f"nothing PipeWire-side could be read ({clock_settings.reason}; "
        f"{xruns.reason}) — {layout.DAEMON_HINT} If there is no sound at "
        "all, that is the problem to fix before any preset.")


def _pipewire_lines(f: dict) -> list[str]:
    """The `=== PipeWire ===` body: where the sound goes, the clock it runs
    on, and whether the graph drops buffers.

    It is the audio server's side, printed above EasyEffects' because a
    check's detail names the sink and a crackle report needs the clock and
    the dropouts beside it (issue #84)."""
    saved = " (from saved config)"
    lines: list[str] = []
    if f.get("pipewire_version") and f.get("wireplumber_version"):
        lines += layout.version_rows(f["pipewire_version"],
                                     f["wireplumber_version"], layout.GUTTER)
    if f.get("output_device"):
        # Whichever sink this names can be a Bluetooth one: the live default
        # follows the headset on connect exactly as EE's own record did. So
        # this stays the one redacted node name on a path the issue form asks
        # for whole.
        source = {"live": "", "pinned": " (pinned in EasyEffects)"}.get(
            f.get("output_device_source", "saved"), saved)
        lines += layout.output_sink_rows(
            f.get("output_label", ""), doctor.no_bt_address(f["output_device"]),
            source, layout.GUTTER)
        lines += layout.volume_rows(f.get("output_volume", ""), layout.GUTTER)
    elif f.get("output_device_source") == "pinned":
        # A parsed rc that pins no device is a "none", not a failed probe:
        # nothing here went unread, and "not read" would send a triager
        # hunting a dead probe that never died (/copy-audit 2026-08-30).
        lines += layout.output_sink_rows(
            "", "", "", layout.GUTTER,
            none="EasyEffects is pinned to an output but its config names "
                 "no device")
    else:
        # No name from either source. The row survives and says why, with
        # this path's context: the rc was the fallback and named nothing.
        lines += layout.output_sink_rows("", "", _NO_SINK_TAIL, layout.GUTTER,
                                         reason=f.get("output_reason", ""))
    # Both rows come straight from PipeWire's own tools (`pw-metadata -n
    # settings`, `pw-top -b -n 7`), rendered by the frame both doctors share.
    if f.get("pw_clock") is not None:
        lines += layout.clock_rows(f["pw_clock"], f.get("pw_xruns"), layout.GUTTER)
    if f.get("pw_xruns") is not None:
        lines += layout.dropouts_rows(f["pw_xruns"], f.get("pw_age"),
                                      f.get("ee_age"), layout.GUTTER)
    return lines


def _setup_lines(f: dict) -> list[str]:
    """The `=== EasyEffects setup ===` body: the install this tool wrote
    into, then, after a group break, what EasyEffects is doing with it now.
    Labels pad to `doctor_layout.GUTTER` so the values line up. No `Tool:` row: the
    report's first line already carries the version."""
    # Rows below come from whichever source is authoritative for that value,
    # so a row EasyEffects could have answered live but didn't says where it
    # came from, including when EE isn't running at all. Stated once up top
    # instead, the rows would read identically whether or not the value was
    # confirmed. The closing block's bypass reminder, which is dropped only on
    # a live reading, would then look arbitrary next to a bypass line equally
    # sure of itself either way.
    saved = " (from saved config)"
    running = f.get("ee_running")
    # Three states, not two: pgrep can be missing, denied or hung, and "no"
    # there would be wrong in the direction that reassures.
    running_txt = ("unknown (pgrep couldn't be run)" if running is None
                   else "yes" if running else "no")
    lines = layout.wrapped_row(
        "EasyEffects",
        f"{f.get('ee_version', '?')}; running: {running_txt}; "
        f"service mode {'on' if f.get('service_mode') else 'off'}, "
        f"autostart {'on' if f.get('autostart_on_login') else 'off'}", layout.GUTTER)
    # Both counts are what the folders hold, including the bypass preset,
    # presets the user put there and stray .irs files. So neither is derived
    # from the other. An earlier wording, "Presets sharing impulse files",
    # explained the gap with a relationship these counts don't establish.
    lines += layout.wrapped_row(
        "Install",
        f"{f.get('install')} — writes to {f.get('output_dir')}; "
        f"{f.get('preset_count', 0)} preset files and "
        f"{f.get('irs_count', 0)} impulse files in the folders", layout.GUTTER)
    lines.append(layout.row(
        "Config",
        f"{f.get('rc_path')} ({'present' if f.get('rc_present') else 'absent'})",
        layout.GUTTER))
    live: list[str] = []
    if f.get("selected_preset"):
        # `Selected preset:`, not `Selected:`, and the name quoted as every
        # other mention of one in this report is. Bare, the bypass preset
        # would render as "Selected: Nothing", which reads as "nothing is
        # selected" and gives no hint the row is about an EasyEffects preset
        # at all. The label is what carries that. It is the widest in the
        # block, and `doctor_layout.GUTTER` is sized for it.
        #
        # The row says what the thing *is*; whether it should be loaded is
        # the check's to say. In particular not "the bypass preset" here:
        # that word belongs to `Global bypass:` below, EasyEffects' own
        # toggle, and spending it on a preset name would make the two rows
        # read as if they contradicted each other.
        live.append(layout.row("Selected preset", f"'{f['selected_preset']}'",
                               layout.GUTTER)
                    + ("" if f.get("selected_is_live") else saved))
    # No live source exists for the chain, so it is always the saved copy,
    # worth marking next to rows that aren't. Wrapped because a full chain is
    # seven plugin names and ran to ~145 columns on one line. Continuations
    # land on the same gutter as the values above. break_on_hyphens is off
    # for the same reason `_cprint_wrapped` turns it off: a plugin name split
    # across lines stops being greppable.
    if f.get("output_plugins"):
        width = console._wrap_width()
        chain = textwrap.wrap(
            ", ".join(f["output_plugins"]),
            width=width, break_on_hyphens=False,
            initial_indent=layout.row("Active chain", "", layout.GUTTER),
            subsequent_indent=" " * layout.GUTTER)
        # The marker is appended after wrapping, not wrapped with the list:
        # split across lines it reads as part of the last plugin name
        # ("limiter#0 (from" / "saved config)").
        if len(chain[-1]) + len(saved) <= width:
            chain[-1] += saved
        else:
            chain.append(" " * layout.GUTTER + saved.strip())
        live += chain
    # Prints even when off: "is it bypassed?" is the first question behind
    # "I hear no difference", and a positive "off" answers it. `Global
    # bypass:`, not `Bypass:`, because this is EasyEffects' one power-button
    # toggle. The short label would collide with the bypass *preset* two
    # rows up: a reader would meet the same word for two things and have to
    # work out that "'Nothing' is the expected bypass" and "Bypass: off" are
    # not contradicting. It is also what the closing block calls it.
    if f.get("bypass_is_live") or f.get("rc_present"):
        live.append(layout.row("Global bypass", "on" if f.get("bypass") else "off",
                               layout.GUTTER)
                    + ("" if f.get("bypass_is_live") else saved))
    if live:
        lines += [""] + live   # the group break: install above, live state below
    return lines


def _environment_lines(f: dict) -> list[str]:
    """Both inventory blocks in print order as one list: the PipeWire rows,
    then the EasyEffects setup.

    For tests and for anyone who wants the whole inventory at once. The
    report prints them as two sections."""
    return _pipewire_lines(f) + _setup_lines(f)


def _collapse_preset_checks(checks: list[CheckResult], *,
                           bypass_present: bool = False,
                           foreign: int = 0) -> list[CheckResult]:
    """Fold a run of passing per-preset checks into one line.

    A machine can have dozens of profiles, and a screenful of identical PASS
    lines buries everything else; any preset with a problem is still listed
    individually, in place of the run. The collapsed line is a `CheckResult`
    carrying no detail, so it renders through the same printer as every other
    check rather than a hand-built copy of its format.

    **Only passes are ever folded**: `problems` is appended whole. That is
    what lets the summary count the returned list rather than the original:
    FAIL, WARN and UNKNOWN totals are identical either way, and the verdict
    reads the same statuses either way. The count of presets behind the
    folded line lives in that line's own label, beside the thing it counts.
    Carried in the summary instead, it would not reconcile with the lines on
    screen.
    """
    presets = [c for c in checks if c.label.startswith("Preset ")]
    problems = [c for c in presets if c.status != DOCTOR_PASS]
    passing = len(presets) - len(problems)

    shown: list[CheckResult] = []
    folded = False
    for c in checks:
        if not c.label.startswith("Preset "):
            shown.append(c)
        elif not folded:
            folded = True
            if passing:
                # The detail reconciles the one number this line cannot
                # explain by itself: the preset count on the `Install:` row
                # of `=== EasyEffects setup ===` above includes the bypass
                # preset (no filters, nothing to check) and any presets the
                # user put there themselves, which this tool doesn't judge.
                # The summary needs no reconciling here: it counts the lines
                # it printed.
                #
                # The label says "passed", not "load their impulse file": a
                # preset can fail this check for reasons that have nothing to
                # do with an impulse file, including having no convolver at
                # all. The detail may say it, because it speaks for the
                # passing ones only, and PASS is exactly that
                # (`check_preset_kernel`). Past tense so it still reads at
                # one preset, which "1 of 1 pass" does not.
                detail = ("Every one of them loads its speaker-correction "
                          "impulse file.")
                if bypass_present:
                    detail += (f" The '{autoload.BYPASS_PRESET_NAME}' bypass "
                               "preset isn't among them — it has no filters "
                               "by design.")
                if foreign:
                    one = foreign == 1
                    detail += (f" {foreign} other preset file{'' if one else 's'}"
                               f" in the folder {'is' if one else 'are'}n't this"
                               f" tool's, so nothing here checked "
                               f"{'it' if one else 'them'}.")
                shown.append(CheckResult(
                    DOCTOR_PASS,
                    f"Presets ({passing} of {len(presets)} passed)",
                    detail))
            shown += problems
    return shown


def _print_doctor_report(report: environment.DoctorReport) -> None:
    """Print a compact, paste-safe diagnostic report."""
    layout.print_report_header(version.get_version())
    if report.speaker_info is not None:
        report_speaker._print_speaker_info(report.speaker_info)
    pipewire = _pipewire_lines(report.facts)
    if pipewire:
        layout.print_environment(pipewire, "=== PipeWire ===")
    layout.print_environment(_setup_lines(report.facts), "=== EasyEffects setup ===")
    layout.print_check_block("=== EasyEffects doctor ===",
                             _collapse_preset_checks(
                                 report.checks,
                                 bypass_present=report.facts.get(
                                     "bypass_preset_present", False),
                                 foreign=report.facts.get(
                                     "foreign_preset_count", 0)))
    # What the doctor can't see — guide the user through the manual checks.
    # The bypass line drops out once we have asked the daemon and it said off:
    # sending someone to verify a setting we just read is how a closing block
    # teaches people to skip it. When bypass is genuinely on, a check says so
    # above and this stops being the place it's raised.
    closing = [
        ("dim", "If you still hear no difference between the preset and bypass:"),
        ("dim", "  • In EasyEffects, toggle the preset off/on to A/B it."),
    ]
    if not report.facts.get("bypass_is_live"):
        closing.append(
            ("dim", "  • Make sure global bypass (the power-button icon, top bar) is OFF."))
    # Same rule for the sink half: we print which output PipeWire is using, and
    # when that is one of the machine's own speakers there is nothing left for
    # the reader to confirm. The volume half always stays: no level we read
    # tells us what the reader can hear.
    # Unless the "Output volume" check already said the output is muted: then
    # the bullet repeats a finding as a chore (/user-review 2026-10-28).
    muted = report.facts.get("output_muted")
    if not (muted and report.facts.get("output_is_speaker")):
        closing.append(
            ("dim", "  • Confirm the volume is up.")
            if report.facts.get("output_is_speaker")
            else ("dim", "  • Confirm system output is the speaker sink.")
            if muted
            else ("dim", "  • Confirm system output is the speaker sink and "
                         "volume is up."))
    layout.print_closing(tuple(closing))


def report_doctor(args) -> None:
    """--doctor entry point: run environment self-diagnostics and print them."""
    report = _gather_doctor_report(args.output_dir, args.irs_dir,
                                   ee_paths.DEFAULT_EASYEFFECTS_RC,
                                   custom_dirs=ee_paths.uses_custom_dirs(
                                       args.output_dir, args.irs_dir),
                                   autoload_dir=args.autoload_dir)
    _print_doctor_report(report)


def _graph_rate_headline(dry_run: bool) -> str:
    """The end-of-run headline. The explanation itself comes from
    `environment.graph_rate_message`, so this path and --doctor cannot drift.
    `kernel_old_message` uses the same arrangement.

    "set to", never "running at": this arm reads `pw-metadata` only, because
    the rate the driver actually ran at costs a five-second `pw-top` window a
    generation run should not pay. The detail below says "is set to" / "is
    pinned to" for the same reason, and a headline claiming to know what ran
    would contradict it one line later.
    """
    presets = ("The presets this run would write are" if dry_run
               else "The presets above are")
    return (f"{presets} built for a {environment.SAMPLE_RATE} Hz graph, "
            "and yours isn't set to one.")


def _plays_presets_flatpak(answered) -> bool:
    """Is the EasyEffects that reads our presets the Flatpak?

    The install whose folders we write to, when it is there. ``answered``
    says which one replied to a version query, None for neither, and decides
    only when it isn't: with both installed, the other can be the one that
    replies, as a native one can't without a display.
    """
    ours = ee_paths.USE_FLATPAK
    if ee_paths.flatpak_app_installed() if ours else tool_env.which("easyeffects"):
        return ours
    other = answered()
    return ours if other is None else other


def require_effect_plugins(args, effects) -> "report_findings.Finding | None":
    """Refuse a run whose presets EasyEffects would play only part of.

    ``effects`` are the `ee_plugins.EFFECTS` names the presets will use. An
    error rather than a warning, as in ee_to_pipewire.py: the preset would
    still load and sound plausible, so a run that ended normally would leave
    the fault unnoticed (issue #194).

    Only for a plugin package the reader can install. What the distribution
    doesn't package comes back as a finding, and the run goes on.

    Passes when the plugins are there and when that couldn't be checked. So
    does a run writing outside EasyEffects' own folders, whose presets may be
    for another machine.
    """
    if not ee_paths.writes_into_ee_tree(args.output_dir, args.irs_dir):
        return None
    flatpak = _plays_presets_flatpak(lambda: _probe_ee_version().is_flatpak)
    missing = ee_plugins.missing(effects, flatpak)
    if not missing:
        return None
    unpackaged = environment.unpackaged_plugins(missing, flatpak)
    fixable = tuple(k for k in missing if k not in unpackaged)
    if not fixable:
        return environment.unpackaged_plugins_finding(unpackaged)
    failure = RuntimeError(environment.missing_plugins_error(fixable))
    failure.next_step = environment.missing_plugins_error_steps(fixable, flatpak)
    raise failure


def warn_ee_environment(args) -> "report_findings.Finding | None":
    """End-of-run check for a normal generation run: loudly warn if the
    installed EasyEffects can't use the presets we just wrote. Silent on the
    happy path. Reuses --doctor's probes; mirrors warn_speaker_firmware_gate.

    Returns the graph-rate finding when one is raised, so its ask reaches the
    closing block. Everything else here is a print, because everything else
    here is about the EasyEffects *install*, which the reader either has to
    fix before anything works or does not have to fix at all.
    """
    probe = _probe_ee_version()
    ee_version, found, ee_is_flatpak = (
        probe.version, probe.found, probe.is_flatpak)
    ver = environment.ee_version_status(ee_version, found, probe.silent,
                                        silent_is_flatpak=probe.silent_is_flatpak)

    if ver.status == DOCTOR_FAIL:
        vstr = ".".join(str(x) for x in ee_version)
        console.cprint("err", f"\n{'=' * 60}")
        console.cprint("err", f"⚠  EasyEffects {vstr} detected — these presets need EasyEffects 8.")
        print()
        console._cprint_wrapped("dim", environment.ee_v7_message(vstr))
        print()
        console.cprint("dim", "To fix, install EasyEffects 8:")
        # Asked, not listed: a hand-maintained list of which distros still
        # ship 7.x has no way of staying true. The machine's own package
        # manager answers the same question and can't go stale.
        for style, text in easyeffects_install_steps():
            console.cprint(style, text)
        return None

    if not found and probe.silent:
        # Installed but unreachable: say so, rather than sending someone off to
        # install what they already have (issue #46).
        # "written above" only holds on a run that wrote something: this check
        # is gated on --skip-ee-check alone, so on a dry run it would refer to
        # presets the same output twice says were not written.
        silent_message = (environment.ee_flatpak_silent_message
                          if probe.silent_is_flatpak
                          else environment.ee_silent_message)
        console.cprint("warn", "\n⚠  " + silent_message(
            probe.silent,
            " and doesn't affect what this run would write." if args.dry_run
            else " and doesn't affect the presets written above."))
    elif not found:
        console.cprint("warn", "\n⚠  Couldn't find EasyEffects — install version 8 to use these "
                       "presets (e.g. the Flathub Flatpak). Ignore if you're "
                       "generating for another machine.")

    # Install-location mismatch (only meaningful for the default EE dirs): the
    # detected EE build differs from where we wrote. Warn so the user can point
    # --output-dir/--irs-dir at the install they actually run.
    if (not ee_paths.uses_custom_dirs(args.output_dir, args.irs_dir)
            and ee_is_flatpak is not None and ee_is_flatpak != ee_paths.USE_FLATPAK):
        run_where = "Flatpak" if ee_is_flatpak else "native"
        where = "Flatpak" if ee_paths.USE_FLATPAK else "native"
        console.cprint("warn", f"\n⚠  Presets were written to the {where} EasyEffects "
                       f"location, but the {run_where} install was detected — if "
                       "that's the one you use, it won't see them (run --doctor).")

    # A graph above the rate we build at makes the preset we just wrote wrong,
    # not merely expensive (issue #84). So it belongs on the run that wrote
    # it, not only in a --doctor most users never type. Settings only: the
    # rate the driver actually ran at costs a five-second pw-top window, which
    # is the diagnostic's to pay and not a generation run's, so this arm reads
    # what the session is configured or pinned to and words itself that way.
    # Only meaningful when the EasyEffects that will play these presets is
    # THIS machine's. With none found, the run is generating for elsewhere
    # (the branch above says so), and this machine's clock describes a graph
    # the presets will never run on.
    if not found:
        return None
    clock = session.read_settings()
    if not clock.ok:
        return None
    finding = environment.graph_rate_finding(0, clock.rate, clock.force_rate)
    if finding is None:
        return None
    console.cprint("warn", "\n⚠  " + _graph_rate_headline(args.dry_run))
    print()
    # Not "dim". Every other wrapped body in this function explains an install
    # the reader still has to go and fix; this one explains a fault that is
    # already audible, and /user-review round 12 read the dimming as "footnote,
    # skip me" on exactly that basis.
    console._cprint_wrapped("warn", finding.detail)
    # The command rides its own unwrapped lines, as it does in the --doctor
    # check's `steps`: folded across two lines it stops being runnable.
    for style, text in environment.graph_rate_steps(clock.force_rate):
        console.cprint(style, text)
    return finding
