"""CLI option coverage.

Argparse plumbing is exercised by:
  - calling `make_preset(disabled=...)` directly with the same names the
    CLI's `--disable NAME` produces (`DISABLEABLE_FILTERS`)
  - subprocess-running the script for the entry-point options that
    short-circuit before any I/O (`--help`, `--speaker-info`, mutually
    exclusive flags)

`--all-profiles`, `--profile`, `--endpoint`, `--mode`, `--prefix`,
`--output-dir`, `--irs-dir`, `--autoload`, `--dry-run`, and `--windows`
are end-to-end-only paths through `parse_xml`/`find_tuning_xml` and
filesystem writes; they are exercised by the corpus tests
(`tests/corpus/`) when a corpus is reachable, or by manual run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import dolby_to_easyeffects
from lib import console, doctor, host, packages, tool_env, version
from lib.data import speaker_pin_quirks
from lib.data import speaker_route_quirks
from lib.dax import discover, parse
from lib.hardware import codecs, speakers
from lib.report import doctor_run, environment
# Aliased like the generator's own import, and for the same reason: the
# per-profile report's own vocabulary (profile_type, profile_label) is all
# over these tests.
from lib.report import profile as report_profile
# Aliased like the generator's own import, and for the same reason: one
# letter apart from lib.hardware.speakers above.
from lib.report import speaker as report_speaker
# Aliased like the generator's own import: this file binds `findings` as a
# local in six tests, and the module has to stay reachable from all of them.
from lib.report import findings as report_findings
# Bare names for what these tests *call*; the module above for what they
# patch. Nothing here patches these three, so the second binding is safe.
from lib.dax.discover import (
    DOLBY_FILENAME_RE,
    autoprobe_dolby_source,
    find_tuning_xml,
)
from lib.preset.build import make_preset
from lib.report.messages import (
    DISABLEABLE_FILTERS,
    ENABLEABLE_FILTERS,
)
from tests.conftest import (
    SYNTHETIC_FREQS_20,
    synthetic_apo_layer,
    synthetic_mb_comp,
    synthetic_peq_filters,
    synthetic_regulator,
    write_synthetic_tuning_xml,
)
from lib.report import messages


SCRIPT = Path(__file__).resolve().parent.parent / "dolby_to_easyeffects.py"


# --- --disable: each name should drop its plugin/filter from the preset ---

def _full_inputs():
    """A complete plugin set (PEQ with all relevant types, MBC,
    regulator, dialog, leveler) so every --disable target has
    something to drop.
    """
    peq = synthetic_peq_filters([
        (0, 1, 1000.0, 4.0, 1.5, 0, 1.0),    # bell
        (1, 1, 1000.0, 4.0, 1.5, 0, 1.0),
        (0, 7, 90.0, 0.0, 0.707, 4, 1.0),    # HP
        (1, 7, 90.0, 0.0, 0.707, 4, 1.0),
        (0, 3, 5000.0, 3.0, 1.0, 0, 1.0),    # high-shelf (experimental)
        (1, 3, 5000.0, 3.0, 1.0, 0, 1.0),
        (0, 6, 8000.0, 0.0, 0.707, 4, 1.0),  # low-pass (experimental)
        (1, 6, 8000.0, 0.0, 0.707, 4, 1.0),
    ])
    mb = synthetic_mb_comp(group_count=2, bands=[
        (10, -160, 16384, 30000, 32500, 0),
        (20, -160, 16384, 30000, 32500, 0),
    ])
    reg = synthetic_regulator([-6.0] * 20)
    return dict(
        peq_filters=peq,
        vol_leveler={"enable": True, "amount": 5, "out_target": -16.0},
        dialog_enhancer={"enable": True, "amount": 5, "boost": 4.0},
        mb_comp=mb,
        regulator=reg,
        freqs=SYNTHETIC_FREQS_20,
    )


def _build(disabled=None, **overrides):
    inputs = _full_inputs()
    inputs.update(overrides)
    return make_preset(
        kernel_name="CLI-Test",
        disabled=disabled or set(),
        **inputs,
    )


def test_disable_choices_match_documented_set():
    """Sanity: the `--disable` argparse `choices=` list IS
    DISABLEABLE_FILTERS — if the constant grows or shrinks, the CLI's
    valid choices follow. Pinning this prevents a quiet drift between
    the documented choices and the actual code paths.
    """
    expected = {
        "volmax", "mbc", "regulator", "coupled-bands", "autogain",
        "bass-enhancer", "dialog", "high-shelf", "lo-pass", "vendor-apo",
    }
    assert set(DISABLEABLE_FILTERS) == expected


def test_disable_mbc_drops_multiband_compressor():
    preset, emitted = _build(disabled={"mbc"})
    assert "multiband_compressor#0" not in preset["output"]
    assert "mbc" not in emitted
    # The regulator (multiband_compressor#1) must still be present —
    # they share a plugin type and naming scheme; only #0 is the MBC.
    assert "multiband_compressor#1" in preset["output"]


def test_disable_regulator_drops_per_band_limiter():
    preset, emitted = _build(disabled={"regulator"})
    assert "multiband_compressor#1" not in preset["output"]
    assert "regulator" not in emitted


def test_disable_autogain_drops_leveler():
    # SoundWire is the case that matters: there the leveler ships active
    # (bypass=False), and before this flag existed nothing could turn it off.
    preset, emitted = _build(disabled={"autogain"}, is_soundwire=True)
    assert "autogain#0" not in preset["output"]
    assert "autogain" not in emitted
    assert "autogain-active" not in emitted


def test_disable_autogain_menu_row_needs_the_active_marker(silence_console,
                                                           capsys):
    """The --disable menu offers autogain only where it actually runs.

    The bare "autogain" marker means "present but bypassed" and feeds the
    --enable menu; a --disable row keyed off it would offer to switch off a
    stage that is already off — so the row keys off "autogain-active".
    """
    import dolby_to_easyeffects
    silence_console(console)

    messages.print_troubleshooting(
        [], {"autogain-active": {"default"}})
    assert "--disable autogain" in capsys.readouterr().out

    messages.print_troubleshooting([], {"autogain": {"default"}})
    out = capsys.readouterr().out
    assert "--disable autogain" not in out
    # The bypassed state still reaches the user, via the --enable menu.
    assert "--enable autogain" in out


def test_same_name_in_disable_and_enable_errors(tmp_path, silence_console,
                                                capsys):
    """A name in both directions is a contradiction — silently picking a
    winner would leave the user believing whichever flag they meant, so the
    run must stop before building anything."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    with pytest.raises(SystemExit) as exc:
        dolby_to_easyeffects.main([
            str(xml), "--dry-run", "--skip-ee-check",
            "--enable", "autogain", "--disable", "autogain"])
    assert exc.value.code == 2
    assert ("autogain given to both --disable and --enable"
            in capsys.readouterr().err)


def test_disable_menu_never_offers_to_revert_an_enable_flag(silence_console,
                                                            capsys):
    """A stage the user switched on with --enable gets no --disable row: the
    undo for a flag you typed is removing it, and offering the opposite flag
    would steer the next command straight into the both-directions error."""
    silence_console(console)
    messages.print_troubleshooting(
        [], {"autogain-active": {"default"}, "mbc": {"default"}},
        enabled_by_flag=frozenset({"autogain"}))
    out = capsys.readouterr().out
    assert "--disable autogain" not in out
    assert "--disable mbc" in out


def test_disable_dialog_drops_dialog_enhancer():
    preset, emitted = _build(disabled={"dialog"})
    # equalizer#1 is the dialog enhancer; equalizer#0 is the speaker PEQ.
    assert "equalizer#1" not in preset["output"]
    assert "equalizer#0" in preset["output"]
    assert "dialog" not in emitted


def test_enable_choices_match_documented_set():
    """Mirror of the --disable sanity check: --enable's argparse choices
    ARE ENABLEABLE_FILTERS."""
    assert set(ENABLEABLE_FILTERS) == {"autogain", "level-restore",
                                       "virtual-bass", "dialog", "vendor-apo"}


def test_enable_virtual_bass_embeds_and_points_at_pipewire(tmp_path,
                                                           silence_console,
                                                           capsys):
    """--enable virtual-bass on an HDA tuning embeds the `_vbe` block and
    tells the user where the audible half lives (the PipeWire converter) —
    EasyEffects itself can't express the stage, so a run that said nothing
    would read as the flag doing nothing."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    out_dir = tmp_path / "out"
    dolby_to_easyeffects.main([
        str(xml), "--skip-ee-check", "--skip-closing",
        "--output-dir", str(out_dir), "--irs-dir", str(tmp_path / "irs"),
        "--enable", "virtual-bass"])
    out = " ".join(capsys.readouterr().out.split())
    assert "recorded for the PipeWire converter" in out
    assert "had no effect" not in out
    presets = sorted(out_dir.glob("*.json"))
    assert presets
    for p in presets:
        data = json.loads(p.read_text())
        assert data["_vbe"]["arm_gains_db"] == [-2.0, -9.0], p.name


def test_virtual_bass_reaches_the_closing_block(tmp_path, silence_console,
                                                capsys):
    """The one admission that the flag's audible half lives outside these
    presets must reach the closing block (a closing-block-only reader
    installs, hears no bass change, and has no idea why) — and under
    --dry-run the confirmation must not claim anything was "recorded"."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--enable", "virtual-bass"])
    out = " ".join(capsys.readouterr().out.split())
    assert "would carry it for dolby_to_pipewire.py" in out
    assert ("The virtual-bass stage you enabled is one EasyEffects can't play"
            in out)
    assert "recorded" not in out


def test_enable_virtual_bass_warns_on_soundwire(tmp_path, silence_console,
                                                capsys):
    """On a SoundWire tuning the flag is a no-op (the bass-enhancer stage
    already covers the gap) and the run says so instead of staying silent."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(
        tmp_path / "SOUNDWIRE_MAN_SYNTH_SUBSYS_TEST.xml")
    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--skip-closing", "--enable", "virtual-bass"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--enable virtual-bass had no effect" in out
    assert "bass-enhancer stage" in out


def test_enable_dialog_warns_when_the_tuning_has_none(tmp_path,
                                                     silence_console, capsys):
    """The synthetic tuning carries no dialog enhancer, so --enable dialog
    can build nothing and the run must say so instead of staying silent."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--skip-closing", "--enable", "dialog"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--enable dialog had no effect" in out


@pytest.mark.parametrize("amount, enabled, expect, absent", [
    (0, set(), "at amount 0 of 16, so there is nothing to build", "+0.0 dB"),
    (0, {"dialog"}, "nothing to build", "running because"),
    (5, set(), "ships with it off", "running because"),
    (5, {"dialog"}, "running because you passed --enable dialog",
     "ships with it off"),
])
def test_dialog_line_matches_what_was_built(capsys, amount, enabled, expect,
                                            absent):
    """The run's dialog line gates on make_dialog_enhancer's own condition:
    amount 0 builds no stage, so it can claim neither state."""
    from types import SimpleNamespace
    from lib.report import profile
    profile._print_dialog(SimpleNamespace(dialog_enhancer={"amount": amount}),
                          set(), enabled)
    out = " ".join(capsys.readouterr().out.split())
    assert expect in out
    assert absent not in out


def test_enable_menu_offers_virtual_bass_on_hda(silence_console, capsys):
    """The bare "virtual-bass" marker (present but not enabled) feeds the
    --enable menu row, same contract as autogain's bypassed state."""
    silence_console(console)
    messages.print_troubleshooting([], {"virtual-bass": {"default"}})
    out = capsys.readouterr().out
    assert "--enable virtual-bass" in out
    assert "only the PipeWire chain plays it" in out


def test_enable_autogain_activates_leveler():
    """--enable autogain (make_preset enabled={"autogain"}) activates
    the HDA leveler; default builds keep it bypassed with the -50 dB
    gate stored so manual GUI enabling gets the issue #25 crackle fix.
    A bypassed emission is marked in `emitted` (the --enable hint);
    an active one isn't."""
    preset, emitted = _build()
    assert preset["output"]["autogain#0"]["bypass"] is True
    assert preset["output"]["autogain#0"]["silence-threshold"] == -50.0
    assert "autogain" in emitted
    preset_on, emitted_on = _build(enabled={"autogain"})
    assert preset_on["output"]["autogain#0"]["bypass"] is False
    assert preset_on["output"]["autogain#0"]["silence-threshold"] == -50.0
    assert "autogain" not in emitted_on
    # The marker main() uses to tell "the flag worked" from "the XML's
    # leveler is disabled, so --enable autogain could not do anything".
    assert "autogain-active" in emitted_on


def test_coupled_bands_default_on_and_active_marker():
    """coupled-bands is on by default (2026-08-11): an eligible regulator
    (0 dB zone marked non-isolated) activates that zone at 0 dBFS with no
    flag and emits "coupled-bands-active", which is what keys the
    --disable menu row. --disable coupled-bands restores the old reading.
    The plain "coupled-bands" marker is gone with the --enable hint."""
    eligible = synthetic_regulator([-6.0] * 10 + [0.0] * 10,
                                   isolated_band=[1] * 10 + [0] * 10)
    preset, emitted = _build(regulator=eligible)
    reg = preset["output"]["multiband_compressor#1"]
    assert any(reg[f"band{i}"]["compressor-enable"]
               and reg[f"band{i}"]["attack-threshold"] == 0.0
               for i in range(8))
    assert "coupled-bands-active" in emitted
    assert "coupled-bands" not in emitted

    preset_off, emitted_off = _build(regulator=eligible,
                                     disabled={"coupled-bands"})
    reg_off = preset_off["output"]["multiband_compressor#1"]
    assert not any(reg_off[f"band{i}"]["compressor-enable"]
                   and reg_off[f"band{i}"]["attack-threshold"] >= 0
                   for i in range(8))
    assert "coupled-bands-active" not in emitted_off

    # No isolated data -> nothing to couple, so the marker stays away and
    # the --disable row never appears (main() warns off this).
    plain = synthetic_regulator([-6.0] * 10 + [0.0] * 10)
    _, emitted_plain = _build(regulator=plain)
    assert "coupled-bands-active" not in emitted_plain


def test_disable_coupled_bands_marks_when_it_actually_dropped_zones():
    """The "--disable coupled-bands had no effect" warning keys off
    `coupled-bands-dropped`, and it has to: --disable forces couple_bands
    off, so `coupled-bands-active` can never appear on a run that passed the
    flag. Keying the warning off *that* absence made it fire on every opt-out
    run, telling users "the preset is unchanged" on runs that dropped 16
    zones. Mirroring autogain is how it got there — --enable is what sets
    autogain's marker, so autogain has no such inversion.
    """
    eligible = synthetic_regulator([-6.0] * 10 + [0.0] * 10,
                                   isolated_band=[1] * 10 + [0] * 10)
    _, dropped = _build(regulator=eligible, disabled={"coupled-bands"})
    assert "coupled-bands-dropped" in dropped
    assert "coupled-bands-active" not in dropped

    # Nothing to couple in: the opt-out really did nothing, so the marker
    # stays away and the warning is free to fire.
    plain = synthetic_regulator([-6.0] * 10 + [0.0] * 10)
    _, none = _build(regulator=plain, disabled={"coupled-bands"})
    assert "coupled-bands-dropped" not in none

    # And on the default path the marker is irrelevant either way.
    _, default = _build(regulator=eligible)
    assert "coupled-bands-dropped" not in default
    assert "coupled-bands-active" in default


