# PipeWire filter-chain: `dolby_to_pipewire.py`

[README](../README.md) · [All docs](README.md)

`dolby_to_pipewire.py` runs your laptop's Dolby speaker tuning as a
self-contained PipeWire filter-chain `.conf`, instead of as an EasyEffects
preset. It needs no GUI, uses less CPU, runs set-and-forget, and works whether
or not EasyEffects is installed.
[`docs/ee-to-pipewire.md`](ee-to-pipewire.md) has the design notes and
equivalence measurements.

<a id="quick-start-pipewire"></a>

## What the run does

The README's [Quick start](../README.md#quick-start) gets the code, its
dependencies and your tuning, then runs this script under
[Without EasyEffects](../README.md#without-easyeffects). This route also needs
the LSP and Calf plugins:
[Plugin dependencies and validation](#plugin-dependencies-and-validation) has
the commands.

```bash
python3 dolby_to_pipewire.py         # add --no-activate to restart PipeWire yourself
```

It drives the preset generator and the `ee_to_pipewire.py` converter. It
generates the EasyEffects preset in a throwaway temporary directory, so nothing
is installed under `~/.local/share/easyeffects`. It converts the preset to a
conf and copies the matching `.irs` beside it. Then it restarts PipeWire and
verifies the sink.

The default converts the **Balanced** voicing, which is Dolby's default.
`--variant detailed` and `--variant warm` pick the others.
`--variant all --target-sink ''` creates one sink per variant, so you can A/B
them from sound settings. Smart-filter routing has to be off for that. Otherwise
PipeWire runs the three in series instead of offering a choice. Expect a subtle
difference. The three voicings sit at most about 1 dB apart, in a broad tilt
through the mids and treble, so an A/B that isn't gapless may not show it. The
voicing curves are Dolby-global, and the device-specific correction applies
under every one: [details](cross-device-findings.md). Every chain loaded can
cost CPU even when it isn't the output you picked, and enough of them can get
PipeWire killed, cutting audio for a moment. If that happens, delete the ones
you don't use ([why](ee-to-pipewire.md#several-virtual-sink-chains-at-once)). A
[Sonitude tuning](sonitude.md) has no voicings, so the run refuses `--variant`
on one.

The conf lands in `~/.config/pipewire/pipewire.conf.d/`, or under
`$XDG_CONFIG_HOME` instead if you've set it. It attaches transparently to your
internal-speaker sink. Apps keep targeting the speaker, while HDMI, Bluetooth
and USB outputs bypass it automatically. The conf is stereo only. It covers the
convolver, PEQ, dialog, multiband compressor, regulator and limiter, plus
`bass_enhancer`, and `stereo_tools` from a hand-edited or legacy preset. An
active `autogain` volume leveler is translated too. Only 4-channel upmix isn't.
See [Limitations](ee-to-pipewire.md#limitations--known-gaps).

- **Already run EasyEffects?** Before activating, quit it and stop it starting
  again: turn off its Background Service and autostart, or remove its autoload.
  Otherwise both chains process the audio at once. Restarting PipeWire stops
  EasyEffects for the session anyway, along with whatever it was applying.
- **To check it's active later**, after a reboot for example, or if there's no
  sound or it doesn't sound right: `python3 dolby_to_pipewire.py --doctor`
  reports what's installed, what PipeWire is doing with it, and what to do
  about each problem it finds. A report with nothing to fix says
  `No blocking problems detected.`
- <a id="remove-the-filter"></a>**To remove the filter:** run
  `python3 dolby_to_pipewire.py --uninstall`. It lists every conf this tool
  installed in PipeWire's config folders, plus the `.irs` copied beside each. It
  asks before removing them, then restarts PipeWire. If you installed with
  `--pipewire-confd-dir` or the WirePlumber folder flags, pass the same flags
  again; it
  restarts nothing when that folder is one PipeWire doesn't read. Add
  `--dry-run` to see the list only, or `--no-activate` to skip the restart.
  Files of your own are kept. Removed files go to the Trash when `gio` is
  installed. To remove only one run's files where several are
  installed, run the two lines that run printed after "To undo".

## Which should I use?

The two paths sound the same:
[measurements](ee-to-pipewire.md#equivalence-to-the-ee-chain) show them
equivalent. Choose on everything else:

- **Features → EasyEffects.** A GUI to tweak and switch presets live. The
  `autogain` volume leveler isn't EE-only: the PW side
  [translates it too](ee-to-pipewire.md#plugin-coverage). Autogain runs by
  default on SoundWire devices. On HDA the generator leaves it bypassed unless
  you pass `--enable autogain`, because its loudness boost can audibly
  [saturate](research/adaptive-processing.md#why-autogain-is-bypassed-by-default)
  on quiet-background content.
- **Lightness / headless / set-and-forget → the PW conf.** No GUI, no extra
  daemon. Running `Dolby-Balanced` at 48 kHz on the X1 Yoga development device,
  the filter-chain costs **~11 % fewer CPU cycles** and **~3.5× less RAM** than
  running EasyEffects. RAM use is ~78 MB vs ~270 MB. The EasyEffects process is
  mostly Qt/GUI. Both are light in absolute terms. The DSP takes roughly a tenth
  of one CPU core, well under 1 % of a typical multi-core laptop. So the memory
  and feature differences usually matter more than the CPU one.
- **Latency → a wash.** Both add zero latency over the PipeWire quantum. The FIR
  is minimum-phase. Both ran xrun-free at 1024/48 kHz.

Those CPU/RAM figures are device-specific. Reproduce them on your own hardware
with [`tools/measure_perf/`](../tools/measure_perf). It uses a
frequency-invariant `perf`-cycle measurement, since laptop clocks don't hold
still.

## Manual two-step (keep the EasyEffects preset files, full flag surface)

The wrapper is a thin orchestrator over the two converters. Run them yourself to
keep the preset JSON and `.irs` under `~/.local/share/easyeffects`, or for flags
the wrapper doesn't expose: `--node-name`, `--no-copy-irs` and autoload.

```bash
# 1. Generate the preset JSON (no EasyEffects install required)
python3 dolby_to_easyeffects.py            # omit --autoload; that only wires EE

# 2. Convert it to a filter-chain conf (the matching .irs is copied beside it)
#    Step 1 prints where it wrote the preset — on a Flatpak EasyEffects that
#    is under ~/.var/app/com.github.wwmm.easyeffects/, not the path below.
python3 ee_to_pipewire.py ~/.local/share/easyeffects/output/Dolby-Balanced.json

# 3. Activate
systemctl --user restart pipewire pipewire-pulse

# 4. Confirm the chain loaded
python3 ee_to_pipewire.py --doctor
```

`ee_to_pipewire.py` itself adds no Python dependencies. At runtime it needs only
the LSP/Calf LV2 plugins.

After a CHANGELOG entry tagged **[AUDIBLE]**, filter-chain users of the manual
two-step re-run `ee_to_pipewire.py` too, since a conf keeps the impulse it was
converted with.

## Plugin dependencies and validation

The chain loads LV2 plugins from your system. LSP provides the PEQ, MBC,
regulator, limiter and virtual-bass filters. Calf provides the `bass_enhancer`
and `stereo_tools` stages and the virtual-bass saturator, when the preset uses
them. On Debian-family systems EasyEffects pulls in LSP but not Calf, which is
listed as an alternative. Elsewhere, check both. If they're missing, the chain
won't load in PipeWire. The converter names the missing package for your
distribution. Install the **LV2 builds**, because the base `lsp-plugins` and
`calf` packages don't all ship the `.lv2` bundle PipeWire loads:

- **Debian/Ubuntu/Mint/Pop!_OS:**
  ```bash
  sudo apt install lsp-plugins-lv2 calf-plugins
  ```
- **Fedora/RHEL/Rocky/Alma:**
  ```bash
  sudo dnf install lsp-plugins-lv2 lv2-calf-plugins
  ```
  On Fedora, PipeWire's LV2 loader is a separate package:
  ```bash
  sudo dnf install pipewire-module-filter-chain-lv2
  ```
- **openSUSE:**
  ```bash
  sudo zypper install lv2-lsp-plugins
  ```
  Add Calf (`lv2-calf`) from [Packman](https://packman.links2linux.de/), since
  openSUSE's own repositories don't carry it.
- **Arch/Manjaro/EndeavourOS:**
  ```bash
  sudo pacman -S lsp-plugins-lv2 calf
  ```
- **Alpine:**
  ```bash
  sudo apk add lsp-plugins-lv2 calf-lv2
  ```
- **Gentoo:** set `USE=lv2` for `media-libs/lsp-plugins` and
  `media-plugins/calf` first.
  ```bash
  sudo emerge media-libs/lsp-plugins media-plugins/calf
  ```
- **NixOS:** add `pkgs.lsp-plugins` and `pkgs.calf` to
  `services.pipewire.extraLv2Packages`, then run `nixos-rebuild switch` and
  `systemctl --user restart pipewire pipewire-pulse`. A `nix-shell` won't do,
  since PipeWire runs outside it
- **FreeBSD:**
  ```bash
  sudo pkg install lsp-plugins-lv2 calf-lv2
  ```
  FreeBSD's packages can't run this route as they ship. `pipewire` is built
  without its LV2 loader, and `lsp-plugins-lv2` 1.2.5 lacks controls the
  filter sets. With PipeWire running, or with `lilv` installed, the script
  says so and writes no conf. Use
  [the EasyEffects route](dolby-to-easyeffects.md) there instead.

Add your distribution's `lv2info` if you want the converter to check the plugin
set before it writes anything:

- **Debian/Ubuntu/Mint/Pop!_OS:**
  ```bash
  sudo apt install lilv-utils
  ```
- **Fedora/RHEL/Rocky/Alma:**
  ```bash
  sudo dnf install lilv
  ```
- **openSUSE:**
  ```bash
  sudo zypper install lilv
  ```
- **Arch/Manjaro/EndeavourOS:**
  ```bash
  sudo pacman -S lilv-tools
  ```
- **Alpine:**
  ```bash
  sudo apk add lilv
  ```
- **Gentoo:** set `USE=tools` for `media-libs/lilv` first.
  ```bash
  sudo emerge media-libs/lilv
  ```
- **NixOS:**
  ```bash
  nix-shell -p lilv
  ```
  The converter runs `lv2info` itself, so this one needn't be visible to
  PipeWire.
- **FreeBSD:**
  ```bash
  sudo pkg install lilv
  ```

You shouldn't need these lists on a run that fails. The converter prints
whichever line matches your `/etc/os-release`, derivatives included. On a
distribution it can't place, it lists them all and points back here.

Before writing the conf, the converter runs `lv2info` to validate it against
installed plugin metadata. If `lv2info` can't load a plugin, the run **refuses
to write the conf** and names the package to install. PipeWire couldn't load
that plugin either, because both resolve plugins through the same library, and
the converter runs `lv2info` with your running PipeWire's plugin search path.
`lv2info` itself is optional. PipeWire needs the lilv *library*, not the
command. Without it, nothing checks the plugin set before the conf is written.
A missing package then shows up only as a sink that never appears after the
restart. The run says so and names the package that would have caught it.

PipeWire also needs its own LV2 loader, and some distributions package it
apart from PipeWire. Fedora is one, and Debian is another from its PipeWire
1.6.11 packages. Without the loader, PipeWire loads no LV2 plugin at all, while
`lv2info` still finds every one. So the converter asks PipeWire directly, with
a probe that creates no node and leaves nothing in the journal. If PipeWire
can't load LV2 plugins, the run refuses to write the conf and names the package
where your package manager has one. Some distributions build PipeWire without
LV2 support, and then no package adds it. `--doctor` and the post-restart check
ask the same question. Pass `--no-validate` to skip both checks.

The run also uses `spa-json-dump` to read the conf back. It uses `pw-cli` and
`pw-dump` to find your speaker sink and confirm the chain loaded. These ship in
the same package as the daemon on Debian, Ubuntu and Arch. Fedora splits them
into `pipewire-utils`. openSUSE and Alpine put `pw-cli` and `pw-dump` in
`pipewire-tools`, and `spa-json-dump` in `pipewire-spa-tools`. The run names
whichever is missing.

A chain that can't load doesn't stop PipeWire from starting. The conf marks its
module `nofail`, so PipeWire skips it and your audio keeps working unprocessed
([#71](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects/issues/71)).

## `dolby_to_pipewire.py` command-line options

Inherited flags behave exactly as in the script that owns them. The wrapper
shares their definitions with `dolby_to_easyeffects.py` for generation and
`ee_to_pipewire.py` for conversion.

**Tuning input** — the script auto-discovers a tuning source when you pass
neither an XML path nor `--windows`. It probes the mounted Windows partitions in
`/proc/mounts` and the current directory.
- `xml_file` — optional positional path to the Dolby DAX3 tuning XML, such as
  `DEV_0287_SUBSYS_*.xml`, or to your laptop's audio driver download (`.exe`,
  `.msi` or `.zip`), or to a DAX2 driver `.inf`. The run unpacks a
  download's tuning files into `driver-cache/`, or into the XDG cache
  (`~/.cache`) when the checkout can't hold it. See
  [Extracting the XML](getting-the-xml.md#from-a-vendor-driver-download).
- `--windows DIR` — auto-discover this device's tuning from a mounted Windows
  directory, by matching the audio codec subsystem ID from `/proc/asound`
- `--best-guess` — on a SoundWire machine, fall back to a manufacturer-matched
  tuning when auto-detection finds no exact hardware match

**Inspection**
- `--list` — show available endpoints and profiles in the XML, then exit
- `--speaker-info` — report detected audio hardware and speaker layout, then
  exit
- `--doctor` — report the state of the installed PipeWire filter chain, plus
  your audio hardware, then exit. If you installed with
  `--pipewire-confd-dir` or the WirePlumber folder flags, pass the same flags.

**Profile selection**
- `--endpoint TYPE` — endpoint type from the XML (default: `internal_speaker`)
- `--mode MODE` — endpoint operating mode (default: `normal`)
- `--profile TYPE` — profile type, such as `dynamic`, `music` or `voice`
  (default: first profile)
- `--all-profiles` — convert every profile except `off` in the selected
  endpoint/mode, each as its own sink. Needs `--target-sink ''`.

**Variant**
- `--variant {balanced,detailed,warm,all}` — which IEQ voicing to convert
  (default: `balanced`, Dolby's default voicing). `all` creates one sink per
  variant for A/B from sound settings, and needs `--target-sink ''`.

**Routing**
- `--target-sink NODE_NAME` — hardware sink the filter attaches to as a
  WirePlumber smart filter (default: auto-detect the internal-speaker sink).
  `''` disables smart-filter routing.
- `--speaker-port-hook {auto,on,off}` — also install a WirePlumber hook that
  bypasses the filter while the target sink's active port is not a speaker
  port, for a headphone jack that shares one sink with the speakers (default:
  `auto`, which installs it when the target sink on this machine has a speaker
  port and another output port). `on` installs it without looking, for a conf
  built away from the machine it will run on.
- `--target-object NODE_NAME` — bind the chain's playback to a specific
  downstream node instead of letting WirePlumber choose. Set automatically when
  installing more than one sink.

**Output**
- `--prefix PREFIX` — prefix for preset/sink names (default: `Dolby` or
  `Sonitude`, as in `Dolby_Balanced` or `Sonitude_Music`)
- `--pipewire-confd-dir DIR` — folder for the generated `.conf` and `.irs` copy
  (default: `~/.config/pipewire/pipewire.conf.d`). Any other folder, such as a
  package's, only receives the files: PipeWire is not restarted and the chain
  isn't checked afterwards. The conf still targets the speaker sink found on
  this machine, so pass `--target-sink` when building for another.
- `--wireplumber-scripts-dir DIR` — folder for the speaker-port hook's
  script, such as a package's `share/wireplumber/scripts` (default:
  `~/.local/share/wireplumber/scripts`)
- `--wireplumber-confd-dir DIR` — folder for the config that loads it, such
  as a package's `share/wireplumber/wireplumber.conf.d` (default:
  `~/.config/wireplumber/wireplumber.conf.d`). The hook needs both
  WirePlumber folders when `--pipewire-confd-dir` is not one of PipeWire's
  own folders: its default, or the `filter-chain.conf.d` beside it.
- `--force` — overwrite existing conf and `.irs` files

**Activation**
- `--no-activate` — don't restart PipeWire or verify the sink, after
  installing or after `--uninstall`; print the manual steps instead

**Filter tweaks**
- `--disable NAME` — drop a filter from the generated chain (repeatable); same
  names as `dolby_to_easyeffects.py`
- `--enable NAME` — switch on an optional stage the chain leaves off
  (repeatable), such as `autogain`
- `--volmax-slot {input-gain,output-gain}` — which regulator gain slot carries
  the static volmax boost (default: `input-gain`)

**Uninstall**
- `--uninstall` — remove the filter-chain confs and `.irs` copies this tool
  installed, after listing them and asking. It restarts PipeWire when a
  removed conf sat in a folder PipeWire reads. Your own files are kept. See
  [To remove the filter](#remove-the-filter).
- `--yes` — with `--uninstall`, don't ask first

**General**
- `--verbose` (alias `-v`) — print the generator's full frequency tables; same
  as `dolby_to_easyeffects.py`
- `--dry-run` — report where each conf would be written without installing it.
  Nothing is written outside the staging directory, except a driver download's
  tuning files unpacked into `driver-cache/` or the XDG cache, and PipeWire
  is not restarted.
  To keep the confs, use `--pipewire-confd-dir` with a folder of your own,
  and the two WirePlumber folder flags with two more, instead.
- `--no-validate` — skip the pre-write checks: the `lv2info` schema self-check
  and PipeWire's own LV2 support
- `--no-color` — disable colored terminal output
- `--version` — print the version and exit

## `ee_to_pipewire.py` command-line options

`ee_to_pipewire.py` converts an EasyEffects preset that
`dolby_to_easyeffects.py` wrote into a PipeWire filter-chain `.conf`, and by
default copies the matching `.irs` beside it. It is step 2 of the
[manual two-step](#manual-two-step-keep-the-easyeffects-preset-files-full-flag-surface),
and `dolby_to_pipewire.py` runs it for you.

- `preset` — positional path to the EasyEffects preset JSON that
  `dolby_to_easyeffects.py` writes, such as
  `~/.local/share/easyeffects/output/Dolby-Balanced.json`. Optional with
  `--doctor`, and not taken with `--uninstall`.

**Inspection**
- `--doctor` — report the state of the installed filter chain, then exit. It
  covers stacked chains, confs that didn't load, a missing impulse response and
  a target sink that no longer exists. If you installed with
  `--pipewire-confd-dir` or the WirePlumber folder flags, pass the same flags.

**Routing**
- `--target-sink NODE_NAME` — hardware sink the filter attaches to as a
  WirePlumber smart filter (default: auto-detect the internal-speaker sink with
  the same probe as `--autoload`). Pass an empty string, `''`, to disable
  smart-filter routing and emit a v1 virtual sink that apps target directly.
- `--speaker-port-hook {auto,on,off}` — also install a WirePlumber hook that
  bypasses the filter while the target sink's active port is not a speaker
  port (default: `auto`). See
  [Headphones on the speakers' sink](ee-to-pipewire.md#headphones-on-the-speakers-sink).

**Output**
- `--pipewire-confd-dir DIR` — folder for `<node-name>.conf` and its `.irs` copy
  (default: `~/.config/pipewire/pipewire.conf.d`). Any other folder, such as a
  package's, only receives the files: PipeWire is not restarted and the chain
  isn't checked afterwards. The conf still targets the speaker sink found on
  this machine, so pass `--target-sink` when building for another.
- `--wireplumber-scripts-dir DIR` — folder for the speaker-port hook's
  script, such as a package's `share/wireplumber/scripts` (default:
  `~/.local/share/wireplumber/scripts`)
- `--wireplumber-confd-dir DIR` — folder for the config that loads it, such
  as a package's `share/wireplumber/wireplumber.conf.d` (default:
  `~/.config/wireplumber/wireplumber.conf.d`). The hook needs both
  WirePlumber folders when `--pipewire-confd-dir` is not one of PipeWire's
  own folders: its default, or the `filter-chain.conf.d` beside it.
- `--node-name NAME` / `--node-description DESC` — override the sink's node name
  and human-readable label (default: derived from the preset filename stem).
  Converting several presets then yields distinct sinks.
- `--force` — overwrite the output conf and the copied `.irs` if they already
  exist

**Impulse response**
- `--irs-dir DIR` — directory holding the `.irs` referenced by the preset's
  convolver (default: the EasyEffects `irs` directory, Flatpak or native)
- `--no-copy-irs` — leave the conf pointing at the original EE-side `.irs`
  instead of copying it beside the conf. The conf then pins that one file.
  Re-run this converter after regenerating a preset whose sound changed, because
  its impulse gets a new name.

**Uninstall**
- `--uninstall` — remove the filter-chain confs and `.irs` copies this tool
  installed, after listing them and asking. Your own files are kept. It prints
  the PipeWire restart rather than running it. With `--pipewire-confd-dir` or
  the WirePlumber folder flags, it looks in those folders.
- `--yes` — with `--uninstall`, don't ask first

**General**
- `--no-validate` — skip the pre-write checks. They refuse a conf naming a
  plugin `lv2info` can't load, or one whose LV2 plugins PipeWire itself can't
  load.
- `--dry-run` — report where the conf and impulse response would be written
  without writing them. To keep the conf, use `--pipewire-confd-dir` with a
  folder of your own, and the two WirePlumber folder flags with two more,
  instead.
- `--skip-next-steps` — replace the post-write next-steps checklist with a
  one-line activation pointer, for callers that handle activation themselves.
  `dolby_to_pipewire.py` passes it automatically.
- `--no-color` — disable colored terminal output. Output is already plain when
  `rich` isn't installed.
- `--version` — print the version and exit
