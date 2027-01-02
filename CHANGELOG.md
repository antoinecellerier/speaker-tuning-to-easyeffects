<!--
Maintainers' release steps:
  1. Move the Unreleased entries under a new "## vYYYY.MM" heading at the
     top of the version list. Use the current year.month. Add a .1/.2 suffix
     if there's already a release this month. Put no date in the heading;
     the tag and the GitHub Release carry it.
  2. Draft the tagline and summary below, unless the release has no theme.
     Have the maintainer validate both before tagging.
  3. Set version = "YYYY.MM" in pyproject.toml, without the v.
     release.yml refuses a tag it doesn't match.
  4. Commit, then: git tag vYYYY.MM && git push origin vYYYY.MM
  5. .github/workflows/release.yml publishes the GitHub Release. It pulls
     the title and notes from this file's matching section.

Release tagline & summary: both or neither; omit both when the release
has no theme.
  - Heading: "## vYYYY.MM — <tagline>". The tagline names what the release
    changes in scope or intent, in <= 8 words, as in "Treble Restored and a
    PipeWire Path". It is neither a feature list nor a slogan. It becomes
    the GitHub Release title.
  - Summary: one or two sentences directly under the heading, before the
    first ###. It names the intent and the main areas touched, and opens
    the release notes. It is exempt from the entry shape below, but it may
    only restate what those entries say. /copy-audit reads the Unreleased
    section only, so prose added at cut time is never fact-checked.

Put the newest release at the top. Within each ### section, put the most
impactful entry first, with [AUDIBLE] and user-facing changes above minor or
internal ones. Order sections the same way: lead with the one carrying the
most user-facing change, as v2026.05 leads with Changed.

Each entry has a fixed shape, in this order, and stops there:
  1. WHAT changed, in user-facing terms. For [AUDIBLE], the effect a
     listener notices, such as dull, harsh, louder, clearer. Otherwise, the
     flag, feature, or fixed symptom.
  2. Optional: ONE clause of mechanism, giving the "how", never the "why".
  3. Optional: the user knob, as the flag name, how to opt out, or
     "re-run to regenerate".
  4. Optional: a link, with the issue/PR number, plus docs/design-notes.md
     for the full why. Include one when a report prompted the change, or when
     the ceiling below forced out something a reader would want. Skip it when
     the change is obvious and nothing was reported. A link to a page that
     only restates the entry costs a click and teaches readers the links
     aren't worth following.
Hard ceiling: <= 3 sentences, ~50 words. If it won't fit, the overflow is
the "deep why". Move that to docs/design-notes.md and link it; do not
inline it.

