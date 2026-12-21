"""Speaker-sink detection for autoload / smart-filter targeting.

Covers the tiered detection added for issue #18 (a Lenovo IdeaPad Pro 5
14AHP9 whose internal speaker is mis-tagged ``audio-card-analog`` instead of
``audio-speakers`` because it falls back to the generic HDA ``HiFi-analog.conf``
UCM2 profile, which sets no ``DeviceIcon``).

The single ``pw-dump`` boundary is ``_enumerate_audio_sinks()``; every test
monkeypatches it to feed synthetic sink lists, except one that patches
``subprocess.run`` directly to exercise the JSON parse + error guards. No test
touches a real PipeWire daemon, and interactive paths are guarded so nothing
ever blocks.
"""

from __future__ import annotations

import builtins
import json
import sys
import subprocess

import pytest

from lib.pipewire import install as pw
from lib import console, doctor, tool_env
from lib.data import speaker_pin_quirks
from lib.data import speaker_route_quirks
from lib.doctor import DOCTOR_WARN
from lib.hardware import amps, codecs, speakers
# Aliased: several tests bind a local named `sinks` for a synthetic sink
# list, which would shadow the module.
from lib.hardware import sinks as hw_sinks
from lib.report import environment
# Aliased like the generator's own import, and for the same reason: one
# letter apart from lib.hardware.speakers above.
from lib.report import speaker as report_speaker


# --- Synthetic sinks (in the _enumerate_audio_sinks() dict shape) -----------

STRICT_SPEAKER = {
    "name": "alsa_output.pci-0000_00_1f.3.analog-stereo",
    "description": "Built-in Audio Analog Stereo",
    "profile": "Analog Stereo",
    "icon_name": "audio-speakers",
    "bus": "pci",
    "api": "alsa",
}

# Issue #18: internal speaker mis-tagged as a generic analog card.
IDEAPAD_ANALOG = {
    "name": "alsa_output.pci-0000_63_00.6.analog-stereo",
    "description": "Ryzen HD Audio Controller Analog Stereo",
    "profile": "Analog Stereo",
    "icon_name": "audio-card-analog",
    "bus": "pci",
    "api": "alsa",
}

HDMI_SINK = {
    "name": "alsa_output.pci-0000_00_1f.3.hdmi-stereo",
    "description": "Built-in Audio Digital Stereo (HDMI)",
    "profile": "Digital Stereo (HDMI)",
    "icon_name": "video-display",
    "bus": "pci",
    "api": "alsa",
}

IEC958_SINK = {
    "name": "alsa_output.pci-0000_00_1f.3.iec958-stereo",
    "description": "Built-in Audio Digital Stereo (IEC958)",
    "profile": "Digital Stereo (IEC958)",
    "icon_name": "audio-card-analog",  # icon doesn't save it — name does
    "bus": "pci",
    "api": "alsa",
}

BLUEZ_SINK = {
    "name": "bluez_output.AA_BB_CC_DD_EE_FF.1",
    "description": "Some Bluetooth Headphones",
    "profile": "",
    "icon_name": "audio-headset",
    "bus": "",
    "api": "bluez5",
}

USB_HEADSET = {
    "name": "alsa_output.usb-Generic_USB_Headset-00.analog-stereo",
    "description": "USB Headset Analog Stereo",
    "profile": "Analog Stereo",
    "icon_name": "audio-headset",
    "bus": "usb",
    "api": "alsa",
}

# A digital output whose node.name lacks the usual hdmi/iec958 token but whose
# profile description marks it digital — must still be excluded (F3).
SPDIF_SINK = {
    "name": "alsa_output.pci-0000_00_1f.3.pro-output-0",
    "description": "Built-in Audio Digital Stereo (S/PDIF)",
    "profile": "Digital Stereo (S/PDIF)",
    "icon_name": "audio-card-analog",
    "bus": "pci",
    "api": "alsa",
}

# A second internal analog sink that is NOT a headset (e.g. a USB DAC) — a
# legitimate relaxed candidate, used for the ambiguous case.
USB_DAC_ANALOG = {
    "name": "alsa_output.usb-Some_DAC-00.analog-stereo",
    "description": "Some USB DAC Analog Stereo",
    "profile": "Analog Stereo",
    "icon_name": "audio-card-analog",
    "bus": "usb",
    "api": "alsa",
}


def _patch_sinks(monkeypatch, sinks):
    """Make both converters' detection see `sinks` (single pw-dump boundary)."""
    monkeypatch.setattr(hw_sinks, "_enumerate_audio_sinks", lambda: list(sinks))


VIRTUAL_SINK = {
    "name": "easyeffects_sink",
    "description": "EasyEffects Sink",
    "profile": "",
    "icon_name": "",
    "bus": "",
    "api": "",
}


def test_sink_kind_separates_a_confident_no_from_dont_know(monkeypatch):
    """The end-of-run reload declines only on 'other' (lib/preset/reload.py):
    an ALSA or Bluetooth node the speaker classifier excluded. A virtual
    sink, a name the enumeration lacks, or a failed probe is 'unknown' — it
    says nothing about where the audio comes out."""
    bt = {"name": "bluez_output.AA_BB.1", "description": "Buds", "profile": "",
          "icon_name": "audio-headset-bluetooth", "bus": "bluetooth", "api": "bluez5"}
    _patch_sinks(monkeypatch, [STRICT_SPEAKER, HDMI_SINK, bt, VIRTUAL_SINK])
    assert hw_sinks.sink_kind(STRICT_SPEAKER["name"]) == "speaker"
    assert hw_sinks.sink_kind(HDMI_SINK["name"]) == "other"
    assert hw_sinks.sink_kind(bt["name"]) == "other"
    assert hw_sinks.sink_kind(VIRTUAL_SINK["name"]) == "unknown"
    assert hw_sinks.sink_kind("alsa_output.not-enumerated") == "unknown"
    _patch_sinks(monkeypatch, [])
    assert hw_sinks.sink_kind(STRICT_SPEAKER["name"]) == "unknown"


def test_sink_kind_relaxed_tier_is_a_speaker_too(monkeypatch):
    """Issue #18: no tagged speaker → the relaxed analog output is the
    speaker, for the reload as for --autoload."""
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, HDMI_SINK])
    assert hw_sinks.sink_kind(IDEAPAD_ANALOG["name"]) == "speaker"
    assert hw_sinks.is_internal_speaker(IDEAPAD_ANALOG["name"])
    assert not hw_sinks.is_internal_speaker(VIRTUAL_SINK["name"])


def _set_tty(monkeypatch, *, stdin=True, stdout=True):
    """Force stdin/stdout isatty() — a prompt requires both to be TTYs."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


# --- Classification ---------------------------------------------------------

@pytest.mark.parametrize("sink,expected", [
    (STRICT_SPEAKER, "strict"),
    (IDEAPAD_ANALOG, "relaxed"),
    (USB_DAC_ANALOG, "relaxed"),
    (HDMI_SINK, "excluded"),
    (IEC958_SINK, "excluded"),
    (SPDIF_SINK, "excluded"),  # digital by profile description, not by node.name
    (BLUEZ_SINK, "excluded"),
    (USB_HEADSET, "excluded"),
])
def test_classify_sink(sink, expected):
    assert hw_sinks._classify_sink(sink) == expected


def test_classify_excludes_virtual_sink():
    """Non-alsa_output nodes (virtual / our own chain) are never relaxed."""
    virtual = {"name": "effect_input.dolby", "icon_name": "", "bus": "", "api": ""}
    assert hw_sinks._classify_sink(virtual) == "excluded"


# --- select_speaker_sinks tiers ---------------------------------------------

def test_strict_match_wins(monkeypatch):
    """A correctly-tagged speaker takes the strict tier even alongside analog."""
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, STRICT_SPEAKER])
    sel = hw_sinks.select_speaker_sinks()
    assert sel["tier"] == "strict"
    assert [s["name"] for s in sel["selected"]] == [STRICT_SPEAKER["name"]]
    # selected carries the full enumerated dict (autoload reads name/desc/profile).
    assert sel["selected"][0]["profile"] == STRICT_SPEAKER["profile"]


def test_relaxed_single_ideapad(monkeypatch):
    """No strict tag → the lone internal analog sink is the relaxed pick."""
    _patch_sinks(monkeypatch, [HDMI_SINK, IDEAPAD_ANALOG, BLUEZ_SINK])
    sel = hw_sinks.select_speaker_sinks()
    assert sel["tier"] == "relaxed"
    assert [s["name"] for s in sel["selected"]] == [IDEAPAD_ANALOG["name"]]


def test_exclusions_yield_none(monkeypatch):
    """HDMI / iec958 / headset / bluez only → no candidate at all."""
    _patch_sinks(monkeypatch, [HDMI_SINK, IEC958_SINK, USB_HEADSET, BLUEZ_SINK])
    sel = hw_sinks.select_speaker_sinks()
    assert sel["tier"] == "none"
    assert sel["selected"] == []
    # all_sinks is preserved for diagnostics.
    assert len(sel["all_sinks"]) == 4


# --- What the diagnostics may say out loud ---------------------------------
#
# The listings below are printed under a call to action that asks the reader to
# paste them into a public issue, and the widest of them prints every sink in
# the graph. A Bluetooth node name is the device's MAC address, so it is
# rendered out — the prefix and profile stay, since "a Bluetooth sink exists"
# is the part with triage value.

def test_sink_listing_prints_no_bluetooth_address(monkeypatch, capsys):
    """The `tier == "none"` path lists *every* sink, headsets included."""
    _patch_sinks(monkeypatch, [HDMI_SINK, USB_HEADSET, BLUEZ_SINK])
    hw_sinks._resolve_autoload_sinks([], dry_run=True)
    out = capsys.readouterr().out
    assert "AA_BB_CC_DD_EE_FF" not in out, (
        "a Bluetooth device's address reached a block the issue form asks "
        "users to paste whole; render it with doctor.no_bt_address() at the "
        "print"
    )
    # Presence still reported: the redaction takes the address, not the fact.
    assert "bluez_output.<mac>.1" in out


"""A Bluetooth *speaker* reaches the strict tier: `_classify_sink` returns
"strict" on device.icon_name=audio-speakers before it excludes bluez. So
"your built-in speakers" can name a headset, and the sink lists the PipeWire
scripts print are not speakers-only."""
BT_SPEAKER = dict(BLUEZ_SINK, icon_name="audio-speakers")


def test_a_bluetooth_speaker_is_autodetected_but_not_printed_raw(monkeypatch):
    """The detector must keep the real name — it goes in the conf — so the
    redaction belongs at the print."""
    _patch_sinks(monkeypatch, [BT_SPEAKER])
    name, warnings = pw._autodetect_speaker_sink()
    assert name == BLUEZ_SINK["name"], "the conf needs the real target"
    assert doctor.no_bt_address(name) == "bluez_output.<mac>.1"


def test_multiple_speaker_sinks_warning_redacts(monkeypatch):
    """Two strict-tier candidates → the "pass --target-sink to pick one"
    warning, which both PipeWire scripts print to the user."""
    _patch_sinks(monkeypatch, [STRICT_SPEAKER, BT_SPEAKER])
    name, warnings = pw._autodetect_speaker_sink()
    assert name is None and warnings
    joined = " ".join(warnings)
    assert "AA_BB_CC_DD_EE_FF" not in joined
    assert STRICT_SPEAKER["name"] in joined, "ordinary names stay typeable"


def test_a_typed_sink_name_is_echoed_verbatim(monkeypatch, capsys):
    """The reader's own argument, not something the tool discovered. Redacting
    it would hide the one-character mistake this message exists to catch."""
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG])
    hw_sinks._resolve_autoload_sinks(["bluez_output.AA_BB_CC_DD_EE_FF.1"],
                                     dry_run=True)
    assert "AA_BB_CC_DD_EE_FF" in capsys.readouterr().out


def test_sink_listing_keeps_ordinary_names_intact(monkeypatch, capsys):
    """The redaction is anchored on the bluez_ prefix, so a normal sink name —
    which triage needs verbatim to reproduce a `--autoload-sink` — is
    untouched."""
    _patch_sinks(monkeypatch, [HDMI_SINK, USB_HEADSET])
    hw_sinks._resolve_autoload_sinks([], dry_run=True)
    out = capsys.readouterr().out
    assert USB_HEADSET["name"] in out
    assert "<mac>" not in out


def test_relaxed_ambiguous_sorted_pci_first(monkeypatch):
    """Two internal analog sinks → relaxed tier, pci preferred over usb."""
    _patch_sinks(monkeypatch, [USB_DAC_ANALOG, IDEAPAD_ANALOG])
    sel = hw_sinks.select_speaker_sinks()
    assert sel["tier"] == "relaxed"
    names = [s["name"] for s in sel["selected"]]
    assert names == [IDEAPAD_ANALOG["name"], USB_DAC_ANALOG["name"]]


def test_empty_yields_none(monkeypatch):
    _patch_sinks(monkeypatch, [])
    sel = hw_sinks.select_speaker_sinks()
    assert sel["tier"] == "none"
    assert sel["all_sinks"] == []


# --- _enumerate_audio_sinks parse + error guards ----------------------------

def test_enumerate_parses_pwdump(monkeypatch):
    """The pw-dump JSON boundary maps props and drops non-Audio/Sink nodes."""
    dump = [
        {"info": {"props": {
            "media.class": "Audio/Sink",
            "node.name": IDEAPAD_ANALOG["name"],
            "node.description": IDEAPAD_ANALOG["description"],
            "device.profile.description": IDEAPAD_ANALOG["profile"],
            "device.icon_name": IDEAPAD_ANALOG["icon_name"],
            "device.bus": IDEAPAD_ANALOG["bus"],
            "device.api": IDEAPAD_ANALOG["api"],
        }}},
        {"info": {"props": {"media.class": "Audio/Source",
                            "node.name": "some.mic"}}},  # dropped
        {"info": {"props": {"media.class": "Video/Sink"}}},  # dropped
    ]

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout=json.dumps(dump), stderr="")

    monkeypatch.setattr(tool_env, "run", fake_run)
    sinks = hw_sinks._enumerate_audio_sinks()
    assert len(sinks) == 1
    # No Device object in the dump, so the route can't be resolved → "".
    assert sinks[0] == {**IDEAPAD_ANALOG, "route": "", "active_port": "",
                        "ports": []}


def test_sinks_from_dump_is_the_boundary_without_the_subprocess():
    """The PipeWire doctor labels its default sink off a dump it already
    holds, through the same reduce `_enumerate_audio_sinks` runs — so the
    pure half must accept a raw dump and reject a non-list one."""
    dump = [
        {"info": {"props": {"media.class": "Audio/Sink",
                            "node.name": IDEAPAD_ANALOG["name"],
                            "node.description": IDEAPAD_ANALOG["description"],
                            "device.api": "alsa"}}},
        {"info": {"props": {"media.class": "Audio/Sink",
                            "node.name": "bluez_output.AA.1",
                            "node.description": "Someone's AirPods",
                            "device.api": "bluez5"}}},
    ]
    sinks = hw_sinks.sinks_from_dump(dump)
    assert [s["name"] for s in sinks] == [IDEAPAD_ANALOG["name"], "bluez_output.AA.1"]
    assert hw_sinks.sink_label(sinks, IDEAPAD_ANALOG["name"]) == IDEAPAD_ANALOG["description"]
    assert hw_sinks.sink_label(sinks, "bluez_output.AA.1") == hw_sinks.BT_SINK_LABEL
    assert hw_sinks.sink_label(sinks, "alsa_output.gone") == ""
    assert hw_sinks.sinks_from_dump({"not": "a list"}) == []
    assert hw_sinks.sinks_from_dump(None) == []
    # pw-dump writes `"info": null` for an object that has gone away, on both
    # the Device pass (params) and the node pass (props). A live graph is a
    # moving target, so a sink listing must survive one without raising —
    # and still find the sinks that are there.
    for gone in ({"id": 9, "type": "PipeWire:Interface:Device", "info": None},
                 {"id": 9, "type": "PipeWire:Interface:Node", "info": None},
                 {"id": 9, "type": "PipeWire:Interface:Node",
                  "info": {"props": None}},
                 {"id": 9, "type": "PipeWire:Interface:Device",
                  "info": {"params": None}}):
        sinks = hw_sinks.sinks_from_dump([gone, *dump])
        assert [s["name"] for s in sinks] == [IDEAPAD_ANALOG["name"],
                                              "bluez_output.AA.1"], gone


def test_soft_mixer_is_read_out_of_a_dump_and_defaults_to_off(monkeypatch):
    """The soft-mixer flag masks the fixed-level warning. Only an explicit true
    counts; an unreadable session must read False, or the mask would silence
    the warning wherever pw-dump failed."""
    assert hw_sinks.soft_mixer_from_dump([]) is False
    assert hw_sinks.soft_mixer_from_dump(None) is False
    assert hw_sinks.soft_mixer_from_dump({"not": "a list"}) is False
    assert hw_sinks.soft_mixer_from_dump(
        [{"info": {"props": {"media.class": "Audio/Sink"}}}]) is False
    # pw-dump writes `"info": null` for an object that went away, and a
    # missing `props` is the same shape one level down. This runs on the
    # ordinary end-of-run warning path, so an AttributeError here would take
    # the run down *after* it had written the user's presets.
    assert hw_sinks.soft_mixer_from_dump([{"id": 42, "info": None}]) is False
    assert hw_sinks.soft_mixer_from_dump([{"id": 42, "info": {}}]) is False
    assert hw_sinks.soft_mixer_from_dump(
        [{"id": 42, "info": {"props": None}}]) is False
    assert hw_sinks.soft_mixer_from_dump([
        {"id": 42, "info": None},
        {"info": {"props": {"api.alsa.soft-mixer": True}}}]) is True
    # Both spellings a PipeWire config can produce, and on any object in the
    # graph — the rule is set per machine, and silence is the safe error.
    for value in (True, "true"):
        assert hw_sinks.soft_mixer_from_dump([
            {"info": {"props": {"node.name": "something.else"}}},
            {"info": {"props": {"api.alsa.soft-mixer": value}}}]) is True, value

    monkeypatch.setattr(hw_sinks, "_read_pw_dump", lambda: None)
    assert hw_sinks.soft_mixer_in_use() is False
    monkeypatch.setattr(hw_sinks, "_read_pw_dump", lambda: [
        {"info": {"props": {"api.alsa.soft-mixer": True}}}])
    assert hw_sinks.soft_mixer_in_use() is True


def test_enumerate_resolves_route_for_analog_stereo(monkeypatch):
    """#18: a classic analog-stereo card whose active output route is "Speaker".

    EasyEffects keys autoload on the route description, so 'route' must be
    "Speaker" even though the card *profile* is "Analog Stereo" — filing the
    entry under the profile is the bug that made the Nothing fallback win.
    """
    dump = [
        {"type": "PipeWire:Interface:Device", "id": 50, "info": {"params": {"Route": [
            {"direction": "Output", "device": 0, "description": "Speaker"},
            {"direction": "Input", "device": 1, "description": "Internal Microphone"},
        ]}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Sink",
            "node.name": IDEAPAD_ANALOG["name"],
            "node.description": IDEAPAD_ANALOG["description"],
            "device.profile.description": "Analog Stereo",
            "device.icon_name": IDEAPAD_ANALOG["icon_name"],
            "device.bus": "pci",
            "device.api": "alsa",
            "device.id": 50,
            "card.profile.device": 0,
        }}},
    ]

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout=json.dumps(dump), stderr="")

    monkeypatch.setattr(tool_env, "run", fake_run)
    sinks = hw_sinks._enumerate_audio_sinks()
    assert len(sinks) == 1
    assert sinks[0]["profile"] == "Analog Stereo"
    assert sinks[0]["route"] == "Speaker"


def test_enumerate_route_matches_profile_on_ucm_hifi(monkeypatch):
    """UCM 'HiFi' cards expose profile == route == "Speaker"; route stays "Speaker"
    (the dev-machine case — confirms the new resolution doesn't regress it)."""
    dump = [
        {"type": "PipeWire:Interface:Device", "id": 48, "info": {"params": {"Route": [
            {"direction": "Output", "device": 3, "description": "Speaker"},
        ]}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Sink",
            "node.name": "alsa_output.pci-0000_00_1f.3.HiFi__Speaker__sink",
            "node.description": "Speaker",
            "device.profile.description": "Speaker",
            "device.icon_name": "audio-speakers",
            "device.bus": "pci",
            "device.api": "alsa",
            "device.id": 48,
            "card.profile.device": 3,
        }}},
    ]

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout=json.dumps(dump), stderr="")

    monkeypatch.setattr(tool_env, "run", fake_run)
    sinks = hw_sinks._enumerate_audio_sinks()
    assert sinks[0]["profile"] == "Speaker"
    assert sinks[0]["route"] == "Speaker"