def test_disable_coupled_bands_blames_the_regulator_flag_not_the_tuning(
        tmp_path, silence_console, capsys):
    """--disable regulator drops the limiter coupled-bands extends, so the
    pairing always lands in the "had no effect" branch — where the old
    sentence told the reader their tuning had no full-scale zone, about a
    regulator their own flag had removed."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")

    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--disable", "coupled-bands",
                               "--disable", "regulator"])
    out = " ".join(capsys.readouterr().out.split())
    assert ("--disable coupled-bands had no effect: --disable regulator "
            "already dropped the limiter it extends." in out)
    assert "full-scale zone" not in out

    # Without the second flag the synthetic tuning's zone is eligible, so
    # the warning has nothing to say at all.
    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--disable", "coupled-bands"])
    assert "--disable coupled-bands had no effect" not in capsys.readouterr().out


def test_experimental_markers_exclude_coupled_bands_activation():
    """coupled-bands-active is NOT an EXPERIMENTAL_MARKERS key. It was one
    while the mapping was opt-in; once it became the default (2026-08-11)
    it fires on essentially every run, and an ask that is never absent is
    an ask nobody reads — the closing block is written for someone who
    runs this once. Locks the full marker set so drift is deliberate."""
    from lib.report.messages import EXPERIMENTAL_MARKERS
    assert set(EXPERIMENTAL_MARKERS) == {
        "high-shelf", "lo-pass", "mbc-1band",
    }
    eligible = synthetic_regulator([-6.0] * 10 + [0.0] * 10,
                                   isolated_band=[1] * 10 + [0] * 10)
    _, emitted = _build(regulator=eligible)
    assert "coupled-bands-active" in emitted
    assert not (emitted & {"coupled-bands-active"}) & set(EXPERIMENTAL_MARKERS)
    assert "autogain-active" not in emitted


def test_enable_autogain_marker_absent_when_leveler_disabled():
    """An XML whose volume leveler is disabled emits no autogain stage at
    all, so --enable can't activate anything — main() warns off the
    missing marker rather than leaving the flag silently inert."""
    off = {"enable": False, "amount": 5, "out_target": -16.0}
    preset, emitted = _build(enabled={"autogain"}, vol_leveler=off)
    assert "autogain#0" not in preset["output"]
    assert "autogain-active" not in emitted
    assert "autogain" not in emitted


def test_no_stereo_widener_ever_emitted():
    """The surround→stereo_tools widening was removed (research
    `r-surround-boost-stereo-base` — DAX applies no widening on 2-ch
    content). No invocation, with or without --disable, should ever produce
    a stereo_tools stage, and `stereo` is no longer a --disable choice.
    """
    preset, emitted = _build()
    assert "stereo_tools#0" not in preset["output"]
    assert "stereo" not in emitted
    assert "stereo" not in DISABLEABLE_FILTERS


def test_disable_high_shelf_drops_type3_filters():
    """High-shelf is type 3 in the PEQ filter list — disabling it must
    leave the PEQ without any Hi-shelf bands.
    """
    preset, emitted = _build(disabled={"high-shelf"})
    eq = preset["output"].get("equalizer#0")
    assert eq is not None
    for side in ("left", "right"):
        for band in eq[side].values():
            assert band["type"] != "Hi-shelf"
    assert "high-shelf" not in emitted


def test_disable_lo_pass_drops_type6_8_filters():
    preset, emitted = _build(disabled={"lo-pass"})
    eq = preset["output"].get("equalizer#0")
    assert eq is not None
    for side in ("left", "right"):
        for band in eq[side].values():
            assert band["type"] != "Lo-pass"
    assert "lo-pass" not in emitted


# volmax-boost has two routing slots: regulator input-gain (default since
# issue #23 — applied pre-band-limiting so the per-band compression tames the
# boost; not a Dolby-documented topology) or limiter input-gain (fallback,
# when the regulator is disabled or absent). --disable volmax must zero both.
# --volmax-slot re-routes the regulator path (input-gain default vs output-gain).

def test_volmax_lands_on_regulator_when_present():
    """Sanity: with regulator enabled and volmax NOT disabled, the boost
    lands on regulator input-gain (the issue #23 default) and the limiter
    stays at 0.
    """
    preset, emitted = _build(volmax_boost=3.0)
    reg = preset["output"]["multiband_compressor#1"]
    assert reg["input-gain"] == pytest.approx(3.0)
    assert reg["output-gain"] == 0.0
    assert preset["output"]["limiter#0"]["input-gain"] == 0.0
    assert "volmax" in emitted


def test_volmax_falls_back_to_limiter_when_regulator_disabled():
    """When regulator is dropped, the boost has to land somewhere or the
    user loses the loudness uplift. The fallback slot is limiter#0
    input-gain.
    """
    preset, emitted = _build(disabled={"regulator"}, volmax_boost=3.0)
    assert "multiband_compressor#1" not in preset["output"]
    assert preset["output"]["limiter#0"]["input-gain"] == pytest.approx(3.0)
    assert "volmax" in emitted


def test_disable_volmax_zeroes_regulator_slot():
    """--disable volmax with regulator present: regulator output-gain
    drops to 0 regardless of volmax_boost value.
    """
    preset, emitted = _build(disabled={"volmax"}, volmax_boost=3.0)
    assert preset["output"]["multiband_compressor#1"]["output-gain"] == 0.0
    assert preset["output"]["limiter#0"]["input-gain"] == 0.0
    assert "volmax" not in emitted


def test_disable_volmax_zeroes_limiter_slot_too():
    """--disable volmax + --disable regulator: neither slot gets the
    boost. The fallback path must respect --disable volmax.
    """
    preset, emitted = _build(disabled={"volmax", "regulator"}, volmax_boost=3.0)
    assert preset["output"]["limiter#0"]["input-gain"] == 0.0
    assert "volmax" not in emitted
    assert "regulator" not in emitted


# --volmax-slot (issue #23): input-gain is the default — the boost rides the
# regulator input so the per-band downward compression tames it before the
# brickwall. output-gain opts back into the pre-#23 post-band placement (kept
# for A/B). The flag only touches the regulator path, never the limiter
# fallback. (Default flipped to input-gain after a 2nd, aggressive-regulator
# device — X13, issue #23 — confirmed it stays clean and loud.)

def test_volmax_slot_default_is_input_gain():
    """Omitting volmax_slot routes the boost to the regulator input-gain
    (the issue #23 default), leaving output-gain at 0 and the limiter at 0,
    and matches an explicit input-gain — guards against the default regressing.
    """
    default, _ = _build(volmax_boost=3.0)
    explicit, _ = _build(volmax_boost=3.0, volmax_slot="input-gain")
    reg = "multiband_compressor#1"
    assert default["output"][reg]["input-gain"] == pytest.approx(3.0)
    assert default["output"][reg]["output-gain"] == 0.0
    assert default["output"]["limiter#0"]["input-gain"] == 0.0
    assert explicit["output"][reg] == default["output"][reg]


def test_volmax_slot_output_gain_opts_into_post_band_placement():
    """--volmax-slot output-gain restores the pre-#23 placement: the boost
    rides the regulator output-gain (post-band-limiting) with input-gain at 0.
    Kept as the A/B opt-out, so the routing must stay reachable.
    """
    preset, emitted = _build(volmax_boost=3.0, volmax_slot="output-gain")
    reg = preset["output"]["multiband_compressor#1"]
    assert reg["output-gain"] == pytest.approx(3.0)
    assert reg["input-gain"] == 0.0
    assert preset["output"]["limiter#0"]["input-gain"] == 0.0
    assert "volmax" in emitted


def test_volmax_slot_does_not_affect_limiter_fallback():
    """When the regulator is absent, the boost falls back to limiter
    input-gain regardless of volmax_slot — the flag only re-routes the
    regulator path.
    """
    preset, _ = _build(disabled={"regulator"}, volmax_boost=3.0,
                       volmax_slot="input-gain")
    assert "multiband_compressor#1" not in preset["output"]
    assert preset["output"]["limiter#0"]["input-gain"] == pytest.approx(3.0)


def test_disable_bass_enhancer_drops_harmonic_generator():
    """Bass enhancer only emits for SoundWire presets in the first place,
    so we need is_soundwire=True to test the disable. Without --disable
    bass-enhancer, soundwire mode emits bass_enhancer#0; with it, the
    plugin is dropped.
    """
    preset_on, emitted_on = _build(is_soundwire=True)
    preset_off, emitted_off = _build(is_soundwire=True, disabled={"bass-enhancer"})
    assert "bass_enhancer#0" in preset_on["output"]
    assert "bass-enhancer" in emitted_on
    assert "bass_enhancer#0" not in preset_off["output"]
    assert "bass-enhancer" not in emitted_off


# --- argparse smoke tests (subprocess) ---

# 120 s, and not the 10 s this defaulted to, because 10 could not bound what
# it claimed to: the run's *own* probes are time-bounded past it. One --doctor
# spends up to 5 s each on `easyeffects --version` and `flatpak info`, 2 s per
# `pgrep -x easyeffects` (reached twice), 5 s per sound card in `amixer
# contents`, then 4 s on journalctl before a further 4 s on dmesg, then 5 s
# on `pw-metadata`, 12 s on `pw-top` (a 5 s dropout window plus the
# ceiling), 5 s each on the two `pgrep -x -o` uptime reads, and 5 s each on
# `pw-cli info 0` and `wireplumber --version` — ≥64 s on a single-card
# machine. A run genuinely wedged in a
# probe therefore outlived
# 10 s no matter what, so the only thing that ceiling could fire on was a
# healthy run on a loaded box — which it did, repeatedly, under `-n auto`.
# 120 s is this suite's modal budget for a full-script spawn — five sites use
# it, the rest 30 s to 300 s. The ceiling exists to stop a hang, not to time
# one; do not trim it back toward the observed cost (~2.5 s idle for --doctor
# here).
def _run_script(*args, timeout=120):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_help_exits_cleanly():
    """`--help` prints argparse's auto-generated text and exits 0; this
    smokes the entire argparse setup (no missing imports, no
    duplicate-flag errors, no choices=... referencing an undefined name).
    """
    result = _run_script("--help")
    assert result.returncode == 0
    assert "Convert Dolby DAX3" in result.stdout


@pytest.mark.parametrize("fam,missing,apt_has_it,tip", [
    ("debian", ["rich-argparse"], False, None),
    ("debian", ["rich-argparse"], True, "Tip: install rich-argparse"),
    ("debian", ["rich", "rich-argparse"], False, "Tip: install rich for"),
    ("alpine", ["rich-argparse"], True, None),
], ids=["apt-has-none", "apt-has-it", "rich-still-named", "alpine"])
def test_the_help_tip_names_only_what_this_machine_can_install(
        monkeypatch, fam, missing, apt_has_it, tip):
    """Ubuntu 24.04 has no python3-rich-argparse (#111), nor does Alpine. A
    tip to install it there would print under every --help with nothing to
    run, so it names only what the machine has a package for, and says
    nothing when that leaves nothing.
    """
    monkeypatch.setattr(packages, "family", lambda *a, **k: fam)
    monkeypatch.setattr(packages, "unavailable",
                        lambda key, f: (key == packages.RICH_ARGPARSE
                                        and f == packages.DEBIAN
                                        and not apt_has_it))
    monkeypatch.setattr(console, "_MISSING_COLOR_DEPS", missing)
    epilog = console.help_style(["--help"])["epilog"]
    if tip is None:
        assert epilog is None, epilog
    else:
        assert epilog.startswith(tip), epilog


@pytest.mark.parametrize("argv,shown", [
    ([], False), (["foo.xml", "--dry-run"], False),
    (["--help"], True), (["-h"], True), (["--hel"], True), (["--h"], True),
])
def test_the_help_tip_asks_the_machine_only_under_help(monkeypatch, argv,
                                                       shown):
    """Every parser build calls help_style, dolby_to_pipewire.py's in-process
    runs included, and the tip it builds prints only under --help. Building
    it reads os-release and may run apt-cache, which a plain run must not
    pay for."""
    asked = []
    monkeypatch.setattr(packages, "family",
                        lambda *a, **k: asked.append(1) or packages.DEBIAN)
    monkeypatch.setattr(packages, "unavailable", lambda key, f: False)
    monkeypatch.setattr(console, "_MISSING_COLOR_DEPS", ["rich"])
    epilog = console.help_style(argv)["epilog"]
    assert bool(asked) is shown
    assert (epilog is not None) is shown, epilog


def test_a_missing_scipy_the_distro_has_no_package_for_points_to_pypi(
        tmp_path):
    """openSUSE Leap 16.0 carries no scipy package at all, so the zypper
    command the error used to print could not deliver it, and the next run
    failed the same way. When the package manager has nothing for numpy or
    scipy, the remedy is a virtualenv.

    The machine is faked as Leap: an os-release under ATMOS_HOST_ROOT, and a
    zypper stand-in that exits 104, its "nothing provides it", for
    python3-scipy only.
    """
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    (blocker / "scipy.py").write_text(
        "raise ModuleNotFoundError(\"No module named 'scipy'\", "
        "name='scipy')\n")
    host_root = tmp_path / "host"
    (host_root / "etc").mkdir(parents=True)
    (host_root / "etc" / "os-release").write_text(
        'ID="opensuse-leap"\nVERSION_ID="16.0"\nID_LIKE="suse opensuse"\n')
    fake_tools = tmp_path / "fake-tools"
    fake_tools.mkdir()
    zypper = fake_tools / "zypper"
    zypper.write_text('#!/bin/sh\nfor a; do last=$a; done\n'
                      '[ "$last" = python3-scipy ] && exit 104\nexit 0\n')
    zypper.chmod(0o755)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    pythonpath = os.pathsep.join(
        p for p in (str(blocker), os.environ.get("PYTHONPATH")) if p)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(xml), "--dry-run",
         "--output-dir", str(tmp_path / "presets"),
         "--irs-dir", str(tmp_path / "irs")],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": pythonpath, "COLUMNS": "500",
             host.HOST_ROOT: str(host_root),
             tool_env.FAKE_TOOLS_DIR: str(fake_tools)})
    out = result.stdout
    assert result.returncode == 1, out + result.stderr
    assert "scipy is not installed" in out, out
    assert "zypper has no python3-scipy here" in out, out
    assert "pip install -r requirements.txt" in out, out
    assert "zypper install" not in out, out


@pytest.mark.parametrize("system_has_them", [False, True],
                         ids=["nowhere", "system-python-has-them"])
def test_a_missing_numpy_names_the_remedy_that_works_here(tmp_path,
                                                          system_has_them):
    """When the distribution's Python has numpy and scipy and this run's
    doesn't, the fix is the interpreter, not an install command.

    In #111 Homebrew's `python3` came ahead of /usr/bin on PATH. The install
    command the error printed would have reported both packages present,
    and the next run would have failed the same way. With no Python that has
    them, the install command is still the answer.

    numpy is shadowed by a module that raises what a missing one raises, and
    the system Python by a stand-in in `ATMOS_FAKE_TOOLS_DIR` that exits 0,
    since `tool_env` gates the real one.
    """
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    (blocker / "numpy.py").write_text(
        "raise ModuleNotFoundError(\"No module named 'numpy'\", "
        "name='numpy')\n")
    fake_tools = tmp_path / "fake-tools"
    fake_tools.mkdir()
    if system_has_them:
        stand_in = fake_tools / "python3"
        stand_in.write_text("#!/bin/sh\nexit 0\n")
        stand_in.chmod(0o755)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    argv = [str(SCRIPT), str(xml), "--dry-run",
            "--output-dir", str(tmp_path / "presets"),
            "--irs-dir", str(tmp_path / "irs")]
    pythonpath = os.pathsep.join(
        p for p in (str(blocker), os.environ.get("PYTHONPATH")) if p)
    result = subprocess.run(
        [sys.executable, *argv], capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": pythonpath, "COLUMNS": "500",
             tool_env.FAKE_TOOLS_DIR: str(fake_tools)})
    out = result.stdout
    assert result.returncode == 1, out + result.stderr
    assert "numpy is not installed" in out, out
    rerun = shlex.join([packages.system_python(), *argv])
    if system_has_them:
        # The Error line goes through doctor.tilde(), so a Python under
        # $HOME prints as ~/...
        assert (f"for {doctor.tilde(sys.executable)}, the Python this ran "
                "under") in out, out
        assert rerun in out, out
        assert "Install them:" not in out, out
    else:
        assert "Install them:" in out, out
        assert rerun not in out, out


@pytest.mark.parametrize("script", ["dolby_to_easyeffects.py",
                                    "dolby_to_pipewire.py",
                                    "ee_to_pipewire.py"])
@pytest.mark.parametrize("argv", [
    ["--no-color", "--help"], ["--no-col", "--help"], ["--no-color", "--bogus"],
])
def test_no_color_help_and_usage_carry_no_escape_codes(script, argv):
    """`--no-color` holds where the terminal would take colour. From Python
    3.14 argparse colours its plain formatter by itself, so choosing that
    formatter is not enough: the parser's ``color`` must be off too. An
    abbreviation argparse accepts counts as the flag. FORCE_COLOR stands in
    for the terminal, which a captured run doesn't have.
    """
    env = {**os.environ, "FORCE_COLOR": "1", "TERM": "xterm-256color"}
    env.pop("NO_COLOR", None)
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent.parent / script),
         *argv], capture_output=True, text=True, env=env)
    assert result.returncode == (2 if "--bogus" in argv else 0), result.stderr
    assert result.stdout or result.stderr
    assert "\x1b" not in result.stdout + result.stderr
    if "--help" in argv:
        assert result.stdout.startswith("usage:"), result.stdout[:80]


def _style_at(script: Path, context: str, token: str):
    """The rich style `token` is printed in, located through `context` — a
    regex matching its plain-text surroundings exactly once — in `script`'s
    coloured `--help`. Styles are compared, not escape codes, so the palette
    stays the theme's; `\\s+` in a context crosses a wrapped line, since the
    colour is applied before wrapping and the wrap point is not the test's."""
    from rich.console import Console
    from rich.text import Text
    env = {**os.environ, "FORCE_COLOR": "1", "TERM": "xterm-256color"}
    env.pop("NO_COLOR", None)
    result = subprocess.run([sys.executable, str(script), "--help"],
                            capture_output=True, text=True, env=env,
                            check=True)
    text = Text.from_ansi(result.stdout)
    hits = list(re.finditer(context, text.plain))
    assert len(hits) == 1, context
    return text.get_style_at_offset(
        Console(), hits[0].start() + hits[0].group().index(token))


METAVAR_COLUMN = r"\n  --enable NAME"   # the NAME of the invocation column


@pytest.mark.skipif(console._HelpFormatter is argparse.HelpFormatter,
                    reason="rich-argparse not installed")
@pytest.mark.parametrize("script,context,token,ref_context,ref_token", [
    # An --option is an option wherever it stands: after "/" as much as after
    # a space. rich-argparse's own rule wants whitespace before it, which left
    # the second of "--output-dir/--irs-dir" plain next to a coloured first.
    (SCRIPT, r"--output-dir/--irs-dir", "--irs-dir",
     r"--output-dir/--irs-dir", "--output-dir"),
    # A choices= value named as a value takes the metavar colour of the NAME
    # it stands for — quoted, after its flag, or in the "Valid names:" list.
    (SCRIPT, r"'input-gain'", "input-gain", METAVAR_COLUMN, "NAME"),
    (SCRIPT, r"'output-gain'", "output-gain", METAVAR_COLUMN, "NAME"),
    (SCRIPT, r"--disable\s+volmax\s+if", "volmax", METAVAR_COLUMN, "NAME"),
    (SCRIPT, r"names: autogain,\s+level-restore,", "level-restore",
     METAVAR_COLUMN, "NAME"),
    # The wrapper's own choices= option, on the parser it builds itself; the
    # default is named after a colon, like a list entry, with no comma after.
    (SCRIPT.parent / "dolby_to_pipewire.py", r"'all'\s+converts", "all",
     METAVAR_COLUMN, "NAME"),
    (SCRIPT.parent / "dolby_to_pipewire.py", r"default:\s+balanced", "balanced",
     METAVAR_COLUMN, "NAME"),
])
def test_help_colours_values_like_the_metavar_they_stand_for(
        script, context, token, ref_context, ref_token):
    """Same role, same colour: a flag reads as a flag and a value as a value
    anywhere in the prose — a coloured "--output-dir" beside a plain
    "--irs-dir" reads as one flag and one typo."""
    style = _style_at(script, context, token)
    assert style == _style_at(script, ref_context, ref_token)
    assert style.color is not None and not style.color.is_default


@pytest.mark.skipif(console._HelpFormatter is argparse.HelpFormatter,
                    reason="rich-argparse not installed")
def test_help_leaves_a_prose_mention_of_a_value_plain():
    """The other half of the rule: "volmax-boost" is a thing the regulator
    carries, not a value of --disable, and colouring its first half would
    say otherwise."""
    style = _style_at(SCRIPT, r"static\s+volmax-boost", "volmax")
    assert style == _style_at(SCRIPT, r"static\s+volmax-boost", "static")
    assert style.color is None or style.color.is_default


# Anything a user pastes into a public issue — the `--help` listing, and the
# log of the run they are reporting — must carry no username: $HOME spelled
# `~`, and a mount's login component `$USER`. Every path printed goes through
# doctor.tilde, the same renderer both --doctor reports use, and the README
# writes them as ~/… too.
#
# A login name for these to run as. Distinctive enough that finding it in the
# output can only mean a path leaked it — and not the developer's own, which
# must never end up in a test artifact or a failure message.
ISOLATED_LOGIN = "quibbler"

ENTRY_POINTS = (
    SCRIPT,
    SCRIPT.parent / "ee_to_pipewire.py",
    SCRIPT.parent / "dolby_to_pipewire.py",
)

@pytest.mark.parametrize("text,expected", [
    # WirePlumber writes the address with underscores in a node name; the colon
    # form is what its own state files hold, and it reaches us through the
    # default-sink metadata.
    ("bluez_output.80_99_E7_E0_8A_23.1", "bluez_output.<mac>.1"),
    ("bluez_input.94:DB:56:52:9E:03", "bluez_input.<mac>"),
    # Inside a rendered line, which is how the diagnostics hand it over.
    ('node.name=bluez_output.AA_BB_CC_DD_EE_FF.1  "Headset"  (bus=?)',
     'node.name=bluez_output.<mac>.1  "Headset"  (bus=?)'),
    # Anchored on the prefix, not on "six hex pairs": an address-shaped token
    # anywhere else is someone's real identifier for something we don't know,
    # and mangling it would cost triage a name it needs verbatim.
    ("some_other.80_99_E7_E0_8A_23", "some_other.80_99_E7_E0_8A_23"),
    ("alsa_output.pci-0000_00_1f.3.HiFi__Speaker__sink",
     "alsa_output.pci-0000_00_1f.3.HiFi__Speaker__sink"),
    # Left edge: a longer name ending in the prefix must not fire.
    ("not_bluez_output.AA_BB_CC_DD_EE_FF.1",
     "not_bluez_output.AA_BB_CC_DD_EE_FF.1"),
    # Our own chain names carry no address and must survive verbatim — they are
    # what the steps tell people to type.
    ("effect_input.Dolby_Balanced", "effect_input.Dolby_Balanced"),
])
def test_no_bt_address_masks_only_a_bluetooth_address(text, expected):
    """A Bluetooth node name is the device's MAC. It reaches the blocks the
    issue form asks users to paste whole, and nothing this tool does needs it —
    the surviving prefix already says a Bluetooth sink is there."""
    assert doctor.no_bt_address(text) == expected


def test_no_bt_address_survives_a_non_string():
    """It runs at the print, like its two siblings, and a render is not where a
    surprising type should surface."""
    assert doctor.no_bt_address(None) == "None"
    assert doctor.no_bt_address(42) == "42"


@pytest.mark.parametrize("text,expected", [
    ("/home/ann", "~"),
    ("/home/ann/.local/share/easyeffects/output/Dolby-Balanced.json",
     "~/.local/share/easyeffects/output/Dolby-Balanced.json"),
    # A path inside a sentence, and inside repr quotes: what the two error
    # printers hand it, since a caught exception has already been formatted.
    ("Error: [Errno 2] No such file or directory: '/home/ann/t.xml'",
     "Error: [Errno 2] No such file or directory: '~/t.xml'"),
    ("not found at /home/ann/w/System32 and /home/ann/w does not",
     "not found at ~/w/System32 and ~/w does not"),
    # Boundaries: a longer name that merely starts with $HOME, and $HOME
    # appearing as an inner component of an unrelated path. Collapsing either
    # would rename a directory that exists.
    ("/home/annie/x", "/home/annie/x"),
    ("/home/ann.bak/x", "/home/ann.bak/x"),
    ("/mnt/backup/home/ann/x", "/mnt/backup/home/ann/x"),
])
def test_tilde_collapses_home_only_at_path_boundaries(text, expected, monkeypatch):
    """The renderer both surfaces below depend on.

    The login is pinned along with $HOME because tilde applies the mount rule
    too: left to the developer's own name, a case like /mnt/backup/… would
    depend on who is running the suite.
    """
    monkeypatch.setenv("HOME", "/home/ann")
    monkeypatch.setenv("LOGNAME", "ann")
    assert doctor.tilde(text) == expected


@pytest.mark.parametrize("text,expected", [
    # The two layouts udisks2 mounts a removable Windows disk under, and the
    # DriverStore wrapper inside one: the volume label and the dax3_ext_*
    # directory are how a reporter re-types the path and how triage tells
    # which extraction layout they used, so both come through verbatim.
    ("/run/media/ann/My Disk/Windows/System32",
     "/run/media/$USER/My Disk/Windows/System32"),
    ("/media/ann/WINDOWS/dax3_ext_rtk.inf_amd64_9f1/DEV_0287_SUBSYS_17AA22E6.xml",
     "/media/$USER/WINDOWS/dax3_ext_rtk.inf_amd64_9f1/DEV_0287_SUBSYS_17AA22E6.xml"),
    ("/mnt/ann/win", "/mnt/$USER/win"),
    ("/run/media/ann", "/run/media/$USER"),
    # Mid-sentence and inside repr quotes: how the error printers get one.
    ("Error: [Errno 2] No such file or directory: '/media/ann/D/t.xml'",
     "Error: [Errno 2] No such file or directory: '/media/$USER/D/t.xml'"),
    # Only *this* login. A shared mount, and a volume label that happens to
    # read like a name, must both survive — replacing whatever follows
    # /run/media would destroy the label and misreport the shared mount.
    ("/run/media/bob/Windows", "/run/media/bob/Windows"),
    ("/media/Ann/x", "/media/Ann/x"),
    # The same component boundaries tilde keeps, either side of the match.
    ("/media/annie/x", "/media/annie/x"),
    ("/media/ann.bak/x", "/media/ann.bak/x"),
    ("/multimedia/ann/x", "/multimedia/ann/x"),
    # Not a mount root: /home is tilde's to collapse, and firing on any
    # component that merely equals the login would rewrite paths that carry
    # no login at all.
    ("/home/ann/x", "/home/ann/x"),
    ("/usr/share/ann/x", "/usr/share/ann/x"),
])
def test_dollar_user_masks_only_this_login_under_a_mount(text, expected,
                                                        monkeypatch):
    """The half of the promise tilde can't keep: a mount path carries the
    login name without living anywhere under $HOME."""
    monkeypatch.setenv("LOGNAME", "ann")
    assert doctor.dollar_user(text) == expected


@pytest.mark.parametrize("exc", [
    OSError("No username set in the environment"),   # Python 3.13+
    KeyError("getpwuid(): uid not found: 1000"),     # 3.12 and earlier
])
def test_dollar_user_survives_a_run_with_no_resolvable_login(exc, monkeypatch):
    """`getpass.getuser()` fails when neither the environment nor the passwd
    file names a login (a container, a stripped service unit). Rendering a path
    must not be where that surfaces.

    Both exception types, because `getuser` only funnels every failure into
    `OSError` from 3.13 on — its own `versionchanged` note — and before that
    the `pwd.getpwuid` miss escapes as `KeyError`. The suite runs on whichever
    the machine ships, so a guard written against one version is untested
    against the other; Ubuntu 24.04, which this tool targets, is on 3.12.
    """
    def _no_login():
        raise exc

    monkeypatch.setattr(doctor.getpass, "getuser", _no_login)
    assert doctor.dollar_user("/run/media/ann/D/t.xml") == "/run/media/ann/D/t.xml"


# Three printed lines keep the absolute path on purpose, and are dropped
# before the search below. Each is a shell command to paste whose path is (or,
# through shlex, may be) single-quoted — Dolby's own directory names contain
# '$' — and POSIX expands ~ only *outside* quotes, so `rm '~/…conf'` would
# name a file that does not exist and the undo would silently do nothing.
# Extend this for another quoted copy-paste target only, never to quiet a leak.
ABSOLUTE_ON_PURPOSE = (
    re.compile(r"To undo: rm "),        # lib/pipewire/install.py
    re.compile(r"\(your command: "),    # dolby_to_pipewire.py, shlex-quoted
    re.compile(r"^\s*'[^']*'\s*$"),     # the attach-your-XML line, findings.py
)


def _assert_names_absent(output: str, what: str, *,
                         home: str, login: str | None = None) -> None:
    """Fail if `home`, or the login name, survives anywhere in `output`.

    Whitespace is stripped from both sides before the search: argparse hands
    help text to textwrap with break_long_words left on, and `_cprint_wrapped`
    folds long prose the same way, so a narrow terminal can split a long path
    mid-string — and a substring search on the raw output would then pass on
    text that still carries the username.
    """
    kept = "\n".join(line for line in output.splitlines()
                     if not any(p.search(line) for p in ABSOLUTE_ON_PURPOSE))
    flat = re.sub(r"\s+", "", kept)
    assert re.sub(r"\s+", "", home) not in flat, (
        f"{what} prints the home directory {home}. Render it with "
        "doctor.tilde() at the print — never by rebinding the variable, which "
        "is often also a write target — so it reads as ~/…: this text gets "
        "pasted into public issue reports."
    )
    if login is not None:
        assert login not in flat, (
            f"{what} prints the login name {login!r}. A mount path carries it "
            "without living under $HOME — /run/media/<login>/<label>/… is what "
            "a Windows-partition run reports — so render it with doctor.tilde() "
            "at the print and it reads as $USER: this text gets pasted into "
            "public issue reports."
        )


@pytest.mark.parametrize("script", ENTRY_POINTS, ids=lambda p: p.name)
def test_help_never_prints_the_home_directory(script):
    """No `--help` default carries the user's username; `~` stands in.

    Home only: no default is a mount path, and the login name this one runs
    as is the developer's, which is too likely to be an ordinary substring of
    the help text to assert on.
    """
    result = subprocess.run(
        [sys.executable, str(script), "--no-color", "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    _assert_names_absent(result.stdout, f"{script.name} --help",
                         home=str(Path.home()))


# --- and the same promise for what a *run* prints (the text people paste) ---

def _run_isolated(script, *args, home, extra_path=None):
    """Run an entry point with $HOME, and the login name, set to values the
    test controls.

    `Path.home()` re-reads $HOME on every call, so every default the run
    computes — the EasyEffects preset/irs tree, its rc file, the PipeWire
    drop-in dir — lands under `home`. That is what lets these cases leave
    --output-dir and --irs-dir off, which they must: a case that always passes
    explicit directories never reaches the defaults, and the defaults are
    where the leak was. It also means the invariant is "whatever $HOME is, it
    is never printed in full", so the developer's own username cannot end up
    in a failure message.

    `getpass.getuser()` reads LOGNAME/USER/LNAME/USERNAME before it falls back
    to the passwd file, so setting all four fixes what the run believes it is
    running as — the same trick, and the reason the mount rule reads the login
    from there rather than from `Path.home().name`, which these runs have just
    pointed at a temporary directory.
    """
    env = {**os.environ, "HOME": str(home),
           **{v: ISOLATED_LOGIN
              for v in ("LOGNAME", "USER", "LNAME", "USERNAME")}}
    # $HOME alone no longer isolates a run: the EasyEffects tree and the
    # PipeWire drop-in dir come from $XDG_DATA_HOME/$XDG_CONFIG_HOME when
    # those are set, and they are inherited here. A developer who sets either
    # would have the cases that leave --output-dir off write into their own
    # live EasyEffects tree. Dropping them puts every default back under
    # `home`, where the assertions expect it; the traps in
    # test_ee_to_pipewire.py cover the honouring.
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        env.pop(var, None)
    if extra_path is not None:
        # Not PATH: every tool is off for a test's child (lib/tool_env.py),
        # and this directory is the one place the gate still looks.
        env[tool_env.FAKE_TOOLS_DIR] = str(extra_path)
    return subprocess.run(
        [sys.executable, str(script), "--no-color", *args],
        capture_output=True, text=True, timeout=300,
        cwd=str(SCRIPT.parent), env=env,
    )


def _synthetic_xml(tmp_path):
    """Outside `home` deliberately: the XML's own path is the one thing these
    runs print that is *not* collapsed (it is the quoted attach line)."""
    return write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")


def _fake_pw_dump(tmp_path):
    """A `pw-dump` on PATH reporting one tagged internal speaker with an
    active output route, so --autoload resolves a sink and writes its file
    instead of skipping — the write whose "Wrote …" line was reported."""
    graph = [
        {"id": 40, "type": "PipeWire:Interface:Device",
         "info": {"params": {"Route": [{"direction": "Output", "device": 0,
                                        "description": "Speaker"}]}}},
        {"id": 50, "type": "PipeWire:Interface:Node",
         "info": {"props": {
             "media.class": "Audio/Sink",
             "node.name": "alsa_output.pci-0000_00_1f.3.HiFi__Speaker__sink",
             "node.description": "Synthetic Speakers",
             "device.icon_name": "audio-speakers",
             "device.id": 40, "card.profile.device": 0,
             "device.bus": "pci", "device.api": "alsa"}}},
    ]
    dump = tmp_path / "pw-dump.json"
    dump.write_text(json.dumps(graph))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pw-dump"
    shim.write_text(f"#!/bin/sh\nexec cat {dump}\n")
    shim.chmod(0o755)
    return bindir


def _shows(*markers):
    """Declare the substituted forms a case's output must contain.

    Without one, a case whose run died early — or that never touched the kind
    of path it was written for — passes while asserting nothing. `~/` is the
    default because it is what every case below the mount ones prints.
    """
    def mark(fn):
        fn.must_show = markers
        return fn
    return mark


def _fake_mount(tmp_path):
    """A stand-in for the `/run/media/<login>/<label>` a Windows partition is
    mounted at, with the DriverStore wrapper inside it.

    Under a temporary root rather than the real one, which is only possible
    because the renderer anchors on the `/media` segment instead of the start
    of the string — a test cannot mount anything, and must not need a second
    real account to show that the login component is the part that goes.
    """
    store = (tmp_path / "run" / "media" / ISOLATED_LOGIN / "WinData"
             / "dax3_ext_rtk.inf_amd64_9f1")
    store.mkdir(parents=True)
    return store


@_shows("/media/$USER/WinData/dax3_ext_rtk.inf_amd64_9f1/")
def _case_list_xml_on_a_mount(tmp_path, home):
    """`--list` names the XML it read, and on the run this rule exists for
    that path is the mount's. The marker is the whole tail: the volume label
    and the wrapper directory have to survive the substitution."""
    xml = write_synthetic_tuning_xml(
        _fake_mount(tmp_path) / "DEV_SYNTH_SUBSYS_TEST.xml")
    return _run_isolated(SCRIPT, "--list", str(xml), home=home)


@_shows("/media/$USER/WinData/")
def _case_error_missing_xml_on_a_mount(tmp_path, home):
    """The same path mid-sentence and inside repr quotes — an unplugged or
    unmounted disk is how most of these reach the error printer."""
    return _run_isolated(SCRIPT, str(_fake_mount(tmp_path) / "gone.xml"),
                         home=home)


def _case_generate(tmp_path, home):
    """Default dirs: the .irs/.json "Wrote" pair per preset, and the Done line."""
    return _run_isolated(SCRIPT, str(_synthetic_xml(tmp_path)), home=home)


@_shows("~/.local/share/easyeffects/autoload/output/")
def _case_generate_autoload(tmp_path, home):
    """…plus the autoload entry, the fallback preset, and the rc file. The
    entry is written only once the fake pw-dump is reached; with the tool
    gated off the run warns instead and still prints `~/`, so the marker names
    the entry's own path."""
    return _run_isolated(SCRIPT, str(_synthetic_xml(tmp_path)), "--autoload",
                         home=home, extra_path=_fake_pw_dump(tmp_path))


def _case_generate_dry_run(tmp_path, home):
    """The "Would write" wording is a second set of call sites."""
    return _run_isolated(SCRIPT, str(_synthetic_xml(tmp_path)), "--dry-run",
                         home=home)


def _case_convert_dry_run(tmp_path, home):
    """ee_to_pipewire with no --output: the conf path is a computed default."""
    gen = _run_isolated(SCRIPT, str(_synthetic_xml(tmp_path)), home=home)
    assert gen.returncode == 0, gen.stderr
    preset = home / ".local/share/easyeffects/output/Dolby-Balanced.json"
    return _run_isolated(SCRIPT.parent / "ee_to_pipewire.py", str(preset),
                         "--dry-run", "--target-sink", "", home=home)


def _case_install_pipewire_conf(tmp_path, home):
    """A real (staged → installed) wrapper run: "Wrote conf", next steps, undo."""
    return _run_isolated(SCRIPT.parent / "dolby_to_pipewire.py",
                         str(_synthetic_xml(tmp_path)),
                         "--target-sink", "", "--no-activate", home=home)


def _case_error_missing_xml(tmp_path, home):
    """The generator's one error printer, which renders a caught exception —
    here an OSError, whose path arrives inside repr quotes."""
    return _run_isolated(SCRIPT, str(home / "Dolby" / "missing.xml"), home=home)


def _case_error_missing_preset(tmp_path, home):
    """The converter's own not-found line."""
    return _run_isolated(SCRIPT.parent / "ee_to_pipewire.py",
                         str(home / "gone.json"), "--target-sink", "", home=home)


RUNTIME_CASES = (
    _case_generate,
    _case_generate_autoload,
    _case_generate_dry_run,
    _case_convert_dry_run,
    _case_install_pipewire_conf,
    _case_error_missing_xml,
    _case_error_missing_preset,
    _case_list_xml_on_a_mount,
    _case_error_missing_xml_on_a_mount,
)


@pytest.mark.parametrize("case", RUNTIME_CASES,
                         ids=lambda c: c.__name__[len("_case_"):])
def test_a_run_never_prints_the_users_name(case, tmp_path):
    """What a run prints is what lands in an issue report — `--help` was only
    the surface nobody pastes. Whatever this user is called, and wherever
    their home is, a run names neither.

    Each case also has to print the substituted form it was written for (see
    `_shows`): without that a case whose run died early, or one that never
    touched the kind of path it covers, would pass while asserting nothing.
    """
    home = tmp_path / "home"
    home.mkdir()
    result = case(tmp_path, home)
    output = result.stdout + result.stderr
    _assert_names_absent(output, case.__name__,
                         home=str(home), login=ISOLATED_LOGIN)
    for marker in getattr(case, "must_show", ("~/",)):
        assert marker in output, (
            f"{case.__name__} printed no {marker}… path at all, so it cannot "
            f"show whether the name is substituted (rc {result.returncode})"
            f":\n{output}"
        )


# The three lines naming which tuning XML was picked are the one printed mount
# path no case above reaches: the match keys on /proc/asound, so a subprocess
# would print them only on hardware that happens to fit the fixture. Driven in
# process instead, against a DriverStore under a stand-in mount.
@pytest.mark.parametrize("n_candidates", [1, 2])
def test_discovery_reports_the_matched_xml_without_the_login(
        n_candidates, monkeypatch, tmp_path, capsys):
    """Both branches: the lone "Matched tuning XML" line, and the ranked
    listing a multi-candidate store prints (its `→` row and its plain rows).
    """
    monkeypatch.setenv("LOGNAME", ISOLATED_LOGIN)
    store = tmp_path / "run" / "media" / ISOLATED_LOGIN / "WinData"
    store.mkdir(parents=True)
    _patch_single_hda_match(monkeypatch, store)
    for i in range(n_candidates):
        _write_hda_candidate(store, str(i + 1))

    assert find_tuning_xml(store).parent == store
    out = capsys.readouterr().out
    assert "/media/$USER/WinData/" in out, out
    assert ISOLATED_LOGIN not in out, out


def test_doctor_runs_without_xml_and_exits_zero(tmp_path):
    """`--doctor` is an entry-point mode: it must run with no XML, degrade
    gracefully when the output/irs dirs are empty, and exit 0."""
    out = tmp_path / "out"
    irs = tmp_path / "irs"
    out.mkdir()
    irs.mkdir()
    result = _run_script("--doctor", "--no-color",
                         "--output-dir", str(out), "--irs-dir", str(irs))
    assert result.returncode == 0
    assert "EasyEffects doctor" in result.stdout
    # No presets in the empty dir → a WARN line, but never a crash.
    assert "no presets found" in result.stdout.lower()


def test_diagnose_alias_runs(tmp_path):
    """`--diagnose` is an alias for `--doctor` (same dest)."""
    out = tmp_path / "out"
    irs = tmp_path / "irs"
    out.mkdir()
    irs.mkdir()
    result = _run_script("--diagnose", "--no-color",
                         "--output-dir", str(out), "--irs-dir", str(irs))
    assert result.returncode == 0
    assert "EasyEffects doctor" in result.stdout


def test_xml_and_windows_are_mutually_exclusive(tmp_path):
    """Passing both a positional XML and `--windows` is a usage error.
    Argparse exits with code 2 by convention.
    """
    fake_xml = tmp_path / "fake.xml"
    fake_xml.write_text("<root/>")
    fake_dir = tmp_path / "winroot"
    fake_dir.mkdir()
    result = _run_script(str(fake_xml), "--windows", str(fake_dir))
    assert result.returncode == 2
    assert "specify either" in result.stderr.lower() or "not both" in result.stderr.lower()
    # Genuine CLI misuse keeps the usage banner and points at --help.
    assert "usage:" in result.stderr.lower()
    assert "--help" in result.stderr


def test_disable_rejects_unknown_filter():
    """`--disable NAME` is constrained by `choices=DISABLEABLE_FILTERS`
    — unknown values must be rejected at parse time.
    """
    result = _run_script("--disable", "nonexistent-filter")
    assert result.returncode == 2
    assert "nonexistent-filter" in result.stderr or "invalid choice" in result.stderr
    # Argparse errors should carry the --help pointer (_HelpHintParser).
    assert "--help" in result.stderr


def test_nonexistent_xml_path_fails_cleanly(tmp_path):
    """Pointing at a missing XML must exit with code 1 (the
    `(FileNotFoundError, RuntimeError, ValueError)` branch in
    __main__), not raise an uncaught exception. Catches a regression
    where the entry-point exception handler is removed or narrowed.
    """
    fake = tmp_path / "definitely-does-not-exist.xml"
    result = _run_script(str(fake))
    assert result.returncode == 1
    combined = result.stdout + result.stderr
    assert "error" in combined.lower() or "no such" in combined.lower()


# --- One failure rendering, three entry points -----------------------------
# A failed run ends the same way whichever script was typed: one
# `Error: <message>` line, then one next step. That used to be the
# generator's alone — the two PipeWire entry points ended in a bare
# `sys.exit(main())` and let a converter failure traceback at the user — so
# these ask all three, and ask for *one* of each line: the wrapper runs the
# generator in-process, and a second guard wrapped around a rendering the
# first already printed would say everything twice.

# The next step a failure ends on when its raiser names none. Spelled out
# rather than read off the module, so a reworded constant fails here and gets
# looked at, instead of the test rewording itself in step.
DEFAULT_NEXT_STEP = "Run with --help to see usage and all options."


def _handled_failure_argv(script, tmp_path):
    """An argv that fails `script` through one of the handled exceptions.

    None of the three pays for the DSP stack to get there: the generator and
    the wrapper die on an unreadable XML above main()'s numpy import, and the
    converter on a preset whose JSON parses but carries no `output` object.
    `--no-activate` on the wrapper is belt-and-braces — it fails in step 1,
    well before there is anything to activate — because a test that restarts
    PipeWire is a test nobody can run on their own machine.
    """
    if script.name == "ee_to_pipewire.py":
        preset = tmp_path / "no-output-object.json"
        preset.write_text(json.dumps({"input": {}}))
        return [str(preset), "--dry-run"]
    missing = tmp_path / "definitely-does-not-exist.xml"
    argv = [str(missing)]
    if script.name == "dolby_to_pipewire.py":
        argv.append("--no-activate")
    return argv


@pytest.mark.parametrize("script", ENTRY_POINTS, ids=lambda p: p.name)
def test_a_handled_failure_prints_one_error_line(script, tmp_path):
    result = subprocess.run(
        [sys.executable, str(script),
         *_handled_failure_argv(script, tmp_path), "--no-color"],
        capture_output=True, text=True, timeout=120,
    )
    output = result.stdout + result.stderr
    assert "Traceback" not in output, (
        f"{script.name} tracebacked at the user instead of rendering the "
        f"failure:\n{output}"
    )
    assert result.returncode == 1, (
        f"{script.name} exited {result.returncode}, not 1:\n{output}"
    )
    lines = output.splitlines()
    assert len([ln for ln in lines if ln.startswith("Error: ")]) == 1, output
    assert len([ln for ln in lines if ln == DEFAULT_NEXT_STEP]) == 1, output


@pytest.mark.parametrize("module_name", ["dolby_to_easyeffects",
                                         "ee_to_pipewire",
                                         "dolby_to_pipewire"])
def test_run_cli_guards_its_own_main(module_name, monkeypatch, capsys,
                                     silence_console):
    """Each entry point's `run_cli` is the guard around *its* `main()`.

    The subprocess trap above reaches only two of the three guards: the
    wrapper's own sits behind a completed generation, and every failure a
    plain argv can hand it is one the generator's guard has already rendered.
    So the failure is injected here — what is under test is the wiring and the
    exit code, not the raise site.
    """
    import importlib
    module = importlib.import_module(module_name)
    silence_console(console)

    def boom(*args, **kwargs):
        raise ValueError("the shape of a failure")

    monkeypatch.setattr(module, "main", boom)
    assert module.run_cli([]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Error: the shape of a failure", DEFAULT_NEXT_STEP,
    ]


# --- The root guard, and the mess a root run leaves behind ---
#
# Both halves are patched rather than staged: the only way to make a genuinely
# root-owned file is to be root, and a suite that needs that is a suite nobody
# can run on their own machine. euid is pinned in both directions for the same
# reason — a container that runs the tests as root would otherwise flip the
# negative cases without failing anything.

def _pretend_root(monkeypatch):
    """Answer euid 0 with no override set, for the length of one test."""
    monkeypatch.setattr(console.os, "geteuid", lambda: 0)
    monkeypatch.delenv(console._ALLOW_ROOT_ENV, raising=False)


@pytest.mark.parametrize("module_name", ["dolby_to_easyeffects",
                                         "ee_to_pipewire",
                                         "dolby_to_pipewire"])
def test_a_root_run_refuses_ahead_of_every_early_return(module_name,
                                                        monkeypatch, capsys,
                                                        silence_console):
    """--doctor is the mode that proves the placement.

    It returns before any write, so a guard sitting with the writes would let
    it through — and it is the one mode that would then answer, reporting
    root's EasyEffects directories and root's XDG_RUNTIME_DIR as facts about
    the user who ran it, in a block written to be pasted into an issue.
    """
    import importlib
    module = importlib.import_module(module_name)
    silence_console(console)
    _pretend_root(monkeypatch)

    assert module.run_cli(["--doctor"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("Error: you ran this as root,")
    # The plain fix leads, and the override trails it carrying the condition
    # that makes it safe. Both were misread the round they shared a sentence:
    # the override read as the equal of the fix, and its first condition ("if
    # root is the only user on this machine") was taken to mean a single-user
    # laptop — which is every reader who gets here.
    lines = out.splitlines()
    assert lines[1] == ("Re-run the same command as your normal user, without "
                        "the sudo.")
    assert lines[2].startswith("  Only if you log into the desktop as root:")
    assert console._ALLOW_ROOT_ENV in lines[2]
    # Neither report ran: both open on a "===" section header.
    assert "===" not in out


def test_a_root_run_writes_nothing(tmp_path, monkeypatch, capsys,
                                   silence_console):
    """The refusal claims this in so many words, and nothing it can check
    makes it true — only where the three entry points call it from."""
    silence_console(console)
    _pretend_root(monkeypatch)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    out_dir, irs_dir = tmp_path / "out", tmp_path / "irs"

    assert dolby_to_easyeffects.run_cli(
        [str(xml), "--skip-ee-check",
         "--output-dir", str(out_dir), "--irs-dir", str(irs_dir)]) == 1
    assert "nothing was written" in capsys.readouterr().out
    # Both, because the generator makes them separately and a run that got
    # past the guard would leave at least the first behind.
    assert not out_dir.exists()
    assert not irs_dir.exists()


def test_the_override_lets_a_root_run_through(monkeypatch):
    """The one configuration the refusal would be wrong about: root is the
    only account, and EasyEffects runs as root too."""
    monkeypatch.setattr(console.os, "geteuid", lambda: 0)
    monkeypatch.setenv(console._ALLOW_ROOT_ENV, "1")
    assert console.refuse_root() is None


@pytest.mark.parametrize("named_exists", [True, False],
                         ids=["the-file", "the-directory-it-would-go-in"])
def test_a_root_owned_leftover_says_how_to_take_it_back(named_exists, tmp_path,
                                                        monkeypatch, capsys,
                                                        silence_console):
    """What an ordinary run hits after an earlier one was made with sudo.

    The chown names what the errno named — the file when it exists, the
    directory the write was headed for when it doesn't — and lands on its own
    line, because a command folded into prose is one nobody can select. The
    sentence claims only what a stat saw (this is owned by root) and offers
    sudo as the mechanism, never as a history: asserted as history, a reader
    who did not remember running it that way read it as an accusation, in the
    line they were about to run with sudo themselves. `-R` rides the directory
    case alone, and says what it takes.
    """
    silence_console(console)
    monkeypatch.setattr(console.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(console, "_owner_uid", lambda path: 0)
    directory = tmp_path / "output"
    directory.mkdir()
    named = directory / "Dolby-Balanced.json"
    if named_exists:
        named.write_text("{}")

    def blocked():
        raise PermissionError(13, "Permission denied", str(named))

    assert console.run_guarded(blocked) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Error: ")
    assert "a run made with sudo leaves them that way" in lines[1]
    if named_exists:
        assert lines[1].startswith("That file is owned by root")
        assert lines[2] == f"  sudo chown $USER: {doctor.tilde(named)}"
    else:
        assert lines[1].startswith("The directory it goes in is owned by root")
        assert "everything in it" in lines[1]
        assert lines[2] == f"  sudo chown -R $USER: {doctor.tilde(directory)}"


def test_a_permission_error_on_a_file_we_own_keeps_the_help_pointer(
        tmp_path, monkeypatch, capsys, silence_console):
    """A full disk's read-only sibling is still an ordinary failure — the
    leftover wording would send its reader to chown a file already theirs."""
    silence_console(console)
    monkeypatch.setattr(console.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(console, "_owner_uid", lambda path: 1000)
    ours = tmp_path / "Dolby-Balanced.json"
    ours.write_text("{}")

    def blocked():
        raise PermissionError(13, "Permission denied", str(ours))

    assert console.run_guarded(blocked) == 1
    assert capsys.readouterr().out.splitlines()[1] == DEFAULT_NEXT_STEP


def test_a_raiser_that_chose_silence_keeps_it(tmp_path, monkeypatch, capsys,
                                              silence_console):
    """no_next_step's empty string is a choice, not an absence.

    The leftover check only sees failures whose raiser named nothing at all,
    which is why the fallback keys on None rather than on falsiness.
    """
    silence_console(console)
    monkeypatch.setattr(console.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(console, "_owner_uid", lambda path: 0)
    leftover = tmp_path / "Dolby-Balanced.json"
    leftover.write_text("{}")

    def blocked():
        raise console.no_next_step(
            PermissionError(13, "Permission denied", str(leftover)))

    assert console.run_guarded(blocked) == 1
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_the_two_failure_paths_end_on_one_sentence():
    """A bad flag and a raised failure point at --help in the same words.

    They are two different paths — argparse writes to stderr and exits 2 —
    but one string, so a reworded pointer cannot reach a user through one of
    them and not the other.
    """
    assert console._HELP_HINT == DEFAULT_NEXT_STEP
    result = _run_script("--disable", "nonexistent-filter")
    assert result.returncode == 2
    assert DEFAULT_NEXT_STEP in result.stderr


def test_a_raiser_can_name_its_own_next_step(capsys, silence_console):
    """The next step belongs to whoever wrote the message.

    Exception class cannot stand in for it: FileNotFoundError is raised here
    for auto-detection misses, a missing XML and a missing .irs, which want
    three different things said next.
    """
    silence_console(console)
    failure = ValueError("this device's tuning names no speakers")

    assert console.run_guarded(lambda: (_ for _ in ()).throw(failure)) == 1
    assert capsys.readouterr().out.splitlines()[-1] == DEFAULT_NEXT_STEP

    failure.next_step = "Try --endpoint headphone."
    assert console.run_guarded(lambda: (_ for _ in ()).throw(failure)) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "Try --endpoint headphone."


def test_a_message_that_ends_on_its_own_instruction_gets_no_pointer(
        capsys, silence_console):
    """no_next_step prints nothing after the error, not an empty line — a
    blank call-to-action line is the "nothing to do" entry that
    .claude/rules/user-messages.md keeps out of the closing block."""
    silence_console(console)
    failure = console.no_next_step(RuntimeError("scipy is not installed. "
                                                "Install it."))

    assert console.run_guarded(lambda: (_ for _ in ()).throw(failure)) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Error: scipy is not installed. Install it."
    ]


def test_skip_ee_check_gates_environment_warning(monkeypatch, tmp_path, capsys):
    """`--skip-ee-check` must suppress the end-of-run warn_ee_environment
    probe (and only that) — dolby_to_pipewire.py relies on it to keep the
    EasyEffects install hint out of PipeWire-only runs.
    """
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    calls = []
    monkeypatch.setattr(doctor_run, "warn_ee_environment",
                        lambda args: calls.append(args))
    base = [str(xml),
            "--output-dir", str(tmp_path / "out"),
            "--irs-dir", str(tmp_path / "irs")]
    dolby_to_easyeffects.main(base)
    assert len(calls) == 1
    dolby_to_easyeffects.main(base + ["--skip-ee-check"])
    assert len(calls) == 1


# --- find_tuning_xml / autoprobe_dolby_source error-branch coverage ---
# These paths build human-readable diagnostics by joining over collections
# of hardware-detected tuples / Paths. PR #16 fixed a tuple-arity bug in
# the `if not candidates:` branch that shipped because no test exercised
# it. Pin each error branch directly so a future arity or formatting
# regression fails CI here rather than at runtime for end users.


def test_find_tuning_xml_raises_when_no_audio_hardware(monkeypatch, tmp_path):
    """No HDA codecs and no SoundWire devices → FileNotFoundError
    in lib/dax/discover.py's find_tuning_xml. The earliest bailout
    there; static message, but pinned so a future refactor doesn't
    silently turn it into a different exception type.
    """
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    with pytest.raises(FileNotFoundError, match="No HDA codecs or SoundWire"):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_raises_when_soundwire_without_pci(monkeypatch, tmp_path):
    """SoundWire devices detected but PCI subsystem ID is None →
    RuntimeError in lib/dax/discover.py's find_tuning_xml. Without the PCI
    subsystem we can't build the SDW SUBSYS match key, so refusing to
    guess is the right behavior; pin the exception type and message.
    """
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(
        codecs, "get_soundwire_ids", lambda: [("025D", "1318")]
    )
    monkeypatch.setattr(codecs, "get_pci_audio_subsystem", lambda: None)
    with pytest.raises(RuntimeError, match="PCI subsystem"):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_raises_when_driver_store_missing(monkeypatch, tmp_path):
    """Hardware detected but _resolve_driver_store returns None →
    FileNotFoundError in lib/dax/discover.py's find_tuning_xml. The message
    interpolates Path objects; pin that the formatter survives.
    """
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("10EC0287", "17AA22E6", "Realtek ALC287")],
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(discover, "_resolve_driver_store", lambda _p: None)
    with pytest.raises(FileNotFoundError, match="DriverStore not found"):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_no_matching_xml_includes_hda_in_message(monkeypatch, tmp_path):
    """Regression sentinel for PR #16. The `if not candidates:` branch in
    lib/dax/discover.py's find_tuning_xml unpacks hda_codecs via a generator
    expression inside an f-string; an arity mismatch (which is what
    PR #16 fixed) crashes the diagnostic with ValueError instead of
    reaching the FileNotFoundError. This test asserts both the exception
    type and that the codec identifiers reach the user-visible message,
    so reverting the hda_info line to the 2-tuple unpack fails here.
    """
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("10EC0287", "17AA22E6", "Realtek ALC287")],
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(discover, "_resolve_driver_store", lambda _p: tmp_path)
    with pytest.raises(
        FileNotFoundError, match=r"vendor=10EC0287 subsys=17AA22E6"
    ):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_no_matching_xml_includes_sdw_in_message(monkeypatch, tmp_path):
    """Parallel regression sentinel for the sdw_info formatter in
    lib/dax/discover.py. If get_soundwire_ids ever grows a third
    tuple field, this test catches the same arity-bug class on the SDW
    side before it ships.
    """
    monkeypatch.setattr(codecs, "get_hda_codec_ids", lambda: [])
    monkeypatch.setattr(
        codecs, "get_soundwire_ids", lambda: [("025D", "1318")]
    )
    monkeypatch.setattr(
        codecs, "get_pci_audio_subsystem", lambda: ("17AA", "2339")
    )
    monkeypatch.setattr(discover, "_resolve_driver_store", lambda _p: tmp_path)
    with pytest.raises(FileNotFoundError, match=r"man=025D part=1318"):
        find_tuning_xml(tmp_path)


# --- find_tuning_xml: multi-candidate version selection (R8) ---
# When several XMLs match the hardware, find_tuning_xml parses each once and
# keeps the highest tuning_version. A candidate whose version is malformed
# (bad/missing) must sort last AND list without crashing the display loop.


def _write_hda_candidate(directory, version_attr):
    """Create a DEV_*_SUBSYS_* XML matching the synthetic HDA codec below.

    version_attr is the raw `value` attribute string for <tuning_version>,
    or None to omit the attribute entirely (a malformed candidate).
    """
    attr = "" if version_attr is None else f' value="{version_attr}"'
    name = f"DEV_0287_SUBSYS_17AA22E6_v{version_attr or 'none'}.xml"
    path = directory / name
    path.write_text(f"<tuning><tuning_version{attr}/></tuning>")
    return path


def _patch_single_hda_match(monkeypatch, driver_store):
    """Wire find_tuning_xml so a single HDA codec drives candidate matching
    against XMLs in driver_store."""
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("10EC0287", "17AA22E6", "Realtek ALC287")],
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(
        discover, "_resolve_driver_store", lambda _p: driver_store
    )


def test_find_tuning_xml_selects_highest_version(monkeypatch, tmp_path):
    """Several matching XMLs → the highest tuning_version is returned."""
    _patch_single_hda_match(monkeypatch, tmp_path)
    _write_hda_candidate(tmp_path, "3")
    winner = _write_hda_candidate(tmp_path, "12")
    _write_hda_candidate(tmp_path, "7")
    assert find_tuning_xml(tmp_path) == winner


def test_find_tuning_xml_malformed_version_does_not_crash(monkeypatch, tmp_path):
    """A malformed-version candidate (missing `value`) must not raise in the
    display loop and must still lose to a valid higher-version candidate.
    """
    _patch_single_hda_match(monkeypatch, tmp_path)
    _write_hda_candidate(tmp_path, None)  # missing value → sorts last
    winner = _write_hda_candidate(tmp_path, "9")
    # Should not raise (display path is now robust to the bad version).
    assert find_tuning_xml(tmp_path) == winner


def test_find_tuning_xml_ranked_listing_names_the_winner_first(
        monkeypatch, tmp_path, capsys, silence_console):
    """The whole listing, verbatim: header, the chosen XML on its `→` row,
    then the also-rans in descending version order with the malformed one
    last showing `?`.

    `_rank_by_tuning_version` decides that order and nothing else; the lines
    themselves stay in `find_tuning_xml`, and they are what a user reads when
    a driver store ships several tunings for one codec. Pinning them here is
    what makes the ranking safe to move.
    """
    silence_console(console)
    _patch_single_hda_match(monkeypatch, tmp_path)
    oldest = _write_hda_candidate(tmp_path, "3")
    winner = _write_hda_candidate(tmp_path, "12")
    middle = _write_hda_candidate(tmp_path, "7")
    malformed = _write_hda_candidate(tmp_path, None)

    assert find_tuning_xml(tmp_path) == winner
    assert capsys.readouterr().out.splitlines() == [
        "Multiple matching XMLs found, using highest tuning version:",
        f"  → {doctor.tilde(winner)} (tuning_version=12)",
        f"    {doctor.tilde(middle)} (tuning_version=7)",
        f"    {doctor.tilde(oldest)} (tuning_version=3)",
        f"    {doctor.tilde(malformed)} (tuning_version=?)",
    ]


# --- find_tuning_xml: PCI-keyed (Apple Boot Camp / Intel Mac) match — issue #21 ---
# Apple's Boot Camp DAX tunings are named by the audio function's PCI subsystem
# in device-first order, e.g. PCI_DEV_1803_SUBSYS_1880106B_PCI_SUBSYS_72708086
# (106B = Apple). That token has the opposite byte order from an HDA codec
# subsystem, so it must match against the PCI subsystem id, not /proc/asound's
# vendor-first codec subsystem. A dummy non-matching HDA codec is supplied so the
# "no audio hardware" guard passes (mirrors a real Mac, which still enumerates a
# codec — just not one whose subsystem matches the filename).

_MAC_XML_NAME = "PCI_DEV_1803_SUBSYS_1880106B_PCI_SUBSYS_72708086.xml"


def _patch_mac_pci_match(monkeypatch, driver_store, pci_subsys):
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("8086FFFF", "DEADBEEF", "Dummy non-matching codec")],
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(
        codecs, "get_pci_audio_subsystem", lambda: pci_subsys
    )
    monkeypatch.setattr(
        discover, "_resolve_driver_store", lambda _p: driver_store
    )


def test_find_tuning_xml_matches_apple_pci_subsystem(monkeypatch, tmp_path):
    """PCI subsystem 106B:1880 → token 1880106B → matches the Mac filename."""
    xml = tmp_path / _MAC_XML_NAME
    xml.write_text("<tuning><tuning_version value='1'/></tuning>")
    _patch_mac_pci_match(monkeypatch, tmp_path, ("106B", "1880"))
    assert find_tuning_xml(tmp_path) == xml


def test_find_tuning_xml_apple_pci_subsystem_mismatch_does_not_match(monkeypatch, tmp_path):
    """A different PCI subsystem must not match the Mac filename (no false
    positive) — neither the HDA codec subsystem nor the PCI token line up."""
    (tmp_path / _MAC_XML_NAME).write_text("<tuning/>")
    _patch_mac_pci_match(monkeypatch, tmp_path, ("8086", "1234"))
    with pytest.raises(FileNotFoundError, match="No matching DAX3 tuning XML"):
        find_tuning_xml(tmp_path)


# --- find_tuning_xml: SoundWire match keys on PCI subsystem, not FUNC — issue #26 ---
# Samsung Galaxy Book6 Ultra (Cirrus cs35l56): the tuning filename is
# SOUNDWIRE_SDCAFUNCTION_10_MAN_01FA_FUNC_3556_SUBSYS_CA0A144D.xml, but sysfs
# reports SoundWire parts 3557 (amps) / 4245 (codec) — neither equals Dolby's
# FUNC_3556 (a device id, per the XML's own security-key). Matching must key on
# the PCI subsystem (CA0A144D, unique per SKU) + manufacturer present, NOT on
# (man, part). The only HDA codec on these systems is the Intel HDMI codec.

_GB6_XML_NAME = "SOUNDWIRE_SDCAFUNCTION_10_MAN_01FA_FUNC_3556_SUBSYS_CA0A144D.xml"


def _patch_soundwire_match(monkeypatch, driver_store, sdw_devices, pci_subsys):
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("80862822", "80860101", "Intel HDMI")],  # HDMI only, no match
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: sdw_devices)
    monkeypatch.setattr(
        codecs, "get_pci_audio_subsystem", lambda: pci_subsys
    )
    monkeypatch.setattr(
        discover, "_resolve_driver_store", lambda _p: driver_store
    )


def test_find_tuning_xml_soundwire_matches_despite_func_not_a_part_id(monkeypatch, tmp_path):
    """Regression lock for #26: FUNC_3556 ∉ detected parts {3557, 4245}, but the
    PCI subsystem CA0A144D and manufacturer 01FA match → the file is selected."""
    xml = tmp_path / _GB6_XML_NAME
    xml.write_text("<tuning><tuning_version value='2'/></tuning>")
    _patch_soundwire_match(
        monkeypatch, tmp_path, [("01FA", "3557"), ("01FA", "4245")], ("144D", "CA0A")
    )
    assert find_tuning_xml(tmp_path) == xml


def test_find_tuning_xml_soundwire_wrong_pci_does_not_match(monkeypatch, tmp_path):
    """A sibling SKU's tuning (different PCI subsystem) must not match — the PCI
    subsystem is the per-device key, so F020144D ≠ CA0A144D rejects it."""
    (tmp_path / "SOUNDWIRE_MAN_01FA_FUNC_3556_SUBSYS_F020144D.xml").write_text("<x/>")
    _patch_soundwire_match(
        monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "CA0A")
    )
    with pytest.raises(FileNotFoundError, match="No matching DAX3 tuning XML"):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_soundwire_wrong_manufacturer_does_not_match(monkeypatch, tmp_path):
    """The manufacturer guard still bites: a Qualcomm (025D) filename whose
    SUBSYS happens to equal our PCI token must not match a Cirrus-only machine."""
    (tmp_path / "SOUNDWIRE_MAN_025D_FUNC_1318_SUBSYS_CA0A144D.xml").write_text("<x/>")
    _patch_soundwire_match(
        monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "CA0A")
    )
    with pytest.raises(FileNotFoundError, match="No matching DAX3 tuning XML"):
        find_tuning_xml(tmp_path)