A change merged from someone else's pull request ends with a credit
sentence that mentions its author and links the PR, as in "Thanks to @user
([#191](<PR URL>))." The release notes carry this section verbatim, so the
mention lists them as a contributor on the release. Write the handle bare:
a handle inside a link mentions no one. Put any other text containing `@`
in backticks, or the release mentions whoever owns that name. The credit is
outside the ceiling.

Keep these out of the entry. They live behind the link, in design-notes or
reference:
  - measurement numbers, such as THD, LUFS, dB;
  - specific device IDs or PCI-subsystem codes;
  - corpus statistics;
  - plugin/library internals, such as LSP/Calf node names, lkahead,
    libebur128…;
  - DSP derivation.
Don't restate provenance, such as "confirmed on a ThinkPad X13". The linked
issue/commit already holds it.

[AUDIBLE] honesty: claim a listening impression ONLY if it was actually
heard on-device. If the output changed but wasn't listened to, say so
plainly.

Worked example, too long: it inlines the deep why and fails the ceiling.
  - **[AUDIBLE]** Cleaner low end on loud bass. volmax-boost now rides the
    regulator input so per-band compression tames it before the brickwall; on
    the dev device this cut a 234 Hz tone from 11.6% to 0.06% THD with broadband
    loudness unchanged, and a corpus audit of threshold_high (median -18 dB)…
The same change, tight: the overflow moved behind the link.
  - **[AUDIBLE]** Cleaner low end on loud, bass-heavy content with volmax. The
    boost now runs through the per-band regulator, which tames it before the
    final limiter instead of distorting. --volmax-slot output-gain restores the
    old placement. ([#23]; measurements and why in docs/design-notes.md)

The pre-v2026.05 sections below were reconstructed from git history,
grouped into the releases that would have been cut at the time.
-->

# Changelog

Notable changes to the converter. Entries tagged **[AUDIBLE]** change the
sound of the generated preset — **re-run the script to regenerate and
reload your preset** (restart PipeWire if you use the filter-chain conf) to
pick them up;
ones also marked (opt-in) change nothing until you pass the flag.
Everything else is tooling, packaging, docs, or new-device support that
doesn't alter existing devices' output.

Versions are date-based (`vYYYY.MM`). Watch this repository on GitHub
(**Watch → Custom → Releases**) to be notified when a new version ships.

## Unreleased

### Added

- On FreeBSD, the run now finds your tuning on a mounted Windows partition by
  itself, as on Linux
  ([#178](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/178)).
- Mark additional tested devices: Microsoft Surface Pro 6
  ([#196](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/196)),
  ThinkPad P1 Gen 3 (20TJ)
  ([#198](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/198)),
  ThinkPad T14 Gen 4 (21K4)
  ([#200](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/200)).

## v2026.12 — Initial FreeBSD Support and a Missing-Plugin Check

The scripts now run on FreeBSD, with EasyEffects. A run now also tells you when
EasyEffects can't find the plugins its presets need.

### Added

- The scripts now run on FreeBSD, with EasyEffects: they match a tuning to your
  audio codec, and the Lenovo fetcher detects the machine type. The PipeWire
  route can't run on FreeBSD's own packages, and `--speaker-info` and `--doctor`
  still have gaps
  ([#178](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/178)).
  Thanks to @demperor-music
  ([#175](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/175)).
- A run now stops before writing presets when EasyEffects can't find the LSP or
  Calf plugins they need, and prints how to install them. It only warns when
  your distribution doesn't package them. Without LSP, EasyEffects skips the
  limiters and usually the loudness boost, so the preset usually plays too
  quiet; `--doctor` reports it for presets already installed.
  ([#194](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/194))
- When a driver download holds no tuning for your laptop, the run lists the ones
  for other hardware with the same audio chip, or counts them when there are
  many, and says when using one makes sense. Passing an XML named for different
  audio hardware prints a warning. SoundWire laptops get neither.
  ([#179](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/179))
- Packagers can point the scripts at their own copies of the tools they run
  by substituting `@TOOLS_PATH@` in `lib/tool_env.py`. Tools tied to the running
  system, such as `pw-cli` and `systemctl`, keep the system `PATH`.
  Thanks to @LRFLEW
  ([#191](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/191)).
- Mark additional tested devices: ThinkPad X1 Carbon 7th (20R1)
  ([#181](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/181)),
  ThinkPad E14 Gen 6 AMD (21M4)
  ([#183](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/183)),
  Lenovo Yoga 7 2-in-1 14AHP9 (83DK)
  ([#184](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/184)),
  ThinkPad X13 Gen 1 (20UG)
  ([#187](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/187)),
  ThinkPad L13 2-in-1 Gen 6 (21RD)
  ([#186](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/186)),
  Lenovo Yoga 7 2-in-1 14AGP11 (83TD)
  ([#190](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/190)),
  Framework Laptop 13 Pro (AMD Ryzen AI 300 Series), with the Intel model's
  tuning passed by hand
  ([#179](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/179)),
  Lenovo IdeaPad Slim 5 16IRH10 (83HS)
  ([#194](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/194)).

## v2026.11.1 — `--help` Works Again on Python 3.15

Fixes the `--help` crash on Python 3.15. Nothing else about the scripts'
behaviour or the generated presets changes.

### Fixed

- `--help` and the usage line printed after a mistyped flag no longer crash
  with a `TypeError` on Python 3.15, in `dolby_to_easyeffects.py` and
  `dolby_to_pipewire.py`
  ([#177](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/177)).

## v2026.11 — Packaging Support and Improved Headphone Bypass on PipeWire

The scripts install as commands with pip or pipx, and the PipeWire scripts can
write into the folders a package chooses. Also: the PipeWire filter is bypassed
on headphones that share one sink with the speakers, tunings whose channels
peak at different levels keep that difference, and ten more laptops are marked
tested.

### Changed

- **[AUDIBLE]** Left and right keep the level difference the tuning asks for,
  closer to Windows on the one device measured, where one listener heard it as
  clearly more centred. Tunings whose channels peak at different levels shift
  in balance and play slightly quieter. Re-run to regenerate.
  ([#150](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/150);
  why in `docs/research/loudness-and-limiting.md`)
- Both PipeWire scripts take `--pipewire-confd-dir DIR`; a folder other than
  PipeWire's own gets the files only, with no restart, and `--doctor` reads
  it. `dolby_to_pipewire.py --output-dir` still works; for a folder PipeWire
  doesn't read, it also needs the WirePlumber folder flags where the
  speaker-port hook applies.
  `ee_to_pipewire.py --output PATH` is gone: the conf is named after its sink,
  which `--node-name` sets.
  ([#73](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/73))

### Added

- The PipeWire filter is bypassed on headphones that share one sink with the
  speakers, through a WirePlumber hook installed when the target sink has such
  a port. `--speaker-port-hook off` skips it, and the two WirePlumber folder
  flags place it for a package; `--speaker-info` and `--doctor` now list each
  sink's ports
  ([#73](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/73)).
- `--doctor` shows the output's volume and mute in both modes, and warns
  when that output is muted. A muted PipeWire chain is flagged under "Chain
  volume", and the PipeWire install says when a chain comes up muted or turned
  down
  ([#152](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/152)).
- The scripts install as commands with pip or pipx, via `pyproject.toml`. A
  read-only or installed copy unpacks driver downloads under `~/.cache`
  instead of `driver-cache/`
  ([#73](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/73)).
- Mark additional tested devices: Lenovo Yoga Pro 7 14ARP8 (83AU)
  ([#152](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/152)),
  Lenovo Yoga Slim 7 14IMH9 (83CV)
  ([#155](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/155)),
  ASUS Vivobook Pro 15 (N6506MJ)
  ([#158](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/158)),
  ThinkPad T14 Gen 3 (21AJ)
  ([#157](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/157)),
  ASUS Zenbook 15 UM3504DA
  ([#161](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/161)),
  ASUS Vivobook Pro 15 (M6500QC)
  ([#163](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/163)),
  HP EliteBook 845 G9
  ([#165](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/165)),
  ASUS Zenbook 14 OLED (UM3402YAR)
  ([#168](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/168)),
  ThinkPad P14s Gen 7 AMD (21X0)
  ([#171](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/171)),
  ThinkPad T14 Gen 5 (21MD)
  ([#172](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/172)).

### Fixed

- The `hda_model=` command printed for a hidden or mis-routed speaker now
  repeats the name for each HD-audio controller the run sees, to reach the
  speakers on laptops with more than one, such as AMD laptops, whose HDMI
  audio has its own. It used to set only the first controller, which can be
  the HDMI one, so rebooting changed nothing
  ([#51](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/51)).
- A speaker warning raised mid-run, such as a hidden or mis-routed speaker or
  the smart-amp gate off, is now named in an EasyEffects run's closing lines.
  Its steps scrolled off before the end, so the presets got judged on speakers
  Linux was driving wrong.
- The PipeWire `--doctor` fails "Installed confs" when no conf is installed
  and no filter chain is loaded, instead of ending on "Nothing failed
  outright".
- The PipeWire scripts' plugin check and `--doctor` search where the running
  PipeWire loads LV2 plugins from, instead of where the shell does. On NixOS,
  the missing-plugin hint names `services.pipewire.extraLv2Packages`, where
  PipeWire looks, and the PipeWire restart the new plugins need. Thanks to
  @LRFLEW
  ([#167](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/167)).

## v2026.10.1 — Less Voice Boost, Gentler Loud Bass, New Tunings

The fixed voice boost ships off, for slightly less voice presence and less
over-emphasis on music. Held loud bass is limited instead of distorting. Laptops
with a Sonitude tuning or an older Dolby DAX2 tuning get presets for the first
time, and `--uninstall` removes what the tool installed.

### Changed

- **[AUDIBLE]** Slightly less voice presence, and less over-emphasis on music
  such as piano, as heard on one device. The dialog enhancer's fixed 2.5 kHz
  boost now ships off, because Windows was measured boosting voices only while
  someone speaks. `--enable dialog` turns it back on.
  ([#137](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/137);
  why in `docs/research/adaptive-processing.md`)
- **[AUDIBLE]** Loud held bass notes are held slightly quieter by the final
  limiter instead of distorting. Measured on one device, not heard. Re-run to
  regenerate.
  ([#137](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/137);
  why in `docs/research/loudness-and-limiting.md`)
- **[AUDIBLE]** Loud bass keeps more of each note's start, closer to Windows:
  the speaker-protection stage reacts more slowly. Held loud bass distorts less
  with two of the three tunings measured and more with the third; one listener
  heard no clear difference. Re-run to regenerate.
  ([#137](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/137);
  why in `docs/research/loudness-and-limiting.md`)
- **[AUDIBLE]** (opt-in) `--enable virtual-bass`: the added bass harmonics start
  sooner after each note, closer to Windows, at the same level. One listener
  heard no difference. Re-run to regenerate. (why in
  `docs/research/virtual-bass.md`)

### Added

- `--uninstall` on all three scripts removes what this tool installed from
  v2026.05 on: presets, impulse files, autoload settings or filter-chain confs.
  It lists them and asks first, and moves files to the Trash when it can. (how
  in `docs/dolby-to-easyeffects.md`)
- Laptops with no Dolby file whose speakers are tuned by the Sonitude APO, such
  as HP's with Bang & Olufsen Audio Control, get experimental presets from that
  tuning, read from the driver download or a mounted Windows: `Sonitude-Music`,
  plus Movie and Voice with `--all-profiles`. One listener found them close to
  Windows, with less bass.
  ([#140](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/140);
  how to run it in `docs/sonitude.md`)
- Drivers that keep their Dolby tuning in their `.inf`, in the older DAX2
  format, get an experimental `Dolby-Balanced` preset from it. So far that is
  Surface drivers; one listener found it about on par with Windows, from
  memory.
  ([#148](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/148);
  details in `docs/reference.md`)
- The PipeWire route warns when a run leaves two or more chains installed as
  separate outputs, and `--doctor` reports it. Each can cost CPU even when it
  isn't selected, and enough of them at once can get PipeWire killed.
  ([#144](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/144);
  why in `docs/research/easyeffects-and-pipewire.md`)
- Mark additional tested devices: ThinkPad P53 (20QQ)
  ([#131](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/131)),
  ThinkPad T490s (20NX)
  ([#133](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/133)),
  ASUS Zenbook 14 (UM3406HA)
  ([#134](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/134)),
  ASUS TUF Gaming A16 (FA607PV)
  ([#137](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/137)),
  ThinkPad E16 Gen 2 (21MA)
  ([#144](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/144)),
  HP ZBook 15 G6
  ([#140](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/140)),
  Microsoft Surface Laptop 3
  ([#148](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/148)).

### Fixed

- **[AUDIBLE]** Tunings whose compressor threshold is deeper than the plugin
  accepts now convert on the PipeWire route instead of being refused. Both
  routes run such a band at the plugin's limit with less makeup, which keeps
  loud content at the tuning's level; not listened to. The corpus has them only
  from ASUS all-in-ones. (why in `docs/research/adaptive-processing.md`)

## v2026.10 — Driver Downloads as Input and Surface Tuning

The converters take a laptop's driver download in place of the tuning XML.
Microsoft Surface speakers get Microsoft's own tuning on top of Dolby's.
Fixes widen where the scripts run (RHEL 9, Fedora's PipeWire, openSUSE Leap,
Ubuntu 24.04) and sharpen `--doctor`'s EasyEffects checks.

### Added

- `dolby_to_easyeffects.py` and `dolby_to_pipewire.py` take your laptop's
  audio driver download (`.exe`, `.msi` or `.zip`) in place of the tuning
  XML, and unpack its tuning files into the checkout's `driver-cache/`.
- **[AUDIBLE]** Surface speakers now also get the tuning Microsoft ships
  beside Dolby's file in its driver, the Surface APO, by default. Heard as
  much better on one device; not compared with Windows.
  `--disable vendor-apo` leaves it out
  ([#113](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/113)).
- Mark additional tested devices: ThinkPad X13 Gen 2 Intel (20WK)
  ([#105](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/105)),
  ThinkPad X13 Yoga Gen 1 (20SX)
  ([#107](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/107)),
  Lenovo IdeaPad Slim 5 14ARP10 (83HT)
  ([#111](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/111)),
  ThinkPad Z13 Gen 1 (21D2)
  ([#115](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/115)),
  ASUS Zenbook Pro 16X OLED UX7602BZ
  ([#117](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/117)),
  Microsoft Surface Laptop 4
  ([#118](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/118)),
  Motorola Moto Book 60 14IRH10R (83J7)
  ([#121](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/121)),
  Microsoft Surface Pro 9
  ([#113](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/113)),
  Lenovo IdeaPad Slim 3 16ARP10 (83K8)
  ([#124](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/124)),
  ThinkPad X13 Gen 3 (21BQ)
  ([#127](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/127)),
  Microsoft Surface Laptop 5
  ([#128](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/128)).

### Fixed

- The PipeWire route now catches a PipeWire that can't load LV2 plugins, such
  as Fedora without `pipewire-module-filter-chain-lv2`. The converter refuses
  to write the conf, and `--doctor` and the post-restart check say so, naming
  the package where one exists. `--no-validate` skips it
  ([#123](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/123)).
- The scripts run on Python 3.9, the `python3` of RHEL, Rocky and Alma 9.
  Three modules failed to import there.
- `--doctor` warns when EasyEffects plays the Dolby speaker tuning on another
  output, such as Bluetooth headphones, and says where EasyEffects' Fallback
  Preset setting is. It used to report that preset as fine.
- `--doctor`'s "Background service" check no longer warns when the
  compositor's config or an autostart entry launches EasyEffects instead of
  its own toggle, and reports unknown when it can't tell. Hyprland, sway and
  similar compositors run the toggle only through a helper such as uwsm, so
  there it gives the line to add to the compositor's startup
  ([#117](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/117)).
- A missing numpy or SciPy gets advice that can work: run with
  `/usr/bin/python3` when it has them but another `python3`, such as
  Homebrew's, comes first on `PATH`, or use a virtualenv where your
  distribution doesn't package them, as openSUSE Leap 16.0 doesn't package
  SciPy
  ([#111](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/111)).
- The `--help` colour tip leaves out a package your distribution doesn't
  carry, such as `python3-rich-argparse` on Ubuntu 24.04, so its command no
  longer fails. The README's install list says which packages to leave out
  where
  ([#111](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/111)).

## v2026.09 — Sharper Diagnosis and Fixes for Uncommon Setups

Deeper checks in the run and `--doctor` — PipeWire's clock and dropouts,
graphs above 48 kHz, speakers the kernel leaves without volume control —
plus fixes for Flatpak, custom XDG paths and non-English systems, and a way
to fetch a Lenovo tuning XML without Windows.

### Added

- A run and `--doctor` warn when your PipeWire graph runs above 48 kHz,
  which makes EasyEffects play the preset louder than intended, and offer a
  session-only test; the filter-chain path isn't affected.
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84);
  measurements in `docs/design-notes.md`)
- A run warns when your kernel lacks an upstream speaker-routing fix for
  your model, leaving a speaker past its volume control, and gives the
  modprobe fix where the kernel accepts one. (why in `docs/design-notes.md`)
- A run and `--doctor` warn when nothing on the machine gives a speaker a
  volume control and no kernel fix lists your model, and say what to check.
  ([#95](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/95))
- The hidden-speaker-pin and speaker-routing warnings link the upstream
  kernel commit behind them.
- `--speaker-info` shows each speaker pin's signal source and the speaker
  codec's firmware defaults.
- Both `--doctor`s print a new `PipeWire` section — versions, output sink,
  clock and dropouts, what a crackling report needs.
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84))
- New `tools/fetch_driver/get_lenovo_dax_xml.py` gets a Lenovo laptop's
  tuning XML without Windows, from Lenovo's own driver package, checksum
  verified. Thanks to @bganne
  ([#81](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/81)).
- `--doctor` warns when your EasyEffects presets came from another version
  of this tool; re-run the script to update them.
- Mark additional tested devices: Framework Laptop 13 Pro (Intel Core Ultra
  Series 3)
  ([#73](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/73)),
  Lenovo Yoga Slim 7 14ARE05
  ([#44](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/44)),
  Lenovo ThinkBook 16p G5 IRX (21N5)
  ([#76](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/76)),
  ThinkPad X1 Yoga Gen 6
  ([#78](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/78)),
  ThinkPad T14 Gen 2 AMD (20XL)
  ([#80](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/80)),
  Lenovo Yoga Pro 7 14IMH9 (83E2)
  ([#83](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/83)),
  ThinkPad T14 Gen 1 (20S1)
  ([#86](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/86)),
  ThinkPad T14s Gen 3 (21BS)
  ([#88](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/88)),
  Lenovo Yoga Slim 7 Pro 14ACH5 (82MS)
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84)),
  Lenovo XiaoXinPro-13ARE 2020 (82DM)
  ([#91](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/91)),
  Lenovo Legion Y7000 2020 (82AV)
  ([#93](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/93)),
  ThinkPad X1 Carbon Gen 11 (21HN)
  ([#95](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/95)),
  ThinkPad X13 Yoga Gen 4 (21F3)
  ([#97](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/97)),
  ThinkPad X1 Carbon Gen 10 (21CC)
  ([#99](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/99)),
  ThinkPad X13 Yoga Gen 2 (20W9)
  ([#101](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/101)),
  Lenovo IdeaPad 3 15ALC6 (82KU)
  ([#103](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/103)).

### Fixed

- On a Flatpak EasyEffects, presets now go to the folder EasyEffects 8
  reads, so a run takes effect without a restart and `--doctor` no longer
  reports no presets. Re-run the script.
  ([#93](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/93))
- On EasyEffects 8.2.9 and older, or when its version can't be read, a run
  hides the EasyEffects window before writing — its Convolver page can crash
  on the write. Audio keeps playing; reopen the window from your app menu.
  ([#95](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/95))
- A custom `XDG_DATA_HOME` or `XDG_CONFIG_HOME` is now honoured for presets,
  EasyEffects settings and the filter-chain conf. Re-run to rewrite them.
  (exceptions in `docs/design-notes.md`)
- `ee_to_pipewire.py --output` with a relative path no longer writes a conf
  PipeWire silently skips. Re-run the converter to fix one.
- On a non-English system, the EasyEffects version and package-manager check
  no longer come back unknown: the tools we query now run in English, your
  shell doesn't.
  ([#93](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/93))
- `--doctor` reads the EasyEffects version on a Flatpak-only machine instead
  of reporting it unknown.
  ([#93](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/93))
- `--doctor` now judges only presets this tool wrote, so another preset (a
  headphone one, say) is neither flagged as broken nor passed as the speaker
  preset.
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84))
- `--doctor` no longer warns about the `Nothing` bypass preset on a headset,
  HDMI or Bluetooth output, where `--autoload` selects it on purpose; it
  still warns when it is selected on the speakers.
- `--doctor` prints the `Output sink:` row even when it can't name the sink,
  and says why.
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84))
- The hidden-speaker-pin warning now covers the HP Envy x360 13-ar0xxx.
- `--speaker-info` no longer calls a speaker pin a tweeter when there is no
  woofer pin beside it.
  ([#84](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/84))

### Changed

- A run now loads the preset into a running EasyEffects — the one it is
  playing, or the starting one — so you hear it without picking it from the
  menu. `--no-reload` opts out.
- A regenerated speaker-correction impulse now takes effect when EasyEffects
  reloads the preset. Impulse files are named after their contents, and old
  ones are deleted once nothing uses them.
- An `ee_to_pipewire.py --no-copy-irs` conf no longer picks up a regenerated
  preset by itself: re-run the converter after regenerating, as the default
  copy always required. (why in `docs/design-notes.md`)
- Both `--doctor` reports name your output device, not just its PipeWire
  node id (Bluetooth devices get a fixed label).

### Docs

- On a device with an aggressive speaker-protection limiter,
  `--volmax-slot output-gain` restores the bass the default takes away — on
  par with Windows by ear and by measurement. The default stays
  `input-gain`, which another device needs to stay clean.
  ([#44](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/44);
  measurements in `docs/design-notes.md`)

## v2026.08 — Clearer Runs and a Standalone PipeWire Path

The run's output was reworked around what a first-time reader can act on —
every warning ends in a flag or a report ask, the closing block states the
differences from Windows, and `--doctor` reads EasyEffects' live state.
`dolby_to_pipewire.py` builds and activates the filter chain in one command
with no EasyEffects involved, and three opt-in flags — volume leveler,
virtual bass, level restore — add what the default preset leaves out.

### Added

- **[AUDIBLE]** (opt-in) New `--enable autogain` turns on the volume leveler
  for Windows-level loudness on HDA devices, where it ships bypassed; it
  stays opt-in because the gain ride can saturate quiet backgrounds. The
  preset carries the raised silence gate that fixes crackle after silence
  with the leveler on, so enabling it by hand is safe too; re-run to
  regenerate
  ([#25](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/25);
  measurements in `docs/design-notes.md`).
- **[AUDIBLE]** (opt-out) New `--disable autogain` flag switches the volume
  leveler off on SoundWire devices, where it runs by default — the escape
  hatch if loudness pumps between quiet and loud passages. Default presets are
  unchanged (README "Disabling and enabling filters").
- **[AUDIBLE]** (opt-in) New experimental `--enable level-restore` flag gives
  back the level the impulse response was normalised by, so a tuning whose
  loudest band outruns its loudness boost stops playing quieter than the
  preset switched off. It costs limiter headroom — loud speech distorted on
  the one device that has heard it — so it stays opt-in
  ([#50](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/50);
  captures in `docs/design-notes.md`).
- **[AUDIBLE]** (opt-in) New experimental `--enable virtual-bass` adds Dolby's
  missing virtual-bass stage — harmonics that suggest bass small speakers
  can't produce — to the PipeWire filter-chain on HDA tunings, from the
  XML's own fields (SoundWire tunings already ship a bass enhancer).
  EasyEffects can't express the parallel stage, so the flag changes nothing
  there; run `dolby_to_pipewire.py` to hear it
  ([#14](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/14);
  measurements in `docs/design-notes.md`).
- New `dolby_to_pipewire.py` turns the tuning XML into an active PipeWire
  filter-chain sink in one command, staging the preset in a throwaway
  directory — no EasyEffects files installed. `--variant` picks the Balanced
  (default) / Detailed / Warm voicing, or `all` for one sink per voicing (it
  and `--all-profiles` require `--target-sink ''`); `--no-activate` skips the
  PipeWire restart ([docs/ee-to-pipewire.md](docs/ee-to-pipewire.md)).
- New `--doctor` on both PipeWire scripts reports the state of an installed
  filter chain — chains stacked on one sink, a conf that didn't load, a
  missing impulse response, a target sink that no longer exists — with what
  to do about each and a block to paste into an issue
  ([docs/ee-to-pipewire.md](docs/ee-to-pipewire.md)).
- Warns when your firmware hides a speaker pin, so Linux never drives those
  speakers — the preset then shapes only what does play. Where the fixup has a
  model name the run prints the `hda_model=` procedure that forces it, and
  elsewhere it names the kernel that carries the fix; `--speaker-info` flags
  pins the kernel left unconfigured
  ([#53](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/53);
  mechanism, the manufacturer-spec cross-check and the quirk-table parse rules
  in `docs/design-notes.md`).
- `--doctor` now checks EasyEffects' global bypass, the first thing to suspect
  behind "I hear no difference" and previously something only you could check
  by hand. Bypass on is a failure — nothing generated here reaches your
  speakers — and the closing block stops asking you to verify it once it has
  read it.
- On the PipeWire path, `--doctor` now reports which output is selected — the
  filter chain, a virtual-sink chain nothing plays through, or a remembered
  choice pointing at a chain that is gone — and any level no sound-settings
  slider shows: a chain turned down on its own volume control, or the sink a
  selected chain feeds
  ([#63](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/63);
  measurements in `docs/design-notes.md`).
- Running any of the three commands as root now stops with an explanation
  instead of writing a preset into root's home, where your session never looks
  — or into yours owned by root, where your next run can no longer replace it.
  `ALLOW_ROOT=1` runs it anyway, for a desktop session that really is root's.
- A run now warns when the tuning's largest correction boost lands on a
  band the speaker-protection limiter leaves unlimited, so that boost and
  the volmax gain reach the final limiter unprotected. Suggests
  `--disable volmax` if bass or loud content distorts; presets are unchanged
  ([#46](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/46)).
- A run now says when the tuning names a different profile than the one
  built: a few XMLs declare the profile the device ships on under Windows,
  and the script always builds the endpoint's first. Rebuild with
  `--profile <name>` to match Windows; presets are otherwise unchanged
  ([#46](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/46)).
- The PipeWire converter now warns when the chain it writes would process your
  audio in series with something else on the same speakers — a running
  EasyEffects, or a second chain aimed at the same sink, the state a second
  voicing or profile leaves you in — and prints the way back
  ([docs/ee-to-pipewire.md](docs/ee-to-pipewire.md) "Not alongside
  EasyEffects").
- The per-preset frequency tables and raw parameter arrays now hide behind
  a new `--verbose`/`-v` flag; a normal run keeps one summary line per
  stage (deepest cuts, band counts, thresholds) and one correction-check
  verdict covering all the presets built. Include a `-v` log when reporting
  a sound problem — the issue form asks for it.
- All three scripts now tab-complete in bash and zsh — flag names, the
  `--disable` / `--enable` / `--variant` value lists, paths, and your live
  PipeWire sink names, where the script has them — via the optional
  `argcomplete` package. Add one `eval` line to your shell rc to enable it
  (README "Shell tab-completion"); without the package the scripts are
  unchanged.
- `--speaker-info` now recognises three more smart-amplifier families — Awinic
  AW88399 on Lenovo Legion, Qualcomm WSA on Snapdragon laptops, and TI TAC5XX2
  — so a loaded amp driver is named, and for Awinic and TAC5XX2 a missing
  firmware blob shows up as evidence, instead of no amplifier at all
  (`docs/design-notes.md` "What counts as a smart amp").
- Mark additional tested devices: ThinkPad T14 Gen 7 Intel
  ([#42](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/42)),
  ThinkPad T14 Gen 1 AMD
  ([#45](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/45)),
  ThinkPad T14 Gen 7 AMD
  ([#48](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/48)),
  Lenovo Yoga Pro 7 14ASP9
  ([#51](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/51)),
  Lenovo Yoga 7 16IAH7
  ([#53](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/53)),
  ThinkPad T14 Gen 2 Intel
  ([#55](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/55)),
  ThinkPad T14s Gen 2 AMD
  ([#57](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/57)),
  Lenovo Yoga Slim 7 14ILL10
  ([#59](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/59)),
  ThinkPad L14 Gen 6 AMD
  ([#61](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/61)),
  ThinkPad X1 Carbon Gen 9
  ([#63](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/63)),
  and Lenovo Legion Y540-15IRH
  ([#70](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/70)).

### Changed

- **[AUDIBLE]** Peaks on loud content are caught earlier on tunings that left
  part of the range unprotected, instead of landing on the final limiter.
  Below peak levels the measured difference is negligible; the engaged path is
  neither captured nor heard by ear yet. `--disable coupled-bands` restores the
  old behaviour — re-run to regenerate
  ([#44](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/44);
  why in `docs/design-notes.md`).
- The end of a run now confirms success and states its differences from
  Windows: whether the volume leveler ships off (where it does), and which
  sound mode was built. It then separates fixes you can apply from the
  project's one-line asks, and the warnings that used to print mid-run are no
  longer buried under the per-band tables.
- On the PipeWire path, a smart-filter chain now calls itself
  `<preset> (speaker filter)` in sound settings, and the run says to leave your
  speakers selected — the chain is inserted into them automatically, and
  picking it instead stacks a second volume control in front. A
  `--target-sink ''` run says the opposite; re-run to regenerate
  ([#63](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/63)).
- `--doctor` now ends on what to do about a problem instead of the hardware
  dump, so the checks, verdict and fix commands survive a short terminal. It
  prints those fix commands — the speaker-pin `hda_model=` procedure, the
  smart-amp `amixer` line — rather than pointing at them, and the PipeWire
  side gained the report link
  ([#53](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/53)).
- `--dry-run` no longer prints the generated conf to stdout — on
  `ee_to_pipewire.py` it reports where the conf and impulse response would be
  written, and nothing else, while `dolby_to_pipewire.py` prints its full
  generation report first. To get a conf without installing it, pass
  `ee_to_pipewire.py --output PATH` (or `dolby_to_pipewire.py --output-dir DIR
  --no-activate`).
- `ee_to_pipewire.py` and `dolby_to_pipewire.py` now print everything you read
  on stdout instead of stderr, matching `dolby_to_easyeffects.py`: a run pipes
  into a file or a pager whole, and `2>/dev/null` no longer hides it.
- `--version`, `--help`, `--list`, `--doctor`, `--speaker-info` and a mistyped
  flag now come back without the start-up pause on `dolby_to_easyeffects.py`
  and `dolby_to_pipewire.py`: the DSP libraries that dominate start-up are
  loaded only once a run reaches the conversion itself. Shell tab-completion
  was already exempt and stays so.
- The rest of the terminal output was reworked against first-time-reader
  reviews: every stage carries a plain-language gloss, every warning ends in
  a symptom-matched flag or a concrete report ask, the smart-amp section no
  longer ends on steps you can't take, the voicing-strength line leads with
  whether Windows applies any, and `--help` groups its options by task.

### Fixed

- **[AUDIBLE]** The speaker-correction curve is no longer applied on profiles
  whose tuning switches the audio optimizer off — `audio-optimizer-enable` was
  never read. Affects the `off` profile and a few devices' `music` profile,
  unchanged everywhere else and not yet heard on affected hardware; re-run to
  regenerate ([docs/cross-device-findings.md](docs/cross-device-findings.md)
  "Curves shipped with the optimizer switched off").
- On the EasyEffects path, `--doctor` no longer reports a preset, output sink
  or bypass state hours out of date: it now asks the running EasyEffects and
  PipeWire rather than a config file EasyEffects rewrites on quit and on an
  autosave timer. It could name the silent bypass preset, or a disconnected
  Bluetooth headset, while a Dolby preset played.
- `--doctor`'s verdict no longer contradicts its report: a warning, or a check
  that couldn't run, now cancels the all-clear (a speaker-muting firmware
  gate used to sit under it), a failing run still ends on a verdict, and it
  names the `[WARN]` lines it prints. The closing block also stops asking you
  to confirm an output sink it can see is selected.
- A conf naming an LV2 plugin your system can't load is no longer written: it
  names the package to install and stops (without `lv2info` to check, it says
  so). A chain that still fails to load no longer stops PipeWire from starting
  — the conf marks its module `nofail`, so a missing plugin costs you the
  chain, not all your audio
  ([#71](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/71)).
- Every message about a missing dependency now prints the install command for
  your distribution — the Python packages, `lv2info`, the PipeWire
  command-line tools and `amixer` join the LV2 plugins — and the EasyEffects 7
  upgrade hint offers your distribution's own package where it ships
  EasyEffects 8, the Flathub Flatpak otherwise. Alpine, Gentoo and NixOS join
  the four families already covered.
- `ee_to_pipewire.py` and `dolby_to_pipewire.py` no longer refuse to write your
  conf when the schema self-check can't read `lv2info`'s output, or when
  `lv2info` never answers for one plugin. A limit the check cannot use is left
  unchecked and reported, naming the plugin — it neither ends the run nor
  passes in silence ([docs/ee-to-pipewire.md](docs/ee-to-pipewire.md)).
- `ee_to_pipewire.py` finds the impulse response on a Flatpak EasyEffects.
  Its `--irs-dir` default was hardcoded to the native path while the
  generator's defaults follow whichever install you have, so the manual
  two-step looked for the file in a directory that never had it. Only the
  two-step was affected — `dolby_to_pipewire.py` passes the directory itself.
- The smart-amp firmware-gate fix command printed at the end of a run now
  works on current kernels: it spells the control's `iface` out instead of
  letting a bare `name=` lookup guess it wrong. The firmware self-check also
  finds compressed `.bin.zst` blobs now, and the hint says what it means if
  toggling the gate changes nothing
  ([#39](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/39)).
- Running the script from a session with no display (ssh, tmux) no longer
  claims EasyEffects isn't installed. `easyeffects --version` needs a
  display to answer, and any failure to answer was read as "not found";
  the script now says the version couldn't be checked and why
  ([#46](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/46)).
- A run that can't succeed now ends the same way on all three commands: one
  line saying what went wrong and what to do next, no Python traceback, no
  directories left behind in your EasyEffects tree, and a missing NumPy or
  SciPy names the one to install.
- A run blocked by a root-owned file an earlier `sudo` run left behind now
  names that file and the `chown` that takes it back, instead of ending on a
  bare permission error and a pointer to `--help`.
- The report-back link at the end of a run is clickable again. It is longer
  than a standard terminal is wide, and coloured output reflowed it mid-URL —
  as did the four "unusual XML field" notes, which carried their own copy of a
  link inside wrapped prose. There is now one link and nothing wraps it.
- A run's output now pastes into a public issue as-is: every path it reports
  renders your home as `~/…` (the undo and re-run commands keep the absolute
  path, since a shell expands neither inside quotes), and reports no longer
  print a connected Bluetooth device's address — the device is still named,
  just without it
  ([#63](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/63)).
- The PipeWire converter now writes the multiband compressor's
  compression-mode and boost settings explicitly instead of inheriting
  plugin defaults (same output today, but no longer tied to
  installed-plugin defaults staying put), and warns on preset content it
  can't translate instead of dropping it silently. Re-run
  `ee_to_pipewire.py` to regenerate (`docs/ee-to-pipewire.md`).
- A copy downloaded as a zip or tarball reports its version instead of
  `unknown`, so `--version`, `--doctor`, and the stamp on every preset and
  `.conf` say which build produced them in a device report. Git now writes the
  version into the archive as it builds it. Applies to releases from this one
  on.

### Docs

- A second device's Dolby-on/off measurements confirm the converter's
  speaker-correction curve on the simplified tuning-file variant — the
  measured Windows response matches the generated filter, so remaining
  Windows-vs-Linux differences there come from Dolby's adaptive loudness
  processing (the opt-in `--enable autogain` covers the largest part)
  ([#44](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/44);
  measurements in `docs/design-notes.md`).
- Documented two independent crackle sources on the PipeWire filter-chain
  path: session quanta below the validated size are an untested regime, with
  a step to isolate them, and the ROG Xbox Ally X has kernel-side
  playback-dropout history whose amp-calibration handling differs by kernel
  lineage — rule the kernel out first
  ([#39](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/39);
  details in `docs/ee-to-pipewire.md`).

## v2026.07 — Matching the Right Tuning to the Device

Fixes device matching where two tunings shared a codec-subsystem id, on
dual-controller AMD laptops, and on Cirrus SoundWire machines, and adds
`--best-guess` for hardware that matches nothing exactly. SoundWire presets
are quieter with two legacy boosts removed, and `--speaker-info` gains an
amplifier-status section.

### Fixed

- **[AUDIBLE]** Auto-detection no longer picks another codec's tuning when two
  tunings share one codec-subsystem id (Lenovo reuses them across Realtek
  codecs), which made affected devices sound clearly wrong; the codec device id
  now disambiguates. Re-run the script to regenerate if yours matched wrongly
  ([#33](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/33)).
- `--speaker-info` (and XML matching on PCI-keyed filenames) now reports the
  analog audio controller's PCI subsystem instead of the GPU HDMI function's,
  which hid the machine SKU id on dual-controller AMD laptops
  ([#33](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/33)).
- `--speaker-info` no longer doubles the SoundWire amplifier count in the
  speaker-layout estimate; each enumerated amp is counted once, with its
  channel count probed from the hardware
  ([#27](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/27)).
- Auto-detection now finds the Dolby tuning on Cirrus cs35l56 SoundWire laptops
  (e.g. Samsung Galaxy Book6), which the old part-id match missed. No change for
  already-matched devices; re-run with `--autoload`
  ([#26](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/26);
  why in `docs/cross-device-findings.md`).

### Changed

- **[AUDIBLE]** SoundWire presets are quieter and less mid-forward: two legacy
  hardcoded boosts are removed, as both compensated an IEQ over-application
  bug fixed in v2026.05. Re-run the script to regenerate; not yet heard
  on-device (SoundWire hardware pending,
  [#29](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/29);
  full why in docs/design-notes.md, unvalidated-scaling entries 1/3).

### Added

- The generation report now warns when the tuning's regulator never engages
  yet carries the volmax loudness boost, since the boost then hits the final
  limiter untamed and can squash loud content; the warning points at
  `--disable volmax`
  ([#27](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/27)).
- Old-kernel hint: when the running kernel series is more than 18 months old,
  the end of a run, `--doctor`, and `--speaker-info` now say so and suggest a
  newer kernel (distro backports / HWE) — speaker-amp fixes land kernel-side,
  and one report's bad sound was fixed entirely by a kernel upgrade
  ([#33](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/33)).
- `--speaker-info` now reports an amplifier-status section — per-amp driver
  bind, a probed channel count, and firmware / kernel-log evidence for both
  HDA and SoundWire smart amps — to help diagnose silent or degraded speakers.
  Known firmware-missing log signatures are flagged; otherwise it points you
  at the log to read yourself
  ([#27](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/27)).
- `--best-guess`: when auto-detection finds no exact hardware match, fall back
  to the only internal-speaker tuning whose manufacturer is present (or list the
  candidates to pass one as the XML path), so a laptop on an unmapped filename
  convention can still generate a preset instead of erroring
  ([#26](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/26)).
- Mark additional tested devices: ThinkPad E14 Gen 2 AMD
  ([#25](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/25)),
  Lenovo Yoga Pro 7 14APH8
  ([#30](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/30)),
  ASUS TUF Gaming A15
  ([#34](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/34)),
  Lenovo IdeaPad Pro 5 14IMH9
  ([#36](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/36)),
  Lenovo IdeaPad Pro 5 14APH8
  ([#33](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/33)).

### Docs

- Field outcome: on the Samsung Galaxy Book6 Ultra, installing the machine's
  Cirrus speaker firmware (extracted from the Windows driver by the reporter)
  fixed the speakers outright, and the generated preset then added no audible
  benefit — that device's voicing lives in the amplifier firmware, not in the
  Dolby host tuning. README now routes the thin-and-quiet-speakers symptom to
  `--speaker-info` and the reporter's extraction write-up
  ([#27](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/27);
  full analysis in `docs/cross-device-findings.md`).
- Research: the loud-bass dynamics gap vs Dolby (generated presets compressing
  loud bass less than DAX) is re-attributed to gain staging, not regulator
  timing. The v2026.06 `--volmax-slot input-gain` default narrows but does not
  close the gap on re-measurement, leaving the band-limiter realization as the
  open lever
  ([#23](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/23);
  evidence in `docs/design-notes.md`).

## v2026.06 — Voicing Corrections and Self-Diagnosis

Two corrections to how a preset is voiced: the loudness boost now runs
through the per-band regulator, and the artificial stereo widening is gone.
Adds `--doctor` for "it loads but sounds like nothing", autoload fixes for
cards it silently missed, and support for simplified-schema tunings.

### Changed

- **[AUDIBLE]** Cleaner low end on loud, bass-heavy content with `volmax`. The
  `volmax-boost` loudness gain now runs *through* the per-band regulator by
  default, so it tames the boosted bass before the final limiter instead of
  distorting it. `--volmax-slot output-gain` restores the old placement. Re-run
  to regenerate
  ([#23](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/23);
  measurements and why in `docs/design-notes.md`).
- **[AUDIBLE]** Stereo image is no longer artificially widened. On
  `dynamic`/`movie` profiles the converter used to push the sides wider (a
  widener mapped from Dolby's `surround-boost`), sometimes hollowing the image;
  a Windows DAX capture showed Dolby does no widening on 2-channel content, so
  the mapping and the defunct `--disable stereo` flag were removed. Re-run to
  regenerate (detail in `docs/design-notes.md`).
- A failed hardware auto-detection now prints a plain `Error: …` pointing at
  `--help`, instead of dumping argparse's full usage banner — which made an
  environment problem (no tuning found) look like a mistyped command. Genuine
  flag mistakes still show usage.

### Added

- **Volume leveler now reproduced in the PipeWire `filter-chain`.** A
  non-bypassed SoundWire `autogain`, previously dropped with a "no LV2
  equivalent" warning, is now emitted as an LSP loudness AGC, so
  `ee_to_pipewire.py` covers every stage of the EE chain. Zero added latency,
  validated EE-vs-PW on-device (details in `docs/design-notes.md`).
- `--doctor` (alias `--diagnose`) — self-diagnostic for "it loads but sounds
  like nothing" reports: checks the EasyEffects version, install, impulse-file
  integrity, the selected preset, and background-service setup, then prints a
  pasteable PASS/WARN/FAIL report. Normal runs also warn when the detected EE
  install can't use the presets (e.g. EE 7 bypasses the v8 convolver).
  ([#22](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/22))
- Simplified-schema DAX3 XMLs are now supported (some Lenovo drivers, e.g. the
  ThinkPad X1 Carbon Gen 8, were previously rejected). The converter maps their
  single speaker correction to the left/right channels and emits a convolver +
  regulator preset, warning that MBC and PEQ are absent in this variant.
  ([#22](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/22))
- Warns when a smart-amp firmware gate is muting the woofers. Some laptops
  (e.g. the Lenovo Yoga Pro 9i) keep the woofers muted until the ALSA control
  `Speaker Force Firmware Load` is enabled, so `--speaker-info` and the
  end-of-run summary now detect the gate and print copy-paste fixes.
  ([#17](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/17))
- Auto-discovery now matches Apple Boot Camp tuning XMLs (Intel-Mac DAX3
  tunings key on a device-first PCI subsystem, the opposite byte order from an
  HDA codec). Tentative — unverified on real T2-Mac Linux hardware.
  ([#21](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/21))
- `--autoload-sink NODE_NAME` (repeatable) — bind autoload to an explicit
  PipeWire sink, bypassing speaker detection. Mirrors `ee_to_pipewire.py`'s
  `--target-sink`.
- Mark additional tested devices: ASUS Zenbook 14 UX3405CA
  ([#19](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/19)),
  Lenovo IdeaPad Pro 5 14AHP9
  ([#18](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/18)),
  and ThinkPad X13 Gen 6 Intel
  ([#23](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/23)).
- Measurement tooling for the unvalidated-scaling capture campaign (no change to
  generated presets): new loud/speech stimuli, a stereo widening readout, and an
  absolute-level comparison mode (`compare_ee_vs_dax.py --absolute`).
- A "Which should I use?" guide in the README weighing EasyEffects against the
  PipeWire `filter-chain` (richer live control vs lower CPU/RAM, both
  zero-added-latency), plus `tools/measure_perf/` to reproduce the figures on
  your own hardware. Numbers + method: `tools/measure_perf/README.md`.
- Colored terminal output for `ee_to_pipewire.py`, matching the main script
  (`--no-color` to disable); `--dry-run` now also reports where the conf and
  IRS would be written.

### Fixed

- Autoload now works on cards whose output *route* differs from their *profile*.
  EasyEffects keys entries on the route but the script wrote the profile, so on
  such cards the Dolby correction was silently never applied; the filename now
  uses the route, and sinks with an unresolvable route are skipped with an
  explanation.
  ([#18](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/18))
- Autoload now finds internal speakers PipeWire doesn't tag `audio-speakers`
  (some laptops use a generic UCM2 profile, so the old strict filter matched
  nothing). It falls back to a relaxed tier of internal analog sinks, prompting
  when several match; `ee_to_pipewire.py`'s smart-filter target gets the same
  fallback.
  ([#18](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/18))
- A newer SoundWire device (Lenovo IdeaPad 5x 2-in-1) now gets its per-band
  regulator limiting; its thresholds lived in a sub-schema the parser didn't
  read, so the small speakers silently ran without their excursion guard. No
  other device's output changes; XML-derived but not yet verified on the
  hardware — if you have this device, re-run the script. (Detail in
  `docs/cross-device-findings.md`.)
- Hardened the SoundWire convolver's pre-chain gain: now capped at +12 dB with a
  warning if a correction curve would exceed it. No real device reaches the cap
  (presets are unchanged) — the failure mode is now a loud warning instead of
  silent clipping.

### Docs

- README restructured into a user-first guide (quick-start-led, collapsible
  reference sections, a pipeline diagram, EasyEffects screenshots). The deep
  DSP/XML internals moved to a new [`docs/reference.md`](docs/reference.md), and
  `docs/design-notes.md` is now explicitly the research log. No change to
  generated output.

## v2026.05 — Treble Restored and a PipeWire Path

Reads the speaker voicing as the percentage it is, so presets stop rolling
the highs off far harder than Dolby intends. Adds `ee_to_pipewire.py` for
running a generated preset as a PipeWire filter chain instead, `--version`
with a provenance stamp, and this changelog.

### Changed

- **[AUDIBLE]** Brought back the treble. The speaker voicing was being
  applied about 10× too strongly, rolling the highs off far harder than
  Dolby intends — up to ~28 dB too quiet at the very top of the band — so
  presets sounded dull and dark, missing high-frequency detail and "air."
  Reading `ieq-amount` as a percentage (its true meaning) restores the
  bright, detailed top end, now within ~1.5 dB of the Dolby reference.
  Validated by on-device measurement on a ThinkPad X1 Yoga Gen 7 and
  corroborated on a second laptop. Re-run the script to regenerate your
  preset.
  ([#13](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/13))

### Added

- `CHANGELOG.md` and a GitHub Releases workflow so notable (especially
  audible) changes are easy to follow; **Watch → Releases** to subscribe.
- `--version` flag on both scripts, and a provenance stamp on every
  generated file (a `_generator` field in the preset JSON, a `# version:`
  line in the PipeWire conf) recording the `git describe` version that
  produced it.
- `ee_to_pipewire.py` companion converter: turns a generated EasyEffects
  preset into a PipeWire `filter-chain` `.conf` (LSP + Calf backed) for
  users who'd rather not run EasyEffects. Attaches as a WirePlumber 0.5+
  smart filter, self-contained conf layout, with a `tools/measure_pw/`
  equivalence harness.
- Recognise Lenovo IdeaPad text-vendor `SUBSYS` values (e.g. `IDEA4002`)
  during device discovery.
- Mark the Lenovo Yoga Pro 9 14IRP8 (83BU, Realtek ALC287 17AA:38BE) as a
  supported device. ([#17](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/17))

### Fixed

- Fix HDA codec unpacking in the autodetection error path. Thanks to
  @kishore-1404
  ([#16](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/16)).

### Docs

- VBE-on-HDA investigation: corpus settles the schema, and cascading LSP
  filters + a Saturator can escape the Virtual Bass Enhancement ceiling
  (wet-only / harmonic-structure). Confirmed the construction/gain tweaks
  remain negligible after the IEQ fix.
  ([#14](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/14),
  [#13](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/13))

## v2026.04.3 — Filter Slopes and the Measurement Harness

Corrects high-pass and low-pass filters that were built twice as steep as
the tuning specifies, and adds the tooling that checks such work: DAX
capture on Windows, EasyEffects capture on Linux, their comparison, and a
pytest suite in CI.

### Changed

- **[AUDIBLE]** Corrected the steepness of high-pass / low-pass filters,
  which were being built twice as steep as the Dolby tuning specifies.
  Affects only devices whose tuning includes HP/LP filters; this is a
  numerical correctness fix — the change in roll-off was not separately
  listening-tested, so regenerate and trust your ears.
- Round multiband-compressor and regulator band parameters to 4 decimals
  (negligible numerically).

### Added

- `tools/measure_dax/` (capture DAX3's response on Windows) and
  `tools/measure_ee/` (capture the live EasyEffects response on Linux),
  plus an EE-on-Linux vs DAX-on-Windows comparison harness.
- pytest suite covering the converter with no proprietary inputs, run in
  GitHub Actions CI.
- Warn when the XML carries unmodeled DSP blocks (DSO, advanced
  virtualizer) or watching-only fields.
- Record the ThinkPad T14s Gen 6 AMD subsystem ID in the tested-devices
  table.

### Docs

- Empirical DAX3 comparison findings and hypothesis testing (rejected the
  "DAX inverts the audio-optimizer" hypothesis; the residual signature is
  structural across profiles); documented the deterministic-from-XML
  constraint in `CLAUDE.md`.
  ([#11](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/11),
  [#12](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/12))

## v2026.04.2 — Loudness Makeup and Wider Tuning Coverage

Applies Dolby's loudness makeup, so a preset no longer plays quieter than
the same laptop under Dolby on Windows, and covers tunings with other band
counts or with high-shelf and low-pass filters. Adds `--dry-run`, coloured
output, and autoprobing of the Dolby source.

### Changed

- **[AUDIBLE]** Louder, closer to Windows. Applies Dolby's loudness
  makeup (`volmax-boost`, typically +6 dB) so the preset no longer sounds
  quieter than the same laptop under Dolby on Windows. If it ends up too
  loud, or the limiter pumps on already-loud tracks, rebuild with
  `--disable volmax`.
- **[AUDIBLE]** Devices whose Dolby tuning uses 1, 3, or 4 dynamics bands
  now get the right number of compression bands instead of being forced to
  2. Most laptops ship 2-band tunings and are unaffected; this changes the
  output only on devices with a different band count (not separately
  listening-tested).
- **[AUDIBLE]** Support high-shelf (type 3) and low-pass (type 6/8) PEQ
  filters for the few devices whose tuning includes them (some Lenovo
  AIO / ALC274 SKUs) — high-shelf affecting high-frequency
  brightness/sibilance, low-pass how rolled-off the highs are.
  **Experimental:** reproduced numerically from the Dolby tuning but not
  yet audibly validated — feedback welcome.

### Added

- Coloured script and `--help` output via optional `rich` /
  `rich-argparse`, richer per-profile headers, and per-profile `--disable`
  hints.
- `--dry-run` to skip writing presets, IRs, and autoload configs.
- Autoprobe a Dolby source when both `--windows` and the XML path are
  omitted; detect extracted drivers by XML content; accept a `C:` drive
  mount in `--windows`.
- Configure EasyEffects' global fallback preset alongside `--autoload`;
  detect Flatpak EasyEffects even before its first launch.

### Fixed

- Reject simplified-schema XMLs with a clear error instead of crashing,
  filter out Fusion mic-AEC XMLs, and improve endpoint error messages.
- Sanitise the XML profile type before using it in output paths.

### Docs

- Expand the cross-device findings to a 1050-XML cohort.

## v2026.04.1 — SoundWire Speakers and Hardware Reporting

First support for SoundWire laptop speakers — presets designed around their
small full-range drivers, and auto-detection of those codecs. Adds
`--speaker-info` for the audio hardware found, and finds a Flatpak
EasyEffects install.

### Added

- **[AUDIBLE]** Better presets for SoundWire laptop speakers (small
  full-range drivers on newer Intel platforms), plus auto-detection of
  those codecs. Aims to restore the brightness these speakers lose after
  the FIR is normalised, add a psychoacoustic bass enhancer so small
  drivers produce more *perceived* bass, and lift presence/clarity for
  dialog. Designed from the speaker characteristics rather than
  listening-validated on a specific device — feedback from SoundWire
  laptop owners welcome. Thanks to @tombreit
  ([#7](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/7)).
- `--speaker-info` to report detected audio hardware and speaker layout.
  Thanks to @tombreit
  ([#7](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/7)).
- Auto-detect Flatpak EasyEffects and write presets to the correct paths.

### Docs

- Tested-devices table, `innoextract` extraction recipe, consolidated
  research under `docs/`, `CLAUDE.md`, and a README restructure that
  front-loads user-facing docs. PR #7 review feedback (ThinkPad X1 Carbon
  Gen 13). ([PR #7](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/7))
  The `innoextract` recipe: thanks to @tombreit
  ([#8](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/pull/8)).

## v2026.02 — First Release

First release of the converter: turns a Dolby DAX3 tuning XML into
EasyEffects 8.x presets — convolver, speaker PEQ, dynamics and a safety
limiter — with endpoint and profile selection, `--all-profiles` and optional
autoload.

### Added

- Convert a Dolby DAX3 tuning XML into EasyEffects 8.x output presets:
  minimum-phase FIR convolver (IEQ target + audio-optimizer speaker
  correction), speaker PEQ (bell, shelf, and high-pass filters), dialog
  enhancer, stereo widening, autogain
  (volume leveler), multiband compressor, per-band regulator, and a
  brickwall safety limiter.
- Endpoint/profile selection, `--all-profiles`, `--autoload`, `--windows`
  auto-discovery, and positional XML path. MIT licensed; DAX3 conversion
  findings documented.

### Notable behaviour baked into this first release

- Autogain is **bypassed by default** — without Dolby's Media Intelligence
  steering it distorts on quiet→loud transitions.
- The convolver's internal autogain is disabled (it would otherwise add a
  ~+50 dB boost), the dynamics processors are downward-only, and limiter
  enum parameters are emitted as string labels (not integer indices).