def test_enumerate_route_empty_when_unresolved(monkeypatch):
    """No matching Output route (only an Input route here) → 'route' is "".

    The profile is deliberately NOT used as a fallback: keying an autoload entry
    on the profile is exactly the #18 mismatch, so the caller skips such sinks.
    """
    dump = [
        {"type": "PipeWire:Interface:Device", "id": 7, "info": {"params": {"Route": [
            {"direction": "Input", "device": 0, "description": "Mic"},
        ]}}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Sink",
            "node.name": "alsa_output.usb-Some_DAC-00.analog-stereo",
            "node.description": "Some USB DAC Analog Stereo",
            "device.profile.description": "Analog Stereo",
            "device.icon_name": "audio-card-analog",
            "device.bus": "usb",
            "device.api": "alsa",
            "device.id": 7,
            "card.profile.device": 0,
        }}},
    ]

    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout=json.dumps(dump), stderr="")

    monkeypatch.setattr(tool_env, "run", fake_run)
    sinks = hw_sinks._enumerate_audio_sinks()
    assert sinks[0]["profile"] == "Analog Stereo"
    assert sinks[0]["route"] == ""


@pytest.mark.parametrize("exc", [
    FileNotFoundError("pw-dump"),
    subprocess.TimeoutExpired("pw-dump", 5),
])
def test_enumerate_subprocess_errors_return_empty(monkeypatch, exc):
    def fake_run(*a, **k):
        raise exc
    monkeypatch.setattr(tool_env, "run", fake_run)
    assert hw_sinks._enumerate_audio_sinks() == []


def test_enumerate_bad_json_returns_empty(monkeypatch):
    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout="not json", stderr="")
    monkeypatch.setattr(tool_env, "run", fake_run)
    assert hw_sinks._enumerate_audio_sinks() == []


def test_enumerate_non_list_json_returns_empty(monkeypatch):
    """Valid JSON that isn't an array (e.g. an error object) must not crash."""
    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout='{"error": "oops"}', stderr="")
    monkeypatch.setattr(tool_env, "run", fake_run)
    assert hw_sinks._enumerate_audio_sinks() == []


# --- _prompt_pick_sink guards -----------------------------------------------

def test_prompt_pick_skips_when_stdin_not_tty(monkeypatch):
    _set_tty(monkeypatch, stdin=False, stdout=True)
    # input() must never be called when stdin isn't a TTY.
    monkeypatch.setattr(builtins, "input",
                        lambda *a: pytest.fail("prompted on non-TTY stdin"))
    assert hw_sinks._prompt_pick_sink([IDEAPAD_ANALOG, USB_DAC_ANALOG]) is None


def test_prompt_pick_skips_when_stdout_piped(monkeypatch):
    # Piping stdout (`--autoload | cat`) leaves stdin a TTY but must NOT prompt,
    # or the program blocks on a prompt the user may not see.
    _set_tty(monkeypatch, stdin=True, stdout=False)
    monkeypatch.setattr(builtins, "input",
                        lambda *a: pytest.fail("prompted with stdout piped"))
    assert hw_sinks._prompt_pick_sink([IDEAPAD_ANALOG, USB_DAC_ANALOG]) is None


@pytest.mark.parametrize("answer,expected_idx", [("1", 0), ("2", 1)])
def test_prompt_pick_valid(monkeypatch, answer, expected_idx):
    _set_tty(monkeypatch)
    monkeypatch.setattr(builtins, "input", lambda *a: answer)
    cands = [IDEAPAD_ANALOG, USB_DAC_ANALOG]
    assert hw_sinks._prompt_pick_sink(cands) is cands[expected_idx]


@pytest.mark.parametrize("answer", ["", "abc", "0", "3", "-1"])
def test_prompt_pick_invalid_or_empty_skips(monkeypatch, answer):
    _set_tty(monkeypatch)
    monkeypatch.setattr(builtins, "input", lambda *a: answer)
    assert hw_sinks._prompt_pick_sink([IDEAPAD_ANALOG, USB_DAC_ANALOG]) is None


def test_prompt_pick_eof_skips(monkeypatch):
    _set_tty(monkeypatch)
    def raise_eof(*a):
        raise EOFError
    monkeypatch.setattr(builtins, "input", raise_eof)
    assert hw_sinks._prompt_pick_sink([IDEAPAD_ANALOG, USB_DAC_ANALOG]) is None


# --- _resolve_autoload_sinks ------------------------------------------------

def test_resolve_override_short_circuits_detection(monkeypatch):
    """--autoload-sink resolves via pw-dump lookup, never via select_*()."""
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, HDMI_SINK])
    monkeypatch.setattr(hw_sinks, "select_speaker_sinks",
                        lambda: pytest.fail("detection consulted despite override"))
    out = hw_sinks._resolve_autoload_sinks([IDEAPAD_ANALOG["name"]], dry_run=True)
    assert [s["name"] for s in out] == [IDEAPAD_ANALOG["name"]]
    assert out[0]["profile"] == "Analog Stereo"  # recovered from pw-dump


def test_resolve_override_unknown_name_empty_profile(monkeypatch):
    _patch_sinks(monkeypatch, [])  # name not present in pw-dump
    out = hw_sinks._resolve_autoload_sinks(["alsa_output.made.up"], dry_run=True)
    assert len(out) == 1
    assert out[0]["name"] == "alsa_output.made.up"
    assert out[0]["profile"] == ""
    assert out[0]["description"] == "alsa_output.made.up"


def test_resolve_strict(monkeypatch):
    _patch_sinks(monkeypatch, [STRICT_SPEAKER, HDMI_SINK])
    out = hw_sinks._resolve_autoload_sinks([], dry_run=True)
    assert [s["name"] for s in out] == [STRICT_SPEAKER["name"]]


def test_resolve_relaxed_single_auto_applies(monkeypatch):
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, HDMI_SINK])
    out = hw_sinks._resolve_autoload_sinks([], dry_run=True)
    assert [s["name"] for s in out] == [IDEAPAD_ANALOG["name"]]


def test_resolve_relaxed_ambiguous_dry_run_never_prompts(monkeypatch):
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, USB_DAC_ANALOG])
    monkeypatch.setattr(builtins, "input",
                        lambda *a: pytest.fail("prompted under --dry-run"))
    out = hw_sinks._resolve_autoload_sinks([], dry_run=True)
    assert out == []  # ambiguous + can't prompt → skip


def test_resolve_relaxed_ambiguous_tty_uses_pick(monkeypatch):
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, USB_DAC_ANALOG])
    _set_tty(monkeypatch)
    monkeypatch.setattr(builtins, "input", lambda *a: "2")
    out = hw_sinks._resolve_autoload_sinks([], dry_run=False)
    # selected is sorted (pci first), so index 2 is the USB DAC.
    assert [s["name"] for s in out] == [USB_DAC_ANALOG["name"]]


def test_resolve_none_returns_empty(monkeypatch):
    _patch_sinks(monkeypatch, [HDMI_SINK, BLUEZ_SINK])
    assert hw_sinks._resolve_autoload_sinks([], dry_run=True) == []


# --- lib.pipewire.install._autodetect_speaker_sink --------------------------

def test_ee_autodetect_strict_single(monkeypatch):
    _patch_sinks(monkeypatch, [STRICT_SPEAKER, HDMI_SINK])
    name, warnings = pw._autodetect_speaker_sink()
    assert name == STRICT_SPEAKER["name"]
    assert warnings == []


def test_ee_autodetect_relaxed_single_warns(monkeypatch):
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, HDMI_SINK])
    name, warnings = pw._autodetect_speaker_sink()
    assert name == IDEAPAD_ANALOG["name"]
    assert warnings  # relaxed fallback returns a name AND a warning
    assert "audio-speakers" in warnings[0]


def test_ee_autodetect_ambiguous_none(monkeypatch):
    _patch_sinks(monkeypatch, [IDEAPAD_ANALOG, USB_DAC_ANALOG])
    name, warnings = pw._autodetect_speaker_sink()
    assert name is None
    assert warnings


def test_ee_autodetect_strict_multiple_none(monkeypatch):
    other = dict(STRICT_SPEAKER, name="alsa_output.pci-0000_aa.analog-stereo")
    _patch_sinks(monkeypatch, [STRICT_SPEAKER, other])
    name, warnings = pw._autodetect_speaker_sink()
    assert name is None
    assert warnings


def test_ee_autodetect_none(monkeypatch):
    _patch_sinks(monkeypatch, [HDMI_SINK])
    name, warnings = pw._autodetect_speaker_sink()
    assert name is None
    assert warnings


# --- Smart-amp firmware-load gate (issue #17) -------------------------------
#
# Some laptops (e.g. Yoga Pro 9i, TI TAS2563/2781 smart amps) leave their
# woofers muted until an ALSA control is switched on. The parser turns
# ``amixer -c N contents`` text into gate records; the detector wraps it with
# the card scan; the warning is what the user actually sees.

# A realistic `amixer -c N contents` excerpt with the gate among other
# controls. The gate is iface=CARD (as modern tas2781 kernels expose it —
# issue #39) while its neighbours stay iface=MIXER.
SAMPLE_AMIXER_CONTENTS = """\
numid=1,iface=MIXER,name='Master Playback Volume'
  ; type=INTEGER,access=rw---R--,values=1,min=0,max=87,step=0
  : values=87
numid=3,iface=CARD,name='Speaker Force Firmware Load'
  ; type=BOOLEAN,access=rw------,values=1
  : values=off
numid=4,iface=MIXER,name='Headphone Playback Switch'
  ; type=BOOLEAN,access=rw------,values=2
  : values=on,on
"""


def test_parse_firmware_gate_among_other_controls():
    assert speakers.parse_firmware_gate_controls(SAMPLE_AMIXER_CONTENTS) == [
        ("3", "CARD", "Speaker Force Firmware Load", False)
    ]


@pytest.mark.parametrize("value,expected_on", [
    ("off", False), ("on", True), ("0", False), ("1", True),
])
def test_parse_firmware_gate_value(value, expected_on):
    # iface=MIXER here on purpose: older kernels exposed the gate that way,
    # and the parser must carry whichever iface it saw into the fix command.
    text = (
        "numid=3,iface=MIXER,name='Speaker Force Firmware Load'\n"
        "  ; type=BOOLEAN,access=rw------,values=1\n"
        f"  : values={value}\n"
    )
    assert speakers.parse_firmware_gate_controls(text) == [
        ("3", "MIXER", "Speaker Force Firmware Load", expected_on)
    ]


@pytest.mark.parametrize("text", [
    "",
    "garbage\nlines with no controls\n",
    # A real control block, but not a firmware gate.
    "numid=5,iface=MIXER,name='Master Playback Volume'\n  : values=50\n",
])
def test_parse_firmware_gate_absent_or_malformed(text):
    assert speakers.parse_firmware_gate_controls(text) == []


def test_detect_firmware_gates_no_amixer(monkeypatch):
    """A missing `amixer` binary must yield [] rather than raising."""
    def fake_run(*a, **k):
        raise FileNotFoundError("amixer")
    monkeypatch.setattr(tool_env, "run", fake_run)
    assert speakers.detect_speaker_firmware_gates() == []


@pytest.mark.parametrize("value,expected_on", [
    ("off", False), ("0", False), ("on", True), ("1", True),
])
def test_detect_firmware_gates_demo_env(monkeypatch, value, expected_on):
    """DEMO_FIRMWARE_GATE injects a synthetic gate (state = the value)."""
    monkeypatch.setenv("DEMO_FIRMWARE_GATE", value)
    gates = speakers.detect_speaker_firmware_gates()
    assert len(gates) == 1 and gates[0].on is expected_on


@pytest.mark.parametrize("hda,soundwire", [
    ([], []),                                             # CI: no sound card
    ([], [("025D", "1318")]),                             # a SoundWire laptop
    ([("10EC0287", "17AA22E6", "Realtek ALC287")], []),   # an HDA laptop
])
def test_demo_speaker_pin_reaches_the_warning(monkeypatch, hda, soundwire):
    """DEMO_SPEAKER_PIN stands in for an affected machine, the way
    DEMO_FIRMWARE_GATE stands in for a TI amp. Without it this message is
    unreachable on any machine but the handful upstream has fixed, so no
    preview or review round ever reads it.

    Parametrised by the *host's* hardware, which the demo must not depend on:
    injecting it inside the HDA branch made it a no-op wherever the real
    machine wasn't HDA — a SoundWire laptop, or CI, which has no /proc/asound
    to make bus_type "hda" at all. That version passed here and failed on CI.
    """
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: hda)
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: soundwire)
    monkeypatch.setenv("DEMO_SPEAKER_PIN", "17aa386a")   # case-insensitive
    info = report_speaker._gather_speaker_pins()
    found = speakers.find_hidden_speaker_pin(info)
    assert found and found[2] == ["0x17"]
    assert [p.node for p in info.unconfigured_pins] == ["0x17", "0x1b", "0x1e"]

    # Unset, nothing is fabricated: the host's own codec list stands. Compared
    # against the stub rather than against the demo tuple, so the check can't
    # come out true by accident on a host that has no codecs to begin with.
    monkeypatch.delenv("DEMO_SPEAKER_PIN")
    assert report_speaker._gather_speaker_pins().hda_codecs == hda


def test_demo_speaker_pin_reaches_the_speaker_report(monkeypatch):
    """--speaker-info and --doctor gather through the other function, whose
    bus-type branch skipped the demo in exactly the same way."""
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])       # as on CI
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(speakers, "detect_speaker_firmware_gates", list)  # no amixer
    monkeypatch.setattr(amps, "_gather_amp_evidence", lambda info: None)
    monkeypatch.setenv("DEMO_SPEAKER_PIN", "17AA386A")
    info = report_speaker._gather_speaker_info()
    assert [p.node for p in info.unconfigured_pins] == ["0x17", "0x1b", "0x1e"]
    assert speakers.find_hidden_speaker_pin(info)


def test_speaker_info_reads_dmi_vendor(monkeypatch, tmp_path):
    """The OEM's name reaches the report from sys_vendor. Framework's DMI
    Family/Product ("Laptop" / "Laptop 13 Pro (…)") never spell it, and the
    device-confirmed workflow builds the tested-table row from these lines
    (issue #73)."""
    for name, text in [("sys_vendor", "Framework\n"),
                       ("product_name", "Laptop 13 Pro (Intel Core Ultra Series 3)\n"),
                       ("product_family", "Laptop\n")]:
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(report_speaker, "_DMI_DIR", tmp_path)
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(speakers, "detect_speaker_firmware_gates", list)
    monkeypatch.setattr(amps, "_gather_amp_evidence", lambda info: None)
    info = report_speaker._gather_speaker_info()
    assert (info.vendor, info.family) == ("Framework", "Laptop")
    assert info.product == "Laptop 13 Pro (Intel Core Ultra Series 3)"


def test_speaker_info_prints_vendor_line_first(silence_console, capsys):
    """Vendor leads the System block — it is the sort key of the tested-devices
    table — and stays out of it on a host whose DMI has none."""
    silence_console(console)
    info = speakers.SpeakerInfo(vendor="Framework", product="Laptop 13 Pro",
                                family="Laptop", kernel="7.2.0")
    report_speaker._print_speaker_info(info)
    out = capsys.readouterr().out
    assert out.index("Vendor:  Framework") < out.index("Product: Laptop 13 Pro")
    info.vendor = ""
    report_speaker._print_speaker_info(info)
    assert "Vendor:" not in capsys.readouterr().out


def test_the_two_subsystem_ids_are_labelled_apart(silence_console, capsys):
    """TRAP: both rows used to be labelled `Subsystem:` — the codec's own SSID
    and the audio controller's PCI subsystem, which are different ids that
    happen to coincide on many machines. Issue #84's report is the shape that
    breaks a reader: two numbers, one word, no way to tell which the triage
    asks for. Neither line was asserted anywhere, so the formats people copy
    into a corpus grep were unpinned too."""
    silence_console(console)
    info = speakers.SpeakerInfo(
        hda_codecs=[("10EC0287", "17AA384F", "Realtek ALC287")],
        pci_subsystem=("17AA", "3835"))
    report_speaker._print_speaker_info(info)
    out = capsys.readouterr().out

    # 0x-prefixed for the codec, vendor:device for the controller — the two
    # forms the kernel and sysfs use, and what a corpus lookup is keyed on.
    assert "Codec subsystem: 0x17AA384F" in out
    assert "Controller subsystem: 17AA:3835" in out
    # And no row is left under the bare word that covered both.
    assert not [ln for ln in out.splitlines()
                if ln.strip().startswith("Subsystem:")]


def _gate(on):
    return speakers.FirmwareGate(
        card_index="0", card_id="sofhdadsp", numid="3", iface="CARD",
        name="Speaker Force Firmware Load", on=on,
    )


def test_warn_firmware_gate_off_prints_fix(silence_console, capsys):
    silence_console(console)
    finding = report_speaker.warn_speaker_firmware_gate([_gate(on=False)])
    out = capsys.readouterr().out
    # iface= must be spelled out — bare name= means iface=MIXER to amixer and
    # fails on the iface=CARD gates modern kernels expose (#39 regression).
    # Double-quoted identifier with inner name quotes: verified against a
    # real iface=CARD control; also survives comma-containing names.
    assert ("amixer -c sofhdadsp cset "
            "\"iface=CARD,name='Speaker Force Firmware Load'\" on") in out
    assert "sudo alsactl store" in out  # one-liner persistence
    # self-check commands: control state, kernel log, firmware blob presence
    assert "cget \"iface=CARD,name='Speaker Force Firmware Load'\"" in out
    assert "journalctl -k" in out
    # unsuffixed glob: SteamOS ships the blobs as TAS2XXX….bin.zst (#39)
    assert "ls -l /lib/firmware/TAS2*" in out
    assert "/lib/firmware/TAS2*.bin" not in out
    assert "TAS2" in out          # names the amp / firmware blob
    # The "did that fix it?" ask used to be two dim lines here, kept quiet so
    # it wouldn't rival the closing CTA. It rides to that block now instead.
    assert finding is not None and finding.kind == "ask"
    assert "#17" in finding.ask
    assert "#17" not in out


@pytest.mark.parametrize("gates", [[], [_gate(on=True)]])
def test_warn_firmware_gate_silent_when_not_off(silence_console, capsys,
                                                gates):
    silence_console(console)
    assert report_speaker.warn_speaker_firmware_gate(gates) is None
    assert capsys.readouterr().out == ""


# --- Old-kernel end-of-run hint (issue #33) ----------------------------------
#
# 6.12 only gets older as wall-clock time passes, so the "old" case is stable;
# the silent case uses a far-future series (assumed recent by design), never a
# real recent one that would age past the cutoff and rot the test.

def test_warn_old_kernel_prints_hint(silence_console, capsys):
    silence_console(console)
    environment.warn_old_kernel("6.12.74+deb13+1-amd64")
    out = capsys.readouterr().out
    assert "6.12" in out
    assert "2024-11" in out                    # names the release month
    # The explanation is the one --doctor gives, verbatim (modulo line wrapping)
    # rather than a second hand-maintained copy that can drift from it. It
    # carries the confirm-symptom and the remedy with the acronym spelt out.
    assert " ".join(environment.kernel_old_message().split()) in " ".join(out.split())
    assert "EasyEffects off" in environment.kernel_old_message()
    assert "hardware-enablement/HWE" in environment.kernel_old_message()


