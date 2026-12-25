"""Which of the plugins our presets need can EasyEffects not find?

EasyEffects builds only some of its effects in. The rest are LV2 plugins from
other packages, looked up by URI when the effect is created. When the lookup
fails, EasyEffects logs it, says so on that effect's own page, and passes the
audio through: the preset still loads and the convolver still runs, without
the stage or its input gain.

Distributions differ in whether installing EasyEffects brings those packages
in. Debian, Fedora and openSUSE recommend them, Arch and Gentoo only mention
them, and the Flatpak gets them as extensions. nixpkgs wires them into
EasyEffects' own LV2_PATH.

The bundles' manifests are read directly rather than through ``lv2info``,
which is a separate package on some distributions. Stdlib-only.
"""

from __future__ import annotations

import configparser
import os
import re
import subprocess
from pathlib import Path

from lib import ee_paths, ee_socket, host, packages, tool_env
from lib.pipewire import session

_LSP = "http://lsp-plug.in/plugins/lv2/"
_CALF = "http://calf.sourceforge.net/plugins/"

# The effects our presets use that EasyEffects doesn't build in: the package
# that carries each, and the URI EasyEffects asks for (its src/<effect>.cpp).
# The convolver and autogain run on libraries EasyEffects links against.
EFFECTS = {
    "equalizer": (packages.LSP_LV2, _LSP, "para_equalizer_x32_lr"),
    "multiband_compressor": (packages.LSP_LV2, _LSP, "sc_mb_compressor_stereo"),
    "limiter": (packages.LSP_LV2, _LSP, "sc_limiter_stereo"),
    "bass_enhancer": (packages.CALF_LV2, _CALF, "BassEnhancer"),
}

# Flathub's. Another build of the app can name its own (`_flatpak_extension`).
FLATPAK_EXTENSIONS = {
    packages.LSP_LV2: "org.freedesktop.LinuxAudio.Plugins.LSP",
    packages.CALF_LV2: "org.freedesktop.LinuxAudio.Plugins.Calf",
}


def effects_in(preset_json: dict) -> set[str]:
    """The effects in one output preset that need a plugin package."""
    output = preset_json.get("output")
    if not isinstance(output, dict):
        return set()
    names = {key.partition("#")[0] for key in output}
    return names & EFFECTS.keys()


# Where EasyEffects always looks, ahead of the LV2_PATH it was started with:
# `extra_lv2_paths` in its src/main.cpp. It sets LV2_PATH to the two together,
# so lilv's own defaults, ~/.lv2 among them, never apply.
EE_LV2_DIRS = ("/usr/lib64/lv2", "/usr/local/lib64/lv2", "/usr/lib/lv2",
               "/usr/local/lib/lv2", "/usr/lib/x86_64-linux-gnu/lv2")


def _other_root(pid: str) -> bool:
    """Does this process see a different root filesystem from ours?"""
    try:
        return not os.path.samestat(os.stat(host.path(f"/proc/{pid}/root")),
                                    os.stat("/"))
    except OSError:
        return False


def _running_lv2_path() -> str | None:
    """The LV2_PATH the running native EasyEffects was started with, "" when
    it had none. None when no native one runs or it can't be read. A Flatpak's
    or a container's is not native: its plugins are its own."""
    try:
        proc = tool_env.run(["pgrep", "-x", "-u", str(os.getuid()),
                             ee_socket.PROCESS_PATTERN],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, timeout=2, check=False)
    except (subprocess.SubprocessError, OSError):
        return None
    for pid in proc.stdout.split():
        try:
            raw = host.path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        if b"\0FLATPAK_ID=" not in b"\0" + raw and not _other_root(pid):
            return session.lv2_path_from_environ(raw) or ""
    return None


def native_lv2_dirs() -> list[Path] | None:
    """Where a native EasyEffects looks for LV2 bundles, or None when that
    can't be told from here.

    With none running, the caller's LV2_PATH stands in for the one it would
    start with. That holds only for a binary under /usr: one in the Nix store
    is a wrapper that sets its own.
    """
    if host.re_rooted():
        return None
    try:
        if Path("/run/.containerenv").exists():
            # A container's own /usr, beside the host's EasyEffects.
            return None
    except OSError:
        pass
    lv2_path = _running_lv2_path()
    if lv2_path is None:
        binary = tool_env.which("easyeffects")
        if not binary or not os.path.realpath(binary).startswith("/usr/"):
            return None
        lv2_path = os.environ.get("LV2_PATH", "")
    # Entries unexpanded: EasyEffects passes them to QDir, which knows no "~".
    return [Path(d) for d in (*EE_LV2_DIRS, *lv2_path.split(":")) if d]