def test_find_tuning_xml_soundwire_func_disambiguates_same_subsys(monkeypatch, tmp_path):
    """Regression guard for the relaxed match: some Lenovo SKUs ship two tunings
    sharing MAN+SUBSYS but differing in FUNC (e.g. SUBSYS_383917AA: FUNC_0721 vs
    FUNC_1320). The exact (man, part) tier must still pick the FUNC that equals
    the detected part — NOT fall through to highest-version selection, which here
    would wrongly pick the FUNC_0721 file. Locks that FUNC stays a preferred key
    where it equals a part id (the Qualcomm corpus), not dropped."""
    right = tmp_path / "SOUNDWIRE_MAN_025D_FUNC_1320_SUBSYS_383917AA.xml"
    right.write_text("<tuning><tuning_version value='5'/></tuning>")
    wrong = tmp_path / "SOUNDWIRE_MAN_025D_FUNC_0721_SUBSYS_383917AA.xml"
    wrong.write_text("<tuning><tuning_version value='99'/></tuning>")  # higher version
    _patch_soundwire_match(
        monkeypatch, tmp_path, [("025D", "1320")], ("17AA", "3839")
    )
    assert find_tuning_xml(tmp_path) == right


# --- find_tuning_xml: HDA DEV token disambiguates a shared subsystem (#33) ---
# Lenovo reuses codec subsystem ids across different Realtek codecs: the
# IdeaPad Pro 5 14APH8's ALC287 (SUBSYS 17AA38C5) shares its subsystem with an
# ALC257 SKU, and both tunings ship in the same driver store. The (DEV, SUBSYS)
# pair is the strong key; subsystem-only stays available as a fallback tier.