@pytest.mark.parametrize("release", ["99.0.0-future", "not-a-kernel"])
def test_warn_old_kernel_silent_when_recent_or_unparseable(silence_console,
                                                           capsys, release):
    silence_console(console)
    environment.warn_old_kernel(release)
    assert capsys.readouterr().out == ""


# --- Amp channel count: probe, don't assume (issue #27) ---------------------
#
# Six mono cs35l56 SoundWire amps were reported as "12 speakers" because each
# enumerated amp defaulted to stereo (×2). The count now sums a *probed* per-amp
# channel count; each SoundWire slave is one amp, default 1.

def test_layout_summary_soundwire_amps_not_doubled():
    """The arithmetic half only — `channels=1` is typed here, not produced, so
    this cannot see the detector regress. `test_detector_counts_six_mono_
    cs35l56_as_six` below reaches the same assertion through the bus walk."""
    info = speakers.SpeakerInfo()
    info.speakers = [speakers.SpeakerPin(f"sdw:{i}", "cs35l56", "amplifier", channels=1)
                     for i in range(6)]
    assert info.layout_summary == "6 speakers → multi-way: 6x amplifier"


def test_layout_summary_hda_stereo_pin_unchanged():
    info = speakers.SpeakerInfo()
    info.speakers = [speakers.SpeakerPin("0x17", "Speaker", "speaker", channels=2)]
    assert info.layout_summary == "2 speakers → full-range stereo"


def test_layout_summary_woofer_less_pins_are_not_multi_way():
    """A mono pin with no bass-named one beside it used to render "1 speakers
    → multi-way: 1x tweeter" — a contradiction in one line — and two such
    stereo pins must not become "full-range" either: nothing probed says
    what they drive, only that no separate woofer pin shows. Keyed on the
    role name, not on there being one role: six mono SoundWire amps keep
    their `multi-way` line (test_layout_summary_soundwire_amps_not_doubled)."""
    info = speakers.SpeakerInfo()
    info.speakers = [speakers.SpeakerPin("0x14", "Speaker", "speaker", channels=1)]
    assert info.layout_summary == "1 speaker, no separate woofer pin"
    info.speakers = [speakers.SpeakerPin("0x14", "Speaker", "speaker", channels=2),
                     speakers.SpeakerPin("0x17", "Speaker", "speaker", channels=2)]
    assert info.layout_summary == "4 speakers, no separate woofer pin"


def test_layout_summary_multiway_sums_channels_by_role():
    info = speakers.SpeakerInfo()
    info.speakers = [
        speakers.SpeakerPin("0x17", "Speaker", "tweeter", channels=2),
        speakers.SpeakerPin("0x1d", "Bass Speaker", "woofer", channels=2),
    ]
    assert info.layout_summary == "4 speakers → multi-way: 2x tweeter + 2x woofer"


def test_amp_channels_from_sysfs(tmp_path):
    dev = tmp_path / "sdw:0:1:01fa:3557:01:0"
    sink = dev / "dp1_sink"
    sink.mkdir(parents=True)
    (sink / "max_ch").write_text("1\n")
    assert speakers._amp_channels_from_sysfs(dev) == 1
    assert speakers._amp_channels_from_sysfs(tmp_path / "missing") is None  # no DisCo props


def test_read_sysfs_int_tolerates_bad_bytes(tmp_path):
    p = tmp_path / "max_ch"
    p.write_bytes(b"\xff\xfe")  # non-UTF-8 sysfs blob → None, not a traceback
    assert speakers._read_sysfs_int(p) is None


# --- The bus walk that produces those counts (issue #27) --------------------
#
# Everything above builds SpeakerPins by hand, so nothing above can see
# `_detect_soundwire_speakers` regress: put the stereo default back and the
# layout test named for issue #27 stays green. Nor does the walk run on a
# developer machine that has /sys/bus/soundwire/devices but nothing on it.
# These reach the same assertions through the detector, over a fake bus.
#
# `codecs.SDW_BUS` is the patch target because codecs *defines* it and
# speakers.py reads it back through the module object on every access — no
# module holds a bare copy of the name, so both patch-collision guards in
# tests/test_layout.py stay silent. SDW_SLAVE_RE is deliberately left real:
# the device-name shape is logic worth exercising, not scaffolding.


def _sdw_bus(tmp_path, *devices):
    """A fake /sys/bus/soundwire/devices from `(name, driver, sinks)` triples.

    *driver* is the basename the device's ``driver`` symlink resolves to —
    sysfs points it at the entry under ``bus/soundwire/drivers/`` — or "" for
    an enumerated slave with nothing bound. *sinks* maps a data-port directory
    to its raw ``max_ch`` bytes, or is None for a device exposing no DisCo
    props at all. Entries are created in argument order, so passing them
    unsorted is what makes the walk's own sort observable.
    """
    bus, drivers = tmp_path / "devices", tmp_path / "drivers"
    bus.mkdir()
    drivers.mkdir()
    for name, driver, sinks in devices:
        dev = bus / name
        dev.mkdir()
        if driver:
            target = drivers / driver
            target.mkdir(exist_ok=True)
            (dev / "driver").symlink_to(target)
        for port, max_ch in (sinks or {}).items():
            (dev / port).mkdir()
            (dev / port / "max_ch").write_bytes(max_ch)
    return bus


def _no_amixer(monkeypatch):
    """Neutralise the mixer fallback the walk ends on.

    It fires whenever no speaker was found, so every case below that leaves
    the list empty would otherwise shell out to the developer's real `amixer`
    with a 5 s timeout — machine-dependent, and slow. FileNotFoundError is the
    branch the function already handles for a host without alsa-utils, and the
    same stand-in `test_detect_firmware_gates_no_amixer` uses.
    """
    def fake_run(*a, **k):
        raise FileNotFoundError("amixer")
    monkeypatch.setattr(tool_env, "run", fake_run)


def _amixer(monkeypatch, *controls):
    """Stand in for `amixer -c0 scontrols` with the given control lines."""
    class R:
        stdout = "\n".join(f"Simple mixer control '{c}',0" for c in controls)
    monkeypatch.setattr(tool_env, "run", lambda *a, **k: R())


@pytest.mark.parametrize("control,is_amp", [
    ("wsa884x DAC", True),      # Qualcomm, the family this fallback never had
    ("cs35l56 DAC", True),
    ("tas2781 DAC", True),      # was missing from the hand-kept pattern
    ("aw88399 DAC", True),      # ditto
    ("rt711 DAC", False),       # jack codec — the old bare `rt\d+` caught it
    ("max98090 DAC", False),    # jack codec — the old bare `max98` caught it
])
def test_mixer_fallback_uses_the_same_amp_registry_as_sysfs(
        tmp_path, monkeypatch, control, is_amp):
    """The fallback appends a SpeakerPin just like the sysfs path, so a part it
    misjudges reaches the speaker count. Its pattern was hand-kept and drifted
    both ways at once — looser than the registry on jack codecs, and blind to
    tas2/aw88/wsa88 — which nothing caught because every other detector test
    neutralises this branch."""
    monkeypatch.setattr(codecs, "SDW_BUS", _sdw_bus(tmp_path))
    _amixer(monkeypatch, control)

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    name = control.split()[0]
    if is_amp:
        assert [s.control_name for s in info.speakers] == [name]
        assert info.sdw_amplifiers == [f"{name} (from ALSA mixer)"]
    else:
        assert info.speakers == []
        assert info.sdw_amplifiers == []


def test_mixer_fallback_only_runs_when_sysfs_found_nothing(tmp_path, monkeypatch):
    """It is a fallback: a machine whose bus already answered must not have
    mixer controls added on top, which would double-count its speakers."""
    node = "sdw:0:1:0217:0204:00:0"
    monkeypatch.setattr(codecs, "SDW_BUS",
                        _sdw_bus(tmp_path, (node, "wsa884x", None)))
    _amixer(monkeypatch, "wsa884x DAC")

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert [s.node for s in info.speakers] == [node]  # not the mixer entry too


def test_detector_counts_six_mono_cs35l56_as_six(tmp_path, monkeypatch):
    """Issue #27's machine, reached through the walk rather than typed in: six
    enumerated slaves, each one mono amp, reported as six speakers not twelve.

    These carry no ``dp*_sink`` at all, which is the case that matters — the
    probe returns None and the ``or 1`` fallback decides the count. That line
    is the whole regression; ``or 2`` restores the twelve.
    """
    _no_amixer(monkeypatch)
    nodes = [f"sdw:0:1:01fa:3557:01:{i}" for i in range(6)]
    # Created out of order: the walk sorts, and the report prints in list order.
    monkeypatch.setattr(codecs, "SDW_BUS", _sdw_bus(
        tmp_path, *((nodes[i], "cs35l56", None) for i in (3, 0, 5, 1, 4, 2))))

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert info.layout_summary == "6 speakers → multi-way: 6x amplifier"
    assert [(s.node, s.channels, s.role) for s in info.speakers] == [
        (n, 1, "amplifier") for n in nodes]
    assert [(a.node, a.driver, a.bound, a.channels) for a in info.amp_status] == [
        (n, "cs35l56", True, 1) for n in nodes]
    assert info.sdw_amplifiers == [f"{n} (driver: cs35l56)" for n in nodes]
    assert info.sdw_codecs == []


@pytest.mark.parametrize("sinks,expected", [
    ({"dp1_sink": b"1\n"}, 1),                       # a mono amp declares one
    ({"dp1_sink": b"2\n"}, 2),                       # a stereo-capable port, honoured
    ({"dp1_sink": b"1\n", "dp3_sink": b"2\n"}, 2),   # two ports → max, never the sum
    ({"dp1_sink": b"0\n"}, 1),                       # 0 is not a channel count
    ({"dp1_sink": b"\xff\xfe"}, 1),                  # non-UTF-8 sysfs blob
    (None, 1),                                       # no DisCo props at all
])
def test_detector_probes_channels_from_the_sink_ports(tmp_path, monkeypatch,
                                                      sinks, expected):
    """Probed, not assumed — and the two unusable readings land on 1 rather
    than propagating a 0 into the layout line. The two-port row is the one
    that separates `max(chans)` from a sum: 1 + 2 would read as three."""
    node = "sdw:0:1:01fa:3557:01:0"
    monkeypatch.setattr(codecs, "SDW_BUS",
                        _sdw_bus(tmp_path, (node, "cs35l56", sinks)))

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert [s.channels for s in info.speakers] == [expected]
    assert [a.channels for a in info.amp_status] == [expected]


@pytest.mark.parametrize("driver,is_amp", [
    ("cs35l56", True),
    ("snd_soc_cs35l56", True),    # module spelling — the token is a substring
    ("rt711", False),             # SoundWire jack codec: "rt13" must not catch it
    ("snd_soc_max98090", False),  # Maxim jack CODEC, not a smart amp
    ("snd_soc_max98357a", False),  # dumb I2S Class-D, no DSP
    ("snd_soc_wsa884x", True),    # Qualcomm WSA on a Snapdragon laptop
    ("wcd938x", False),           # ...and the jack codec sharing its bus
    ("snd_soc_tac5xx2_sdw", True),
])
def test_detector_keeps_non_amps_out_of_the_speaker_count(tmp_path, monkeypatch,
                                                          driver, is_amp):
    """A bound slave is an amp only if its driver carries an
    ``amps._AMP_DRIVER_TOKENS`` token, so the detector and the firmware
    profiler decide "is this a smart amp" from one source. A jack codec that
    slipped through would add a SpeakerPin and inflate the layout count — the
    #27 failure by another route.
    """
    _no_amixer(monkeypatch)
    node = "sdw:0:1:01fa:3557:01:0"
    monkeypatch.setattr(codecs, "SDW_BUS",
                        _sdw_bus(tmp_path, (node, driver, None)))

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    # Every driver here is also pinned against _amp_firmware_profile below;
    # both readings must agree, or one report contradicts the other.
    assert (amps._amp_firmware_profile(driver) is not None) is is_amp
    if is_amp:
        assert [s.node for s in info.speakers] == [node]
        assert info.sdw_codecs == []
    else:
        assert info.speakers == []
        assert info.amp_status == []          # not an amp, so not amp status
        assert info.sdw_amplifiers == []
        assert info.sdw_codecs == [f"{node} (driver: {driver})"]
        assert info.layout_summary == "Could not determine speaker layout"


def test_detector_reports_an_unbound_slave_without_counting_it(tmp_path,
                                                               monkeypatch):
    """An enumerated slave with no driver is surfaced neutrally — it may be a
    non-amp peripheral, or one still binding — so it reaches amp_status and
    nothing else. A SpeakerPin here would count a speaker nothing can drive."""
    _no_amixer(monkeypatch)
    node = "sdw:0:1:01fa:3557:01:0"
    monkeypatch.setattr(codecs, "SDW_BUS",
                        _sdw_bus(tmp_path, (node, "", None)))

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert info.amp_status == [speakers.AmpStatus(node, "", False, 0)]
    assert info.speakers == []
    assert info.sdw_amplifiers == [] and info.sdw_codecs == []


def test_detector_treats_a_regular_driver_file_as_unbound(tmp_path, monkeypatch):
    """The bind test is ``is_symlink``, not ``exists``, and only a symlink
    resolves to the driver's own name. Under ``exists`` this device comes back
    bound to a driver literally called "driver", which matches no amp token —
    so it lands in sdw_codecs and the unbound signal, the one thing amp_status
    exists to give, disappears without an error."""
    _no_amixer(monkeypatch)
    node = "sdw:0:1:01fa:3557:01:0"
    bus = _sdw_bus(tmp_path, (node, "", None))
    (bus / node / "driver").write_text("not a symlink\n")
    monkeypatch.setattr(codecs, "SDW_BUS", bus)

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert [(a.node, a.driver, a.bound) for a in info.amp_status] == [
        (node, "", False)]
    assert info.sdw_codecs == []


def test_detector_skips_bus_entries_that_are_not_slaves(tmp_path, monkeypatch):
    """``sdw-master-0`` really does sit on the bus beside the slaves, so the
    name filter is load-bearing rather than defensive: without it the master
    is walked too, and a bus with two links reports two extra devices."""
    _no_amixer(monkeypatch)
    monkeypatch.setattr(codecs, "SDW_BUS", _sdw_bus(
        tmp_path,
        ("sdw-master-0", "intel_sdw_master", None),   # a real sibling entry
        ("sdw:0:1:01fa:3557", "cs35l56", None),       # truncated: no unique id
    ))

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert info == speakers.SpeakerInfo()


def test_detector_is_a_no_op_without_a_soundwire_bus(tmp_path, monkeypatch):
    """No bus directory at all — every HDA laptop, and CI. The record is left
    exactly as the caller handed it over, so an HDA scan that ran first is not
    disturbed."""
    _no_amixer(monkeypatch)
    monkeypatch.setattr(codecs, "SDW_BUS", tmp_path / "no-soundwire-here")

    info = speakers.SpeakerInfo()
    speakers._detect_soundwire_speakers(info)

    assert info == speakers.SpeakerInfo()


# --- Smart-amp firmware/log evidence: bus-agnostic, driver-keyed (issue #27) -

@pytest.mark.parametrize("driver,has_globs,kw", [
    ("cs35l56", True, "cs35l"),
    ("snd_soc_cs35l41", True, "cs35l"),   # Cirrus over HDA, not just SoundWire
    ("snd_soc_tas2781", True, "tas2"),    # TI smart amp (issue #17 family)
    ("snd_soc_tas2783_sdw", True, "tas2"),  # its SoundWire sibling
    ("max98373", False, "max98"),         # Maxim DSM — no separate fw blob
    ("snd_hda_scodec_max98390_i2c", False, "max98"),  # its HDA side codec, 7.5
    ("rt1318", False, "rt13"),            # Realtek SoundWire — no separate fw blob
    ("snd_soc_rt1316_sdw", False, "rt13"),
    # RT1320 loads its MCU patch from realtek/rt1320/ on every init. Both the
    # module and the bound SoundWire driver name must reach its own row,
    # ahead of the blob-less rt13 one.
    ("snd_soc_rt1320_sdw", True, "rt13"),
    ("rt1320-sdca", True, "rt13"),
    # Awinic AW88399 woofer amp, HDA side codec on 2025 Lenovo Legion (7.3).
    ("snd_hda_scodec_aw88399", True, "aw88"),
    ("snd_soc_aw88395", True, "aw88"),    # ASoC sibling, same aw88NNN_acf.bin
    # Qualcomm WSA on Snapdragon laptops: VISENSE protection, no blob to find.
    ("snd_soc_wsa884x", False, "wsa88"),
    ("wsa883x", False, "wsa88"),
    # TI TAC5XX2: SoundWire, Meteor Lake, and it *does* ship a blob.
    ("snd_soc_tac5xx2_sdw", True, "tac5"),
])
def test_amp_firmware_profile_known(driver, has_globs, kw):
    globs, keywords = amps._amp_firmware_profile(driver)
    assert bool(globs) is has_globs
    assert kw in keywords


@pytest.mark.parametrize("driver", [
    "snd_hda_codec_realtek",
    "snd_soc_max98090",   # Maxim jack CODEC, not a smart amp
    "snd_soc_max98357a",  # dumb I2S Class-D amp, no DSP firmware
    "wcd938x",            # Qualcomm jack codec — shares the bus with the WSA amps
    "lpass_wsamacro",     # the WSA *DAI block*, not an amplifier
])
def test_amp_firmware_profile_unknown(driver):
    # 'max98' must not be a bare substring match (it would catch these).
    assert amps._amp_firmware_profile(driver) is None


def test_amp_families_failure_markers():
    # Markers are co-located per family; every blob-loading family carries a
    # source-verified tell, and Maxim deliberately carries none (its missing DSM
    # param is silent/non-fatal — we must not invent a marker for it).
    markers = {fam[0][0]: fam[3] for fam in amps._AMP_FAMILIES}
    assert (markers["cs35l"] and markers["tas2"] and markers["rt1320"]
            and markers["aw88"])
    # Qualcomm loads no blob, so like Maxim it carries no honest tell — and an
    # empty marker must not reach the OR-join below.
    assert markers["wsa88"] == ""
    assert markers["tac5"]
    assert markers["max98373"] == ""
    # rt1316/rt1318 never call request_firmware; the rt1320 tells are its own.
    assert markers["rt13"] == ""
    # The compiled union must be exactly the non-empty family markers, OR-joined.
    assert amps._AMP_LOG_ERROR_RE.pattern == "|".join(
        m for m in markers.values() if m)


