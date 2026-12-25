# Troubleshooting

[README](../README.md) · [All docs](README.md)

Run `python3 dolby_to_easyeffects.py --doctor` first, or
`python3 dolby_to_pipewire.py --doctor` on the PipeWire filter-chain. Each
reports what it finds and what to do about it.

## Symptoms

- **I hear no difference from bypass.** With EasyEffects,
  [check its setup](#troubleshooting-a-preset-that-sounds-like-nothing) before
  suspecting the preset. On the PipeWire filter-chain,
  [check the filter](#no-difference-on-the-pipewire-filter-chain).
- **It sounds right, but quieter than Windows.**
  [Try the loudness options](#troubleshooting-correct-but-too-quiet) in order.
- **Loud parts distort or sound crushed, the volume pumps, or highs are
  harsh.** [Rebuild the preset without the filter responsible](filters.md).
- **The effect is gone after I close EasyEffects or reboot.**
  [Enable its Background Service](#easyeffects-background-service).
- **The PipeWire filter is gone after a reboot.**
  `dolby_to_pipewire.py --doctor` says whether the filter loaded:
  [check the PipeWire filter](#no-difference-on-the-pipewire-filter-chain).
- **The PipeWire filter plays on wired headphones.**
  `dolby_to_pipewire.py --doctor` says what to change, when the sink marks
  one of its ports as the speakers.
  [Headphones on the speakers' sink](ee-to-pipewire.md#headphones-on-the-speakers-sink).
- **The Dolby tuning plays on HDMI, Bluetooth or a headset.** `--doctor` says
  what to change.
  [Stop it playing there](dolby-to-easyeffects.md#if-the-dolby-tuning-still-plays-on-other-outputs).
- **I re-ran the script but hear no change.** The run can't reload a Flatpak
  EasyEffects, so pick the preset again in its Presets menu. Only releases
  whose changelog entry is tagged **[AUDIBLE]** change the sound:
  [Staying up to date](../README.md#staying-up-to-date).
- **Autoload picked the wrong output, or found none.**
  [Name the output with `--autoload-sink`](dolby-to-easyeffects.md#command-line-options).
- **"No matching DAX3 tuning XML found".** On a SoundWire machine, try
  [`--best-guess`](dolby-to-easyeffects.md#command-line-options). Otherwise,
  [get your tuning file](getting-the-tuning-file.md) another way.
- **"None of the tunings in … is for this laptop".** The driver download is
  likely for another model.
  [Get your own model's](getting-the-xml.md#from-a-vendor-driver-download).
- **Speakers thin and quiet even with EasyEffects off.**
  [Check for missing amplifier firmware](#troubleshooting-correct-but-too-quiet)
  with `--speaker-info`.
- **Audio cuts out for a moment when I switch outputs, with several PipeWire
  chains installed.** PipeWire may be getting overloaded and restarted:
  [keep one chain](ee-to-pipewire.md#several-virtual-sink-chains-at-once), and
  `--doctor` lists them.
- **I'd rather not run EasyEffects.**
  [Use the PipeWire filter-chain](dolby-to-pipewire.md) instead.
- **Something else.** [Report it](#reporting-a-problem).

## Troubleshooting: a preset that sounds like nothing

This section is about the EasyEffects setup. For the PipeWire filter-chain,
go to
[No difference on the PipeWire filter-chain](#no-difference-on-the-pipewire-filter-chain).

If you loaded a generated preset in EasyEffects and hear no difference from
bypass, check the EasyEffects setup before suspecting the preset. Each of the
following makes a correct preset inaudible. Run:

```
python3 dolby_to_easyeffects.py --doctor
```

It checks the common causes and prints a pasteable report:

- **EasyEffects 7.** Version 8 changed the preset format. On EasyEffects 7 the
  speaker-correction filter loads nothing, so the preset is effectively
  bypassed. This repo targets EasyEffects 8.x. If your distro ships 7, install
  the [Flatpak](https://flathub.org/apps/com.github.wwmm.easyeffects), as the
  README's [With EasyEffects](../README.md#with-easyeffects) step says.
- **Wrong install location.** The presets were written to the Flatpak path while
  you run the native package, or vice versa. EasyEffects never sees them.
- **A missing impulse file.** The convolver references a `.irs` that isn't in
  the irs directory, so the speaker correction is silent.
- <a id="missing-effect-plugins"></a>**Missing effect plugins.** The limiters,
  the equalizer and the loudness boost need the LSP plugins, and the bass
  enhancer on SoundWire laptops needs Calf. Without them EasyEffects skips those
  effects and plays the rest, so the preset usually sounds too quiet. To check
  in EasyEffects itself, pick the preset and click *Limiter* in its list of
  effects. If the plugins are missing, the page says *Effect Not Available*.
  `--doctor` prints how to install them. Then restart EasyEffects. A run that
  finds them missing stops before writing presets, unless your distribution has
  no package for them: then it only warns.
- **No Dolby preset selected**, or EasyEffects' global bypass is on. Its switch
  is the highlighted top-left toggle below. If you use the Flatpak EasyEffects,
  the run can't select the preset: pick it in Presets. If your output is a
  headset, HDMI or Bluetooth, having `Nothing` selected is the expected
  [bypass fallback](dolby-to-easyeffects.md#autoload), not a fault. `--doctor`
  says so, and reports which preset your speakers autoload instead.
- <a id="easyeffects-background-service"></a>**EasyEffects not running in the
  background.** The preset only processes audio while EasyEffects is active, so
  it can vanish after you close the window or reboot. In EasyEffects →
  Preferences → Background Service, shown below, enable *Enable service mode*
  and *Autostart on login*. `--doctor` reports whether
  both are set, or whether a startup file it reads, such as your compositor's
  config, launches EasyEffects instead.

![EasyEffects' global on/off toggle, highlighted at top left. If it's off, every preset is bypassed.](images/ee-global-bypass.jpg)

![EasyEffects Background Service preferences. Enable service mode and autostart on login so the preset keeps applying after you close the window or reboot.](images/ee-background-service.jpg)

A normal generation run also warns at the end if it detects an EasyEffects
version that can't use the presets it just wrote. `--doctor` reports the
version too. To check it in EasyEffects itself, open its About dialog:

![Checking the EasyEffects version](images/ee-version.jpg)

### No difference on the PipeWire filter-chain

On the [PipeWire filter-chain](dolby-to-pipewire.md) route, run:

```
python3 dolby_to_pipewire.py --doctor
```

It checks that route's own failures: chains stacked on one sink, a conf that
didn't load, a PipeWire that can't load LV2 plugins, a missing impulse file,
and a target sink that's gone. A report with nothing to fix says
`No blocking problems detected.`

## Troubleshooting: correct but too quiet

If the preset sounds right but quieter than Windows, part of the gap is
expected. On HDA speakers, Dolby's dynamic volume leveler ships bypassed,
because without Dolby's content analysis it distorts on quiet→loud transitions
([why](research/adaptive-processing.md#why-autogain-is-bypassed-by-default)).
Try these in order. When you re-run `dolby_to_pipewire.py`, add `--force`, so
that it replaces the filter you installed.

- **On EasyEffects, check that its plugins are installed.** Without LSP the
  preset loses its loudness boost, and `--enable level-restore` changes nothing.
  `python3 dolby_to_easyeffects.py --doctor` reports it
  ([how to check by hand](#missing-effect-plugins)).
- **Re-run the script with `--enable autogain`.** On HDA speakers, the volume
  leveler ships bypassed by default and carries most of the loudness gap: ~+9 dB
  measured on program material. The trade-off: without Dolby's content analysis,
  it can audibly saturate when loud sound arrives over a quiet background. That
  is why it isn't the default. If you hear that, drop the flag again. With
  EasyEffects, for still more loudness, raise the Autogain *Target* a few dB in
  its window, at increased saturation risk. If you instead enable Autogain by
  hand on a preset generated before this option existed, also raise its *Silence
  threshold* to about −50 dB. Otherwise, sounds arriving after silence will
  crackle.
- **If it is quieter than with the preset switched off entirely**, not just
  quieter than Windows, re-run with `--enable level-restore`. The flag hands
  back the level the preset loses below bypass. **Experimental**: the restored
  level also drives the final limiter harder. Of four laptops heard with it, two
  picked up distortion or crackle on loud content and two reported none in daily
  use. If you hear it, add `--disable volmax` or drop the flag. Report either
  way on
  [#50](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/50).
  The script's end-of-run menu offers this flag only on tunings where it would
  change the level. The `level-restore` note in
  [Disabling and enabling filters](filters.md) explains why the preset can play
  below bypass.
- **Allow volume above 100%** in your desktop environment. GNOME:
  `gsettings set org.gnome.desktop.sound allow-volume-above-100-percent true`.
  KDE Plasma: volume applet settings → *Raise maximum volume*. Any environment:
  `wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.25`, or pavucontrol.
  Over-amplification is digital gain applied after the preset's limiter, so
  extreme values can clip.
- **Check mixer levels.** In `alsamixer`, set Master/PCM/Speaker to 100%.
- **Built from a [Sonitude tuning](sonitude.md)?** The run refuses
  `--enable autogain`, `--enable level-restore` and `--volmax-slot` on one. The
  other steps here apply.
- **On the PipeWire path, check which output is selected.** If your sound
  settings show the filter chain itself, `Dolby-… (speaker filter)`, instead of
  your speakers, both volumes apply. Pick your speakers, since the chain is
  inserted into them automatically. `python3 dolby_to_pipewire.py --doctor`
  reports which is selected.
- On a device whose regulator is aggressive, `--volmax-slot output-gain` can
  bring back bass and a little loudness that the per-band limiter takes away.
  This was confirmed by ear on one device
  ([#44](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/44)).
  See [Disabling and enabling filters](filters.md).
- **Speakers thin and quiet even with EasyEffects off.** Run `--speaker-info`.
  If it flags an amplifier-firmware error, your distro lacks this machine's
  speaker firmware, which no preset can fix
  ([background](cross-device-findings.md)).
  [Issue #27](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/27)
  links a worked, device-specific example of extracting the firmware from the
  Windows driver.

## Reporting a problem

Include the `--doctor` report, and a `-v` log for a sound problem. To report
a device, whether it works or not, use the
[device report](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/new?template=device-report.yml).

Each generated preset and `.conf` is stamped with the version that produced it,
so you can always tell what made a file when reporting an issue. The preset
JSON holds it in a `_generator` field, and the conf in a `# version:` line.
`--version` prints the version.