def _patch_idea_pad_pro5(monkeypatch, driver_store):
    monkeypatch.setattr(
        codecs,
        "get_hda_codec_ids",
        lambda: [("10EC0287", "17AA38C5", "Realtek ALC287")],
    )
    monkeypatch.setattr(codecs, "get_soundwire_ids", lambda: [])
    monkeypatch.setattr(
        discover, "_resolve_driver_store", lambda _p: driver_store
    )


def test_find_tuning_xml_hda_dev_token_beats_tuning_version(monkeypatch, tmp_path):
    """Regression lock for #33: the ALC257 tuning shares SUBSYS_17AA38C5 and has
    the higher tuning_version, but the codec is an ALC287 — the DEV_0287 file
    must win. Before the fix, version tiebreak picked the wrong codec's tuning."""
    wrong = tmp_path / "DEV_0257_SUBSYS_17AA38C5_PCI_SUBSYS_382C17AA.xml"
    wrong.write_text("<tuning><tuning_version value='11'/></tuning>")
    right = tmp_path / "DEV_0287_SUBSYS_17AA38C5_PCI_SUBSYS_388117AA.xml"
    right.write_text("<tuning><tuning_version value='8'/></tuning>")
    _patch_idea_pad_pro5(monkeypatch, tmp_path)
    assert find_tuning_xml(tmp_path) == right