def _declares(manifest: str, base: str, name: str) -> bool:
    """Does this manifest declare the plugin ``base + name``? LSP writes it
    through a prefix (``plug:sc_limiter_stereo``), Calf in full."""
    return base in manifest and re.search(
        rf"[:/]{re.escape(name)}(?![\w-])", manifest) is not None


def missing_native(effects, dirs) -> tuple[str, ...]:
    """The `lib.packages` keys behind the ``effects`` no bundle in ``dirs``
    provides."""
    wanted = {EFFECTS[e] for e in effects}
    for folder in dirs:
        if not wanted:
            break
        try:
            manifests = sorted(folder.glob("*/manifest.ttl"))
        except OSError:
            continue
        for path in manifests:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            wanted = {w for w in wanted if not _declares(text, w[1], w[2])}
    return _in_order(key for key, _base, _name in wanted)


def _flatpak_extension(key: str) -> tuple[str, str]:
    """The ID and branch of this extension the deployed EasyEffects mounts,
    from the app's own metadata: Fedora's build uses org.fedoraproject IDs.
    Flathub's ID and no branch when that can't be read. Flatpak ignores any
    other branch on disk.

    Of two installed, the per-user one: `flatpak run` looks there first
    (``man flatpak-run``)."""
    plugin = "." + FLATPAK_EXTENSIONS[key].rpartition(".")[2]
    for root in reversed(ee_paths.flatpak_install_roots()):
        path = root / ee_paths.FLATPAK_APP_ID / "current/active/metadata"
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, configparser.Error):
            continue
        for section in parser.sections():
            kind, _, name = section.partition(" ")
            if kind == "Extension" and name.endswith(
                    ".LinuxAudio.Plugins" + plugin):
                return name, parser.get(section, "version", fallback="")
        break
    return FLATPAK_EXTENSIONS[key], ""


def flatpak_install_args(key: str) -> str:
    """What to hand ``flatpak install`` for this package's extension. The
    remote is named only for Flathub's: without one, flatpak searches those
    configured and asks."""
    name, branch = _flatpak_extension(key)
    remote = "flathub " if name == FLATPAK_EXTENSIONS[key] else ""
    return remote + name + (f"//{branch}" if branch else "")


def _flatpak_deployed(key: str) -> bool:
    name, branch = _flatpak_extension(key)
    for root in ee_paths.flatpak_install_roots():
        extension = root.parent / "runtime" / name
        try:
            # <id>/<arch>/<branch>
            if any(extension.glob(f"*/{branch or '*'}")):
                return True
        except OSError:
            continue
    return False


def missing_flatpak(effects) -> tuple[str, ...] | None:
    """The `lib.packages` keys whose Flatpak extension isn't deployed, or
    None when no EasyEffects Flatpak is deployed where we can look."""
    if not ee_paths.flatpak_app_installed():
        return None
    return _in_order(key for key in {EFFECTS[e][0] for e in effects}
                     if not _flatpak_deployed(key))


def _in_order(keys) -> tuple[str, ...]:
    found = set(keys)
    return tuple(k for k in FLATPAK_EXTENSIONS if k in found)


def missing(effects, flatpak: bool) -> tuple[str, ...] | None:
    """The plugin packages these effects need and EasyEffects can't find, as
    `lib.packages` keys. None when it couldn't be checked."""
    if not effects:
        return None
    # Copy previews, as DEMO_SPEAKER_PIN is (lib/hardware/speakers.py): "lsp",
    # "calf", both comma-separated, or "none" answer for this machine.
    demo = (os.environ.get("DEMO_MISSING_PLUGINS") or "").strip().lower()
    if demo:
        absent = {f"{name.strip()}-lv2" for name in demo.split(",")}
        return _in_order({EFFECTS[e][0] for e in effects} & absent)
    if flatpak:
        return missing_flatpak(effects)
    dirs = native_lv2_dirs()
    return None if dirs is None else missing_native(effects, dirs)