@pytest.mark.parametrize("line,is_error", [
    # cs35l56/57 failure markers — verified verbatim against the driver source
    # AND printed by the real #27 device (Galaxy Book6 Ultra, missing machine fw).
    # FIRMWARE_MISSING & friends are the actual #27 tell: our first marker set
    # (boot/init timeouts only) reported "no errors" on this exact failure.
    ("cs35l56 sdw:0:1: Firmware boot timed out(3): HALO_STATE=0x2", True),
    ("cs35l56 sdw:0:3: init_completion timed out (SDW)", True),
    ("cs35l56 sdw:0:2:01fa:3557:01:5: FIRMWARE_MISSING", True),
    ("cs35l56 sdw:0:1:01fa:3557:01:2: Calibration disabled due to missing firmware controls", True),
    ("cs35l56 sdw:0:1:01fa:3557:01:2: Can't read tuning IDs", True),
    # Other covered families — markers from tas2781-* and rt1320-sdw.c.
    ("tas2781 i2c-TXNW2781:00: FW download failed = -2", True),
    ("tas2781 i2c-TXNW2781:00: Request firmware tas2781_RCA1.bin failed", True),
    ("rt1320 sdw:0:0:025d:1320:00: Failed to load rt1320 firmware", True),
    # Awinic: the two prints that mean no ACF and a rejected ACF. Both name the
    # file, which is what keeps them off the success line below.
    ("aw88399-hda i2c-AWDZ8399:00: request [aw88399_acf.bin] failed!", True),
    ("aw88395 5-0034: load [aw88395_acf.bin] failed!", True),
    # The HDA side codec's per-machine name from 7.4 on.
    ("aw88399-hda i2c-AWDZ8399:00: request [awinic/aw88399_acf_17aa3938.bin] "
     "failed!", True),
    ("aw88399-hda i2c-AWDZ8399:00: load [awinic/aw88399_acf_17aa3938.bin] "
     "failed!", True),
    # TAC5XX2 — its firmware name is built per machine, so the markers key on
    # the driver's own wording rather than any filename.
    ("tac5xx2-sdw sdw:0:1:0102:5572:01: firmware with no files", True),
    ("tac5xx2-sdw sdw:0:1:0102:5572:01: Firmware download failed: -2", True),
    ("tac5xx2-sdw sdw:0:1:0102:5572:01: fw file: tac5572-0-1.bin is empty "
     "or invalid", True),
    ("tac5xx2-sdw sdw:0:1:0102:5572:01: firmware ready, 3 files", False),
    # TAS2783, the SoundWire part the tas2 row also catches. Its driver words
    # every failure differently from tas2781's, so the row carries both sets.
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: Failed to read fallback fw binary "
     "15E2-0-8.bin", True),
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: fw with no files", True),
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: error playback without fw download",
     True),
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: firmware request failed for uid=8, "
     "ret=-12", True),
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: fw request, wait_event timeout", True),
    # The preferred name missing is routine: the driver says so and falls back.
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: Failed to read preferred fw binary: "
     "15E2-0-0x8.bin, attempting fallback binary load", False),
    # From 7.5 each missed name is routine and one line closes the search.
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: Failed to read fw binary "
     "15E2-0-0x8.bin", False),
    ("slave-tas2783 sdw:0:0:0102:0000:01:8: no firmware binary found", True),
    # The driver names the same file on the way *in*; matching the filename
    # alone would call a healthy load a failure.
    ("snd_hda_scodec_aw88399: loaded aw88399_acf.bin - size: 91234", False),
    ("aw88399-hda i2c-AWDZ8399:00: Loaded firmware "
     "awinic/aw88399_acf_17aa3938.bin", False),
    # "dev init failed" is the driver's catch-all after a successful load —
    # too generic to attribute to firmware, so deliberately not a marker.
    ("aw88399-hda i2c-AWDZ8399:00: dev init failed", False),
    # benign / nuanced lines are NOT flagged — shown verbatim, never a verdict.
    # patched=0 in particular is not a failure marker (and was never a success one);
    # the DSP1/Firmware:/regulator lines are normal bring-up chatter from #27.
    ("cs35l56: Cirrus Logic CS35L57 Rev B2 OTP1 fw:4.2.1 (patched=0)", False),
    ("cs35l56 sdw:0:1: DSP1: Firmware: 1a00d6 vendor: 0x2 v4.2.1, 42 algorithms", False),
    ("cs35l56 sdw:0:1: DSP1: cirrus/cs35l56-b0-dsp1-misc-aabb.wmfw", False),
    ("cs35l56 sdw:0:1: supply VDD_A not found, using dummy regulator", False),
    # The generic loader's "Direct firmware load … failed" is not a driver tell;
    # we key only on the driver's own prints, so it stays unflagged.
    ("Direct firmware load for cirrus/cs35l56-x.wmfw failed", False),
    # The doc's ".bin file required but not found" is prose the driver never
    # prints — must NOT be treated as a marker (it would be dead code).
    ("cs35l56 sdw:0:1: .bin file required but not found", False),
    ("some unrelated kernel message", False),
])
def test_amp_log_is_error(line, is_error):
    assert amps._amp_log_is_error(line) is is_error


def test_scan_amp_log_filters_and_flags_errors():
    log = ("kernel: cs35l56 sdw:0:1: DSP1: cirrus/cs35l56.wmfw\n"
           "kernel: random unrelated line\n"
           "kernel: cs35l56 sdw:0:1: Firmware boot timed out(3): HALO_STATE=0x2\n")
    assert amps.scan_amp_log(log, ["cs35l", "cirrus"]) == [
        (False, "kernel: cs35l56 sdw:0:1: DSP1: cirrus/cs35l56.wmfw"),
        (True, "kernel: cs35l56 sdw:0:1: Firmware boot timed out(3): HALO_STATE=0x2"),
    ]
    assert amps.scan_amp_log(log, []) == []


def test_list_firmware_files(tmp_path):
    (tmp_path / "cirrus").mkdir()
    (tmp_path / "cirrus" / "cs35l56-b0-dsp1-misc-aabb-amp1.bin").write_text("x")
    (tmp_path / "cirrus" / "other.bin").write_text("x")
    found = amps._list_firmware_files(["cirrus/cs35l*"], roots=[tmp_path])
    assert found == ["cirrus/cs35l56-b0-dsp1-misc-aabb-amp1.bin"]


def test_tas2783_blobs_are_found_by_directory(tmp_path):
    """TAS2783 names each blob after the machine, with no part-name prefix, so
    only linux-firmware's directory finds it. Without that glob a machine whose
    blobs are installed would report "none found"."""
    blob_dir = tmp_path / "ti" / "audio" / "tas2783"
    blob_dir.mkdir(parents=True)
    (blob_dir / "15E2-0-0x8.bin").write_text("x")
    globs, _keywords = amps._amp_firmware_profile("snd_soc_tas2783_sdw")
    assert amps._list_firmware_files(globs, roots=[tmp_path]) == [
        "ti/audio/tas2783/15E2-0-0x8.bin"]


def test_aw88399_hda_blobs_are_found_by_directory(tmp_path):
    """From 7.4 the AW88399 HDA side codec requests a per-machine ACF under
    awinic/, which a root-level glob alone would report as "none found"."""
    (tmp_path / "awinic").mkdir()
    (tmp_path / "awinic" / "aw88399_acf_17aa3938.bin.zst").write_text("x")
    (tmp_path / "aw88399_acf.bin").write_text("x")
    globs, _keywords = amps._amp_firmware_profile("snd_hda_scodec_aw88399")
    assert amps._list_firmware_files(globs, roots=[tmp_path]) == [
        "aw88399_acf.bin", "awinic/aw88399_acf_17aa3938.bin.zst"]


def test_rt1320_blobs_are_found_by_directory(tmp_path):
    """RT1320's always-requested MCU patch and its per-machine DSP program
    share realtek/rt1320/, under names no part-prefix glob reaches; the
    dspfw-name fallback sits at the root. All three are found, compressed or
    not, and a register-only rt1316 gets no globs to search with."""
    blob_dir = tmp_path / "realtek" / "rt1320"
    blob_dir.mkdir(parents=True)
    (blob_dir / "rt1320-patch-code-vc.bin.zst").write_text("x")
    (blob_dir / "rt1320_LG_16Z95U_SKU1.dat").write_text("x")
    (tmp_path / "rt1320_custom.dat.xz").write_text("x")
    globs, _keywords = amps._amp_firmware_profile("snd_soc_rt1320_sdw")
    assert amps._list_firmware_files(globs, roots=[tmp_path]) == [
        "realtek/rt1320/rt1320-patch-code-vc.bin.zst",
        "realtek/rt1320/rt1320_LG_16Z95U_SKU1.dat",
        "rt1320_custom.dat.xz"]
    assert amps._amp_firmware_profile("snd_soc_rt1316_sdw")[0] == []


# --- Merged "Speaker amplifier status" section: terse, expand on problems ----

def _astat(node, driver="cs35l56", bound=True, channels=1):
    return speakers.AmpStatus(node=node, driver=driver, bound=bound, channels=channels)


def test_amp_status_lines_healthy_is_terse():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat(f"sdw:{i}") for i in range(6)]
    info.amp_firmware = ["cirrus/cs35l56-amp1.bin"]
    info.amp_log = [(False, "DSP1: cirrus/cs35l56.wmfw")]
    lines = report_speaker._amp_status_lines(info)
    assert lines[0] == "  6 amplifier(s) bound (cs35l56); 1ch"
    assert not any("⚠" in l for l in lines)


def test_amp_status_lines_unbound_is_neutral():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0", bound=False, channels=0), _astat("sdw:1")]
    lines = report_speaker._amp_status_lines(info)
    assert any("no driver bound" in l and "sdw:0" in l for l in lines)
    assert not any("⚠" in l for l in lines)  # neutral — not a "silent speaker" alarm


def test_amp_status_lines_includes_firmware_gate_off():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.firmware_gates = [speakers.FirmwareGate("0", "sofhdadsp", "3", "CARD",
                                          "Speaker Force Firmware Load", on=False)]
    lines = report_speaker._amp_status_lines(info)
    assert any("Force Firmware Load" in l and "OFF" in l for l in lines)
    # This section is where --speaker-info and --doctor both end, so it is the
    # only place either can hand over the fix — flagging without it leaves the
    # reader with a diagnosis and no command.
    fix = [l for l in lines if "amixer" in l]
    assert fix and "iface=CARD" in fix[0] and fix[0].rstrip().endswith(" on")
    assert fix[0].strip() == f"turn it on:  {speakers.amixer_enable_cmd(info.firmware_gates[0])}"


def test_amp_status_lines_gate_on_offers_no_fix():
    info = speakers.SpeakerInfo()
    info.firmware_gates = [speakers.FirmwareGate("0", "sofhdadsp", "3", "CARD",
                                          "Speaker Force Firmware Load", on=True)]
    lines = report_speaker._amp_status_lines(info)
    assert not any("amixer" in l for l in lines)
    assert not any("⚠" in l for l in lines)


def test_amp_status_lines_flags_log_error_and_missing_firmware():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.amp_firmware = []
    info.amp_firmware_missing = True
    info.amp_log = [(True, "Firmware boot timed out(3): HALO_STATE=0x2")]
    lines = report_speaker._amp_status_lines(info)
    assert any("amp firmware/init error" in l for l in lines)
    assert any("Firmware boot timed out" in l for l in lines)
    assert any("none found under /lib/firmware" in l for l in lines)
    # The error case must also hand over the command to read the full log.
    assert any("see full log" in l and "journalctl" in l for l in lines)


def test_amp_status_lines_log_error_truncation_is_surfaced():
    # >3 errors: show 3 and say how many were dropped (never a silent cap).
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.amp_log = [(True, f"cs35l56 sdw:0:{i}: FIRMWARE_MISSING") for i in range(6)]
    lines = report_speaker._amp_status_lines(info)
    assert sum("FIRMWARE_MISSING" in l for l in lines) == 3
    assert any("+3 more" in l for l in lines)


def test_amp_status_lines_no_ok_verdict_when_log_clean():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.amp_log = [(False, "cs35l56 sdw:0:1: DSP1: cirrus/cs35l56.wmfw")]
    lines = report_speaker._amp_status_lines(info)
    joined = "\n".join(lines).lower()
    # Points at the raw log AND tells the reader our scan isn't authoritative.
    assert "no known failure marker" in joined
    assert "read them yourself" in joined
    # No positive health verdict in any wording — broader than one literal.
    assert not any(w in joined for w in
                   ("loaded ok", "firmware ok", "amp ok", "healthy", "all good", "✓"))


def test_amp_status_lines_grep_hint_uses_scanned_keywords():
    # The printed self-check command must match what the report actually scanned.
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0", driver="max98373")]
    info.amp_log_grep = "max98"
    info.amp_log = [(False, "max98373 ...: some line")]
    lines = report_speaker._amp_status_lines(info)
    assert any("grep -iE 'max98'" in l for l in lines)
    assert not any("cs35l|tas2|cirrus" in l for l in lines)


def test_amp_status_lines_missing_firmware_clean_log_still_points_at_log():
    # Regression: firmware missing + readable-but-empty log must not dangle the
    # "see the kernel log" reference with nothing below it.
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.amp_firmware_missing = True
    info.amp_log = []  # readable, but no amp lines this boot
    lines = report_speaker._amp_status_lines(info)
    assert any("inspect" in l and "journalctl" in l for l in lines)


def test_amp_status_lines_log_inaccessible():
    info = speakers.SpeakerInfo()
    info.amp_status = [_astat("sdw:0")]
    info.amp_log_available = False
    assert any("not accessible" in l for l in report_speaker._amp_status_lines(info))


def test_amp_status_lines_empty():
    assert report_speaker._amp_status_lines(speakers.SpeakerInfo()) == ["  (no smart amplifier detected)"]


@pytest.mark.parametrize("mode,check", [
    ("ok", lambda L: any("6 amplifier(s) bound" in l for l in L)
                     and not any("⚠" in l for l in L)),
    ("unbound", lambda L: any("no driver bound" in l for l in L)),
    ("fail", lambda L: any("amp firmware/init error" in l for l in L)),
])
def test_demo_amp_status_env(monkeypatch, mode, check):
    monkeypatch.setenv("ATMOS_DEMO_AMP_STATUS", mode)
    info = speakers.SpeakerInfo()
    assert speakers._maybe_demo_amp_status(info) is True
    assert check(report_speaker._amp_status_lines(info))


@pytest.mark.parametrize("value", ["", "faill", "true", "1"])
def test_demo_amp_status_unknown_value_is_no_demo(monkeypatch, value):
    # An unset or typo'd value must NOT silently fake a healthy report.
    monkeypatch.setenv("ATMOS_DEMO_AMP_STATUS", value)
    info = speakers.SpeakerInfo()
    assert speakers._maybe_demo_amp_status(info) is False
    assert info.amp_status == []


# --- A woofer pin the BIOS hides (issue #53) --------------------------------
#
# On some laptops the firmware reports the pin complex driving the woofers as
# unconnected, so the kernel configures only the tweeter pin and the preset
# shapes half the speaker set. The codec dumps below are the two states of the
# development machine (ThinkPad X1 Yoga Gen 7, ALC287 17AA:22E6), whose PSREF
# entry lists "2W x2 woofers and 0.8W x2 tweeters".
#
# CODEC_TWO_PINS is captured verbatim from its /proc/asound/card0/codec#0.
# CODEC_ONE_PIN is that same dump with pin 0x17's default config rewritten to
# the unconnected value 0x411111f0 — synthesized, not captured, because no
# report we hold contains an affected machine's dump. It reproduces exactly
# what upstream commit b70f007a9fc6 describes for the issue #53 machine.
#
# Both keep pins 0x1b and 0x1e, which are output-capable with no default
# config and are *genuinely spare*. They are why the warning can't be inferred
# from the pins alone: they look identical to a hidden woofer.

def _codec_dump(ssid="0x17aa22e6", bass_pin_default="0x90170111",
                bass_control=None, bass_conn="0x02 0x03* 0x06 0x08",
                bass_driver_conn="0x02 0x03", dac_volume=True):
    hidden = bass_pin_default == "0x411111f0"
    # The driver builds a mixer control only for a pin it drives, so the
    # firmware-hidden woofer has none — until a fixup overrides the pin, when
    # the control appears while /proc goes on printing 0x411111f0 (issue #53).
    # Hence the override: that third state is neither of the other two.
    if bass_control is None:
        bass_control = not hidden
    bass_render = ("[N/A] Speaker at Ext Rear" if hidden
                   else "[Fixed] Speaker at Int N/A")
    bass_ctl = ('\n  Control: name="Bass Speaker Playback Switch", '
                "index=0, device=0" if bass_control else "")

    # A connection list prints as a count line and then the entries, indented,
    # on the next one. The In-driver list only appears when the driver's cached
    # list differs from the hardware's; "" for either omits its pair of lines
    # entirely, which is what a dump that never printed one looks like.
    def conn(label, entries):
        if not entries:
            return ""
        return f"\n  {label}: {len(entries.split())}\n     {entries}"

    bass_conns = (conn("Connection", bass_conn)
                  + conn("In-driver Connection", bass_driver_conn))
    # Node 0x02 is the DAC the speaker pins land on. Its amp is the only
    # output volume on that path — pin amps here are mute-only (nsteps=0x00).
    dac_amp = ("ofs=0x57, nsteps=0x57, stepsize=0x02, mute=0" if dac_volume
               else "N/A")
    return f"""\
Codec: Realtek ALC287
Address: 0
Vendor Id: 0x10ec0287
Subsystem Id: {ssid}
Default Amp-In caps: N/A
Default Amp-Out caps: N/A
Node 0x02 [Audio Output] wcaps 0x41d: Stereo Amp-Out
  Control: name="DAC1 Playback Volume", index=0, device=0
  Amp-Out caps: {dac_amp}
  Amp-Out vals:  [0x43 0x43]
Node 0x06 [Audio Output] wcaps 0x411: Stereo
  Converter: stream=0, channel=0
Node 0x14 [Pin Complex] wcaps 0x40058d: Stereo Amp-Out
  Pincap 0x0001003c: OUT EAPD Detect
  Amp-Out caps: ofs=0x00, nsteps=0x00, stepsize=0x00, mute=1
  Pin Default 0x90170110: [Fixed] Speaker at Int N/A
    Conn = Analog, Color = Unknown
  Control: name="Speaker Playback Switch", index=0, device=0
  Connection: 1
     0x02
Node 0x17 [Pin Complex] wcaps 0x40058d: Stereo Amp-Out
  Pincap 0x0001003c: OUT HP Detect
  Amp-Out caps: ofs=0x00, nsteps=0x00, stepsize=0x00, mute=1
  Pin Default {bass_pin_default}: {bass_render}
    Conn = Analog, Color = Unknown{bass_ctl}{bass_conns}
Node 0x18 [Pin Complex] wcaps 0x40048b: Stereo Amp-In
  Pincap 0x00003724: IN Detect
  Pin Default 0x411111f0: [N/A] Speaker at Ext Rear
Node 0x1b [Pin Complex] wcaps 0x40058f: Stereo Amp-In Amp-Out
  Pincap 0x0001373c: IN OUT EAPD Detect
  Pin Default 0x411111f0: [N/A] Speaker at Ext Rear
Node 0x1e [Pin Complex] wcaps 0x400501: Stereo
  Pincap 0x00000010: OUT
  Pin Default 0x411111f0: [N/A] Speaker at Ext Rear
Node 0x21 [Pin Complex] wcaps 0x40058d: Stereo Amp-Out
  Pincap 0x0001001c: OUT HP EAPD Detect
  Pin Default 0x03211020: [Jack] HP Out at Ext Left
  Control: name="Headphone Playback Switch", index=0, device=0
"""


CODEC_TWO_PINS = _codec_dump()
CODEC_ONE_PIN = _codec_dump(bass_pin_default="0x411111f0")

# An HDMI codec as it appears beside the analog one in real reports. Its SSID
# must never be tested against the quirk table.
CODEC_HDMI = """\
Codec: Intel Alderlake-P HDMI
Address: 2
Vendor Id: 0x8086281c
Subsystem Id: 0x80860101
Node 0x05 [Pin Complex] wcaps 0x400781: Digital
  Pincap 0x09000094: OUT Detect HDMI DP
  Pin Default 0x18560010: [Jack] Digital Out at Int HDMI
"""


def test_parse_codec_pins_two_speakers():
    ssid, pins, unconfigured = speakers.parse_hda_codec_pins(CODEC_TWO_PINS)
    assert ssid == "17AA22E6"
    assert [(s.node, s.role, s.channels) for s in pins] == [
        ("0x14", "tweeter", 2), ("0x17", "woofer", 2)]
    assert all(s.codec == "17AA22E6" for s in pins)


def test_parse_codec_pins_hidden_woofer():
    """With 0x17 marked unconnected the woofer stops being a speaker pin and
    becomes indistinguishable from the spare ones."""
    _, pins, unconfigured = speakers.parse_hda_codec_pins(CODEC_ONE_PIN)
    assert [s.node for s in pins] == ["0x14"]
    assert "0x17" in [p.node for p in unconfigured]
    # With no bass-named pin beside it this is not a tweeter (issue #84:
    # "tweeter" sat a few lines above "full-range stereo") — and not
    # "full-range" either: nothing probed says what it drives.
    assert [s.role for s in pins] == ["speaker"]