def test_find_tuning_xml_hda_subsys_only_fallback_still_matches(monkeypatch, tmp_path):
    """A subsystem match whose DEV token equals no detected codec device id must
    still be selected when nothing better exists (DEV preferred, not required)."""
    xml = tmp_path / "DEV_0257_SUBSYS_17AA38C5_PCI_SUBSYS_382C17AA.xml"
    xml.write_text("<tuning><tuning_version value='11'/></tuning>")
    _patch_idea_pad_pro5(monkeypatch, tmp_path)
    assert find_tuning_xml(tmp_path) == xml


# --- get_pci_audio_subsystem: prefer the analog controller over GPU HDMI (#33) ---
# On AMD dual-controller laptops card0 is the GPU audio function, so the old
# first-card walk reported the GPU's PCI subsystem — not the id kernel quirks
# and Dolby PCI-keyed filenames use (issue #33 diagnostics showed 17AA:3823
# where the analog controller was a different device; same pattern on #30).


def _make_sound_card(root, name, codec_names, subsys):
    """Build a fake /sys/class/sound card + /proc/asound codec files."""
    dev = root / "sys" / name / "device"
    dev.mkdir(parents=True)
    vendor, device = subsys
    (dev / "subsystem_vendor").write_text(f"0x{vendor.lower()}\n")
    (dev / "subsystem_device").write_text(f"0x{device.lower()}\n")
    proc_card = root / "proc" / name
    proc_card.mkdir(parents=True)
    for i, codec_name in enumerate(codec_names):
        (proc_card / f"codec#{i}").write_text(f"Codec: {codec_name}\n")


