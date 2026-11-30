#!/usr/bin/env python3
# PYTHON_ARGCOMPLETE_OK
"""Convert an EasyEffects output preset into a PipeWire `filter-chain` `.conf`.

The preset is the JSON `dolby_to_easyeffects.py` emits.

Scope (see docs/ee-to-pipewire.md for full detail):
  - convolver, equalizer (PEQ), equalizer (dialog), multiband_compressor
    (MBC + regulator), limiter, and autogain are translated (LSP-backed);
    bass_enhancer and stereo_tools are translated (Calf-backed).
  - autogain (EE-native libebur128 volume leveler) → LSP autogain_stereo,
    a K-weighted loudness AGC. Bypassed instances (the HDA default) are
    skipped silently; active ones (SoundWire, or HDA with
    --enable autogain) are translated.
  - Stereo only; no 4-channel upmix. By default the conf is a
    WirePlumber 0.5+ smart filter pinned to the auto-detected
    internal-speaker sink (--target-sink overrides; '' gives a plain
    v1 virtual sink).

Reads the EE preset JSON, walks `plugins_order`, dispatches each plugin
to a stage emitter, generates pair-wise stereo links, and writes a
PipeWire SPA-JSON conf. Stage parameters round-trip with the source
preset to 4 decimals (dB → linear conversions are explicit).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from lib import (console, doctor, ee_paths, invocation, packages, tool_env,
                 uninstall)
from lib.hardware import sinks
from lib.pipewire import (checks, install, port_hook, session, validate,
                          vbe)
# Aliased: main() binds a local named `conf` for the rendered conf text, which
# would shadow the module for every later line that reads through it.
from lib.pipewire import conf as pw_conf

# Optional tab-completion (docs/shell-completion.md). Absent argcomplete,
# this module stays stdlib-only and works the same without completion.
try:
    import argcomplete
except ImportError:
    argcomplete = None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def add_routing_args(container, *, only=None):
    """Routing flags (dolby_to_pipewire.py shares --target-sink)."""
    add, added = console._make_adder(container, only)
    add(
        "--target-sink",
        default=None,
        help="hardware sink node.name to attach the filter to as a "
             "WirePlumber smart filter (default: the internal-speaker sink, "
             "auto-detected via pw-dump). Apps target this sink as usual and "
             "the filter inserts itself into the path. There is a single "
             "volume control, as long as your speakers stay the selected "
             "output. HDMI, Bluetooth and USB outputs bypass the filter "
             "automatically. Pass '' for the v1 virtual-sink conf, for "
             "WirePlumber < 0.5 or a non-standard policy. Apps then target "
             "effect_input.<name> directly.",
    )
    add(
        "--speaker-port-hook",
        choices=("auto", "on", "off"),
        default="auto",
        help="also install a WirePlumber hook that bypasses the filter while "
             "the target sink's active port is not a speaker port. It is for "
             "a sound card whose headphone jack shares one sink with the "
             "speakers, where the filter would otherwise keep processing on "
             "headphones. auto (default) reads the target sink's ports on "
             "the machine running this, and installs it when that sink has "
             "a speaker port and another output port. on installs it "
             "without looking, for a conf "
             "built away from the machine it will run on. off never installs "
             "it. Needs the smart-filter routing --target-sink gives.",
    )
    add(
        "--target-object",
        default=None,
        help="bind the chain's playback to a specific downstream node.name "
             "instead of letting WirePlumber choose. Useful for routing into "
             "a measurement null sink. End users usually want the default "
             "--target-sink routing instead. It attaches the chain to the "
             "auto-detected speaker sink as a WirePlumber 0.5+ smart filter, "
             "so apps keep targeting your speakers as usual.",
    )
    return added


def add_uninstall_args(container, *, only=None):
    """Uninstall flags (dolby_to_pipewire.py shares both)."""
    add, added = console._make_adder(container, only)
    uninstall.add_args(
        add, "remove the filter-chain confs and .irs copies this tool "
             "installed, after listing them and asking. Your own files are "
             "kept.")
    return added


def confd_dir(flag: Path | None) -> Path:
    """Return the folder the conf and its .irs copy go to.

    ``--pipewire-confd-dir`` when given, else PipeWire's per-user drop-in
    folder. A given folder is resolved: a relative one would bake a relative
    IRS filename into the conf, which PipeWire resolves against its own CWD
    and misses. Both converters read it here, so the wrapper's preview and
    its child's write name the same folder.
    """
    if flag is None:
        return checks.DEFAULT_PW_CONFD_DIR.expanduser()
    return flag.expanduser().resolve()


def print_keep_files(hook: bool) -> None:
    """After a dry run into PipeWire's own folder: how to write the files to
    folders of the reader's own instead of installing them.

    The flags to add, not the reader's command echoed back: its paths would
    put their home folder on a line meant to be pasted into an issue, and
    rendering them with ``~`` breaks the quoting a paste needs. ``hook`` is
    whether this conf wanted the speaker-port hook. Only then are the
    WirePlumber folders named: the real run would refuse without them, and
    elsewhere they would only print "unused"."""
    flags = "--pipewire-confd-dir CONF_DIR"
    if hook:
        flags += (" --wireplumber-scripts-dir WP_SCRIPTS_DIR"
                  " --wireplumber-confd-dir WP_CONFD_DIR")
    console._cprint_wrapped(
        "dim", "  To get these files without installing them, run the same "
        "command without --dry-run, adding:", indent="  ")
    console.cprint("cta", f"    {flags}")
    if hook:
        # Neutral on why: `auto` read a shared port, `on` asked without
        # looking, and either way the conf comes with the hook.
        console._cprint_wrapped(
            "dim", "  (the WP_ folders take the WirePlumber files of the "
            "speaker-port hook this conf comes with)", indent="   ")


def wireplumber_dirs(args) -> tuple[Path, Path] | None:
    """Return the (scripts, conf.d) folders the two WirePlumber flags name,
    resolved, or None for the per-user folders WirePlumber reads
    (``port_hook.paths``). `check_wireplumber_dirs` makes it both or
    neither."""
    if args.wireplumber_scripts_dir is None:
        return None
    return (args.wireplumber_scripts_dir.expanduser().resolve(),
            args.wireplumber_confd_dir.expanduser().resolve())


def check_wireplumber_dirs(parser, args) -> None:
    """Refuse one WirePlumber folder without the other: the hook would land
    half where the reader said and half in their home folder."""
    if ((args.wireplumber_scripts_dir is None)
            != (args.wireplumber_confd_dir is None)):
        parser.error("--wireplumber-scripts-dir and --wireplumber-confd-dir "
                     "go together: the speaker-port hook's two files need "
                     "both folders")


def add_output_args(container, *, only=None):
    """Output naming/location flags (dolby_to_pipewire.py shares both
    folders and --force)."""
    add, added = console._make_adder(container, only)
    add(
        "--pipewire-confd-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="folder for the generated conf and its .irs copy, both named "
             "after the sink's node name, such as Dolby_Balanced.conf "
             f"(default: {doctor.tilde(checks.DEFAULT_PW_CONFD_DIR)}, which "
             "PipeWire reads). Point it elsewhere to build the files for "
             "another location, such as a package: PipeWire is then not "
             "restarted, the chain is not checked afterwards, and the run "
             "lists the files. The conf still targets the speaker sink "
             "found on this machine, so pass --target-sink when building "
             "for another.",
    )
    add(
        "--wireplumber-scripts-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="scripts folder for the --speaker-port-hook script, such as a "
             "package's share/wireplumber/scripts (default: "
             f"{doctor.tilde(port_hook.paths()[0].parent)}). Goes with "
             "--wireplumber-confd-dir.",
    )
    add(
        "--wireplumber-confd-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="wireplumber.conf.d folder for the config that loads the "
             "--speaker-port-hook script, such as a package's "
             "share/wireplumber/wireplumber.conf.d (default: "
             f"{doctor.tilde(port_hook.paths()[1].parent)}). Both WirePlumber "
             "folders are needed for the hook when --pipewire-confd-dir is "
             "not one of PipeWire's own folders: its default above, or the "
             "filter-chain.conf.d beside it.",
    )
    add(
        "--node-name",
        default=None,
        help=f"PipeWire node-name suffix, sanitised to [A-Za-z0-9_]. "
             f"Default: derived from the preset filename stem, such as "
             f"Dolby-Balanced.json → Dolby_Balanced. Converting multiple "
             f"presets then produces distinct sink names without collision. "
             f"Falls back to {pw_conf.DEFAULT_NODE_NAME!r} if the stem is "
             f"empty after sanitisation.",
    )
    add(
        "--node-description",
        default=None,
        help=f"human-readable node description. Default: derived from the "
             f"preset filename stem, such as \"Dolby-Balanced\", falling "
             f"back to {pw_conf.DEFAULT_NODE_DESCRIPTION!r}.",
    )
    add(
        "--force",
        action="store_true",
        help="overwrite the output conf and the copied .irs if they already "
             "exist",
    )
    return added


def add_impulse_response_args(container, *, only=None):
    """Impulse-response flags, never shared with the wrapper.

    The wrapper stages the .irs in a tempdir and must keep the default
    copy-beside-conf behavior."""
    add, added = console._make_adder(container, only)
    add(
        "--irs-dir",
        type=Path,
        default=ee_paths.DEFAULT_IRS_DIR,
        help=f"directory containing the .irs file referenced by the "
             f"preset's convolver (default: {doctor.tilde(ee_paths.DEFAULT_IRS_DIR)})",
    )
    add(
        "--no-copy-irs",
        action="store_true",
        help="keep the conf pointing at the original EE-side .irs instead "
             "of copying it next to the generated conf. By default the "
             "converter copies the impulse response from --irs-dir into the "
             "conf's directory and rewrites the convolver filename. The "
             "PipeWire chain then has no runtime dependency on the "
             "EasyEffects path layout. With this flag the conf pins that "
             "one file by name.",
    )
    return added


def add_general_args(container, *, only=None):
    """General flags (dolby_to_pipewire.py shares --no-validate)."""
    add, added = console._make_adder(container, only)
    add(
        "--no-validate",
        action="store_true",
        help="skip the schema self-check against lv2info port metadata. "
             "By default, when lv2info and spa-json-dump are installed, "
             "ee_to_pipewire checks the conf's control values against the "
             "port metadata of the LV2 plugins the conf names, within a time "
             "budget. The check catches unknown port symbols and "
             "out-of-range values. It refuses to write a conf naming a "
             "plugin lv2info cannot load at all. Without both tools the "
             "schema can't be checked, and this flag silences the reminder "
             "saying so. It also skips asking PipeWire whether it can load "
             "LV2 plugins at all, which refuses the conf when it can't, "
             "with or without those tools. Pass it to build a conf for a "
             "different machine, or when a check is wrong about a plugin you "
             "know works.",
    )
    add(
        "--dry-run",
        action="store_true",
        help="report where the conf and impulse response would be written, "
             "without writing them. A missing impulse file is reported "
             "instead of stopping the run. To get the conf itself without "
             "installing it, run without this flag, using "
             "--pipewire-confd-dir with a folder of your own, and "
             "--wireplumber-scripts-dir and --wireplumber-confd-dir with two "
             "more.",
    )
    add(
        "--skip-next-steps",
        action="store_true",
        help="drop the post-write next-steps checklist, for callers that "
             "handle activation themselves. The checklist says to restart "
             "PipeWire, verify the sink and quit EasyEffects. When this "
             "converter runs standalone, a one-line activation pointer "
             "replaces it. "
             f"{invocation.script('dolby_to_pipewire.py')} passes this flag "
             "automatically and prints its own steps instead.",
    )
    console.add_color_and_version_args(add)
    return added


def build_parser(argv: list[str] | None = None) -> argparse.ArgumentParser:
    parser = console._Parser(
        description="Convert an EasyEffects output preset to a PipeWire "
                    "filter-chain .conf. The conf keeps the preset as "
                    "converted, so re-run this converter after regenerating "
                    "a preset whose sound changed. See "
                    "docs/ee-to-pipewire.md.",
        **console.help_style(argv),
    )
    parser.add_argument(
        "preset",
        type=Path,
        nargs="?",
        help="path to the EasyEffects preset JSON that "
             f"{invocation.script('dolby_to_easyeffects.py')} writes, such as "
             "~/.local/share/easyeffects/output/Dolby-Balanced.json",
    )
    group = parser.add_argument_group("inspection")
    group.add_argument(
        "--doctor",
        action="store_true",
        help="report the state of the installed filter chain, then exit. It "
             "covers stacked chains, confs that didn't load, a missing "
             "impulse response and a target sink that no longer exists. It "
             "takes no preset, because it inspects what is already "
             "installed. If you installed with --pipewire-confd-dir or "
             "the WirePlumber folder flags, pass the same flags here too.",
    )
    add_routing_args(parser.add_argument_group("routing"))
    add_output_args(parser.add_argument_group("output"))
    add_impulse_response_args(parser.add_argument_group("impulse response"))
    # A mode of its own, so after the groups a conversion reads through.
    add_uninstall_args(parser.add_argument_group("uninstall"))
    add_general_args(parser.add_argument_group("general"))
    return parser


def _complete_sink_names(prefix: str, **_kwargs) -> list[str]:
    """Tab-completion for --target-sink / --target-object.

    Offers PipeWire node.name values, from the same pw-dump boundary
    _autodetect_speaker_sink() uses."""
    try:
        names = [s.get("name", "") for s in sinks._enumerate_audio_sinks()]
    except Exception:  # a wedged or absent PipeWire must never break TAB
        return []
    return [n for n in names if n.startswith(prefix)]


def _attach_completers(parser: argparse.ArgumentParser) -> None:
    """Tell argcomplete what each value-taking option means.

    argparse records `type=Path` for the preset JSON and the two directories
    alike, and nothing at all for PipeWire node names."""
    from argcomplete.completers import DirectoriesCompleter, FilesCompleter

    completers = {
        "preset":             FilesCompleter(("json",)),
        "pipewire_confd_dir": DirectoriesCompleter(),
        "wireplumber_scripts_dir": DirectoriesCompleter(),
        "wireplumber_confd_dir":   DirectoriesCompleter(),
        "irs_dir":            DirectoriesCompleter(),
        "target_sink":        _complete_sink_names,
        "target_object":      _complete_sink_names,
    }
    for action in parser.actions:
        completer = completers.get(action.dest)
        if completer is not None:
            action.completer = completer


# What to do after a schema self-check that raised rather than reporting, in
# place of the generic --help pointer: no flag list fixes an LV2 plugin that
# will not answer. Validation runs before the conf is written, on every path
# including --dry-run, so the first half is true wherever it is raised from.
_VALIDATE_NEXT_STEP = ("The conf was not written — re-run with --no-validate "
                       "to skip the schema self-check.")


# Which vendor a plugin URI belongs to, and the `lib.packages` key naming the
# package that carries its LV2 build. Keyed on the URI namespace rather than
# the URI, so a plugin either vendor adds later is covered without a second
# edit here.
_PLUGIN_VENDORS = (
    ("http://lsp-plug.in/", "LSP", packages.LSP_LV2),
    ("http://calf.sourceforge.net/", "Calf", packages.CALF_LV2),
)


def _chain_vendors(stages) -> list[str]:
    """Return the `lib.packages` keys this particular chain's plugins need.

    The stages are right here, so the no-tooling reminder resolves the
    condition instead of restating it. An earlier wording hedged, "plus Calf
    if it includes bass_enhancer / stereo_tools", leaving the reader to work
    out what their own chain includes from a preset they did not write
    (tests/test_ee_to_pipewire.py
    test_main_reminds_about_plugins_when_lv2info_absent).
    """
    keys = []
    for uri in sorted(n.get("plugin") or "" for st in stages for n in st.nodes
                      if n.get("type") == "lv2"):
        for prefix, _vendor, key in _PLUGIN_VENDORS:
            if uri.startswith(prefix) and key not in keys:
                keys.append(key)
    return keys


def _vendor_labels(keys, fam: str) -> list[str]:
    """"LSP (lsp-plugins-lv2)" for each key, named for this machine."""
    out = []
    for _prefix, vendor, key in _PLUGIN_VENDORS:
        if key not in keys:
            continue
        named = packages.names([key], fam)
        out.append(f"{vendor} ({named[0]})" if named else vendor)
    return out


def _print_missing_plugins(uris: tuple[str, ...],
                           detail: tuple[str, ...] = (), *,
                           daemon_lv2: bool) -> None:
    """Say which packages to install for the plugins lv2info would not load.

    Grouped by vendor rather than listed one URI per line: the reader installs
    packages, and a chain missing LSP is usually missing every LSP plugin in
    it, which as a flat list reads as five separate problems.

    `detail` is lv2info's own words, and it goes *after* the summary and dim.
    It names each plugin by URI, which is the least readable identifier here,
    so it should not be the first thing on screen. It stays because an issue
    report is worth more with it than without.
    """
    fam = packages.family()
    groups: dict[str, list[str]] = {}
    keys = []
    for uri in uris:
        for prefix, vendor, key in _PLUGIN_VENDORS:
            if uri.startswith(prefix):
                # The package is named, so the bare plugin name identifies it.
                named = packages.names([key], fam)
                label = f"{vendor} ({named[0]})" if named else vendor
                groups.setdefault(label, []).append(uri.rsplit("/", 1)[-1])
                if key not in keys:
                    keys.append(key)
                break
        else:
            # An unrecognised namespace still has to be actionable, and the
            # whole URI is the only thing we can honestly say about it.
            groups.setdefault("no package known for", []).append(uri)
    count = ("an LV2 plugin" if len(uris) == 1
             else f"{len(uris)} of the LV2 plugins")
    # lv2info's "no" is the daemon's when it searched the daemon's LV2_PATH
    # (`daemon_lv2`). Without that, it rests on this shell's environment
    # matching the daemon's, which NixOS's does not: its PipeWire service
    # loads plugins from services.pipewire.extraLv2Packages alone. There the
    # refusal names the tool that answered, and says why.
    shell_only = fam == packages.NIXOS and not daemon_lv2
    who = "lv2info" if shell_only else "PipeWire"
    console.cprint("err", f"error: {who} cannot load {count} this chain "
                   "needs; conf not written")
    for label, plugin_names in groups.items():
        console.cprint("err", f"  {label}: {', '.join(sorted(plugin_names))}")
    for line in detail:
        console.cprint("dim", f"  {line}")
    if shell_only:
        console.cprint("dim", "  (no running PipeWire daemon could be read, "
                       "so lv2info searched its own path, not PipeWire's; if "
                       "the plugins are in services.pipewire.extraLv2Packages, "
                       "start PipeWire and run this again)")
    # The command, not just the package names. Three first-time readers in a
    # row stopped here and guessed their own package manager, and two of them
    # guessed `apt` on a machine we had not asked about: the names alone are
    # the one step in this block that cannot be pasted.
    console.cprint("cta", "Install them, then run this command again:")
    packages.print_install_hint(keys, console.cprint,
                                restart=pw_conf.PIPEWIRE_RESTART_CMD)


def _print_missing_lv2_loader(loader) -> None:
    """Refuse a chain PipeWire has no way to load, and say how to fix that.

    The conf would install cleanly and the restart would skip it, so the
    sink never appears. PipeWire's own line goes under the error, as
    `_print_missing_plugins` prints lv2info's, because it is what a reader
    searching for the fault will find."""
    console.cprint("err", "error: PipeWire can't load LV2 plugins on this "
                   "machine, and this chain needs them; conf not written")
    for style, text in packages.lv2_loader_steps(
            loader.built_without, line=loader.line,
            then=(("cta", "Then run this command again."),)):
        console.cprint(style, f"  {text}")


def main(argv: list[str] | None = None, wrapped: bool = False,
         outcome: dict | None = None) -> int:
    """Run the converter and return its exit code.

    ``wrapped`` marks an in-process dolby_to_pipewire.py run. The wrapper
    owns all activation messaging ([3/3] activates, lists the steps, or says
    dry run), so the --skip-next-steps "To activate:" fallback is dropped.
    Kept, it would print the identical restart command two lines above
    [3/3]'s step 1 (user-review round 5). ``outcome``, when given, gets
    ``hook``: whether this conf wanted the speaker-port hook, which the
    wrapper's dry-run closing words its command by."""
    parser = build_parser(argv)
    if argcomplete is not None:
        _attach_completers(parser)
        argcomplete.autocomplete(parser)
    args = parser.parse_args(argv)
    check_wireplumber_dirs(parser, args)
    if args.no_color:
        console._disable_color()
    console.refuse_root()

    if uninstall.requested(parser, args, {
            "pipewire_confd_dir", "wireplumber_scripts_dir",
            "wireplumber_confd_dir"}):
        return _uninstall(args)
    # Inspection mode: reads the installed state, converts nothing, so the
    # preset positional is optional — and required for everything else.
    if args.doctor:
        return checks.report_pw_doctor(args.pipewire_confd_dir,
                                       wireplumber_dirs(args))
    if args.preset is None:
        parser.error("a preset path is required (or --doctor to inspect what "
                     "is already installed)")

    preset_path: Path = args.preset
    if not preset_path.is_file():
        console.cprint("err", f"error: preset not found: {doctor.tilde(preset_path)}")
        return 2
    try:
        preset = json.loads(preset_path.read_text())
    except json.JSONDecodeError as e:
        console.cprint("err", f"error: preset JSON is malformed: {e}")
        return 2

    # Default node-name / -description are derived from the preset
    # filename stem so converting multiple presets produces distinct
    # sinks (e.g. Dolby-Balanced.json → Dolby_Balanced; Dolby-Detailed.json
    # → Dolby_Detailed). Without this, every conversion lands on the
    # same conf path and PW node name. The DEFAULT_NODE_NAME fallback
    # only kicks in for pathological stems (empty after sanitisation).
    if args.node_name is None:
        derived = pw_conf._sanitize_name(preset_path.stem).strip("_")
        node_name = derived if derived else pw_conf.DEFAULT_NODE_NAME
    else:
        node_name = args.node_name
    if args.node_description is None:
        node_description = preset_path.stem or pw_conf.DEFAULT_NODE_DESCRIPTION
    else:
        node_description = args.node_description
    # Decorated further down, once the routing mode is known: only a smart
    # filter is the "don't pick me" case, and only a derived description is
    # ours to change — someone who passed --node-description asked for that
    # name verbatim.
    describe_as_filter = (args.node_description is None
                          and bool(preset_path.stem))

    safe_node_name = pw_conf._sanitize_name(node_name)
    conf_dir = confd_dir(args.pipewire_confd_dir)
    output_path = conf_dir / f"{safe_node_name}.conf"
    # A conf built for another location can't keep pointing at this
    # machine's EasyEffects impulse file: the target has no such file, and a
    # convolver whose file is missing stops the whole conf loading.
    if args.no_copy_irs and not checks.is_live_conf_dir(conf_dir):
        console._cprint_wrapped(
            "err", "error: --no-copy-irs keeps the conf pointing at this "
            "machine's EasyEffects impulse file, which a build for another "
            "location can't carry; drop --no-copy-irs.", indent="   ")
        return 2

    try:
        chain = pw_conf.build_chain(preset, args.irs_dir.expanduser(),
                                    must_exist=not args.dry_run)
    except FileNotFoundError as e:
        # The message names the .irs it looked for; the Path itself stays
        # absolute inside the chain, where it becomes a convolver filename
        # module-filter-chain reads without expanding ~.
        console.cprint("err", f"error: {doctor.tilde(e)}")
        return 2

    if not chain.stages:
        console.cprint("err", "error: no stages emitted (preset is empty or every "
                      "plugin was skipped)")
        return 1

    # The chain above was built with must_exist=False under --dry-run, so an
    # .irs that isn't where --irs-dir says travels all the way to "Would copy
    # impulse response", naming a file nothing found. Said here, where the
    # path was resolved, and said as what it is: the same run without the flag
    # stops on this file. Deduplicated because the stereo convolver is two
    # nodes reading one file.
    if args.dry_run:
        for irs in dict.fromkeys(
                Path(node["config"]["filename"])
                for stage in chain.stages for node in stage.nodes
                if node.get("label") == "convolver"):
            if not irs.is_file():
                console.cprint("warn", "[warn] impulse file not found: "
                               f"{doctor.tilde(irs)} — a real run stops here "
                               "(pass --irs-dir)")

    # The generator's --enable virtual-bass records its values as a `_vbe`
    # block. The branch itself only exists here: EasyEffects' serial
    # pipeline can't express it, so this conf is the one place it plays.
    vbe_links: list[dict] = []
    vbe_meta = preset.get("_vbe")
    if isinstance(vbe_meta, dict):
        chain.stages, vbe_links = vbe.wrap_chain(chain.stages, vbe_meta)
        console.cprint("ok", f"[virtual-bass] experimental: deep bass "
                      f"({vbe_meta['src_lo_hz']:g}-{vbe_meta['mix_lo_hz']:g} Hz) "
                      f"small speakers can't play is filled in with "
                      f"quieter higher tones ({vbe_meta['mix_lo_hz']:g}-"
                      f"{vbe_meta['mix_hi_hz']:g} Hz) your ear reads as bass "
                      f"(issue #14)")
        console.cprint("dim", "  (sounds wrong? re-run without "
                      "--enable virtual-bass)")

    # The IRS is copied next to the conf so the PW chain is self-contained;
    # --no-copy-irs keeps the original EE-side absolute path baked into the
    # conf. In dry-run the destination is still computed so the printed conf
    # reflects what a real run would produce.
    target_irs = conf_dir / f"{safe_node_name}.irs"
    src_irs: Path | None = None
    if not args.no_copy_irs:
        src_irs = install._retarget_convolver_irs(chain.stages, target_irs)

    # Resolve the smart-filter target sink. ``--target-sink ''`` (empty
    # string) explicitly disables smart-filter mode; an unset flag falls
    # through to autodetection.
    if args.target_sink == "":
        target_sink: str | None = None
        console.cprint("dim", "[smart-filter] disabled by --target-sink ''; emitting "
                      "v1 virtual-sink conf (apps will target effect_input."
                      f"{safe_node_name} directly)")
        # Detail at the detection site, where the flag that caused it is still
        # in view. In this mode the reader has to pick the chain as their
        # output, which is what puts two volume controls in the path.
        # `undo` names the way out of the mode, but only for a chain nobody
        # pinned. A pinned playback side is how dolby_to_pipewire.py installs
        # several at once, and there dropping the flag is refused outright.
        # On that run it would be advice the tool turns down, printed once per
        # variant.
        # "the only control you touch", not "one volume control": the chain
        # sink keeps a volume in smart-filter mode too, and it still
        # attenuates. What changes is that nothing puts you on that slider.
        undo = ("; without --target-sink '' it attaches to your speakers "
                "instead — nothing to select, and the speaker's is then the "
                "only control you touch" if args.target_object is None else "")
        console._cprint_wrapped(
            "dim", f"  ({install.V1_SECOND_VOLUME_HINT}{undo})", indent="   ")
        # The reading, where the flag that causes it is still in view. Advice
        # ("leave them at 100%") is not the same as a diagnosis ("they are at
        # 40%"), and once this sink is selected the speaker's own level is
        # invisible from the slider the reader will be moving.
        attenuated = install.speaker_attenuation()
        if attenuated:
            console._cprint_wrapped(
                "warn", f"  ({attenuated} — that comes off everything on top "
                "of this sink's own control)", indent="   ")
        # Which control to use has a measured consequence, so say which half is
        # affected. The speaker correction is linear and identical either way;
        # only the compressor's behaviour on loud content moves with it
        # (`r-chain-as-system-output`, issue #63).
        # "compressor and limiter", not "the compressor": the measurement says
        # the MBC, regulator and limiter all see the attenuated signal, and
        # naming one of the three reads as a promise about the other two.
        console._cprint_wrapped(
            "dim", "  (the speaker correction is identical either way — only "
            "the compression and limiting follow this control, on loud "
            "content)", indent="   ")
    elif args.target_sink:
        target_sink = args.target_sink
        console.cprint("ok", f"[smart-filter] target sink: {target_sink} (from "
                     "--target-sink)")
    else:
        target_sink, detect_warnings = install._autodetect_speaker_sink()
        # Warnings print on both paths: a relaxed-tier match returns a name
        # *and* a warning explaining the fallback.
        for w in detect_warnings:
            console.cprint("warn", f"[smart-filter] {w}")
        # The reason `_autodetect_speaker_sink` returns names the tool but
        # cannot carry a package, because it returns strings, not styled
        # lines. Without this hint the same missing tool would be answered two
        # ways on one machine: named with its package by the generator's
        # autoload path, and named alone here. Fedora, openSUSE and Alpine all
        # ship it apart from the daemon, so this is a package a reader can
        # actually be missing.
        if not target_sink and tool_env.which("pw-dump") is None:
            console.cprint("cta", "[smart-filter] install PipeWire's "
                           "command-line tools and this run can find it:")
            packages.print_install_hint([packages.PW_TOOLS], console.cprint)
        if target_sink:
            # Names the override (round 7): without it a reader whose
            # detection picked the wrong device would assume their only path
            # was filing a report. The dim line says how to find NAME
            # (round 8): the flag alone leaves no way to discover a value.
            # Redacted: this name came from the graph, not from the reader. A
            # Bluetooth speaker reaches the strict tier (lib/hardware/sinks.py
            # `_classify_sink`), so "your built-in speakers" can name a headset
            # and print its address. The `--target-sink` echo above is left
            # verbatim on purpose: that one the reader typed.
            console.cprint("ok", f"[smart-filter] your built-in speakers: "
                         f"{doctor.no_bt_address(target_sink)} "
                         "(autodetected — wrong device? --target-sink NAME "
                         "overrides)")
            console.cprint("dim", "  (list sink names with: pw-cli ls Node | grep "
                          "alsa_output)")
        else:
            console.cprint("warn", "[smart-filter] falling back to v1 virtual-sink "
                           "conf (apps will target effect_input."
                           f"{safe_node_name}); pass --target-sink "
                           "<node.name> to enable smart-filter routing.")
            # This path reaches the same v1 conf without the reader having asked
            # for it, so it needs the consequence spelled out too, including
            # that the chain does nothing until picked.
            console._cprint_wrapped(
                "dim", "  (until you pick it as your output it processes "
                f"nothing, and {install.V1_SECOND_VOLUME_HINT})", indent="   ")
            # No speaker reading on this branch, deliberately: we are here
            # *because* _autodetect_speaker_sink() found nothing, so there is no
            # sink to read a level from. --doctor still catches it later, from
            # the graph, where the chain's actual downstream is visible.

    if target_sink and describe_as_filter:
        node_description += pw_conf.SMART_DESCRIPTION_SUFFIX

    # None is the per-user pair WirePlumber reads, which only a conf PipeWire
    # loads may default to. A conf built for somewhere else gets its hook
    # somewhere else too, and only the reader knows where.
    hook_dirs = wireplumber_dirs(args)
    live = checks.is_live_conf_dir(conf_dir)
    want_hook, no_hook_why = _wants_port_hook(
        args, target_sink, placeable=hook_dirs is not None or live)
    if outcome is not None:
        outcome["hook"] = want_hook
    if want_hook and hook_dirs is None and not live:
        # Before anything is written, and under --dry-run too: a real run
        # stops here.
        console._cprint_wrapped(
            # The flag, not the path: wrapped prose splits a long path
            # mid-word, and a package's path is long.
            "err", "error: the folder given to --pipewire-confd-dir is not "
            "one of PipeWire's own, so the speaker-port hook's two "
            "WirePlumber files have no default place to go. Name their "
            "folders with --wireplumber-scripts-dir and "
            "--wireplumber-confd-dir, or pass --speaker-port-hook off.",
            indent="   ")
        return 1
    # No reason means the run already said why (or `off` asked for none).
    if hook_dirs is not None and not want_hook and no_hook_why:
        console._cprint_wrapped(
            "dim", f"[speaker-port] no hook for this conf ({no_hook_why}), so "
            "the WirePlumber folders given are unused", indent="   ")
    if not live and no_hook_why == _NO_SHARED_PORT:
        # Built for elsewhere, `auto` asked the wrong machine.
        console._cprint_wrapped(
            "warn", "[speaker-port] this conf is built for another machine, "
            "and auto read this one's sink. If the machine it runs on shares "
            "its headphone jack with the speakers, pass --speaker-port-hook "
            f"on{'' if hook_dirs is not None else _WITH_FOLDERS}.",
            indent="   ")
    if want_hook and hook_dirs is not None and live:
        # The conf goes live, so a hook WirePlumber never loads would leave
        # the bypass silently missing. This tool can't tell which folders a
        # given WirePlumber reads; its own per-user ones it does
        # (`port_hook.paths`).
        console._cprint_wrapped(
            "warn", "[speaker-port] the hook's files go to the WirePlumber "
            "folders given, and WirePlumber loads them only if it reads "
            "those folders. Without the two flags they go to your own "
            "WirePlumber folders, which it reads.", indent="   ")

    links = pw_conf.emit_links(chain.stages) + vbe_links
    conf = pw_conf.format_conf(chain.stages, links, node_name,
                               node_description,
                               target_object=args.target_object,
                               target_sink=target_sink,
                               warnings=chain.warnings,
                               speaker_port_only=want_hook)

    for w in chain.warnings:
        console.cprint("warn", f"[warn] {w}")

    if not args.no_validate:
        # PipeWire's own LV2 support, asked of PipeWire: lv2info loads plugins
        # through lilv itself, so it passes on a machine whose PipeWire can't
        # load any of them (issue #123). First, and alone: nothing the schema
        # check says matters until PipeWire can load the plugins at all, and
        # its copy assumes a conf that gets written. Only an answer refuses:
        # an unasked or unanswered probe writes the conf as before.
        if any(n.get("type") == "lv2" for st in chain.stages for n in st.nodes):
            loader = session.lv2_loader()
            if loader.present is False:
                _print_missing_lv2_loader(loader)
                return 1
        try:
            report = validate.run(conf)
        except Exception as e:
            e.next_step = _VALIDATE_NEXT_STEP
            raise
        if report.status == validate.NO_TOOLING:
            console.cprint("dim", f"[validate] skipped: {report.reason}")
            # With lv2info this run would refuse to write a conf naming a
            # plugin that cannot load. Without it nothing checks, so the same
            # missing package becomes a chain that quietly never loads. Say
            # what that looks like, and that installing one package buys the
            # check back. Not required: PipeWire loads plugins through the
            # lilv *library*, not this CLI. Its own LV2 loader is the one
            # other piece, and the probe above asks PipeWire for it.
            fam = packages.family()
            needed = _vendor_labels(_chain_vendors(chain.stages), fam)
            # A chain can be entirely builtin — a convolver-only preset has no
            # LV2 node at all — and then there is nothing the missing check
            # would have looked at. Saying "the plugins this chain needs:"
            # followed by nothing is worse than silence.
            if needed:
                console.cprint("warn", "[validate] nothing checked that the LV2 "
                               "plugins this chain needs are installed: "
                               f"{' and '.join(needed)}. If one is missing the "
                               "chain won't load, and the first sign is a sink "
                               "that never appears after the restart.")
            # Only the tools actually absent, all of them, in one command.
            # Read off the report rather than probed again here, so the remedy
            # and the skip cannot disagree about which tool is missing.
            # Telling someone whose PipeWire is plainly running to install
            # PipeWire reads as a message that has not looked at their
            # machine. `needed` may be empty above while `wanted` is not: a
            # builtin-only chain still can't run the check.
            # `lv2info` is worth offering only to a chain that has LV2
            # nodes for it to look at. `spa-json-dump` always is, because
            # without it the conf is not parsed at all and *nothing* was
            # checked, so `needed` must not gate it.
            wanted = [key for tool, key, useful in (
                ("lv2info", packages.LV2INFO, bool(needed)),
                ("spa-json-dump", packages.SPA_TOOLS, True))
                if tool in report.missing_tools and useful]
            if wanted:
                # "a later run", not "before the conf is written": the conf is
                # written a line later, and phrased as a precondition this
                # would read as a step to do first.
                console.cprint("cta", "[validate] a later run can check this for "
                               "you:")
                # A tool this family has no package for is spoken by the
                # hint itself (packages.UNPACKAGED), so there is nothing to
                # bolt on here.
                packages.print_install_hint(wanted, console.cprint)
        elif report.status == validate.UNCHECKED:
            # The check could not run at all — degraded gracefully, and the
            # conf is still written.
            console.cprint("dim", f"[validate] skipped (setup): {report.reason}")
        else:
            # Warnings print on a pass too. The most important is "no lv2info
            # schema available for <uri>", raised when a referenced LSP/Calf
            # plugin isn't installed, so its ports couldn't be checked.
            # Without them the conf writes "successfully" while the chain
            # silently fails to load for a missing runtime dependency.
            #
            # They print before the errors and in their own style, and say
            # which they are: a run that fails renders both, and a warning
            # that arrives in the failure's colour with no word to correct it
            # reads as one of the reasons the conf was refused.
            for w in report.warnings:
                console.cprint("warn", f"[validate] warning: {w}")
            if report.status == validate.ERRORS:
                # Always: a schema error is a separate defect from a missing
                # package, and a run can carry both. Rendering them together
                # under the package header would hide the second one until
                # the reader had installed the package and re-run
                # (tests/test_ee_to_pipewire.py
                # test_a_schema_error_survives_a_missing_package_in_the_same_run).
                for err in report.errors:
                    console.cprint("err", f"[validate] error: {err}")
                if report.unloadable:
                    # Not a schema problem: lv2info resolves plugins through
                    # the same lilv the filter-chain's LV2 loader does, so a
                    # URI it won't answer for is one the daemon won't load.
                    # The converse needs the loader too (the probe above). The remedy is a
                    # package, not a value, and the lines above are lv2info's
                    # own words about a URI — neither names what to install.
                    _print_missing_plugins(report.unloadable,
                                           report.unloadable_notes,
                                           daemon_lv2=report.daemon_lv2)
                else:
                    console.cprint("err", "error: schema validation failed; conf "
                                   "not written")
                    if any("unknown port symbol" in e for e in report.errors):
                        # Seen with FreeBSD's lsp-plugins 1.2.5, whose
                        # equalizer and limiter lack ports the conf sets.
                        console.cprint(
                            "dim", "  The installed plugins don't have these "
                            "controls. One cause is an lsp-plugins older than "
                            "the one this tool's confs are written for.")
                        if packages.family() == packages.FREEBSD:
                            console.cprint(
                                "cta",
                                f"  {packages.FREEBSD_USE_EASYEFFECTS}.")
                return 1

    if args.dry_run:
        # The conf itself is not shown: on a terminal it is a few hundred
        # lines of JSON between the troubleshooting menu and the end of the
        # run, which buries everything either side of it. Someone who wants
        # the text has --pipewire-confd-dir, which writes it wherever they
        # point it without installing anything into the PipeWire drop-in
        # directory.
        would_irs = (target_irs if (src_irs is not None
                     and src_irs.resolve() != target_irs.resolve())
                     else None)
        install._print_results(output_path, would_irs, dry_run=True)
        if want_hook:
            install._print_port_hook(port_hook.paths(hook_dirs),
                                     dry_run=True)
        if live and not wrapped:
            print_keep_files(want_hook)
        return 0

    if output_path.exists() and not args.force:
        console.cprint("err", f"error: {doctor.tilde(output_path)} exists; pass "
                      "--force to overwrite")
        return 1
    if want_hook:
        # Before anything is written: a conf carrying the marker with no hook
        # beside it would read as protected and not be.
        for path in port_hook.foreign(hook_dirs):
            console.cprint("err", f"error: {doctor.tilde(path)} exists and "
                           "isn't a file this tool wrote; move it away, or "
                           "pass --speaker-port-hook off")
            return 1

    # IRS copy: skip when source and target are the same path (no-op),
    # otherwise honour the same --force semantics as the conf write.
    copied_irs: Path | None = None
    if src_irs is not None and src_irs.resolve() != target_irs.resolve():
        if target_irs.exists() and not args.force:
            console.cprint("err", f"error: {doctor.tilde(target_irs)} exists; pass "
                          "--force to overwrite")
            return 1
        target_irs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_irs, target_irs)
        copied_irs = target_irs

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(conf)
    install._print_results(output_path, copied_irs, dry_run=False)
    if want_hook:
        install._print_port_hook(port_hook.write(hook_dirs), dry_run=False)
    # Both speak of this machine's speakers and sound settings, which a
    # folder nothing here loads never reaches; --doctor reads the folder
    # once it is installed.
    if live:
        checks.warn_if_stacked(output_path, target_sink)
    if (live and target_sink is None
            and (not wrapped or args.target_sink != "")):
        # The wrapper counts its whole run once, after its last conf lands, but
        # only for a run it knows is v1 (--target-sink ''). One that fell back
        # here because no speaker sink was detected is this conf's to count.
        checks.warn_if_crowded(1 + len(checks.virtual_sink_confs(
            output_path.parent, exclude=[output_path])))
    checks.warn_if_easyeffects_running(
        conf_dir=output_path.parent,
        hook_dirs=hook_dirs if want_hook else None)
    if not live:
        # Restart and verify steps would test this machine for files it
        # never loads. Under a wrapper, its [3/3] says so for the whole run.
        if not wrapped:
            install._print_built_elsewhere(
                [output_path]
                + ([target_irs] if src_irs is not None
                   and target_irs.exists() else [])
                + (list(port_hook.paths(hook_dirs)) if want_hook else []))
        return 0
    if args.skip_next_steps:
        # Checklist suppressed, but a freshly written conf must never go
        # unmentioned as inactive — keep the one action that makes it live.
        # Unless a wrapper is driving: its [3/3] owns activation.
        if not wrapped:
            console.cprint("cta", f"To activate: {pw_conf.PIPEWIRE_RESTART_CMD}")
    else:
        install._print_next_steps(node_name, target_object=args.target_object,
                                  selectable=target_sink is None)
    return 0