def test_parse_codec_pins_reports_spare_output_pins():
    """0x1b and 0x1e are output-capable with no default config; 0x18 is an
    input pin and 0x21 is a configured jack, so neither may be listed."""
    _, _, unconfigured = speakers.parse_hda_codec_pins(CODEC_TWO_PINS)
    assert [p.node for p in unconfigured] == ["0x1b", "0x1e"]
    assert all(p.pin_default == "0x411111f0" for p in unconfigured)
    assert all(p.codec == "17AA22E6" for p in unconfigured)


def test_parse_codec_pins_hdmi_has_no_speakers():
    ssid, pins, unconfigured = speakers.parse_hda_codec_pins(CODEC_HDMI)
    assert ssid == "80860101"
    assert pins == [] and unconfigured == []


# --- Which converter a pin listens to ---------------------------------------
#
# The same dumps read for their routing. On the development machine pin 0x17
# sits on a four-entry connection list with 0x03 selected, and the driver has
# overridden the list it caches down to two entries — the three states below
# are that pin starred elsewhere, starred where the driver wants it, and a
# dump that prints no connection lines for it at all.

CODEC_ROUTE_WRONG = _codec_dump(bass_conn="0x02 0x03 0x06* 0x08",
                                bass_driver_conn="")
CODEC_ROUTE_FIXED = _codec_dump(bass_conn="0x02* 0x03 0x06 0x08",
                                bass_driver_conn="0x02")
CODEC_ROUTE_UNREADABLE = _codec_dump(bass_conn="", bass_driver_conn="")


def test_parse_routing_reads_the_selected_source():
    routing = speakers.parse_hda_codec_routing(CODEC_TWO_PINS)
    assert routing.codec == "17AA22E6"
    route = routing.routes["0x17"]
    assert route.sources == ("0x02", "0x03", "0x06", "0x08")
    assert route.selected == "0x03"
    # The star is the whole answer: the same list, starred elsewhere, is a
    # different route with the same sources.
    assert speakers.parse_hda_codec_routing(
        CODEC_ROUTE_WRONG).routes["0x17"].selected == "0x06"


def test_parse_routing_single_connection_has_no_marker():
    """The kernel reads the selector only when there is a choice, so a
    one-entry list prints unstarred — there the sole entry is the selection,
    and a parser that waited for a star would call pin 0x14 unrouted."""
    route = speakers.parse_hda_codec_routing(CODEC_TWO_PINS).routes["0x14"]
    assert route.sources == ("0x02",)
    assert route.selected == "0x02"


def test_parse_routing_reads_the_in_driver_override():
    routing = speakers.parse_hda_codec_routing(CODEC_ROUTE_FIXED)
    assert routing.routes["0x17"].driver_sources == ("0x02",)
    # Printed only where the driver's cached list differs from the hardware's,
    # which is why its absence carries meaning: pin 0x14 has none.
    assert routing.routes["0x14"].driver_sources == ()
    assert routing.routes["0x17"].sources == ("0x02", "0x03", "0x06", "0x08")


def test_parse_routing_marks_a_widget_with_no_output_amp():
    """Node 0x06 prints no Amp-Out line and pin 0x17's is the mute-only amp
    every pin carries (nsteps=0x00) — neither can turn anything down."""
    volume = speakers.parse_hda_codec_routing(CODEC_TWO_PINS).volume
    assert volume["0x02"] is True
    assert volume["0x06"] is False
    assert volume["0x17"] is False
    # "N/A" is the third way the caps can read, and it means the same as none.
    assert speakers.parse_hda_codec_routing(
        _codec_dump(dac_volume=False)).volume["0x02"] is False
    # A node the dump never printed is absent, not False: the map says what a
    # codec has, and cannot be asked about a widget it never saw.
    assert "0x99" not in volume


def test_parse_routing_tolerates_a_zero_length_connection():
    """HDMI pins print "Connection: 0" with no list under them — here as the
    last line of the dump, so a count line with nothing after it at all."""
    routing = speakers.parse_hda_codec_routing(CODEC_HDMI + "  Connection: 0\n")
    assert routing.routes["0x05"].sources == ()
    assert routing.routes["0x05"].selected == ""


def test_parse_routing_does_not_bind_a_mixers_list_to_a_pin():
    """A search over the whole file would hand pin 0x17 the mixer's list: a
    rendered connection list names no widget of its own, and only the Node
    block it sits under says whose it is."""
    dump = CODEC_ROUTE_UNREADABLE.replace(
        "Node 0x18 [Pin Complex]",
        "Node 0x0c [Audio Mixer] wcaps 0x20010b: Stereo Amp-In\n"
        "  Amp-In caps: ofs=0x00, nsteps=0x03, stepsize=0x27, mute=0\n"
        "  Connection: 2\n"
        "     0x02 0x0b\n"
        "Node 0x18 [Pin Complex]")
    routing = speakers.parse_hda_codec_routing(dump)
    assert routing.routes["0x17"].sources == ()
    assert routing.routes["0x14"].sources == ("0x02",)
    # The mixer is no pin, so it gets no route — but it is a node, so its
    # (input-only) amp is still recorded as carrying no output volume.
    assert "0x0c" not in routing.routes
    assert routing.volume["0x0c"] is False


def test_parse_routing_missing_connection_line_yields_no_selected():
    """A dump that prints nothing about a pin's sources leaves every field
    empty — there is no source to guess at, and guessing is what would put a
    wrong node id in front of a user."""
    route = speakers.parse_hda_codec_routing(CODEC_ROUTE_UNREADABLE).routes["0x17"]
    assert route.sources == ()
    assert route.selected == ""
    assert route.driver_sources == ()


def test_detect_hda_speakers_records_the_routing_it_already_read(tmp_path):
    """Wiring guard, and a cost one: routing comes out of the codec dump the
    pin scan reads, so it adds nothing to what a default run touches."""
    proc = tmp_path / "proc/asound/card0"
    proc.mkdir(parents=True)
    (proc / "codec#0").write_text(CODEC_TWO_PINS)
    (proc / "codec#2").write_text(CODEC_HDMI)

    info = speakers.SpeakerInfo()
    speakers._detect_hda_speakers(info, tmp_path / "proc/asound",
                                  tmp_path / "sys/class/sound")
    assert sorted(info.routing) == ["17AA22E6", "80860101"]
    analog = info.routing["17AA22E6"]
    assert analog.routes["0x17"].selected == "0x03"
    assert analog.volume["0x02"] is True


@pytest.mark.parametrize("cfg,speaker,unconnected", [
    (0x90170110, True, False),   # "[Fixed] Speaker at Int N/A"
    (0x90170121, True, False),   # what the issue #53 fixup writes for 0x17
    (0x411111f0, False, True),   # "[N/A] Speaker at Ext Rear"
    (0x03211020, False, False),  # "[Jack] HP Out at Ext Left"
    (0x18560010, False, False),  # "[Jack] Digital Out at Int HDMI"
    (0x03a11030, False, False),  # "[Jack] Mic at Ext Left"
])
def test_pin_config_fields_decode_as_the_kernel_renders_them(
        cfg, speaker, unconnected):
    """The classifier reads the raw 32-bit config now, because an override
    arrives as a number with no rendered line to match against. Each value
    here is one a real dump carries, paired with how /proc renders it."""
    assert speakers._pin_is_internal_speaker(cfg) is speaker
    assert speakers._pin_is_unconnected(cfg) is unconnected


def test_parse_pin_config_overrides():
    assert speakers.parse_pin_config_overrides(
        "0x17 0x90170121\n0x1b 0x411111f0\n") == {
            "0x17": 0x90170121, "0x1b": 0x411111f0}
    # An empty file is what a codec with no override reports, and the header
    # -less format means a malformed line can only be skipped.
    assert speakers.parse_pin_config_overrides("") == {}
    assert speakers.parse_pin_config_overrides("garbage\n0xzz 0x1\n") == {}


def test_read_pin_config_overrides_lines_up_proc_and_sysfs(tmp_path):
    """card index and codec address name both views, so nothing needs parsing
    to pair them: /proc/asound/card0/codec#0 ↔ /sys/class/sound/hwC0D0."""
    proc = tmp_path / "proc/asound/card0"
    proc.mkdir(parents=True)
    codec_path = proc / "codec#0"
    codec_path.write_text(CODEC_ONE_PIN)
    sysfs = tmp_path / "sys/class/sound"
    (sysfs / "hwC0D0").mkdir(parents=True)
    (sysfs / "hwC0D0/driver_pin_configs").write_text("0x17 0x90170121\n")

    assert speakers.read_pin_config_overrides(codec_path, sysfs) == {
        "0x17": speakers.PinOverride(0x90170121, "kernel fixup")}
    # user_pin_configs is the only one of the two gated behind
    # CONFIG_SND_HDA_RECONFIG, and it outranks the driver's where both exist.
    (sysfs / "hwC0D0/user_pin_configs").write_text("0x17 0x90170110\n")
    assert speakers.read_pin_config_overrides(codec_path, sysfs) == {
        "0x17": speakers.PinOverride(0x90170110, "manual pincfg")}
    # A codec with neither file reads as a machine with nothing overridden.
    assert speakers.read_pin_config_overrides(proc / "codec#1", sysfs) == {}


def _info(codec_dumps, cards=("0 [PCH ]: HDA-Intel - HDA Intel PCH",),
          pci=None, overrides=None):
    """A SpeakerInfo as _gather_speaker_info would build it from *codec_dumps*."""
    info = speakers.SpeakerInfo(sound_cards=list(cards), pci_subsystem=pci)
    for dump in codec_dumps:
        ssid, pins, unconfigured = speakers.parse_hda_codec_pins(dump, overrides)
        info.speakers.extend(pins)
        info.unconfigured_pins.extend(unconfigured)
        info.hda_codecs.append(("10EC0287", ssid, "Realtek ALC287"))
        routing = speakers.parse_hda_codec_routing(dump)
        if routing.codec:
            info.routing[routing.codec] = routing
            info.pin_configs[routing.codec] = \
                speakers.parse_hda_pin_defaults(dump)
    return info


# 17AA:386A is the issue #53 machine: in the table, HDA_CODEC_QUIRK-keyed, and
# fixed by b70f007a9fc6. Its `since` is machine-written and moves on upstream's
# schedule, so no test here may assume a value for it.
ISSUE_53_SSID = "0x17aa386a"

# The state that used to be unreadable: the fixup is applied, so the driver
# drives 0x17 and builds its control, while /proc goes on printing the
# firmware's 0x411111f0 for it — the register a fixup never writes.
CODEC_FIXUP_APPLIED = _codec_dump(ssid=ISSUE_53_SSID,
                                  bass_pin_default="0x411111f0",
                                  bass_control=True)
FIXUP_OVERRIDE = {"0x17": speakers.PinOverride(0x90170121, "kernel fixup")}


def test_override_reveals_the_pin_proc_still_calls_unconnected():
    _, pins, unconfigured = speakers.parse_hda_codec_pins(
        CODEC_FIXUP_APPLIED, FIXUP_OVERRIDE)
    assert [(s.node, s.role, s.override) for s in pins] == [
        ("0x14", "tweeter", ""), ("0x17", "woofer", "kernel fixup")]
    assert "0x17" not in [p.node for p in unconfigured]


def test_warning_clears_once_the_fixup_is_applied():
    """The regression that mattered: reading /proc alone, a user who applied
    the modprobe fix was told to apply it again, on every run, forever — and
    step 2 of that procedure asked them to confirm something that could never
    happen."""
    assert speakers.find_hidden_speaker_pin(_info([CODEC_FIXUP_APPLIED])) is not None
    assert speakers.find_hidden_speaker_pin(
        _info([CODEC_FIXUP_APPLIED], overrides=FIXUP_OVERRIDE)) is None


def test_detect_hda_speakers_reads_the_override(tmp_path):
    """Wiring guard: the parser honouring an override is worth nothing if the
    gatherer never reads one."""
    proc = tmp_path / "proc/asound/card0"
    proc.mkdir(parents=True)
    (proc / "codec#0").write_text(CODEC_FIXUP_APPLIED)
    sysfs = tmp_path / "sys/class/sound"
    (sysfs / "hwC0D0").mkdir(parents=True)
    (sysfs / "hwC0D0/driver_pin_configs").write_text("0x17 0x90170121\n")

    info = speakers.SpeakerInfo()
    speakers._detect_hda_speakers(info, tmp_path / "proc/asound", sysfs)
    assert [(s.node, s.override) for s in info.speakers] == [
        ("0x14", ""), ("0x17", "kernel fixup")]
    assert [p.node for p in info.unconfigured_pins] == ["0x1b", "0x1e"]


def test_speaker_info_tags_an_overridden_pin(capsys):
    """Without the tag, an applied fixup and a BIOS-declared speaker render
    identically — leaving the user's verification step nothing to look at."""
    info = _info([CODEC_FIXUP_APPLIED], overrides=FIXUP_OVERRIDE)
    report_speaker._print_speaker_info(info)
    out = capsys.readouterr().out
    assert "0x17: Bass Speaker Playback Switch (woofer, stereo) [kernel fixup]" in out
    assert "0x14: Speaker Playback Switch (tweeter, stereo) — driven from 0x02\n" in out



def test_speaker_info_does_not_call_a_lone_pin_a_tweeter(capsys):
    """TRAP (issue #84): the reporter's paste read `0x14: Speaker Playback
    Switch (tweeter, stereo)` two sections above `2 speakers → full-range
    stereo`. The two sections describe the same pin and may not disagree."""
    info = _info([CODEC_ONE_PIN])
    report_speaker._print_speaker_info(info)
    out = capsys.readouterr().out
    assert "0x14: Speaker Playback Switch (speaker, stereo)" in out
    assert "full-range stereo" in out
    assert "tweeter" not in out


def test_hidden_pin_detected_on_listed_machine():
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    found = speakers.find_hidden_speaker_pin(info)
    assert found is not None
    quirk, codec_ssid, missing, _key = found
    assert codec_ssid == "17AA386A"
    assert quirk.model == "alc287-yoga9-bass-spk-pin"
    # Only the pin that is actually absent — 0x14 is configured and must not
    # be reported as something the kernel isn't driving.
    assert missing == ["0x17"]


def test_no_warning_when_both_pins_present():
    """The same listed machine, once the quirk is applied, must go silent —
    otherwise the warning would never stop firing after the user fixed it."""
    info = _info([_codec_dump(ssid=ISSUE_53_SSID)])
    assert speakers.find_hidden_speaker_pin(info) is None


def test_no_warning_for_unlisted_machine():
    """One pin on a machine upstream has no fixup for is simply a 2-driver
    laptop — the case that covers most reports we hold (#33, #36, #44, #46,
    #50, all "Stereo speakers, 2W x2" per the manufacturer)."""
    info = _info([_codec_dump(ssid="0x17aa38dc",
                              bass_pin_default="0x411111f0")])
    assert speakers.find_hidden_speaker_pin(info) is None


def test_hdmi_codec_ssid_never_matches():
    """A listed id appearing as an HDMI codec's SSID must not fire: pins are
    counted per codec, and an HDMI codec has none to be short of."""
    hdmi = CODEC_HDMI.replace("0x80860101", ISSUE_53_SSID)
    info = _info([_codec_dump(ssid="0x17aa38dc"), hdmi])
    assert speakers.find_hidden_speaker_pin(info) is None


def test_pci_keyed_quirk_matches_off_sof():
    """17AA:3801 is SND_PCI_QUIRK-keyed, so on a legacy HDA card it may match
    the PCI subsystem id even though the codec's own id differs."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_pin_default="0x411111f0")],
                 pci=("17AA", "3801"))
    assert speakers.find_hidden_speaker_pin(info) is not None


def test_pci_keyed_quirk_ignored_on_sof():
    """On SOF the kernel sees a zeroed PCI subsystem id and can only match on
    the codec's, so claiming a PCI match there would be a match the kernel
    never makes (upstream commit b70f007a9fc6)."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_pin_default="0x411111f0")],
                 cards=("0 [sofhdadsp ]: sof-hda-dsp - sof-hda-dsp",),
                 pci=("17AA", "3801"))
    assert speakers.find_hidden_speaker_pin(info) is None


def test_codec_keyed_quirk_never_matches_pci_id():
    """17AA:386A is HDA_CODEC_QUIRK-keyed: upstream matches it against the
    codec's subsystem id only, so a PCI-id match must not be claimed."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_pin_default="0x411111f0")],
                 pci=("17AA", "386A"))
    assert speakers.find_hidden_speaker_pin(info) is None


def test_soundwire_machine_is_never_checked():
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    info.soundwire_devices = [("01FA", "3556")]  # flips bus_type to soundwire
    assert speakers.find_hidden_speaker_pin(info) is None


def test_warning_offers_no_modprobe_line_without_a_forcible_name(capsys):
    """17AA:38CF's fixup has no name in the kernel's models table, so there is
    nothing to force — printing a command that can't work would be worse than
    saying an upgrade is the only route."""
    info = _info([_codec_dump(ssid="0x17aa38cf",
                              bass_pin_default="0x411111f0")])
    assert report_speaker.warn_hidden_speaker_pin(
        speakers.find_hidden_speaker_pin(info), info) is not None
    out = capsys.readouterr().out
    assert "sudo tee" not in out and "hda_model" not in out
    assert "can't be forced by hand" in out


def test_hidden_pin_warning_copy(capsys):
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    found = speakers.find_hidden_speaker_pin(info)
    finding = report_speaker.warn_hidden_speaker_pin(found, info)
    out = capsys.readouterr().out
    assert finding is not None and finding.kind == "hint"
    # The fix, its verification, and its undo must all be present: a modprobe
    # line with no way back is not a safe thing to print.
    assert "alc287-yoga9-bass-spk-pin" in out
    assert "--speaker-info" in out
    assert f"rm {report_speaker._MODPROBE_CONF}" in out
    # The upgrade route has to be the one this machine's row implies — but
    # which one that is moves under the weekly table refresh, and quoting a
    # branch's wording here failed the week 386A's quirk reached a release.
    # So: assert the block prints whatever upgrade_prospect returns for the
    # matched row, and leave which branch says what to the tests below.
    assert " ".join(report_speaker.upgrade_prospect(found[0], info.kernel).split()) \
        in " ".join(out.split())


def test_hidden_pin_warning_silent_without_match(capsys):
    assert report_speaker.warn_hidden_speaker_pin(None, speakers.SpeakerInfo()) is None
    assert capsys.readouterr().out == ""


def test_speaker_pin_doctor_check():
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    check = report_speaker.speaker_pin_status(info)
    assert check is not None and check.status == DOCTOR_WARN
    assert report_speaker.speaker_pin_status(_info([_codec_dump(ssid=ISSUE_53_SSID)])) is None


def test_hda_model_module_falls_back_to_legacy(tmp_path):
    """No hda_model parameter anywhere (legacy snd-hda-intel, or nothing
    loaded) must still yield a usable module/parameter pair."""
    assert speakers.hda_model_module(True, tmp_path) == ("snd_hda_intel", "model")


def test_hda_model_module_finds_whichever_driver_exposes_it(tmp_path):
    """The parameter moved between SOF modules across kernels, so it is found
    by scanning rather than by name."""
    params = tmp_path / "snd_sof_intel_hda_generic" / "parameters"
    params.mkdir(parents=True)
    (params / "hda_model").write_text("\n")
    assert speakers.hda_model_module(True, tmp_path) == (
        "snd_sof_intel_hda_generic", "hda_model")


# `since` exists so the three upgrade situations can be told apart. Getting
# this wrong sends a reader after a kernel they already have, or after one
# that doesn't carry the fix at all.

def _quirk(since, model="alc287-yoga9-bass-spk-pin"):
    return speaker_pin_quirks.PinQuirk(model, pins="0x17", since=since,
                                       codec_only=True)


def test_upgrade_prospect_not_in_any_release():
    text = report_speaker.upgrade_prospect(_quirk(""), release="7.1.5-amd64")
    assert "not in any released kernel yet" in text
    assert "upgrad" in text  # says so explicitly rather than staying silent


def test_upgrade_prospect_user_is_behind():
    text = report_speaker.upgrade_prospect(_quirk("7.2"), release="7.0.0-1009-oem")
    assert "Linux 7.2 and newer" in text
    assert "already" not in text


def test_upgrade_prospect_user_is_already_past_it():
    """The case a boolean could not express: their kernel carries the fix and
    the pin is still missing, so telling them to upgrade is telling them to go
    and get what they have."""
    text = report_speaker.upgrade_prospect(_quirk("6.15"), release="7.1.5+deb14-amd64")
    assert "new enough to carry this fix" in text
    assert "7.1" in text and "6.15" in text
    # Follows "your kernel isn't applying it": "should already be applying"
    # read as the tool contradicting itself.
    assert "should already be" not in text
    assert "can't tell which" in text and "undo step below" in text
    # No forcible name: no undo step to point at.
    nameless = report_speaker.upgrade_prospect(
        _quirk("6.15", model=""), release="7.1.5+deb14-amd64")
    assert "undo step" not in nameless and "only route" in nameless


def test_upgrade_prospect_unparseable_kernel_falls_back_to_upgrade_advice():
    text = report_speaker.upgrade_prospect(_quirk("7.2"), release="not-a-version")
    assert "Linux 7.2 and newer" in text


# The table covers fixups that declare a machine's *only* speaker pin (HP
# Spectre x360, ASUS ROG), not just a second one. Two things follow, and both
# were wrong under the first pin-counting predicate.

def test_fires_when_the_declared_pin_is_missing_but_another_speaker_exists():
    """17AA:390D declares 0x17. A machine showing only 0x14 is short of it,
    even though it has a speaker pin — so "has speakers" can't be the test."""
    info = _info([_codec_dump(ssid="0x17aa390d",
                              bass_pin_default="0x411111f0")])
    assert speakers.find_hidden_speaker_pin(info) is not None