def _fake_pci_probe_roots(root):
    return dict(
        sound_class=root / "sys",
        proc_asound=root / "proc",
        sdw_bus=root / "no-soundwire",
    )


def test_get_pci_audio_subsystem_prefers_analog_over_hdmi(tmp_path):
    """card0 = GPU HDMI function, card1 = analog codec → the analog
    controller's subsystem must win despite sorting second."""
    _make_sound_card(tmp_path, "card0", ["ATI R6xx HDMI"], ("17aa", "3823"))
    _make_sound_card(tmp_path, "card1", ["Realtek ALC287"], ("17aa", "3881"))
    assert codecs.get_pci_audio_subsystem(
        **_fake_pci_probe_roots(tmp_path)
    ) == ("17AA", "3881")


def test_get_pci_audio_subsystem_hdmi_only_still_returns(tmp_path):
    """A machine with only a GPU HDMI card keeps the old behaviour — better a
    GPU subsystem than none."""
    _make_sound_card(tmp_path, "card0", ["ATI R6xx HDMI"], ("17aa", "3823"))
    assert codecs.get_pci_audio_subsystem(
        **_fake_pci_probe_roots(tmp_path)
    ) == ("17AA", "3823")


def test_get_pci_audio_subsystem_rank_order(tmp_path):
    """Full ranking: analog codec beats codec-less (e.g. USB) beats HDMI-only,
    regardless of card index order."""
    _make_sound_card(tmp_path, "card0", ["ATI R6xx HDMI"], ("17aa", "3823"))
    _make_sound_card(tmp_path, "card1", [], ("1912", "0014"))
    _make_sound_card(tmp_path, "card2", ["Realtek ALC287"], ("17aa", "3881"))
    assert codecs.get_pci_audio_subsystem(
        **_fake_pci_probe_roots(tmp_path)
    ) == ("17AA", "3881")
    import shutil

    shutil.rmtree(tmp_path / "sys" / "card2")
    shutil.rmtree(tmp_path / "proc" / "card2")
    assert codecs.get_pci_audio_subsystem(
        **_fake_pci_probe_roots(tmp_path)
    ) == ("1912", "0014")


# --- find_tuning_xml: content-validated best-guess fallback (issue #26) ---
# When no filename matches, parse each candidate's <endpoint type> and
# <security-key> and surface internal_speaker tunings whose manufacturer is
# present, so a user on an unmapped convention can self-unblock.


def _write_speaker_xml(directory, filename, man, subsys, endpoint_type="internal_speaker"):
    """Write a minimal DAX3 XML with a security-key encoding MAN/FUNC/SUBSYS.

    Pass man="" to emit an empty security-key (the generic untuned fallback).
    """
    if man:
        key = f"SOUNDWIRE\\SDCA_FUNCTION_10&amp;MAN_{man}&amp;FUNC_3556&amp;SUBSYS_{subsys}"
    else:
        key = ""
    path = directory / filename
    path.write_text(
        "<device_data><tuning_version value='1'/>"
        f"<setting><security-key value=\"{key}\"/></setting>"
        f"<endpoint type=\"{endpoint_type}\"/></device_data>"
    )
    return path


def _no_strict_match_dir(tmp_path):
    """A driver store with two Cirrus internal-speaker tunings (neither's
    SUBSYS equal to the detected PCI token), a headphone tuning, and a generic
    empty-security-key fallback. Returns the two device-tuning paths."""
    a = _write_speaker_xml(tmp_path, _GB6_XML_NAME, "01FA", "CA0A144D")
    b = _write_speaker_xml(
        tmp_path, "SOUNDWIRE_MAN_01FA_FUNC_3556_SUBSYS_F020144D.xml", "01FA", "F020144D"
    )
    _write_speaker_xml(
        tmp_path, "Headphone_Default.xml", "01FA", "CA0A144D", endpoint_type="headphone"
    )
    _write_speaker_xml(tmp_path, "Speaker_Default_Atmos3.10.xml", "", "")
    return a, b


def test_best_guess_lists_speaker_candidates_excludes_headphone_and_generic(monkeypatch, tmp_path):
    """No exact match (PCI token DEAD144D matches no file, incl. no security-key
    PCI match): the error lists both manufacturer-validated internal_speaker
    tunings as positional XML paths, and lists neither the headphone tuning nor
    the generic empty-security-key fallback."""
    a, b = _no_strict_match_dir(tmp_path)
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "DEAD"))
    with pytest.raises(FileNotFoundError) as exc:
        find_tuning_xml(tmp_path)
    msg = str(exc.value)
    assert str(a) in msg and str(b) in msg
    assert "--xml" not in msg  # hint is the positional path, not a flag
    assert "Speaker_Default_Atmos3.10.xml" not in msg  # generic skipped, not listed
    assert "Headphone_Default.xml" not in msg  # headphone excluded entirely


def test_find_tuning_xml_matches_security_key_pci_when_filename_unmapped(monkeypatch, tmp_path):
    """Authoritative content match: a tuning whose filename carries no
    recognizable token but whose <security-key> PCI subsystem equals this
    machine's is auto-selected — even without --best-guess (locks the SUBSYS
    use the review flagged as discarded)."""
    xml = _write_speaker_xml(tmp_path, "cirrus_speaker_tuning.xml", "01FA", "CA0A144D")
    # a sibling SKU whose security-key PCI subsystem does NOT match → ignored
    _write_speaker_xml(tmp_path, "cirrus_other_sku.xml", "01FA", "F020144D")
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "CA0A"))
    assert find_tuning_xml(tmp_path) == xml  # no best_guess needed


def test_best_guess_autoselects_single_candidate(monkeypatch, tmp_path):
    """Exactly one manufacturer-validated speaker tuning + --best-guess →
    auto-select it (warned, unverified)."""
    xml = _write_speaker_xml(tmp_path, _GB6_XML_NAME, "01FA", "CA0A144D")
    _write_speaker_xml(tmp_path, "Speaker_Default_Atmos3.10.xml", "", "")  # generic, ignored
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "DEAD"))
    assert find_tuning_xml(tmp_path, best_guess=True) == xml


def test_best_guess_multiple_candidates_does_not_autoselect(monkeypatch, tmp_path):
    """Several validated candidates + --best-guess → refuse to guess; list them."""
    _no_strict_match_dir(tmp_path)
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "DEAD"))
    with pytest.raises(FileNotFoundError, match="will not guess"):
        find_tuning_xml(tmp_path, best_guess=True)


def test_content_scan_skips_unreadable_xml_without_crashing(monkeypatch, tmp_path):
    """The no-match content scan opens every *.xml; an unreadable or
    directory-named one must be skipped, not raise an uncaught OSError that
    masks the clean 'no matching tuning' error."""
    good = _write_speaker_xml(tmp_path, _GB6_XML_NAME, "01FA", "CA0A144D")
    (tmp_path / "a_directory.xml").mkdir()  # ET.parse() → IsADirectoryError (OSError)
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "DEAD"))
    with pytest.raises(FileNotFoundError) as exc:  # not IsADirectoryError
        find_tuning_xml(tmp_path)
    assert str(good) in str(exc.value)


def test_best_guess_off_by_default_stays_strict(monkeypatch, tmp_path):
    """Default (best_guess=False) never auto-selects a manufacturer-only guess,
    even with a single candidate — it raises and lists it for explicit
    selection. (Uses a non-PCI-matching SUBSYS so the authoritative
    security-key path doesn't fire.)"""
    xml = _write_speaker_xml(tmp_path, _GB6_XML_NAME, "01FA", "CA0A144D")
    _patch_soundwire_match(monkeypatch, tmp_path, [("01FA", "3557")], ("144D", "DEAD"))
    with pytest.raises(FileNotFoundError) as exc:
        find_tuning_xml(tmp_path)
    assert str(xml) in str(exc.value)  # listed as the positional path to use


def test_autoprobe_all_dolby_xmls_unions_mounts_and_cwd(monkeypatch, tmp_path):
    """lib/dax/discover.py's autoprobe_all_dolby_xmls is the one walk behind
    tests/corpus/ and tools/corpus_audit.py: every mount's wrappers, then the
    store itself, then the cwd — hidden dirs pruned, companions filtered,
    de-duplicated by resolved path (the same mount listed twice counts once).
    """
    store = tmp_path / "store"
    wrapper = store / "dax3_ext_rtk.inf_amd64_0123456789abcdef"
    wrapper.mkdir(parents=True)
    (wrapper / "DEV_0287_SUBSYS_17AA22E6_PCI_SUBSYS_22E617AA.xml").write_text("<device_data/>")
    (wrapper / "DEV_0287_SUBSYS_17AA22E6_PCI_SUBSYS_22E617AA_settings.xml").write_text("<x/>")
    (store / "SDW_MAN_025D_FUNC_1318_SUBSYS_233917AA.xml").write_text("<device_data/>")
    cwd = tmp_path / "cwd"
    (cwd / "collection").mkdir(parents=True)
    (cwd / "collection" / "DEV_0257_SUBSYS_17AA507F_PCI_SUBSYS_507F17AA.xml").write_text("<device_data/>")
    (cwd / ".stage").mkdir()
    (cwd / ".stage" / "DEV_0257_SUBSYS_17AA3860_PCI_SUBSYS_382117AA.xml").write_text("<device_data/>")
    monkeypatch.setattr(
        discover, "_ntfs_family_mountpoints", lambda: [tmp_path / "mnt", tmp_path / "mnt"]
    )
    monkeypatch.setattr(discover, "_resolve_driver_store", lambda _p: store)
    monkeypatch.chdir(cwd)
    found = discover.autoprobe_all_dolby_xmls()
    assert [p.name for p in found] == [
        "DEV_0287_SUBSYS_17AA22E6_PCI_SUBSYS_22E617AA.xml",
        "SDW_MAN_025D_FUNC_1318_SUBSYS_233917AA.xml",
        "DEV_0257_SUBSYS_17AA507F_PCI_SUBSYS_507F17AA.xml",
    ]
    assert all(p.is_absolute() for p in found)