# Appended to advice to add `--speaker-port-hook on` where the hook's files
# have no default place: `on` alone would be refused.
_WITH_FOLDERS = (" with --wireplumber-scripts-dir and --wireplumber-confd-dir "
                 "for its files")

# Why `auto` skipped the hook after reading the sink: the one reason a conf
# built for elsewhere may have got wrong, since it read this machine.
_NO_SHARED_PORT = ("the target sink, as this machine shows it, doesn't have "
                   "both a speaker port and another output port")


def _wants_port_hook(args, target_sink: str | None,
                     placeable: bool = True) -> tuple[bool, str]:
    """Whether this conf gets the speaker-port hook (``lib.pipewire.port_hook``),
    and why not when it doesn't, for WirePlumber folders left unused.

    ``placeable`` is whether the hook's files have somewhere to go. Without
    it the caller refuses the run, so the line announcing the hook is held
    back: the hook won't be added.

    ``auto`` answers from the target sink's ports in the running graph. A
    sink it can't see gets no hook, and a line saying how to ask for one
    when the reader named the sink themselves: that is the run building a
    conf for another machine."""
    mode = args.speaker_port_hook
    no_routing = "it needs smart-filter routing, which this conf doesn't have"
    if not target_sink:
        if mode == "on":
            console.cprint("warn", "[speaker-port] --speaker-port-hook on "
                           f"ignored: {no_routing}")
            # Said just now: the "unused" line would say it again.
            return False, ""
        return False, no_routing
    if mode == "off":
        return False, ""
    if mode == "on":
        if placeable:
            console._cprint_wrapped(
                "ok", "[speaker-port] adding the WirePlumber script that "
                "switches the filter off while the speakers aren't the active "
                "output (from --speaker-port-hook on)", indent="   ")
        return True, ""
    sink = next((s for s in sinks._enumerate_audio_sinks()
                 if s["name"] == target_sink), None)
    if sink is None:
        if args.target_sink:
            console._cprint_wrapped(
                "dim", f"[speaker-port] {target_sink} isn't in the running "
                "graph, so its ports weren't read; if its headphone jack "
                "shares that sink with the speakers, add "
                f"--speaker-port-hook on{'' if placeable else _WITH_FOLDERS}",
                indent="   ")
        return False, "the target sink's ports weren't read"
    others = sinks.non_speaker_ports(sink)
    if not others:
        # The rule `non_speaker_ports` applies, in --speaker-port-hook's words.
        return False, _NO_SHARED_PORT
    if not placeable:
        return True, ""
    names = ", ".join(p["description"] or p["name"] for p in others)
    that = "that output is" if len(others) == 1 else "one of those is"
    console._cprint_wrapped(
        "ok", f"[speaker-port] your speakers share this output with: {names}. "
        "Adding a small WirePlumber script that switches the filter off "
        f"while {that} in use, so only the speakers get the tuning "
        "(--speaker-port-hook off skips it)", indent="   ")
    wp = session.wireplumber_version()
    if wp.ok and (0, 5) <= wp.parts < port_hook.ORDERED_LOAD:
        # "may": read from upstream's source, not seen on such a version.
        console._cprint_wrapped(
            "warn", f"[speaker-port] WirePlumber {wp.text} may start the "
            "script too late to notice headphones already plugged in when you "
            "log in; unplugging and replugging them applies it. "
            f"{'.'.join(map(str, port_hook.ORDERED_LOAD))} and later load it "
            "in time", indent="   ")
    return True, ""