def test_fires_when_the_codec_has_no_speaker_pins_at_all():
    """103C:8519's fixup declares 0x14 — the only speaker. Before it applies
    the codec has no speaker pins, and keying off speakers alone would skip
    exactly the machine that needs this."""
    dump = _codec_dump(ssid="0x103c8519", bass_pin_default="0x411111f0")
    dump = dump.replace("Pin Default 0x90170110: [Fixed] Speaker at Int N/A",
                        "Pin Default 0x411111f0: [N/A] Speaker at Ext Rear")
    info = _info([dump])
    assert info.speakers == []
    found = speakers.find_hidden_speaker_pin(info)
    assert found is not None and found[0].pins == "0x14"
    assert found[2] == ["0x14"]


def test_silent_once_every_declared_pin_is_present():
    """The regression the pin-counting predicate would have shipped: a fixup
    declaring one pin, on a machine that now has it, must stop warning."""
    info = _info([_codec_dump(ssid="0x17aa390d")])
    assert speakers.find_hidden_speaker_pin(info) is None


# The negative signal (issue #53): the table only knows machines upstream has
# been told about, so a hidden woofer nobody has reported yet is invisible
# here. Its owner can read the spec sheet in seconds; we can't.

def test_asks_about_speaker_count_when_nothing_matched():
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_pin_default="0x411111f0")])
    finding = report_speaker.unlisted_speaker_pin_finding(info)
    assert finding is not None and finding.kind == "ask"
    assert "more speakers" in finding.ask
    # Names the pins, since nothing is printed above it in a normal run.
    assert "0x14" in finding.detail and "0x17" in finding.detail


def test_no_speaker_count_ask_when_the_pair_is_complete():
    """Two speaker pins and spare output pins is the development machine —
    nothing ambiguous, so nothing to ask."""
    assert report_speaker.unlisted_speaker_pin_finding(_info([_codec_dump()])) is None


def test_no_speaker_count_ask_when_a_quirk_already_matched():
    """That run has a real fix to offer; a question would compete with it."""
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    assert report_speaker.unlisted_speaker_pin_finding(info) is None


def test_no_speaker_count_ask_without_spare_output_pins():
    """No unconfigured output pin means there is nowhere for a hidden speaker
    to be, so a single pair is simply a single pair."""
    dump = _codec_dump(ssid="0x17aa9999", bass_pin_default="0x411111f0")
    info = _info([dump])
    info.unconfigured_pins.clear()
    assert report_speaker.unlisted_speaker_pin_finding(info) is None


# --- Regressions caught in review of the issue #53 work ---------------------

def test_other_codecs_cannot_borrow_the_machine_pci_id():
    """A PCI-keyed quirk describes the machine, not a codec. Lending that id to
    an HDMI codec that merely has a spare output pin produced a warning naming
    the wrong codec that no user action could ever clear."""
    analog = _codec_dump(ssid="0x17aa9999")          # both pins configured
    hdmi = CODEC_HDMI.replace(
        "Pin Default 0x18560010: [Jack] Digital Out at Int HDMI",
        "Pin Default 0x411111f0: [N/A] Speaker at Ext Rear")
    # 1028:0B37 is PCI-keyed and declares 0x14 0x17.
    info = _info([analog, hdmi], pci=("1028", "0B37"))
    assert speakers.find_hidden_speaker_pin(info) is None


def test_declared_pins_must_exist_on_the_matching_codec():
    """A codec that has neither pin the fixup names is not the codec the fixup
    is about, whatever id matched."""
    hdmi = CODEC_HDMI.replace("0x80860101", "0x10280B37")
    info = _info([hdmi])
    assert speakers.find_hidden_speaker_pin(info) is None


def test_microsoft_usb_device_does_not_read_as_a_sof_machine():
    """"microsoft" contains "sof". An unanchored substring test over the cards
    file let a plugged-in webcam silently disable the PCI-keyed arm, so the
    same machine reported differently depending on what was plugged in."""
    cards = ("0 [PCH            ]: HDA-Intel - HDA Intel PCH",
             "1 [Studio         ]: USB-Audio - Microsoft LifeCam Studio")
    assert speakers._card_uses_sof(list(cards)) is False
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_pin_default="0x411111f0")],
                 cards=cards, pci=("17AA", "3801"))
    assert speakers.find_hidden_speaker_pin(info) is not None


@pytest.mark.parametrize("line,expected", [
    ("0 [sofhdadsp      ]: sof-hda-dsp - sof-hda-dsp", True),
    ("0 [PCH            ]: HDA-Intel - HDA Intel PCH", False),
    ("1 [Studio         ]: USB-Audio - Microsoft LifeCam Studio", False),
    ("2 [Headset        ]: USB-Audio - Microsoft Modern USB Headset", False),
    ("0 [Generic        ]: HDA-Intel - HD-Audio Generic", False),
])
def test_card_uses_sof_reads_the_driver_field(line, expected):
    assert speakers._card_uses_sof([line]) is expected


def test_modprobe_line_names_the_driver_that_owns_the_codec(tmp_path):
    """SOF modules are routinely loaded beside snd_hda_intel, so "whichever
    module exposes hda_model" wrote the option to a module driving nothing."""
    params = tmp_path / "snd_sof_intel_hda_generic" / "parameters"
    params.mkdir(parents=True)
    (params / "hda_model").write_text("\n")
    assert speakers.hda_model_module(False, tmp_path) == ("snd_hda_intel", "model")
    assert speakers.hda_model_module(True, tmp_path) == (
        "snd_sof_intel_hda_generic", "hda_model")


def test_warning_names_only_the_missing_pin(capsys):
    """0x14 is configured on this machine; saying the kernel isn't driving it
    would send the reader after a pin that works."""
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    report_speaker.warn_hidden_speaker_pin(speakers.find_hidden_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "pin 0x17" in out and "0x14" not in out


def test_copy_never_asserts_a_pin_count_it_cannot_know(capsys):
    """The detector fires with zero configured pins too, where "one pin
    configured ... a second one — the woofers" is false twice over."""
    dump = _codec_dump(ssid="0x103c8519", bass_pin_default="0x411111f0")
    dump = dump.replace("Pin Default 0x90170110: [Fixed] Speaker at Int N/A",
                        "Pin Default 0x411111f0: [N/A] Speaker at Ext Rear")
    info = _info([dump])
    found = speakers.find_hidden_speaker_pin(info)
    report_speaker.warn_hidden_speaker_pin(found, info)
    out = capsys.readouterr().out
    check = report_speaker.speaker_pin_status(info)
    assert "one internal speaker pin" not in out + check.detail
    assert "second one" not in out + check.detail
    assert "pin 0x14" in out and "pin 0x14" in check.detail
    # No speaker pin survives here, so there is no "rest" to shape.
    assert "shapes the rest alone" not in out


def test_doctor_carries_the_fix_only_when_there_is_one():
    """--doctor used to send every reader elsewhere for the modprobe line, and
    the 30 model-less rows have none to send them to."""
    listed = _info([_codec_dump(ssid=ISSUE_53_SSID,
                                bass_pin_default="0x411111f0")])
    check = report_speaker.speaker_pin_status(listed)
    assert any("| sudo tee /etc/modprobe.d/speaker-pin-fix.conf" in text
               for _, text in check.steps)
    # Nothing may send the reader off to another invocation for the fix.
    assert "--doctor" not in check.detail

    nameless = _info([_codec_dump(ssid="0x17aa38cf",
                                  bass_pin_default="0x411111f0")])
    nameless_check = report_speaker.speaker_pin_status(nameless)
    # The steps still carry the verification link; what they must not carry
    # is a command the row has no name for.
    assert not any("sudo" in text for _, text in nameless_check.steps)
    assert "modprobe" not in nameless_check.detail


def test_doctor_and_the_end_of_run_block_print_one_procedure(capsys):
    """TRAP: the two surfaces used to hold separate copies of the fix. Same
    builder now, so a command edited on one side can't go stale on the other."""
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    report_speaker.warn_hidden_speaker_pin(speakers.find_hidden_speaker_pin(info), info)
    printed = capsys.readouterr().out
    commands = [t for style, t in report_speaker.speaker_pin_status(info).steps
                if style == "cta"]
    assert commands
    for text in commands:
        assert text in printed


def test_pin_fix_names_the_module_that_owns_the_codec():
    """Legacy HDA takes `model=`; the SOF parameter is scanned from /sys/module
    and covered by test_modprobe_line_names_the_driver_that_owns_the_codec."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    legacy = [t for _, t in report_speaker.speaker_pin_fix_steps(quirk, ["0x17"], False, 90)]
    assert any("options snd_hda_intel model=alc287-yoga9-bass-spk-pin" in t
               for t in legacy)


_HDA_DRIVER = "/sys/bus/pci/drivers/snd_hda_intel"
_PCI_DEVICES = "/sys/bus/pci/devices"


def test_model_option_reaches_every_snd_hda_intel_controller(fake_host):
    """TRAP (#51): `model=` is indexed by probe slot, so a bare name reached
    only the first controller — on the 14ASP9 its HDMI card, leaving the
    ALC287 on card 1 untouched. One copy per bound controller reaches it
    whatever the slot; the driver's own sysfs entries are not controllers."""
    for entry in ("0000:c4:00.1", "0000:c4:00.6", "bind", "unbind", "new_id",
                  "module"):
        fake_host(f"{_HDA_DRIVER}/{entry}", "")
    assert speakers.hda_model_option("alc287-yoga9-bass-spk-pin", False) == (
        "options snd_hda_intel model="
        "alc287-yoga9-bass-spk-pin,alc287-yoga9-bass-spk-pin", 2)


def test_model_option_counts_controllers_switched_off_with_enable(fake_host):
    """TRAP: `enable=0,1` (a common way to silence HDMI audio) leaves slot 0
    taken but unbound, so counting bound controllers alone printed one copy
    and it landed on the switched-off slot. Every HD-audio-class PCI function
    counts, whether bound or not; other classes and wide PCI domains too."""
    fake_host(f"{_HDA_DRIVER}/0000:c4:00.6", "")
    fake_host(f"{_PCI_DEVICES}/0000:c4:00.1/class", "0x040300\n")
    fake_host(f"{_PCI_DEVICES}/0000:c4:00.6/class", "0x040300\n")
    fake_host(f"{_PCI_DEVICES}/0000:c4:00.0/class", "0x030000\n")
    assert speakers.hda_model_option("x", False) == (
        "options snd_hda_intel model=x,x", 2)
    fake_host(f"{_PCI_DEVICES}/10000:e0:1f.3/class", "0x040380\n")
    assert speakers.hda_model_option("x", False)[1] == 3


def test_model_option_stays_single_on_one_controller_and_on_sof(
        fake_host, tmp_path):
    """#53's Intel machine has one controller: its shipped line must not
    change. SOF's hda_model is a single string, never an array."""
    fake_host(f"{_HDA_DRIVER}/0000:00:1f.3", "")
    assert speakers.hda_model_option("x", False) == (
        "options snd_hda_intel model=x", 1)
    params = tmp_path / "snd_sof_intel_hda_generic" / "parameters"
    params.mkdir(parents=True)
    (params / "hda_model").write_text("\n")
    fake_host(f"{_HDA_DRIVER}/0000:01:00.1", "")
    assert speakers.hda_model_option("x", True, tmp_path) == (
        "options snd_sof_intel_hda_generic hda_model=x", 1)


def test_repeated_model_name_is_explained_where_it_is_printed(fake_host):
    """A doubled name with no word of why reads as a paste error, and the
    natural "fix" is the single name that misses the speakers."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]

    def prose():
        return " ".join(t for s, t in report_speaker.speaker_pin_fix_steps(
            quirk, ["0x17"], False, 90) if s != "cta")

    fake_host(f"{_HDA_DRIVER}/0000:00:1f.3", "")
    assert "repeated once per audio controller" not in prose()
    fake_host(f"{_HDA_DRIVER}/0000:01:00.1", "")
    assert "repeated once per audio controller" in prose()


def test_model_name_is_explained_before_the_command_not_after(fake_host):
    """A reader meeting a model name not theirs, or a doubled one, in a line
    they are about to sudo stops there; an explanation under it came too
    late for both reviewers who read it."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    fake_host(f"{_HDA_DRIVER}/0000:00:1f.3", "")
    fake_host(f"{_HDA_DRIVER}/0000:01:00.1", "")
    lines = [t for _, t in report_speaker.speaker_pin_fix_steps(
        quirk, ["0x17"], False, 80)]
    command = next(i for i, t in enumerate(lines) if "echo 'options" in t)
    before = " ".join(" ".join(lines[:command]).split())
    assert "kernel's label for the fix" in before
    assert "repeated once per audio controller" in before


def test_pin_fix_wraps_prose_but_never_a_command():
    """A command folded by textwrap doesn't run; the terminal soft-wrapping a
    long one is fine. So width may only reflow the prose."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    narrow = report_speaker.speaker_pin_fix_steps(quirk, ["0x17"], True, 40)
    commands = [t for style, t in narrow if style == "cta"]
    assert any(len(t) > 40 for t in commands)          # left intact
    assert all(len(t) <= 40 for style, t in narrow if style == "dim")


def test_report_never_calls_a_flagged_pin_an_ordinary_spare(capsys):
    """TRAP: --doctor prints the fix and then, 40 lines down, this section. A
    blanket "spare pins are normal" and a flat speaker count under a warning
    that says one is missing read as the bottom line, and talk the reader out
    of the fix they were just handed."""
    info = _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])
    report_speaker._print_speaker_info(info)
    out = capsys.readouterr().out

    assert "0x17: pincap OUT HP Detect" in out
    lines = out.splitlines()
    # The flag is the line under the pin, not its tail: appended, it was the
    # end of a 130-column line and wrapped away from the pin it flagged.
    at = next(i for i, l in enumerate(lines) if l.strip().startswith("0x17:"))
    assert "⚠" in lines[at + 1] and "kernel fix" in lines[at + 1]
    spare = next(i for i, l in enumerate(lines) if l.strip().startswith("0x1b:"))
    assert "⚠" not in lines[spare] and "⚠" not in lines[spare + 1]
    assert "(spare pins are normal" not in out
    assert "the flagged pin above would add more" in out


def test_ordinary_machine_keeps_the_plain_spare_pin_note(capsys):
    """The development machine's 0x1b/0x1e really are spare, and nothing here
    may imply otherwise — most reports come from machines like this one."""
    report_speaker._print_speaker_info(_info([_codec_dump()]))
    out = capsys.readouterr().out
    assert "(spare pins are normal" in out
    assert "⚠" not in out and "flagged pin" not in out


def test_verification_step_points_at_the_surface_the_reader_is_on():
    """A --doctor reader has the hardware section on screen already; telling
    them to re-run with --speaker-info reads as a third command to type."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    run = " ".join(t for _, t in report_speaker.speaker_pin_fix_steps(quirk, ["0x17"], True, 90))
    doctor = " ".join(t for _, t in report_speaker.speaker_pin_fix_steps(
        quirk, ["0x17"], True, 90, speaker_info_shown=True))

    assert "re-run with --speaker-info" in run
    assert "re-run with --speaker-info" not in doctor
    # "above", not "below": --doctor prints its inventory before the checks
    # (.claude/rules/user-messages.md), so this used to send the reader
    # scrolling the wrong way past the section it names.
    assert "section above" in doctor
    assert "[kernel fixup]" in run and "[kernel fixup]" in doctor
    # Only the pointer may differ — the commands are the shared part.
    assert ([t for s, t in report_speaker.speaker_pin_fix_steps(quirk, ["0x17"], True, 90)
             if s == "cta"]
            == [t for s, t in report_speaker.speaker_pin_fix_steps(
                quirk, ["0x17"], True, 90, speaker_info_shown=True)
                if s == "cta"])


def test_fix_says_the_quirk_name_is_not_a_model_name():
    """`alc287-yoga9-bass-spk-pin` on a Yoga 7 reads like someone else's fix
    in a line the reader is about to run with sudo — upstream's own entry for
    this codec id is named "Lenovo Yoga 7 16IAP7"."""
    quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    prose = " ".join(" ".join(
        t for s, t in report_speaker.speaker_pin_fix_steps(
            quirk, ["0x17"], True, 90) if s != "cta").split())
    assert "not your model" in prose and "hardware id" in prose


def test_pin_fix_is_empty_without_a_forcible_name():
    nameless = speaker_pin_quirks.PinQuirk("", pins="0x17", since="6.10",
                                           codec_only=True)
    assert report_speaker.speaker_pin_fix_steps(nameless, ["0x17"], True, 90) == ()


def test_no_ask_when_the_run_printed_no_procedure():
    """user-messages.md: a finding the user cannot act on carries no ask."""
    nameless = speaker_pin_quirks.PinQuirk("", pins="0x17", since="6.10",
                                           codec_only=True)
    assert report_speaker._hidden_pin_finding(nameless, ["0x17"]).ask == ""
    forcible = nameless._replace(model="alc287-yoga9-bass-spk-pin")
    assert report_speaker._hidden_pin_finding(forcible, ["0x17"]).ask


def test_default_run_gatherer_skips_the_amp_evidence_sweep(monkeypatch):
    """_gather_speaker_info shells out to journalctl/dmesg and globs
    /lib/firmware for a report a default run never prints."""
    def boom(*a, **k):
        raise AssertionError("default run must not gather amp evidence")

    monkeypatch.setattr(amps, "_gather_amp_evidence", boom)
    monkeypatch.setattr(speakers, "detect_speaker_firmware_gates", boom)
    info = report_speaker._gather_speaker_pins()
    assert isinstance(info, speakers.SpeakerInfo)


# --- A speaker pin driven past its volume control ----------------------------
#
# The routing quirk class (`r-speaker-dac-misrouted` in
# docs/research/hardware-and-drivers.md): the pin is
# configured and looks healthy, but takes its signal from a widget with no
# output volume amp. Anchored to 17AA:3906 (Legion Pro 7i 16IAX10H), the
# codec-keyed row whose fixup carries a forcible name; its `since` is
# machine-written, so no test here may assume a value for it.

LEGION_SSID = "0x17aa3906"


def test_misrouted_pin_detected_on_listed_machine():
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    found = speakers.find_misrouted_speaker_pin(info)
    assert found is not None
    quirk, codec_ssid, pin, source, _key = found
    assert codec_ssid == "17AA3906"
    assert quirk.model == "alc287-lenovo-legion-aw88399"
    assert pin.node == "0x17"
    assert source == "0x06"


def test_routing_silent_once_the_pin_selects_an_allowed_source():
    """The fixed state must go quiet, or the warning never stops firing after
    the user's reboot — the same trap the pin warning had to dodge."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02* 0x03 0x06 0x08",
                              bass_driver_conn="0x02")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_the_source_has_a_volume_control():
    """Selected off the fixup's list but onto a widget with volume — the
    development machine's own shape (0x17 on 0x03) — is not the fault this
    class warns about, whatever the table says."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03* 0x06 0x08",
                              bass_driver_conn="")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_the_pin_is_not_a_configured_speaker():
    """A pin the kernel isn't driving can't be mis-routed — that state is the
    *pin* table's finding. This precondition is also what keeps the 28
    machines listed in both tables to one warning at a time."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_pin_default="0x411111f0",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_the_connection_is_unreadable():
    """No selected source, no finding: the table alone is an authority, not
    an observation, and firing on it was the recorded reason this class
    stayed unbuilt."""
    info = _info([_codec_dump(ssid=LEGION_SSID, bass_conn="",
                              bass_driver_conn="")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_the_driver_list_already_matches_the_fixup():
    """An In-driver list equal to the fixup's own says the override is
    applied; a starred entry contradicting it means our reading of the
    selector is wrong, and the kernel outranks our parse."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="0x02")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_the_source_is_not_in_the_dump():
    """A selected widget the dump never printed is unknown, not ampless —
    the detector may only claim what it read."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x0a* 0x08",
                              bass_driver_conn="")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_pci_keyed_route_quirk_matches_off_sof():
    """1028:075C is SND_PCI_QUIRK-keyed (and its fixup targets mixer 0x0c,
    not a DAC), so on a legacy HDA card it may match the PCI subsystem id."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")],
                 pci=("1028", "075C"))
    found = speakers.find_misrouted_speaker_pin(info)
    assert found is not None
    assert found[0].model == "alc298-spk-volume"