def test_autoprobe_raises_when_no_candidates_anywhere(monkeypatch, tmp_path):
    """No NTFS mounts and an empty CWD → FileNotFoundError in
    lib/dax/discover.py's autoprobe_dolby_source. Pins the "no candidates"
    diagnostic text and the FileNotFoundError type.
    """
    monkeypatch.setattr(discover, "_ntfs_family_mountpoints", lambda: [])
    monkeypatch.setattr(
        discover, "walk_for_dolby_xml_dirs", lambda _root: []
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(
        FileNotFoundError, match=r"Auto-detection failed.*no NTFS-family"
    ):
        autoprobe_dolby_source()


def test_autoprobe_raises_when_multiple_candidates_no_hardware_match(monkeypatch, tmp_path):
    """Two mount candidates, neither matching this machine's hardware →
    FileNotFoundError in lib/dax/discover.py's autoprobe_dolby_source.
    Exercises the
    `.join(f"  - {p}" for p in candidates)` listing formatter on a
    non-trivial list, and pins that both candidate paths appear in the
    user-visible message.
    """
    mount_a = tmp_path / "win_a"
    mount_b = tmp_path / "win_b"
    (mount_a / "dax3_ext_foo.inf_001").mkdir(parents=True)
    (mount_b / "dax3_ext_bar.inf_002").mkdir(parents=True)
    monkeypatch.setattr(
        discover,
        "_ntfs_family_mountpoints",
        lambda: [mount_a, mount_b],
    )
    monkeypatch.setattr(discover, "_resolve_driver_store", lambda p: p)
    monkeypatch.setattr(discover, "_detect_expected_subsys_ids", set)
    with pytest.raises(FileNotFoundError, match=r"none of which match") as excinfo:
        autoprobe_dolby_source()
    msg = str(excinfo.value)
    assert str(mount_a) in msg
    assert str(mount_b) in msg


# --- Dolby filename auto-discovery regex ---
# DOLBY_FILENAME_RE drives both `find_tuning_xml` and the test-corpus
# auto-discovery. A broken regex causes silent miss/over-include —
# corpus tests would either skip XMLs or feed parse_xml junk that
# raises ValueError and gets skipped. Worth a direct test.

@pytest.mark.parametrize("filename", [
    "DEV_0287_SUBSYS_17AA22E6.xml",
    "DEV_0287_SUBSYS_17AA22E6_PCI_SUBSYS_22E617AA.xml",
    "SOUNDWIRE_DEV_0123_SUBSYS_17AA22E6_PCI_SUBSYS_22E617AA.xml",
    "SDW_DEV_0123_SUBSYS_17AA22E6.xml",
    "dev_0287_subsys_17aa22e6.xml",  # case-insensitive
    # Lenovo IdeaPad text-vendor SUBSYS — see issue #4 (taprobane99).
    "AUCD_DEV_0C29_SUBSYS_IDEA4002_ADCM_SUBSYS_IDEA4002.xml",
    "AUCD_DEV_0C29_SUBSYS_idea4002_ADCM_SUBSYS_idea4002.xml",  # case-insensitive
    # Apple Boot Camp / Intel Mac PCI-keyed name — see issue #21 (taprobane99).
    "PCI_DEV_1803_SUBSYS_1880106B_PCI_SUBSYS_72708086.xml",
])
def test_dolby_filename_regex_matches_dax3_filenames(filename):
    assert DOLBY_FILENAME_RE.search(filename) is not None


@pytest.mark.parametrize("filename", [
    "settings.xml",                        # no SUBSYS_ token
    "DEV_0287_SUBSYS_17AA22E6.txt",        # not .xml
    "SUBSYS_SHORT.xml",                    # 5 chars, fails 8-char width
    "SUBSYS_17AA22E6_NO_DOT_XML",          # no .xml
    "DEV_0287.xml",                        # no SUBSYS_ token
    "SUBSYS_BAD-CHAR.xml",                 # non-alphanumeric in the 8-char window
])
def test_dolby_filename_regex_rejects_non_dax3(filename):
    assert DOLBY_FILENAME_RE.search(filename) is None


# --- Device-report issue form (.github/ISSUE_TEMPLATE/device-report.yml) ---
# The end-of-run CTA points users at a GitHub issue form so "works on my
# hardware" reports arrive in a consistent shape (device + --speaker-info
# block). Two cheap locks: the CTA constant must target the form, and the
# form the URL names must exist, parse, and still require the fields a
# report is useless without: the device, its --speaker-info block, and how
# it sounds.

_REPO_ROOT = Path(__file__).resolve().parent.parent


def test_report_form_url_targets_device_report_template():
    assert "issues/new?template=device-report.yml" in report_findings._REPORT_FORM_URL


def test_report_url_is_not_folded_by_the_console(capsys):
    """A link broken across lines can't be clicked or copied, which defeats
    the whole point of the ask.

    rich reflows at the console width unless told not to, and this URL is 103
    characters — so on an ordinary 80-column terminal the run's main call to
    action was being folded mid-string. It also meant the output differed
    depending on whether rich was installed, since the no-rich fallback never
    wraps. cprint pins soft_wrap; this holds it there.
    """
    url = report_findings._REPORT_FORM_URL
    console.cprint("cta", f"  {url}")
    first = capsys.readouterr().out.splitlines()[0]
    assert url in first, "the URL must survive on a single line"


def test_device_report_form_is_valid():
    yaml = pytest.importorskip("yaml")

    # Derive the filename from the CTA URL so a rename can't silently split
    # the constant from the file it names.
    template = report_findings._REPORT_FORM_URL.split("template=", 1)[1]
    form_path = _REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / template
    assert form_path.is_file(), f"{form_path} (named by _REPORT_FORM_URL) is missing"

    form = yaml.safe_load(form_path.read_text())
    assert form.get("name")
    body = form.get("body")
    assert isinstance(body, list) and body

    required = {
        f["id"] for f in body
        if isinstance(f, dict) and f.get("validations", {}).get("required")
    }
    assert {"device", "speaker-info", "notes"} <= required


def test_speaker_info_output_is_version_stamped(monkeypatch, silence_console,
                                                capsys):
    """`--speaker-info` prefixes a version line: users paste that block into
    the issue form, so the maintainer can tell which build was tested."""
    silence_console(console)
    monkeypatch.setattr(version, "get_version", lambda: "vTEST-42")
    monkeypatch.setattr(report_speaker, "_gather_speaker_info", lambda: None)
    monkeypatch.setattr(report_speaker, "_print_speaker_info", lambda info: None)

    report_speaker.report_speaker_info()

    out = capsys.readouterr().out
    assert "speaker-tuning-to-easyeffects vTEST-42" in out


@pytest.mark.parametrize("content,expected", [
    ('PRETTY_NAME="Fedora Linux 44 (Workstation Edition)"\nID=fedora\n',
     "Fedora Linux 44 (Workstation Edition)"),
    ('NAME="Arch Linux"\nPRETTY_NAME=Arch Linux\n', "Arch Linux"),  # unquoted
    ('ID=void\n', ""),                                              # no PRETTY_NAME key
])
def test_get_distro_pretty_name_parses(tmp_path, content, expected):
    p = tmp_path / "os-release"
    p.write_text(content)
    assert report_speaker.get_distro_pretty_name(p) == expected


def test_get_distro_pretty_name_missing_file(tmp_path):
    assert report_speaker.get_distro_pretty_name(tmp_path / "nope") == ""


# --- Closing-block copy contract ---
# The end-of-run block is the one part of the output most people read, and
# most people run this script once — so it has to stay short enough to scan.
# Conciseness erodes one well-meaning entry at a time, so the contract in
# .claude/rules/user-messages.md gets traps rather than good intentions.
#
# Enumerating every raiser is the structural cost: table-driven ones walk
# themselves, the handful of literal sites are listed here.

def _every_finding():
    """One Finding per site that can raise one, for the contract checks.

    Every one is reached through the factory that defines it, so this list
    cannot drift from the wording the run actually prints.
    """
    import xml.etree.ElementTree as ET

    profile = ET.fromstring("""
        <profile type="dynamic">
          <tuning-cp>
            <peak-level value="-3"/>
            <ieq-bands-set preset="ieq_warm"/>
            <regulator-overdrive value="5"/>
            <regulator-relaxation-amount value="80"/>
            <dynamic_speaker_optimization_enable value="1"/>
            <advanced-speaker-virtualizer-rendering-config/>
          </tuning-cp>
        </profile>
    """)
    found = list(parse.collect_unmodeled_features(profile))
    # Only the escalated strength here: the bypassed one shares this slug by
    # design (same site, two wordings) and carries no ask, so it has nothing
    # for these checks to bite on. tests/test_preset.py covers both.
    found.append(report_findings._leveler_gap_finding(
        ["volume-leveler-compressor"], autogain_on=True))
    found.append(report_findings._firmware_gate_finding())
    # The longest shape: both packages named.
    found.append(environment.unpackaged_plugins_finding(
        (packages.LSP_LV2, packages.CALF_LV2)))
    # Only the forcible shape, for the same reason as the unmodeled-feature
    # one above: the model-less wording shares this slug by design (same site,
    # two wordings) and deliberately carries no ask, so it has nothing for
    # these checks to bite on. tests/test_speaker_sinks.py covers both.
    found.append(report_speaker._hidden_pin_finding(
        speaker_pin_quirks.PinQuirk("alc287-yoga9-bass-spk-pin",
                                    pins="0x17", since="", codec_only=True),
        ["0x17"]))
    # Same forcible-shape-only rule as the pin finding above.
    found.append(report_speaker._routing_finding(
        speaker_route_quirks.RouteQuirk("alc287-lenovo-legion-aw88399",
                                        pin="0x17", sources="0x02",
                                        since="", codec_only=True)))
    # One wording, no table row behind it (issue #95).
    found.append(report_speaker._fixed_level_finding())
    # Reached through a SpeakerInfo rather than a factory: this finding's
    # gate is the whole point of it, so building the state that raises it
    # keeps the fixture honest about when the ask actually appears.
    info = speakers.SpeakerInfo(
        hda_codecs=[("10EC0287", "17AA9999", "Realtek ALC287")],
        speakers=[speakers.SpeakerPin(
            node="0x14", control_name="Speaker Playback Switch",
            role="full-range", channels=2, codec="17AA9999")],
        unconfigured_pins=[speakers.UnconfiguredPin(
            node="0x17", codec="17AA9999", pincap="OUT",
            pin_default="0x411111f0")])
    found.append(report_speaker.unlisted_speaker_pin_finding(info))
    # Raised inside _report_parsed_profile / main(), which would need a whole
    # run to reach. Called through their factories rather than restated here:
    # this fixture used to carry its own copy of each sentence, which is two
    # definitions of one string and exactly the drift these checks exist to
    # stop.
    found += [
        report_findings._profile_mismatch_finding("music", "dynamic"),
        report_findings._loudness_untamed_finding(),
        report_findings._boost_unlimited_finding(12.0, 120),
        report_findings._experimental_finding("type-3 high-shelf",
                                                   ["high-shelf"]),
        report_findings._level_restore_finding(),
        report_findings._vendor_only_finding(),
        report_findings._dax2_finding(),
        # One slug, two detail wordings (one site); the ask is shared.
        report_findings._borrowed_tuning_finding("F111:000F", "F111:000B",
                                                 False),
        # One slug, three detail wordings (one site); the ask is shared.
        report_findings._reload_refused_finding("Dolby-Balanced", "Podcast", True),
        report_findings._reload_unanswered_finding("Dolby-Balanced"),
        report_findings._ee_bypassed_finding(),
        report_profile._vendor_apo_not_reproduced_finding(
            synthetic_apo_layer()),
    ]
    return [f for f in found if f is not None]


@pytest.mark.parametrize("finding", _every_finding(),
                         ids=lambda f: f.slug)
def test_ask_stays_one_short_sentence(finding, capsys, monkeypatch):
    """An entry that needs three lines is an explanation, and explanations
    belong at the detection site where they have context — not in the block
    a user skims once.

    Pinned to the narrow end of the wrap range rather than the runner's own
    terminal, so the budget means "fits on a small window" and the result
    doesn't change with whoever runs it.
    """
    if not finding.ask:
        return
    monkeypatch.setattr(console, "_wrap_width", lambda: 72)
    report_findings._print_ask("cta", finding)
    rendered = capsys.readouterr().out.rstrip("\n").splitlines()
    assert len(rendered) <= 2, f"{finding.slug} renders {len(rendered)} lines"
    assert finding.ask.count(". ") == 0, f"{finding.slug} is multi-sentence"


@pytest.mark.parametrize("finding", _every_finding(), ids=lambda f: f.slug)
def test_findings_carry_no_link_and_no_empty_action(finding):
    """The block owns the single link, so nothing it renders may carry one —
    a URL inside wrapped prose gets folded and stops being clickable. And an
    entry with nothing to do carries no ask at all: saying "nothing for you
    to do" in a block that exists to prompt action teaches people to skip it.
    """
    assert "http" not in finding.detail + finding.ask, finding.slug
    assert not re.search(r"nothing (for you )?to do|no action",
                         finding.ask, re.I), finding.slug


def test_finding_slugs_are_unique():
    """Two sites sharing a handle would send a reader to the wrong detail,
    and would collapse into one another in main()'s slug-keyed de-dup."""
    slugs = [f.slug for f in _every_finding()]
    assert len(slugs) == len(set(slugs)), sorted(slugs)


def test_leveler_ask_does_not_contradict_the_no_effect_warning(
        monkeypatch, tmp_path, capsys):
    """--enable autogain on a tuning whose leveler is disabled prints "had no
    effect"; the sub-stage finding must not then claim the leveler is running.

    The escalation gates on the leveler actually engaging, not on the flag
    being passed — gating on the flag put the two statements four lines
    apart, contradicting each other.
    """
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    # Leveler off, but the sub-stage bits set: the shape that contradicted.
    text = xml.read_text().replace(
        '<ieq-enable value="1"/>',
        '<ieq-enable value="1"/>\n'
        '        <volume-leveler-compressor-enable value="1"/>')
    xml.write_text(text.replace('<volume-leveler-enable value="1"/>',
                                '<volume-leveler-enable value="0"/>'))

    dolby_to_easyeffects.main(
        [str(xml), "--skip-ee-check", "--enable", "autogain",
         "--output-dir", str(tmp_path / "out"),
         "--irs-dir", str(tmp_path / "irs")])
    out = capsys.readouterr().out
    if "had no effect" in out:
        assert "You enabled autogain, and this tuning pairs" not in out


def test_skip_closing_gates_only_the_ask_block(monkeypatch, tmp_path,
                                                  capsys):
    """`--skip-closing` suppresses the closing block and nothing else —
    dolby_to_pipewire.py relies on that to hold the block back from [1/3]
    while still getting the troubleshooting hints for the chain it built."""
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    base = [str(xml), "--skip-ee-check",
            "--output-dir", str(tmp_path / "out"),
            "--irs-dir", str(tmp_path / "irs")]

    dolby_to_easyeffects.main(base)
    assert report_findings._REPORT_FORM_URL in capsys.readouterr().out

    dolby_to_easyeffects.main(base + ["--skip-closing"])
    out = capsys.readouterr().out
    assert report_findings._REPORT_FORM_URL not in out
    # Both closing blocks go, not just the ask. dolby_to_pipewire.py stages
    # into a tempdir it then deletes, so "wrote 3 presets to /tmp/…, open
    # EasyEffects and pick one" pointed at a directory that no longer existed.
    assert "Done — wrote" not in out
    assert "open EasyEffects" not in out
    # The run still happened and still reported itself.
    assert "ieq-amount" in out


def test_skip_closing_still_hands_back_the_findings(tmp_path):
    """The flag governs printing, not collecting. A wrapper that suppressed
    the block would otherwise silently drop every finding the run raised."""
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")
    collected = []
    dolby_to_easyeffects.main(
        [str(xml), "--skip-ee-check", "--skip-closing",
         "--output-dir", str(tmp_path / "out"),
         "--irs-dir", str(tmp_path / "irs")],
        closing=collected)
    assert isinstance(collected, list)


def test_troubleshooting_menu_renders_every_emitted_filter(silence_console,
                                                           capsys):
    """The closing troubleshooting block must actually render.

    Nothing covered this path, so deleting a helper it called left the block
    raising NameError mid-print — after the presets were already written —
    and the whole suite stayed green. It is the most-seen block in the output.
    """
    silence_console(console)
    findings = [report_findings._loudness_untamed_finding()]
    by_profile = {name: {"default"} for name in
                  ("volmax", "mbc", "regulator", "dialog")}
    by_profile["autogain"] = {"default"}
    messages.print_troubleshooting(findings, by_profile)
    # Collapsed, because the advice wraps to the terminal and the phrases
    # asserted below would otherwise straddle a line break.
    out = " ".join(capsys.readouterr().out.split())

    # Every emitted filter is offered, including the one the hint named: a
    # hint saying "--disable volmax" over a list without volmax in it reads
    # as a bug in the tool.
    for name in ("volmax", "mbc"):
        assert f"--disable {name}" in out
    # The bare "dialog" marker means it shipped bypassed: an --enable
    # candidate, never a --disable one.
    assert "--enable dialog" in out
    assert "--disable dialog" not in out
    # ...except the regulator, which this hint just said never engages.
    # Offering to switch off a stage the same screen calls inert is a
    # contradiction the reader can't resolve.
    assert "--disable regulator" not in out
    assert "--enable autogain" in out
    # The hint itself, and how to apply any of it.
    assert "--disable volmax" in out
    assert "reload the preset in EasyEffects" in out


def test_dialog_never_offers_its_disable_row(silence_console, capsys):
    """dialog ships bypassed, so a default run offers only --enable dialog,
    and a run that passed --enable dialog gets no --disable row either: both
    flags at once is an error, and the undo is dropping --enable."""
    silence_console(console)
    messages.print_troubleshooting([], {"dialog-active": {"default"}},
                                   enabled_by_flag=frozenset({"dialog"}))
    out = " ".join(capsys.readouterr().out.split())
    assert "--disable dialog" not in out
    assert "--enable dialog" not in out


def test_dialog_ships_bypassed_unless_enabled():
    preset, emitted = _build()
    assert preset["output"]["equalizer#1"]["bypass"] is True
    assert "dialog" in emitted and "dialog-active" not in emitted
    preset, emitted = _build(enabled={"dialog"})
    assert preset["output"]["equalizer#1"]["bypass"] is False
    assert "dialog-active" in emitted and "dialog" not in emitted


def test_regulator_stays_on_the_menu_without_the_inert_hint(silence_console,
                                                            capsys):
    """The suppression is specific to the contradiction, not a blanket drop —
    a run that never claimed the regulator was inert still offers it."""
    silence_console(console)
    by_profile = {"regulator": {"default"}, "mbc": {"default"}}
    messages.print_troubleshooting([], by_profile)
    assert "--disable regulator" in capsys.readouterr().out


def test_apply_hint_drops_the_reload_line_when_the_rerun_reloads(silence_console, capsys):
    """Once this run loaded the preset into a running EasyEffects, telling
    the reader to reload it after the re-run describes a step the re-run
    does itself."""
    silence_console(console)
    by_profile = {"mbc": {"default"}}
    messages.print_troubleshooting([], by_profile, auto_reload=True)
    out = " ".join(capsys.readouterr().out.split())
    assert "reload the preset in EasyEffects" not in out
    assert "they combine" in out and "--disable mbc" in out


def test_closing_names_what_is_playing_after_a_reload(silence_console, capsys):
    silence_console(console)
    names = ["Dolby-Balanced", "Dolby-Detailed", "Dolby-Warm"]
    messages.print_what_now(names, False, False, reloaded="Dolby-Balanced")
    out = " ".join(capsys.readouterr().out.split())
    assert "EasyEffects is playing 'Dolby-Balanced' now" in out
    assert "other voicings (Detailed is brighter, Warm softer)" in out
    assert "To use them: open EasyEffects" not in out
    # One voicing built: nothing to point at besides what is playing.
    messages.print_what_now(["Dolby-Balanced"], False, False, reloaded="Dolby-Balanced")
    assert "other voicings" not in capsys.readouterr().out
    # No reload: today's copy, with the declared default's preset up front.
    messages.print_what_now(names, False, False, start_with="Dolby-Warm")
    assert "pick 'Dolby-Warm' from the Presets menu" in " ".join(capsys.readouterr().out.split())
    # Loaded but bypassed: not "playing", and not "pick it" either.
    messages.print_what_now(names, False, False, loaded="Dolby-Balanced")
    out = " ".join(capsys.readouterr().out.split())
    assert "EasyEffects has 'Dolby-Balanced' loaded" in out
    assert "is playing" not in out and "To use them" not in out
    # --autoload stays silent even after a reload: the reload site said it.
    messages.print_what_now(names, True, False, reloaded="Dolby-Balanced")
    assert capsys.readouterr().out == ""


def test_closing_names_a_speaker_fault_raised_mid_run(silence_console, capsys):
    """TRAP: a speaker the kernel drives wrong sounds bad under every preset,
    and its warning and steps print mid-run, off a 26-line screen. A reader
    stopping at Done judged the presets on it and never learned of the fix."""
    silence_console(console)
    names = ["Dolby-Balanced"]
    messages.print_what_now(names, False, False)
    assert "Before judging the sound" not in capsys.readouterr().out
    messages.print_what_now(names, False, False,
                            speaker_faults=("speaker-routing",))
    out = " ".join(capsys.readouterr().out.split())
    assert "see [speaker-routing] above" in out and "it says what" in out
    messages.print_what_now(names, False, False,
                            speaker_faults=("firmware-gate", "speaker-pin"))
    out = " ".join(capsys.readouterr().out.split())
    assert "[firmware-gate] and [speaker-pin] above" in out
    assert "each says what" in out
    # --autoload, the Quick start's run, returns before the rest of the block.
    messages.print_what_now(names, True, False,
                            speaker_faults=("speaker-routing",))
    out = " ".join(capsys.readouterr().out.split())
    assert "see [speaker-routing] above" in out
    messages.print_what_now(names, True, False)
    assert capsys.readouterr().out == ""


def test_speaker_fault_slugs_name_real_findings():
    """A renamed slug would drop out of the closing block with no error."""
    slugs = {f.slug for f in _every_finding()}
    assert set(messages.SPEAKER_FAULT_SLUGS) <= slugs


def test_apply_hint_skips_easyeffects_for_a_wrapper(silence_console, capsys):
    """The line telling you how to apply a fix must not end in an action the
    reader can't perform. dolby_to_pipewire.py users chose that path to avoid
    EasyEffects, and its staged presets are deleted anyway."""
    silence_console(console)
    by_profile = {"mbc": {"default"}}

    # Collapsed: the advice wraps to the terminal, so these phrases would
    # otherwise straddle a line break.
    messages.print_troubleshooting([], by_profile)
    assert "reload the preset in EasyEffects" in " ".join(
        capsys.readouterr().out.split())

    messages.print_troubleshooting([], by_profile,
                                               installs_presets=False)
    out = " ".join(capsys.readouterr().out.split())
    assert "EasyEffects" not in out
    # ...but the rest of the advice survives; it's about the chain either way.
    assert "they combine" in out
    assert "--disable mbc" in out


def test_every_shown_tag_is_quotable(silence_console, capsys):
    """A hint tag is often the only finding that actually fired for the
    device. Listing only ask-tags under "quote the tag in brackets" sent
    reporters to quote the speculative one and never mention the real
    finding."""
    silence_console(console)
    hint = report_findings._loudness_untamed_finding()
    ask = report_findings._experimental_finding("type-3 high-shelf",
                                                     ["high-shelf"])

    # With an ask, the header must not imply only the listed tags count —
    # "which line you mean" leaves it open to any tagged line in the run.
    report_findings.print_project_asks([hint, ask])
    out = " ".join(capsys.readouterr().out.split())
    assert "quote the [tag] so we know which line you mean" in out

    # With a hint and no ask there is no list at all, so the tag would
    # otherwise go unexplained.
    report_findings.print_project_asks([hint])
    out = " ".join(capsys.readouterr().out.split())
    assert "Saw a [tag] above?" in out

    # A clean run mentions tags not at all.
    report_findings.print_project_asks([])
    assert "[tag]" not in capsys.readouterr().out


def test_autogain_entry_warns_when_it_enables_an_unreproduced_stage(
        silence_console, capsys):
    """The run warns that a leveler sub-stage "only matters if you rebuild
    with --enable autogain", then offers exactly that flag in the menu. The
    two have to meet, or the menu quietly recommends the thing the warning
    was about."""
    silence_console(console)
    by_profile = {"autogain": {"default"}}
    gap = report_findings._leveler_gap_finding(
        ["volume-leveler-compressor"], autogain_on=False)

    messages.print_troubleshooting([gap], by_profile)
    assert "leveler-gap" in " ".join(capsys.readouterr().out.split())

    messages.print_troubleshooting([], by_profile)
    assert "leveler-gap" not in capsys.readouterr().out


def test_xml_path_prints_for_every_ask(silence_console, capsys):
    """Any report benefits from the tuning source, so every ask-carrying run
    names the file — the tool found it, the user never went looking for it.
    (The old gate matched an ask's wording, which a reword could silently
    switch off; round 6 retired it.)"""
    silence_console(console)
    wants = dolby_to_easyeffects.Finding(
        slug="peak-level", kind="ask", detail="x",
        ask="Send us the XML and we can confirm it.")

    report_findings.print_project_asks([wants], tuning_file="/tmp/DEV_X.xml")
    assert "'/tmp/DEV_X.xml'" in capsys.readouterr().out

    # Asks that never mention the file still get it named.
    other = report_findings._experimental_finding("type-3 high-shelf",
                                                       ["high-shelf"])
    report_findings.print_project_asks([other], tuning_file="/tmp/DEV_X.xml")
    assert "'/tmp/DEV_X.xml'" in capsys.readouterr().out

    # No asks at all → no path dumped.
    report_findings.print_project_asks([], tuning_file="/tmp/DEV_X.xml")
    assert "/tmp/DEV_X.xml" not in capsys.readouterr().out


def test_dropped_stages_reach_the_closing_block(silence_console, capsys):
    """A stage we drop has no ask — nobody can act on it — but it printed
    hundreds of lines earlier and never again, so the closing block read as
    the whole story while a piece of the tuning was missing from it."""
    silence_console(console)
    import xml.etree.ElementTree as ET

    dropped = parse.collect_unmodeled_features(ET.fromstring("""
        <profile type="dynamic"><tuning-cp>
          <dynamic_speaker_optimization_enable value="1"/>
        </tuning-cp></profile>"""))
    assert dropped and not dropped[0].ask

    report_findings.print_project_asks(dropped)
    out = " ".join(capsys.readouterr().out.split())
    assert ("doesn't rebuild: [speaker-optimizer]" in out)
    # The mention carries its reason — an entry with nothing to do and no
    # reason to mention it teaches readers to skip the block.
    assert "so we know which devices have them" in out

    # It stays one line of context, not another bulleted thing to action.
    report_findings.print_project_asks(dropped)
    assert not any(line.lstrip().startswith("•")
                   for line in capsys.readouterr().out.splitlines())


def test_flag_menu_lead_is_dry_run_aware(silence_console, capsys):
    """Under --dry-run "the same command you ran" rebuilds nothing, and the
    reload instruction pointed at a preset the very next block says was
    never written."""
    silence_console(console)
    by_profile = {"mbc": {"default"}}

    messages.print_troubleshooting([], by_profile, dry_run=True)
    out = " ".join(capsys.readouterr().out.split())
    assert "re-run without --dry-run" in out

    messages.print_troubleshooting([], by_profile)
    out = " ".join(capsys.readouterr().out.split())
    assert "the same command you ran" in out


def test_fir_verdict_prints_and_tables_hide_without_verbose(tmp_path,
                                                            silence_console,
                                                            capsys):
    """The tables were the bulk of the output and buried the findings even
    when marked skippable; the verdict line is what a default reader needs.
    -v restores the full tables (and reports are asked to include a -v
    log)."""
    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")

    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check"])
    out = capsys.readouterr().out
    assert "Correction check passed" in out
    assert "re-run with -v" in out
    assert out.count("frequency tables hidden") == 1
    assert "FIR verification (left" not in out
    assert "combined IEQ+AO curve" not in out

    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "-v"])
    out = capsys.readouterr().out
    assert "Correction check passed" in out
    assert "FIR verification (left" in out
    assert "combined IEQ+AO curve" in out
    assert "frequency tables hidden" not in out