def _uninstall(args) -> int:
    """``--uninstall``: this route's confs, then a pointer to the EasyEffects
    route's when it has presets installed too. ``--pipewire-confd-dir``
    names the directory a custom install went to. Prints the restart rather
    than running it, as this converter does on install."""
    from lib.pipewire import uninstall as pw_uninstall
    rc = pw_uninstall.run(args.pipewire_confd_dir,
                          hook_dirs=wireplumber_dirs(args),
                          dry_run=args.dry_run, assume_yes=args.yes,
                          restart=False)
    point_to_easyeffects_uninstall()
    return rc


def point_to_easyeffects_uninstall() -> None:
    """Say so when the EasyEffects route has presets installed too, which a
    PipeWire uninstall leaves. Lazy: the check reaches lib/preset, which this
    converter otherwise never imports."""
    from lib.preset import uninstall as ee_uninstall
    if ee_uninstall.ours_present():
        print()
        console._cprint_wrapped(
            "dim", "EasyEffects presets from "
            f"{invocation.script('dolby_to_easyeffects.py')} are installed "
            "too. This leaves them; to remove them as well:")
        console.cprint("dim", "  " + uninstall.command(
            "dolby_to_easyeffects.py", "--uninstall"))


def run_cli(argv: list[str] | None = None) -> int:
    """main() under the shared failure rendering — the generator's run_cli by
    the same name and for the same reason.

    Not what dolby_to_pipewire.py calls: it drives ``main(wrapped=True)``
    directly, so a conversion failure travels up as an exception and is
    rendered once, by the wrapper's own guard, rather than here and again
    there."""
    return console.run_guarded(lambda: main(argv))


if __name__ == "__main__":
    sys.exit(run_cli())