def test_pci_keyed_route_quirk_ignored_on_sof():
    """Same reasoning as the pin detector: SOF zeroes the PCI subsystem id
    the kernel sees, so a PCI match there is one the kernel never makes."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")],
                 cards=("0 [sofhdadsp ]: sof-hda-dsp - sof-hda-dsp",),
                 pci=("1028", "075C"))
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_codec_keyed_route_quirk_never_matches_pci_id():
    """17AA:3906 is HDA_CODEC_QUIRK-keyed; a machine whose *PCI* id happens
    to read the same must not borrow it."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")],
                 pci=("17AA", "3906"))
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_soundwire_machine_never_checked_for_routing():
    info = speakers.SpeakerInfo(soundwire_devices=[("025d", "0711")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_route_and_pin_warnings_never_fire_together():
    """1028:0A61 sits in both tables. Whichever state the machine is in, the
    user gets exactly one speaker warning — the configured-speaker
    precondition resolves it with no suppression code."""
    dell = "0x10280a61"
    # Pin hidden: the pin table's case, and the routing detector must yield.
    hidden = _info([_codec_dump(ssid=dell, bass_pin_default="0x411111f0",
                                bass_conn="0x02 0x03 0x06* 0x08",
                                bass_driver_conn="")])
    assert speakers.find_hidden_speaker_pin(hidden) is not None
    assert speakers.find_misrouted_speaker_pin(hidden) is None
    # Fixup applied: both quiet.
    fixed = _info([_codec_dump(ssid=dell, bass_conn="0x02* 0x03 0x06 0x08",
                               bass_driver_conn="0x02")])
    assert speakers.find_hidden_speaker_pin(fixed) is None
    assert speakers.find_misrouted_speaker_pin(fixed) is None
    # A hdajackretask-style pin override without the reroute: the pin warning
    # goes quiet and the routing one takes over — the machine-checkable form
    # of "a pin override is not a substitute" (`r-woofer-pin-hidden` in
    # docs/research/hardware-and-drivers.md, issue #53).
    half = _info([_codec_dump(ssid=dell, bass_pin_default="0x411111f0",
                              bass_control=True,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")],
                 overrides={"0x17": speakers.PinOverride(0x90170121, "user")})
    assert speakers.find_hidden_speaker_pin(half) is None
    assert speakers.find_misrouted_speaker_pin(half) is not None


def test_route_warning_yields_to_the_pin_one_on_a_different_pin():
    """1043:3A20 is in both tables naming DIFFERENT pins — the chain declares
    0x14 and reroutes 0x17 — so both faults are visible at once. They are one
    missing fixup with one remedy, and two procedures would write the same
    modprobe file twice, the second `tee` discarding the first."""
    info = _info([_codec_dump(ssid="0x10433a20",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    # 0x14 unconfigured (the pin fault), 0x17 configured but mis-routed.
    info.speakers = [s for s in info.speakers if s.node != "0x14"]
    info.unconfigured_pins.append(speakers.UnconfiguredPin(
        node="0x14", codec="10433A20", pincap="OUT EAPD Detect",
        pin_default="0x411111f0"))
    assert speakers.find_hidden_speaker_pin(info) is not None
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_silent_when_an_override_makes_the_star_unreadable():
    """/proc stars the entry at AC_VERB_GET_CONNECT_SEL, which indexes the
    *driver's* cached list once an override has run, while the list printed
    is the hardware's. A cached list that isn't a prefix of it puts the two
    in different index spaces, so the star names some other widget."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="0x03 0x02")])
    assert speakers.find_misrouted_speaker_pin(info) is None


def test_routing_warning_copy(capsys):
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    finding = report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "[speaker-routing]" in out
    assert "driving pin 0x17 on codec 17AA3906" in out
    assert '"Bass Speaker Playback Switch"' in out
    assert "widget 0x06, which reports no volume amplifier" in out
    assert "routes that pin to 0x02" in out
    # Hedged: what the fault sounds like varies by machine, and no message
    # may promise a woofer the dump didn't name.
    assert "Usually heard as" in out
    assert "model=alc287-lenovo-legion-aw88399" in out.replace("\n", "")
    assert finding is not None and finding.ask


def test_routing_warning_silent_without_a_match(capsys):
    info = _info([CODEC_TWO_PINS])
    assert report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info) is None
    assert capsys.readouterr().out == ""


def test_routing_warning_offers_no_procedure_without_a_forcible_name(capsys):
    """1028:0A61 reaches its helper through an unnamed wrapper — the majority
    of the table — so the warning states the upgrade route and stops, and
    the finding carries no ask (user-messages.md: no ask without a
    procedure)."""
    info = _info([_codec_dump(ssid="0x10280a61",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    finding = report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "no name the driver accepts" in out
    assert "modprobe.d" not in out
    assert finding is not None and finding.ask == ""


def test_routing_copy_names_the_widget_it_read_not_a_dac(capsys):
    """ALC298's fixup routes the pin to mixer 0x0c, so no surface may call
    the target a DAC — 'widget' is the only word the dump backs."""
    info = _info([_codec_dump(ssid="0x17aa9999",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")],
                 pci=("1028", "075C"))
    found = speakers.find_misrouted_speaker_pin(info)
    report_speaker.warn_speaker_routing(found, info)
    out = capsys.readouterr().out
    assert "routes that pin to 0x0c" in out
    assert "DAC" not in out
    assert "DAC" not in report_speaker.speaker_route_status(info).detail


def test_doctor_and_the_end_of_run_block_print_one_routing_procedure(capsys):
    """Same builder on both surfaces, like the pin fix — a command edited on
    one side can't go stale on the other."""
    info = _info([_codec_dump(ssid=LEGION_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info)
    printed = capsys.readouterr().out
    commands = [t for style, t in report_speaker.speaker_route_status(info).steps
                if style == "cta"]
    assert commands
    for text in commands:
        assert text in printed


def test_both_fixes_write_one_modprobe_file():
    """Two conf files would set the same module option twice with undefined
    precedence, and the shipped #53 undo step already names this path."""
    pin_quirk = speaker_pin_quirks._SPEAKER_PIN_QUIRKS[(0x17AA, 0x386A)]
    route_quirk = speaker_route_quirks._SPEAKER_ROUTE_QUIRKS[(0x17AA, 0x3906)]
    pin_steps = [t for _, t in report_speaker.speaker_pin_fix_steps(
        pin_quirk, ["0x17"], False, 90)]
    route_steps = [t for _, t in report_speaker.speaker_route_fix_steps(
        route_quirk, "0x06", False, 90)]
    conf = "/etc/modprobe.d/speaker-pin-fix.conf"
    assert any(conf in t for t in pin_steps)
    assert any(conf in t for t in route_steps)


def test_speaker_info_prints_where_a_pin_is_driven_from(capsys):
    """The suffix prints on healthy machines too — the fix's confirm step
    points a rebooted reader at it, so it has to exist before the fix as
    well as after."""
    report_speaker._print_speaker_info(_info([CODEC_TWO_PINS]))
    out = capsys.readouterr().out
    assert "0x14: Speaker Playback Switch (tweeter, stereo) — driven from 0x02" in out
    assert "0x17: Bass Speaker Playback Switch (woofer, stereo) — driven from 0x03" in out
    assert "no volume control" not in out


def test_speaker_info_flags_only_the_misrouted_pin(capsys):
    report_speaker._print_speaker_info(
        _info([_codec_dump(ssid=LEGION_SSID,
                           bass_conn="0x02 0x03 0x06* 0x08",
                           bass_driver_conn="")]))
    out = capsys.readouterr().out
    # Joined: the no-volume clause takes this entry past the wrap width, so
    # it reaches the reader over two lines.
    joined = " ".join(l.strip() for l in out.splitlines())
    assert "0x17: Bass Speaker Playback Switch (woofer, stereo) — driven " \
           "from 0x06, which has no volume control" in joined
    assert "⚠ a kernel fix routes this to 0x02" in out
    # The healthy pin carries its source and nothing else.
    assert "0x14: Speaker Playback Switch (tweeter, stereo) — driven from 0x02\n" in out


def test_speaker_info_omits_the_source_it_could_not_read(capsys):
    """No 'unknown' rendering: an unreadable selector is not a fault, so the
    line simply ends where the evidence does."""
    report_speaker._print_speaker_info(
        _info([_codec_dump(bass_conn="", bass_driver_conn="")]))
    out = capsys.readouterr().out
    assert "0x17: Bass Speaker Playback Switch (woofer, stereo)\n" in out


def test_demo_speaker_route_reaches_the_warning(monkeypatch):
    """DEMO_SPEAKER_ROUTE stands in for an affected machine the way
    DEMO_SPEAKER_PIN does — nothing in any tuning XML can trigger a
    machine-keyed warning, so previews need the hook."""
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setenv("DEMO_SPEAKER_ROUTE", "17aa3906")   # case-insensitive
    info = report_speaker._gather_speaker_pins()
    found = speakers.find_misrouted_speaker_pin(info)
    assert found is not None and found[3] == "0x06"

    monkeypatch.delenv("DEMO_SPEAKER_ROUTE")
    assert report_speaker._gather_speaker_pins().hda_codecs == []


def test_no_routing_ask_without_a_forcible_name():
    """user-messages.md: a finding the user cannot act on carries no ask."""
    nameless = speaker_route_quirks.RouteQuirk("", pin="0x17", sources="0x02",
                                               since="6.10", codec_only=True)
    assert report_speaker._routing_finding(nameless).ask == ""
    forcible = nameless._replace(model="alc285-speaker2-to-dac1")
    assert report_speaker._routing_finding(forcible).ask


# ---- the verification link -----------------------------------------------
#
# Every warning above asserts "upstream carries a fix for this exact model".
# The link is what lets a reader check that instead of trusting it.

UPSTREAM_COMMIT = "https://github.com/torvalds/linux/commit/"
UPSTREAM_TABLE = ("https://github.com/torvalds/linux/blob/master/"
                  "sound/hda/codecs/realtek/alc269.c")


def _with_commit(monkeypatch, table, key, commit):
    """The live row with a *commit* of our choosing. The shipped value is
    machine-written — blame's answer moves when upstream edits the line — so
    no test may assume it, any more than a `since`."""
    row = table[key]._replace(commit=commit)
    monkeypatch.setitem(table, key, row)
    return row


def _url_lines(out):
    return [line for line in out.splitlines() if "http" in line]


def _hidden_pin_info():
    return _info([_codec_dump(ssid=ISSUE_53_SSID,
                              bass_pin_default="0x411111f0")])


def _misrouted_info(ssid=LEGION_SSID, **kwargs):
    return _info([_codec_dump(ssid=ssid, bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")], **kwargs)


def test_pin_warning_links_the_upstream_commit_on_its_own_line(capsys, monkeypatch):
    """The URL sits alone on its line so wrapping can never fold it — the
    carve-out user-messages.md grants a verification link and nothing else."""
    _with_commit(monkeypatch, speaker_pin_quirks._SPEAKER_PIN_QUIRKS,
                 (0x17AA, 0x386A), "deadbeef1234")
    info = _hidden_pin_info()
    report_speaker.warn_hidden_speaker_pin(
        speakers.find_hidden_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "The upstream change that lists your id 0x17aa, 0x386a:" in out
    assert _url_lines(out) == [f"  {UPSTREAM_COMMIT}deadbeef1234"]


def test_pin_warning_without_a_commit_links_the_table_and_names_the_id(capsys, monkeypatch):
    """A row the updater hasn't linked yet still gives the reader somewhere
    to look: the table itself and the id to search it for."""
    _with_commit(monkeypatch, speaker_pin_quirks._SPEAKER_PIN_QUIRKS,
                 (0x17AA, 0x386A), "")
    info = _hidden_pin_info()
    report_speaker.warn_hidden_speaker_pin(
        speakers.find_hidden_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "lists your id 0x17aa, 0x386a — search this file for it:" in out
    assert _url_lines(out) == [f"  {UPSTREAM_TABLE}"]


def test_routing_warning_links_the_upstream_commit(capsys, monkeypatch):
    _with_commit(monkeypatch, speaker_route_quirks._SPEAKER_ROUTE_QUIRKS,
                 (0x17AA, 0x3906), "deadbeef1234")
    info = _misrouted_info()
    report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert _url_lines(out) == [f"  {UPSTREAM_COMMIT}deadbeef1234"]


def test_fallback_link_names_the_table_key_not_the_codec_id(capsys, monkeypatch):
    """On a PCI-keyed match the codec's own id is not what upstream's table
    lists, so telling the reader to search for it would find nothing."""
    _with_commit(monkeypatch, speaker_route_quirks._SPEAKER_ROUTE_QUIRKS,
                 (0x1028, 0x075C), "")
    info = _misrouted_info(ssid="0x17aa9999", pci=("1028", "075C"))
    report_speaker.warn_speaker_routing(
        speakers.find_misrouted_speaker_pin(info), info)
    out = capsys.readouterr().out
    assert "lists your id 0x1028, 0x075c" in out
    assert "0x17aa, 0x9999" not in out


def test_doctor_checks_carry_the_link_even_without_a_procedure(monkeypatch):
    """A model-less row prints no procedure and used to print nothing a
    reader could check either. The link rides in the steps, not the detail,
    because the printer wraps the detail."""
    row = _with_commit(monkeypatch, speaker_route_quirks._SPEAKER_ROUTE_QUIRKS,
                       (0x17AA, 0x3906), "deadbeef1234")
    monkeypatch.setitem(speaker_route_quirks._SPEAKER_ROUTE_QUIRKS,
                        (0x17AA, 0x3906), row._replace(model=""))
    check = report_speaker.speaker_route_status(_misrouted_info())
    assert "http" not in check.detail
    texts = [t for _, t in check.steps]
    assert texts[1:3] == ["The upstream change that lists your id 0x17aa, 0x3906:",
                         f"  {UPSTREAM_COMMIT}deadbeef1234"]
    # The upgrade picture follows the link; no procedure follows it here.
    assert any("kernel" in t for t in texts[2:])
    assert not any("sudo" in t for t in texts)

    _with_commit(monkeypatch, speaker_pin_quirks._SPEAKER_PIN_QUIRKS,
                 (0x17AA, 0x386A), "deadbeef1234")
    check = report_speaker.speaker_pin_status(_hidden_pin_info())
    texts = [t for _, t in check.steps]
    assert texts[1:3] == ["The upstream change that lists your id 0x17aa, 0x386a:",
                         f"  {UPSTREAM_COMMIT}deadbeef1234"]
    assert any("sudo tee" in t for t in texts[2:])


def test_speaker_info_prints_the_link_under_the_flagged_pin(capsys, monkeypatch):
    """A pasted --speaker-info report carries the link too — one line under
    the pin it flags, and under no other."""
    _with_commit(monkeypatch, speaker_pin_quirks._SPEAKER_PIN_QUIRKS,
                 (0x17AA, 0x386A), "deadbeef1234")
    report_speaker._print_speaker_info(_hidden_pin_info())
    out = capsys.readouterr().out
    assert ("      ⚠ a kernel fix declares this a speaker; it lists your id "
            f"0x17aa, 0x386a:\n        {UPSTREAM_COMMIT}deadbeef1234\n") in out
    assert out.count("⚠") == 1

    _with_commit(monkeypatch, speaker_route_quirks._SPEAKER_ROUTE_QUIRKS,
                 (0x17AA, 0x3906), "")
    report_speaker._print_speaker_info(_misrouted_info())
    out = capsys.readouterr().out
    assert ("      ⚠ a kernel fix routes this to 0x02; search this file for "
            f"0x17aa, 0x3906:\n        {UPSTREAM_TABLE}\n") in out
    assert out.count("⚠") == 1


def test_a_healthy_machine_prints_no_link(capsys):
    report_speaker._print_speaker_info(_info([CODEC_TWO_PINS]))
    assert "http" not in capsys.readouterr().out


# --- A speaker path with no volume amp, on a machine no table lists ---------
#
# Issue #95, a used ThinkPad X1 Carbon Gen 11: the fault the routing class
# describes, on a machine neither quirk table names. Its BIOS had the
# microphone switched off, which blanked the connector values the kernel's
# fixup is matched on, so the match failed and the woofer landed on an
# ampless converter with no row anywhere to notice.
#
# So this detector cannot lean on a table the way the two above do — it has
# only the dump, which is why every leg of its reading gets a test here, and
# why the copy it feeds offers a cause instead of asserting one.

UNLISTED_SSID = "0x1d059999"


def _fixed_level_info(ssid=UNLISTED_SSID, **kwargs):
    """The mis-routed dump under a machine id of our choosing — the same
    fixture on purpose: only the id decides which detector speaks."""
    return _misrouted_info(ssid=ssid, **kwargs)


def _hidden_pin_dump(ssid):
    """A machine in the *pin* table, with the routing fault underneath it."""
    return _info([_codec_dump(ssid=ssid, bass_pin_default="0x411111f0",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])


@pytest.fixture
def no_soft_mixer(monkeypatch):
    """Pin the software-mixer probe off: it shells out to pw-dump, and
    unpinned the copy assertions would depend on the host session."""
    monkeypatch.setattr(hw_sinks, "soft_mixer_in_use", lambda: False)


def test_the_unlisted_machine_is_in_neither_quirk_table():
    """The fixture's premise. If upstream ever lists 1D05:9999, every silence
    below passes for the wrong reason."""
    assert (0x1D05, 0x9999) not in speaker_pin_quirks._SPEAKER_PIN_QUIRKS
    assert (0x1D05, 0x9999) not in speaker_route_quirks._SPEAKER_ROUTE_QUIRKS



def test_fixed_level_detected_on_an_unlisted_machine():
    found = speakers.find_fixed_level_speaker_pin(_fixed_level_info())
    assert found is not None
    codec_ssid, pin, source = found
    assert (codec_ssid, pin.node, source) == ("1D059999", "0x17", "0x06")


def test_fixed_level_silent_when_the_route_table_lists_the_machine():
    """Same dump, listed id: the table warning owns the machine."""
    info = _fixed_level_info(ssid=LEGION_SSID)
    assert speakers.find_misrouted_speaker_pin(info) is not None
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_the_pin_table_lists_the_machine():
    """The other table, reached through the state it describes."""
    info = _hidden_pin_dump(ISSUE_53_SSID)
    assert speakers.find_hidden_speaker_pin(info) is not None
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_a_pci_keyed_row_exists_on_sof():
    """"No upstream fix is listed" must hold on SOF too, where the kernel
    can't use the PCI-keyed row: the lookup drops the SOF restriction."""
    info = _fixed_level_info(
        ssid="0x17aa9999", pci=("1028", "075C"),
        cards=("0 [sofhdadsp ]: sof-hda-dsp - sof-hda-dsp",))
    assert speakers.find_misrouted_speaker_pin(info) is None
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_the_source_carries_volume():
    """Selected onto the DAC with the amp; and the dev machine's shape, 0x17
    on a widget the dump never printed (unknown, not proven ampless)."""
    onto_the_dac = _info([_codec_dump(ssid=UNLISTED_SSID,
                                      bass_conn="0x02* 0x03 0x06 0x08",
                                      bass_driver_conn="")])
    assert speakers.find_fixed_level_speaker_pin(onto_the_dac) is None
    assert speakers.find_fixed_level_speaker_pin(_info([CODEC_TWO_PINS])) is None


def test_fixed_level_silent_when_the_source_is_a_mixer():
    """A mixer's amp sits on its input side, which the parser doesn't read:
    unknown, not ampless."""
    dump = _codec_dump(ssid=UNLISTED_SSID, bass_conn="0x02 0x03 0x06* 0x08",
                       bass_driver_conn="").replace(
        "Node 0x06 [Audio Output]", "Node 0x06 [Audio Mixer]")
    assert speakers.find_fixed_level_speaker_pin(_info([dump])) is None


def test_fixed_level_silent_when_the_pin_carries_its_own_volume():
    """The pin is on the path too: a pin that can attenuate is not stuck."""
    dump = _codec_dump(ssid=UNLISTED_SSID, bass_conn="0x02 0x03 0x06* 0x08",
                       bass_driver_conn="")
    # 0x14 prints the identical mute-only caps line, so the rewrite is
    # confined to the block after "Node 0x17".
    head, _, pin_block = dump.partition("Node 0x17")
    dump = head + "Node 0x17" + pin_block.replace("nsteps=0x00",
                                                  "nsteps=0x1f", 1)
    routing = speakers.parse_hda_codec_routing(dump)
    assert routing.volume["0x17"] is True, "the rewrite missed 0x17"
    assert routing.volume["0x14"] is False, "the rewrite hit 0x14 too"
    assert speakers.find_fixed_level_speaker_pin(_info([dump])) is None


def test_fixed_level_silent_when_no_other_source_has_volume():
    """No source with an amp means no setting could help — nothing to say."""
    info = _info([_codec_dump(ssid=UNLISTED_SSID, dac_volume=False,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_the_driver_list_omits_the_starred_widget():
    """The star indexes the driver's cached list once an override ran; a
    list without the starred widget means the star names something else."""
    info = _info([_codec_dump(ssid=UNLISTED_SSID,
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="0x02 0x03")])
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_the_connection_is_unreadable():
    """No selected source, nothing to say."""
    info = _info([_codec_dump(ssid=UNLISTED_SSID, bass_conn="",
                              bass_driver_conn="")])
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_silent_when_the_pin_is_not_a_configured_speaker():
    """A pin the kernel isn't driving plays nothing at all, at any level."""
    info = _info([_codec_dump(ssid=UNLISTED_SSID,
                              bass_pin_default="0x411111f0",
                              bass_conn="0x02 0x03 0x06* 0x08",
                              bass_driver_conn="")])
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_fixed_level_never_fires_beside_the_table_warnings():
    """One speaker warning per run. Asserted as exactly one, so a fixture that
    stopped reaching its detector fails instead of passing as silence."""
    for info in (_fixed_level_info(),
                 _fixed_level_info(ssid=LEGION_SSID),
                 _hidden_pin_dump(ISSUE_53_SSID)):
        fired = [detect.__name__ for detect in
                 (speakers.find_hidden_speaker_pin,
                  speakers.find_misrouted_speaker_pin,
                  speakers.find_fixed_level_speaker_pin)
                 if detect(info) is not None]
        assert len(fired) == 1, fired


def test_routing_records_each_widgets_type():
    """The "is the source a converter?" leg reads this map, and a node the
    dump never printed has to stay absent from it — reading a missing key as
    some type is how the mixer carve-out would leak."""
    routing = speakers.parse_hda_codec_routing(
        _codec_dump(ssid=UNLISTED_SSID, bass_conn="0x02 0x03 0x06* 0x08",
                    bass_driver_conn=""))
    assert routing.kinds["0x06"] == "Audio Output"
    assert routing.kinds["0x17"] == "Pin Complex"
    assert "0x03" not in routing.kinds


def test_fixed_level_warning_copy(capsys, no_soft_mixer):
    info = _fixed_level_info()
    finding = report_speaker.warn_fixed_level_speaker(
        speakers.find_fixed_level_speaker_pin(info), info)
    out = capsys.readouterr().out
    joined = " ".join(line.strip() for line in out.splitlines())
    assert "[speaker-fixed-level]" in out
    assert "driving pin 0x17 on codec 1D059999" in joined
    assert '"Bass Speaker Playback Switch"' in joined
    assert "widget 0x06, which reports no volume amplifier" in joined
    # "widget" is the only word the dump backs — the sibling class reaches
    # mixer targets, and no surface may promote one to a DAC.
    assert "DAC" not in out
    # No verification link: there is no upstream row to point a reader at,
    # and the one-link rule forbids inventing a URL for the note to hang on.
    assert "http" not in out
    # The load-bearing hedge. One report is not a diagnosis, and this whole
    # class exists for machines upstream has never seen.
    assert "The one cause seen so far" in joined
    assert finding is not None and finding.kind == "ask"
    # "volume" is the --disable menu's regulator symptom
    # (test_finding_asks_do_not_borrow_other_filters_symptoms).
    assert finding.ask and "volume" not in finding.ask


def test_fixed_level_warning_silent_without_the_fault(capsys, no_soft_mixer):
    info = _info([CODEC_TWO_PINS])
    assert report_speaker.warn_fixed_level_speaker(
        speakers.find_fixed_level_speaker_pin(info), info) is None
    assert capsys.readouterr().out == ""


def test_fixed_level_warning_silent_under_a_software_mixer(capsys, monkeypatch):
    """PipeWire scaling the samples itself makes the hardware fault
    inaudible — the one shape where the dump is right and the message would
    be wrong. Masking is a report-layer decision, so the detector goes on
    reporting what it read; only the two surfaces fall silent."""
    monkeypatch.setattr(hw_sinks, "soft_mixer_in_use", lambda: True)
    info = _fixed_level_info()
    found = speakers.find_fixed_level_speaker_pin(info)
    assert found is not None
    assert report_speaker.warn_fixed_level_speaker(found, info) is None
    assert report_speaker.fixed_level_status(info) is None
    assert capsys.readouterr().out == ""


def test_doctor_and_the_end_of_run_block_print_one_fixed_level_procedure(
        capsys, no_soft_mixer):
    """Same builder on both surfaces, like the two table procedures — a step
    edited on one side cannot go stale on the other."""
    info = _fixed_level_info()
    report_speaker.warn_fixed_level_speaker(
        speakers.find_fixed_level_speaker_pin(info), info)
    printed = capsys.readouterr().out
    check = report_speaker.fixed_level_status(info)
    assert (check.status, check.label) == (DOCTOR_WARN, "Speaker level")
    assert "DAC" not in check.detail
    assert "issue #95" in check.detail
    for text in [t for style, t in check.steps if style == "cta"]:
        assert text in printed
    # That loop is empty on a machine without the thinklmi attribute, and
    # which machine this is decides it (the builder's Lenovo leg reads the
    # filesystem). So the shared-builder claim is pinned on the builder
    # itself too: each surface renders exactly what it produced.
    assert check.steps[1:] == report_speaker.fixed_level_fix_steps(
        "0x17", "0x06", console._wrap_width() - 9, speaker_info_shown=True)
    for _style, text in report_speaker.fixed_level_fix_steps(
            "0x17", "0x06", console._wrap_width()):
        assert text in printed


def test_fixed_level_steps_offer_the_lenovo_read_only_where_the_attribute_exists(
        tmp_path):
    """thinklmi exposes the BIOS microphone switch under firmware-attributes,
    readable as root without a reboot — but a command promised on a machine
    that hasn't got the file fails at the reader's first step."""
    missing = report_speaker.fixed_level_fix_steps(
        "0x17", "0x06", 90, lenovo_attribute=tmp_path / "missing")
    assert not any("sudo cat" in text for _style, text in missing)

    attribute = tmp_path / "MicrophoneAccess"
    attribute.mkdir()
    present = report_speaker.fixed_level_fix_steps(
        "0x17", "0x06", 90, lenovo_attribute=attribute)
    commands = [text for style, text in present if style == "cta"]
    assert len(commands) == 1
    assert "sudo cat" in commands[0] and "current_value" in commands[0]

    # And the confirm step names the surface the reader is standing on, the
    # rule the two table procedures already follow.
    for shown, phrase in ((True, "section above"),
                          (False, "re-run with --speaker-info")):
        steps = report_speaker.fixed_level_fix_steps(
            "0x17", "0x06", 200, speaker_info_shown=shown,
            lenovo_attribute=attribute)
        joined = " ".join(text for _style, text in steps)
        assert "driven from" in joined and phrase in joined, shown


def test_speaker_info_notes_the_dead_path_on_an_unlisted_machine(capsys, monkeypatch):
    """A pasted --speaker-info report carries the same reading — one note
    under the pin it flags, and no link, because there is no commit to cite.
    The table flag prints instead wherever there is one."""
    # Pinned, not left real: the note now asks whether PipeWire mixes in
    # software, so the capture machine's own session would otherwise decide
    # half of what this asserts.
    monkeypatch.setattr(hw_sinks, "soft_mixer_in_use", lambda: False)
    report_speaker._print_speaker_info(_fixed_level_info())
    out = capsys.readouterr().out
    joined = " ".join(l.strip() for l in out.splitlines())
    assert "driven from 0x06, which has no volume control" in joined
    assert joined.count("⚠ nothing on its path carries a volume amp") == 1
    assert ("check your firmware setup for a disabled audio or microphone "
            "port" in joined)
    assert "http" not in out
    # Wrapped, unlike the table flag, whose second line is a URL that has to
    # survive verbatim. Unwrapped the note ran to 148 columns and the entry
    # it hangs off to 101, folding away from the pin they belong to — which
    # is the very thing splitting the flag onto its own line fixed.
    section = out.split("=== HDA internal speakers ===")[1].split("===")[0]
    assert max(len(l) for l in section.splitlines()) <= console._wrap_width()

    report_speaker._print_speaker_info(_fixed_level_info(ssid=LEGION_SSID))
    out = capsys.readouterr().out
    assert "nothing on its path carries a volume amp" not in out
    assert "⚠ a kernel fix routes this to" in out


def test_speaker_info_keeps_the_evidence_but_drops_the_errand_under_a_soft_mixer(
        capsys, monkeypatch):
    """PipeWire scaling before the card makes the fault inaudible, which is
    what `_fixed_level_masked` silences in the run and --doctor. This report
    is not those, and its hardware reading is true either way — so the reading
    stays and only the imperative goes. Sending someone into firmware setup
    over something they cannot hear is the one shape the mask exists for."""
    monkeypatch.setattr(hw_sinks, "soft_mixer_in_use", lambda: True)
    report_speaker._print_speaker_info(_fixed_level_info())
    out = capsys.readouterr().out
    joined = " ".join(l.strip() for l in out.splitlines())
    assert "⚠ nothing on its path carries a volume amp" in joined
    assert "no fix for this machine's id is listed" in joined
    assert "firmware" not in joined


def test_demo_speaker_route_reaches_the_unlisted_warning(monkeypatch):
    """One hook, two machines: the injected SSID is the only thing deciding
    which of the two warnings a preview walks, so each id has to land in its
    own detector and nowhere else."""
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setenv("DEMO_SPEAKER_ROUTE", "1d059999")   # case-insensitive
    info = report_speaker._gather_speaker_pins()
    found = speakers.find_fixed_level_speaker_pin(info)
    assert found is not None and found[2] == "0x06"
    assert speakers.find_misrouted_speaker_pin(info) is None

    monkeypatch.setenv("DEMO_SPEAKER_ROUTE", "17aa3906")
    info = report_speaker._gather_speaker_pins()
    assert speakers.find_misrouted_speaker_pin(info) is not None
    assert speakers.find_fixed_level_speaker_pin(info) is None


def test_the_free_check_leads_the_fixed_level_steps(tmp_path):
    """The sysfs read answers in a second and says whether the reboot is even
    worth it, so it goes first. It used to hang off the BIOS step as a
    sub-bullet, and a reader going top to bottom rebooted into firmware setup
    before trying it (user review). Numbering has to close up where the
    machine has no such attribute, or the steps read 2, 3 with no 1."""
    attribute = tmp_path / "MicrophoneAccess"
    attribute.mkdir()
    steps = report_speaker.fixed_level_fix_steps(
        "0x17", "0x06", 200, lenovo_attribute=attribute)
    texts = [text for _style, text in steps if text]
    assert texts[1].startswith("1.") and "reads from Linux" in texts[1]
    assert any(t.startswith("2.") and "BIOS/UEFI" in t for t in texts)
    assert any(t.startswith("3.") and "driven from" in t for t in texts)
    # The command is a cta line, so it is not swallowed by the dim prose.
    assert any(style == "cta" and "MicrophoneAccess" in text
               for style, text in steps)

    without = report_speaker.fixed_level_fix_steps(
        "0x17", "0x06", 200, lenovo_attribute=tmp_path / "absent")
    plain = [text for _style, text in without if text]
    assert any(t.startswith("1.") and "BIOS/UEFI" in t for t in plain)
    assert any(t.startswith("2.") and "driven from" in t for t in plain)
    assert not any("sudo cat" in t for t in plain)


def test_the_demo_route_carries_the_pin_defaults_it_is_matched_on(monkeypatch):
    """Real detection fills pin_configs in beside the routing, and the report
    prints them under the speakers — the evidence line a reporter is asked to
    paste. The demo left them empty, so a preview of the very warning they
    were added for was missing them (user review)."""
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setenv("DEMO_SPEAKER_ROUTE", "1D059999")
    info = report_speaker._gather_speaker_pins()
    configs = info.pin_configs.get("1D059999")
    assert configs, "the demo must carry pin defaults like a real machine"
    # Both speaker pins, and #95's own blanked headset-mic connector.
    assert configs["0x14"] == 0x90170110 and configs["0x17"] == 0x90170111
    assert configs["0x19"] == 0x411111F0
    report_speaker._print_speaker_info(info)


def test_demo_hooks_do_not_leave_the_hosts_pci_id_behind(monkeypatch):
    """Both hooks substitute a whole audio identity, and the PCI subsystem id
    is part of it: `_quirk_for_codec` falls back to it for any row that is not
    codec-only, so a host whose own PCI id is one of the 132 PCI-usable rows
    would answer "listed upstream" for a made-up codec and invert the preview.
    Pinned with a real such id, which is what a laptop supplies for free."""
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    listed = ("1028", "075C")
    assert (0x1028, 0x075C) in speaker_route_quirks._SPEAKER_ROUTE_QUIRKS
    monkeypatch.setattr(codecs, "get_pci_audio_subsystem", lambda: listed)

    monkeypatch.setenv("DEMO_SPEAKER_ROUTE", "1D059999")
    info = report_speaker._gather_speaker_pins()
    assert info.pci_subsystem is None
    # The point of the id: no table lists it, so the hedged warning fires and
    # the table-driven one stays quiet, on any host.
    assert speakers.find_fixed_level_speaker_pin(info) is not None
    assert speakers.find_misrouted_speaker_pin(info) is None

    monkeypatch.delenv("DEMO_SPEAKER_ROUTE")
    monkeypatch.setenv("DEMO_SPEAKER_PIN", "17AA386A")
    info = report_speaker._gather_speaker_pins()
    assert info.pci_subsystem is None


def test_speaker_info_prints_every_pins_firmware_default(capsys):
    """Some kernel fixups are matched on the firmware's pin defaults rather
    than on a model id (snd_hda_pick_pin_fixup), and issue #95's fault was a
    BIOS setting rewriting one of them — so a pasted report has to carry
    the values, or nobody can check it against upstream's signature table."""
    report_speaker._print_speaker_info(_info([CODEC_TWO_PINS]))
    joined = " ".join(ln.strip() for ln in capsys.readouterr().out.splitlines())
    assert "Pin defaults on codec 17AA22E6" in joined
    assert "0x17=0x90170111" in joined and "0x21=0x03211020" in joined
    assert "0x1b=0x411111f0" in joined


# --- Output ports (issue #73) ------------------------------------------------

def _route(name, description, port_type, device, available="unknown"):
    """An EnumRoute/Route entry as pw-dump prints one: `info` is a flat
    count-then-pairs list."""
    return {"direction": "Output", "name": name, "description": description,
            "available": available, "device": device, "devices": [device],
            "info": [2, "port.type", port_type, "card.profile.port", "2"]}


def _card_dump(active, *ports, node="alsa_output.pci-0000_00_1f.3.analog-stereo"):
    return [
        {"type": "PipeWire:Interface:Device", "id": 64, "info": {"params": {
            "Route": [active],
            "EnumRoute": [*ports, {"direction": "Input", "name": "mic",
                                   "devices": [7]}],
        }}},
        {"type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Sink", "node.name": node,
            "device.id": 64, "card.profile.device": 7}}},
    ]


SPEAKER_PORT = _route("analog-output-speaker", "Speakers", "speaker", 7)
HEADPHONE_PORT = _route("analog-output-headphones", "Headphones",
                        "headphones", 7, available="no")


def test_a_shared_sink_lists_its_headphone_port():
    """The #73 card: speakers and the jack are two ports of one sink."""
    sink, = hw_sinks.sinks_from_dump(
        _card_dump(SPEAKER_PORT, SPEAKER_PORT, HEADPHONE_PORT))
    assert sink["active_port"] == "analog-output-speaker"
    assert [(p["name"], p["type"], p["available"]) for p in sink["ports"]] == [
        ("analog-output-speaker", "speaker", "unknown"),
        ("analog-output-headphones", "headphones", "no")]
    assert [p["name"] for p in hw_sinks.non_speaker_ports(sink)] == [
        "analog-output-headphones"]


def test_a_speaker_only_sink_has_no_other_port():
    """A UCM card: the speaker sink carries the speaker route alone."""
    sink, = hw_sinks.sinks_from_dump(_card_dump(SPEAKER_PORT, SPEAKER_PORT))
    assert hw_sinks.non_speaker_ports(sink) == []


def test_ports_of_another_profile_device_are_not_this_sinks():
    hdmi = _route("hdmi-output-0", "HDMI", "hdmi", 4)
    sink, = hw_sinks.sinks_from_dump(_card_dump(SPEAKER_PORT, SPEAKER_PORT, hdmi))
    assert [p["name"] for p in sink["ports"]] == ["analog-output-speaker"]


def test_port_lines_star_the_active_port_and_skip_portless_sinks():
    dump = _card_dump(SPEAKER_PORT, SPEAKER_PORT, HEADPHONE_PORT) + [
        {"type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Sink", "node.name": "effect_input.X"}}}]
    assert hw_sinks.port_lines(hw_sinks.sinks_from_dump(dump)) == [
        "  alsa_output.pci-0000_00_1f.3.analog-stereo",
        "    * analog-output-speaker (speaker)",
        "      analog-output-headphones (headphones, not available)"]


def test_a_sink_with_no_speaker_typed_port_has_nothing_to_tell_apart():
    """The generic `analog-output` port: calling it "not the speakers" would
    switch the tuning off for good."""
    analog = _route("analog-output", "Analog Output", "analog", 7)
    sink, = hw_sinks.sinks_from_dump(_card_dump(analog, analog))
    assert hw_sinks.non_speaker_ports(sink) == []