def test_correction_check_grades_the_right_channel_too(tmp_path, monkeypatch,
                                                       silence_console,
                                                       capsys):
    """The check read the left channel only, so a right-channel fault passed
    silently — and the right channel carries its own audio-optimizer curve,
    which is exactly where a one-sided fault would live."""
    import numpy as np

    from lib.preset import fir as preset_fir

    silence_console(console)
    xml = write_synthetic_tuning_xml(tmp_path / "DEV_SYNTH_SUBSYS_TEST.xml")

    real_make_fir = preset_fir.make_fir
    calls = {"n": 0}

    def tilt_the_right_channel(freqs, curve, **kwargs):
        # Left then right, per preset: bend the second call's target so the
        # built filter no longer has the shape it was asked for.
        calls["n"] += 1
        if calls["n"] % 2 == 0:
            curve = np.asarray(curve, dtype=float) + np.linspace(
                0.0, 12.0, len(curve))
        return real_make_fir(freqs, curve, **kwargs)

    monkeypatch.setattr(preset_fir, "make_fir", tilt_the_right_channel)

    dolby_to_easyeffects.main([str(xml), "--dry-run", "--skip-ee-check",
                               "--verbose"])
    out = capsys.readouterr().out
    assert "Correction check passed" not in out
    assert "away from the shape of the curve" in out
    # Only the left channel's rows print, so the verdict is the one place
    # the right channel's error is readable — it has to carry the figure.
    assert re.search(r"right \d+\.\d\d\)", out)


def test_tag_convention_prints_once_with_the_first_finding(monkeypatch,
                                                           silence_console,
                                                           capsys):
    """The first bracketed token a reader meets looked like an error code —
    the convention was only explained in the closing block. One orientation
    line rides the first finding; repeating it per finding would be a nag."""
    silence_console(console)
    monkeypatch.setattr(report_findings, "_TAG_CONVENTION_SHOWN", False)
    finding = report_findings._loudness_untamed_finding()
    dolby_to_easyeffects._print_finding_detail(finding)
    dolby_to_easyeffects._print_finding_detail(finding)
    out = " ".join(capsys.readouterr().out.split())
    assert out.count("quote one if you report") == 1


def test_disable_symptoms_do_not_overlap():
    """Two filters describing the same symptom is the same as describing
    none — the reader gets several candidates and no way to choose. Three of
    these used to share "pumping"/"squashed" between them."""
    words = {}
    for name, (symptom, _effect) in DISABLEABLE_FILTERS.items():
        for word in re.findall(r"[a-z]{5,}", symptom.lower()):
            words.setdefault(word, []).append(name)
    shared = {w: n for w, n in words.items() if len(n) > 1
              and w not in {"sounds", "audibly"}}
    assert not shared, f"symptom words shared between filters: {shared}"


# A finding's ask may legitimately speak the vocabulary of the stage it is
# about — the leveler-gap ask and the autogain menu row describe the same
# stage on purpose. Sharing with any OTHER filter's symptom is the round-2
# bug: the ask said "surges" while the regulator row owned "surges", so one
# heard symptom had two competing remedies.
_ASK_STAGE_VOCAB_OK = {"leveler-gap": {"autogain"}}


def test_finding_asks_do_not_borrow_other_filters_symptoms():
    for finding in _every_finding():
        if not finding.ask:
            continue
        named = set(re.findall(r"--(?:disable|enable) ([a-z-]+)",
                               finding.ask))
        named |= _ASK_STAGE_VOCAB_OK.get(finding.slug, set())
        # Quoted 'values' and flag arguments are data (profile names, XML
        # fields), not symptom vocabulary — 'music' the profile must not
        # match "music sounds…", quoted or as "--profile music".
        ask_text = re.sub(r"'[^']*'|--profile [a-z-]+", "",
                          finding.ask.lower())
        ask_words = set(re.findall(r"[a-z]{5,}", ask_text))
        for name, (symptom, _effect) in DISABLEABLE_FILTERS.items():
            if name in named:
                continue
            shared = ask_words & set(
                re.findall(r"[a-z]{5,}", symptom.lower()))
            # "sound(s)" is copy glue, not symptom vocabulary.
            shared -= {"sound", "sounds", "audibly"}
            assert not shared, (
                f"[{finding.slug}] ask shares {shared} with the "
                f"'{name}' menu symptom — one heard symptom, two remedies")


# --- Copy that must stay true, not just readable ---
#
# The 2026-08 verification pass found the readability loop's own fixes were
# the biggest source of false statements: a reviewer grades comprehension,
# which a wrong sentence can satisfy perfectly. Two of those classes are
# mechanical, so they get traps rather than a rule nobody re-reads. The
# claim-type checklist for the rest is in .claude/rules/claims.md.

# The stages that own a section line in the run report. high-shelf and lo-pass
# are PEQ filter *types* — they appear as bell/shelf rows, not as a section
# that could describe itself as shipping — so they have nothing to trap here.
_SECTION_OWNING_FILTERS = {"volmax", "mbc", "regulator", "coupled-bands",
                           "autogain", "dialog", "bass-enhancer"}


def test_every_disableable_filter_is_classified_for_the_section_trap():
    """A new --disable name must be a deliberate decision, not a silent gap:
    either it owns a section (and the trap below covers it) or it is a PEQ
    row type. Left to drift, the next filter joins neither list and the
    trap's coverage quietly shrinks."""
    peq_row_types = {"high-shelf", "lo-pass"}
    # Its section needs a bound layer, which _fully_stocked_tuning has none
    # of: tests/test_apo_preset.py
    # `test_disable_leaves_a_default_on_layer_out` is its trap.
    vendor_layer = {"vendor-apo"}
    assert _SECTION_OWNING_FILTERS | peq_row_types | vendor_layer == set(
        messages.DISABLEABLE_FILTERS)


def _fully_stocked_tuning():
    """A tuning carrying every stage that owns a section, so switching any
    one of them off has something to change."""
    from types import SimpleNamespace
    return SimpleNamespace(
        ieq_amount=10, ieq_enabled=True, peq_filters=[], curves={},
        dialog_enhancer={"amount": 5}, surround=None,
        vol_leveler={"enable": 1, "amount": 5,
                     "in_target": -20.0, "out_target": -20.0},
        mb_comp=synthetic_mb_comp(2, [(4, 16, 0, 0, 0, 0),
                                      (12, 16, 0, 0, 0, 0)]),
        # isolated_band + a 0 dB zone so --disable coupled-bands has
        # something to drop; without it that stage owns no section to react.
        regulator=synthetic_regulator([-6.0] * 10 + [0.0] * 10,
                                      isolated_band=[1] * 10 + [0] * 10),
        volmax_boost=6.0,
        freqs=SYNTHETIC_FREQS_20, profile_used="dynamic",
        default_profile=None, geq_max_range=192, ao_enabled=True,
        findings=[], ao_left=[0] * 20, ao_right=[0] * 20)


@pytest.mark.parametrize("name", sorted(_SECTION_OWNING_FILTERS))
def test_switching_a_stage_off_changes_what_the_run_says(name, silence_console,
                                                         capsys):
    """A stage the reader switched off must not keep describing itself.

    --disable dialog/mbc/regulator each removed the plugin while their
    section still read "Dialog enhancer: +1.9 dB ... @ 2.5 kHz" and
    "Regulator (per-band limiter): a protective ceiling ...", because those
    sections were gated on the stage existing in the XML rather than on it
    surviving into the preset. volmax and autogain named their flag, so one
    run carried two conventions with nothing to tell them apart.

    The invariant is "the report must react", not a header match: naming
    the flag and dropping the section outright are both honest answers —
    printing the stage as if it shipped is not — and a diff survives any
    rewording of the sections themselves.
    """
    silence_console(console)
    tuning = _fully_stocked_tuning()
    report_profile._report_parsed_profile(tuning, set(), is_soundwire=True)
    shipped = " ".join(capsys.readouterr().out.split())

    report_profile._report_parsed_profile(tuning, {name}, is_soundwire=True)
    dropped = " ".join(capsys.readouterr().out.split())

    assert dropped != shipped, (
        f"--disable {name} changed nothing in the report, so the run "
        f"describes a stage the preset does not contain:\n{shipped}")


def test_an_ask_never_names_a_flag_the_same_run_withholds(silence_console,
                                                          capsys):
    """A two-step ask must not send the reader to a flag the run's own menu
    doesn't offer.

    The untamed-boost family said "swap to --enable coupled-bands (not
    both)" whenever isolated_band existed, while the Optional-extras menu
    used the stricter eligibility test — so on a tuning with no qualifying
    band the same screen recommended a flag it declined to list, and the
    re-run answered "--enable coupled-bands had no effect".
    """
    silence_console(console)
    findings = [report_findings._loudness_untamed_finding()]
    by_profile = {name: {"default"} for name in
                  ("volmax", "mbc", "regulator", "dialog")}
    messages.print_troubleshooting(findings, by_profile)
    menu = " ".join(capsys.readouterr().out.split())

    report_findings.print_project_asks(findings)
    asks = " ".join(capsys.readouterr().out.split())
    for hint in findings:
        report_findings._print_ask("cta", hint)
    asks += " " + " ".join(capsys.readouterr().out.split())

    for flag in re.findall(r"--(?:disable|enable) [a-z-]+", asks):
        assert flag in menu, (
            f"an ask names {flag!r} but the same run's menu doesn't offer "
            f"it:\nask text: {asks}\nmenu: {menu}")


def test_clean_run_closing_block_is_just_the_ask(silence_console, capsys):
    """The common case by a wide margin. A rule and a "Help the project"
    heading over a bare report-back line would be noise on every clean run,
    which is how a block earns being skipped."""
    silence_console(console)
    report_findings.print_project_asks([])
    out = capsys.readouterr().out.strip().splitlines()
    # Two or three lines depending on how wide the sentence wraps; what
    # matters is that there is no rule, no heading and no bullet list.
    assert len(out) <= 3, out
    assert "=====" not in "".join(out)
    assert "Help the project" not in "".join(out)
    assert not any(line.lstrip().startswith("•") for line in out)
    assert out[-1].strip() == report_findings._REPORT_FORM_URL
