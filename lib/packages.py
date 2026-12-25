"""Which package carries a dependency, on each distribution family.

Package names are per-distribution facts, and they differ more than they look
like they should: the LV2 build of LSP is ``lsp-plugins-lv2`` on Debian,
Fedora, Arch and Alpine but ``lv2-lsp-plugins`` on openSUSE; Calf's is
``calf-plugins``, ``lv2-calf-plugins``, ``calf`` and ``calf-lv2`` across the
rest; and ``lv2info`` lives in ``lilv-utils``, ``lilv`` and ``lilv-tools``
depending on where you are. A message that names one distribution's package
sends everyone else to a package that does not exist — and naming the wrong
*sub*-package is worse than naming none, because it installs cleanly and
still leaves the chain unable to load.

Stdlib-only, like ``version.py`` and ``ee_paths.py``: this is imported by both
PipeWire scripts and must not drag anything in
(``tests/test_layout.py``'s ``STDLIB_ONLY``).

Names verified on 2026-08-22 against each distribution's own binary index,
not against a project page: repology tracks Debian, Fedora and openSUSE at
*source* granularity, so its listing says ``lsp-plugins`` where the installable
package is ``lsp-plugins-lv2``. What was actually consulted:
``apt-cache show`` on Debian sid, Fedora's mdapi (rawhide), the openSUSE
Factory binary index and the ``pipewire`` spec's own ``%files`` sections,
archlinux.org's package API, pkgs.alpinelinux.org (including its file-contents
index), packages.gentoo.org plus the ebuilds' ``IUSE``, and nixpkgs master.
The LV2 build is the one that matters — the base ``lsp-plugins`` and ``calf``
packages do not all ship the .lv2 bundle PipeWire loads.

The unpacker rows (``INNOEXTRACT``, ``SEVENZIP``, ``MSITOOLS``) were checked on
2026-10-10 against the same indexes, file lists included, since a package can
exist without the binary a caller looks for: Debian 12's ``7zip`` ships only
``7zz``, Debian 13's only ``7z``. The same day ``tools/unpack_distro_matrix.py``
ran each printed command in a container, minus ``sudo``, and found the binary
``lib/driver_package.py`` looks for on Debian 12 and stable, Ubuntu 24.04 and
26.04, Fedora 44, Rocky 9 with EPEL, Arch, Alpine edge and openSUSE Leap 16.0.
Rocky 9 without EPEL came back not installable for all three, as
``_KNOWN_GAPS`` expects. Every row ships innoextract 1.9: its changelog adds
Inno Setup 6.1.0, and installers from 6.1.2 on need 1.10. The NixOS and Gentoo
rows went unchecked.

The PipeWire LV2-loader rows (``PW_LV2_LOADER``) were checked end to end on
2026-10-09 by ``tools/pw_distro_matrix.py``: a stock PipeWire probed in a
container, the printed command run, and the probe asked again. Fedora 44,
Ubuntu 26.04 and Alpine edge went from absent to present on the package
named; Ubuntu 24.04 and Rocky 9 came back absent with no package their
package manager has; Debian 12 and stable, openSUSE Leap 16.0 and Arch (with
``pipewire-pulse``) had it already.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from lib import host, tool_env

DEBIAN = "debian"
FEDORA = "fedora"
SUSE = "suse"
ARCH = "arch"
ALPINE = "alpine"
GENTOO = "gentoo"
NIXOS = "nixos"
FREEBSD = "freebsd"

# Ordered as the install docs list them, so the two read alike: the Linux
# distributions, then FreeBSD.
FAMILIES = (DEBIAN, FEDORA, SUSE, ARCH, ALPINE, GENTOO, NIXOS, FREEBSD)

LABELS = {
    DEBIAN: "Debian/Ubuntu/Mint/Pop!_OS",
    FEDORA: "Fedora/RHEL/Rocky/Alma",
    SUSE: "openSUSE",
    ARCH: "Arch/Manjaro/EndeavourOS",
    ALPINE: "Alpine",
    GENTOO: "Gentoo",
    FREEBSD: "FreeBSD",
    NIXOS: "NixOS",
}

_INSTALL = {
    DEBIAN: "sudo apt install",
    FEDORA: "sudo dnf install",
    SUSE: "sudo zypper install",
    ARCH: "sudo pacman -S",
    ALPINE: "sudo apk add",
    GENTOO: "sudo emerge",
    FREEBSD: "sudo pkg install",
    # NixOS has no "install this package" verb — see `_nixos_command`.
    NIXOS: "",
}


# The families whose install idiom really is "<prefix> <names>". NixOS is the
# one that isn't, and every invariant below that assumes a pasteable command
# is checked against this rather than `FAMILIES`.
COMMAND_FAMILIES = tuple(f for f in FAMILIES if _INSTALL[f])

# Keys are what a caller means, not what any one distribution calls it.
LSP_LV2 = "lsp-lv2"
CALF_LV2 = "calf-lv2"
LV2INFO = "lv2info"
PW_TOOLS = "pipewire-tools"
PW_LV2_LOADER = "pipewire-lv2-loader"
SPA_TOOLS = "spa-tools"
ALSA_UTILS = "alsa-utils"
EASYEFFECTS = "easyeffects"
NUMPY = "numpy"
SCIPY = "scipy"
RICH = "rich"
RICH_ARGPARSE = "rich-argparse"
# The unpackers `lib/driver_package.py` runs on a vendor's driver download.
INNOEXTRACT = "innoextract"
SEVENZIP = "7zip"
MSITOOLS = "msitools"

PYTHON_KEYS = (NUMPY, SCIPY, RICH, RICH_ARGPARSE)

# The keys a `nix-shell` genuinely satisfies: the things *this process* runs —
# its own interpreter's modules, and the CLIs it execs. The rest are what the
# PipeWire daemon or the user's desktop has to find, and those live outside
# any shell this tool could suggest, so on NixOS they get a note naming the
# configuration option instead of a command. The distinction only
# matters there; every other family installs into the system either way.
NIX_SHELL_KEYS = PYTHON_KEYS + (LV2INFO, ALSA_UTILS, INNOEXTRACT, SEVENZIP,
                                MSITOOLS)

_NAMES = {
    LSP_LV2: {DEBIAN: "lsp-plugins-lv2", FEDORA: "lsp-plugins-lv2",
              SUSE: "lv2-lsp-plugins", ARCH: "lsp-plugins-lv2",
              ALPINE: "lsp-plugins-lv2", GENTOO: "media-libs/lsp-plugins",
              FREEBSD: "lsp-plugins-lv2"},
    # No openSUSE row on purpose: Calf reaches openSUSE only through Packman,
    # a third-party repository, so `lv2-calf` does not resolve on a stock
    # system. Named beside LSP in one `zypper install`, it would be reported
    # missing, and under `zypper -n` the whole transaction would abort and
    # leave the reader with neither.
    CALF_LV2: {DEBIAN: "calf-plugins", FEDORA: "lv2-calf-plugins",
               ARCH: "calf", ALPINE: "calf-lv2",
               GENTOO: "media-plugins/calf", FREEBSD: "calf-lv2"},
    # NixOS has a row where the LV2 plugins do not, and the difference is who
    # runs the thing: `lv2info` is exec'd by this process, so a `nix-shell`
    # reaches it. nixpkgs puts lilv's binaries in the default `out` output.
    LV2INFO: {DEBIAN: "lilv-utils", FEDORA: "lilv",
              SUSE: "lilv", ARCH: "lilv-tools", ALPINE: "lilv",
              GENTOO: "media-libs/lilv", FREEBSD: "lilv", NIXOS: "lilv"},
    # `pw-cli` and `pw-dump` on one row, `spa-json-dump` on the next, because
    # openSUSE and Alpine ship them in *different* packages — openSUSE's
    # pipewire.spec puts `pw-*` in `%files tools` and `spa-json-dump` in
    # `%files spa-tools`. One key for both would have told an openSUSE reader
    # whose spa-json-dump is missing to install `pipewire-tools`, which
    # installs cleanly and changes nothing. FreeBSD ships all three in
    # `pipewire`, checked with `pkg which` on 15.1.
    PW_TOOLS: {DEBIAN: "pipewire-bin", FEDORA: "pipewire-utils",
               SUSE: "pipewire-tools", ALPINE: "pipewire-tools",
               FREEBSD: "pipewire"},
    SPA_TOOLS: {DEBIAN: "pipewire-bin", FEDORA: "pipewire-utils",
                SUSE: "pipewire-spa-tools", ALPINE: "pipewire-spa-tools",
                FREEBSD: "pipewire"},
    # PipeWire's LV2 loader for filter chains: the filter-graph plugin
    # `libspa-filter-graph-plugin-lv2.so` from 1.4, the module
    # `libpipewire-module-filter-chain-lv2.so` on 0.3.73-1.2 (issue #123).
    # The Debian row is Ubuntu's name from 25.10, and Debian's own from
    # pipewire 1.6.11-1, which moved the loader out of `libspa-0.2-modules`
    # into a package that one only Suggests, so an upgrade drops the loader
    # without saying so. Earlier Debian folds it into `libspa-0.2-modules`
    # and has no `-extra` package. Ubuntu 24.04 and EL build PipeWire without
    # LV2. Both rows are in `_KNOWN_GAPS`, so the name is printed only where
    # the package manager has it. Arch's `pipewire-audio` also carries the
    # graph core every filter chain needs. Alpine edge splits the graph core
    # (`pipewire-filter-graph`) from one package per plugin type; its stable
    # releases ship the loader in `pipewire-libs`, which PipeWire needs, so
    # only edge can be missing it. openSUSE and NixOS ship it in packages
    # PipeWire already depends on, so they get no name to print. FreeBSD has
    # no package with it: the port's LV2 option is off by default, so the row
    # is `UNPACKAGED` below instead of a name that installs without the plugin.
    PW_LV2_LOADER: {DEBIAN: "libspa-0.2-modules-extra",
                    FEDORA: "pipewire-module-filter-chain-lv2",
                    ARCH: "pipewire-audio", ALPINE: "pipewire-filter-graph-lv2",
                    GENTOO: "media-video/pipewire"},
    ALSA_UTILS: {DEBIAN: "alsa-utils", FEDORA: "alsa-utils",
                 SUSE: "alsa-utils", ARCH: "alsa-utils", ALPINE: "alsa-utils",
                 GENTOO: "media-sound/alsa-utils", FREEBSD: "alsa-utils",
                 NIXOS: "alsa-utils"},
    EASYEFFECTS: {DEBIAN: "easyeffects", FEDORA: "easyeffects",
                  SUSE: "easyeffects", ARCH: "easyeffects",
                  ALPINE: "easyeffects", GENTOO: "media-sound/easyeffects",
                  FREEBSD: "easyeffects", NIXOS: "easyeffects"},
    # FreeBSD's Python packages are named for the interpreter they build for.
    # Fill {version} from the running interpreter in names(), so the hint stays
    # right when the system Python or the command used to run this script moves.
    NUMPY: {DEBIAN: "python3-numpy", FEDORA: "python3-numpy",
            SUSE: "python3-numpy", ARCH: "python-numpy", ALPINE: "py3-numpy",
            GENTOO: "dev-python/numpy", FREEBSD: "py{version}-numpy",
            NIXOS: "numpy"},
    SCIPY: {DEBIAN: "python3-scipy", FEDORA: "python3-scipy",
            SUSE: "python3-scipy", ARCH: "python-scipy", ALPINE: "py3-scipy",
            GENTOO: "dev-python/scipy", FREEBSD: "py{version}-scipy",
            NIXOS: "scipy"},
    RICH: {DEBIAN: "python3-rich", FEDORA: "python3-rich",
           SUSE: "python3-rich", ARCH: "python-rich", ALPINE: "py3-rich",
           GENTOO: "dev-python/rich", FREEBSD: "py{version}-rich", NIXOS: "rich"},
    # No Alpine row: `py3-rich-argparse` does not exist there, and `apk add`
    # fails the whole transaction on one unknown name — so naming it would
    # have cost the reader the three packages that do exist.
    RICH_ARGPARSE: {DEBIAN: "python3-rich-argparse",
                    FEDORA: "python3-rich-argparse",
                    SUSE: "python3-rich-argparse",
                    ARCH: "python-rich-argparse",
                    GENTOO: "dev-python/rich-argparse",
                    FREEBSD: "py{version}-rich-argparse", NIXOS: "rich-argparse"},
    INNOEXTRACT: {DEBIAN: "innoextract", FEDORA: "innoextract",
                  SUSE: "innoextract", ARCH: "innoextract",
                  ALPINE: "innoextract", GENTOO: "app-arch/innoextract",
                  FREEBSD: "innoextract", NIXOS: "innoextract"},
    # `7zip` ships `7z` on Debian 13, Ubuntu 24.04+, Fedora, Arch and Alpine,
    # but only `7zz` on Debian 12, and nixpkgs' `_7zz` only `7zz`: the
    # unpacker looks for either name, so one package name serves them all.
    # FreeBSD's `7-zip` ships both `7z` and `7zz`, checked with `pkg info -l`.
    SEVENZIP: {DEBIAN: "7zip", FEDORA: "7zip", SUSE: "7zip", ARCH: "7zip",
               ALPINE: "7zip", GENTOO: "app-arch/7zip", FREEBSD: "7-zip",
               NIXOS: "_7zz"},
    # No Gentoo row: msitools is not in Gentoo's main tree.
    MSITOOLS: {DEBIAN: "msitools", FEDORA: "msitools", SUSE: "msitools",
               ARCH: "msitools", ALPINE: "msitools", FREEBSD: "msitools",
               NIXOS: "msitools"},
}

ALL_KEYS = tuple(_NAMES)

# Keys every command family must name — a half-filled row here is a message
# that covers five distributions and silently drops the sixth. Only the keys
# without a single exempt family qualify; the rest each owe the reader a line
# saying where the thing comes from instead, via `UNPACKAGED` below.
COMPLETE_KEYS = (LSP_LV2, LV2INFO, ALSA_UTILS, EASYEFFECTS, NUMPY, SCIPY,
                 RICH, INNOEXTRACT, SEVENZIP)

# What to say when a family has no package for a key. A gap has to be spoken:
# dropping the key silently turns "install these two" into a command that
# installs one and reports success.
# Phrased so the verb agrees whichever way it is filled in: one of these
# rows names a single tool and the other names two.
_PW_OWN = "the pipewire package itself carries {}"
# An LV2 plugin goes where the PipeWire daemon looks: its user service's
# LV2_PATH is built from services.pipewire.extraLv2Packages alone, so
# environment.systemPackages never reaches it. The lv2info checks search the
# daemon's LV2_PATH too (`session.daemon_lv2_env`), so one option serves both.
_NIX_LV2_BODY = "add {} to services.pipewire.extraLv2Packages"
_NIX_PLAIN_BODY = "add {} to environment.systemPackages"
# Said after the instruction, so it reads as the reason no shell is offered.
_NIX_LV2_WHY = "; a nix-shell doesn't reach the PipeWire daemon"
_NIX_REBUILD = ", then run nixos-rebuild switch"
# The running daemon keeps the LV2_PATH it started with until PipeWire
# restarts. switch-to-configuration-ng's source restarts changed user units
# only since nixpkgs 2ff37e40e0 (on nixos-26.05), so an older system goes on
# loading, and reporting, the old plugin set. Harmless where the switch did it.
_NIX_RESTART = " and restart PipeWire"

UNPACKAGED = {
    (CALF_LV2, SUSE): "Calf is not in openSUSE's own repositories — add the "
                      "Packman repository and install lv2-calf",
    (RICH_ARGPARSE, ALPINE): "Alpine has no rich-argparse package; --help "
                             "stays plain without it",
    (PW_TOOLS, ARCH): _PW_OWN.format("pw-cli and pw-dump"),
    (PW_TOOLS, GENTOO): _PW_OWN.format("pw-cli and pw-dump"),
    (SPA_TOOLS, ARCH): _PW_OWN.format("spa-json-dump"),
    (SPA_TOOLS, GENTOO): _PW_OWN.format("spa-json-dump"),
    (PW_TOOLS, NIXOS): _PW_OWN.format("pw-cli and pw-dump"),
    (SPA_TOOLS, NIXOS): _PW_OWN.format("spa-json-dump"),
    (MSITOOLS, GENTOO): "msitools is not in Gentoo's main tree — unpack the "
                        ".msi on another machine, copy the whole unpacked "
                        "folder here, and pass the XML inside it",
}

# What to say where no package name for PipeWire's LV2 loader can be printed:
# a family with no row, a row its package manager doesn't have, or a
# distribution we can't place. The file names are what a reader can search
# their distribution's package index for.
LV2_LOADER_GENERIC = (
    "install the package that provides PipeWire's LV2 filter-chain support — "
    "libspa-filter-graph-plugin-lv2.so, or libpipewire-module-filter-chain-"
    "lv2.so before PipeWire 1.4; some distributions build PipeWire without "
    "it")
UNPACKAGED.update({(PW_LV2_LOADER, fam): LV2_LOADER_GENERIC
                   for fam in (SUSE, NIXOS)})
# The FreeBSD port has an LV2 option, but the binary package is built without
# it: no `pkg install` name gives the reader the plugin. Checked on 15.1 by
# `pkg which` (no libspa-filter-graph-plugin-lv2.so) and the port's Makefile.
UNPACKAGED[(PW_LV2_LOADER, FREEBSD)] = (
    "FreeBSD's pipewire package is built without LV2 — rebuild "
    "multimedia/pipewire with the LV2 option")
# The rebuild is not the whole fix there, so the remedy must not end on "then
# run this again". lsp-plugins-lv2 is 1.2.5 in both package branches (15.1,
# read in a VM on 2026-11-30: docs/development.md "On FreeBSD, in a VM"), and
# the conf's validation rejects it where lv2info is there to run it. What
# PipeWire does with such a conf unvalidated is not known, so the copy claims
# only the check. No version in the copy: it is not read from the machine, and
# the port will move.
_FREEBSD_LSP_TOO_OLD = (
    "FreeBSD's lsp-plugins-lv2 package also lacks controls this chain sets, "
    "so after the rebuild the conf check (lv2info, from lilv) still refuses "
    "it")
# The route to point a FreeBSD reader at instead. It claims where EasyEffects
# is packaged (read in the same VM), not that it sounds right there: that
# rests on one user's report in PR #175.
FREEBSD_USE_EASYEFFECTS = (
    "On FreeBSD, use dolby_to_easyeffects.py instead: EasyEffects is in the "
    "`latest` package branch")

# What NixOS installs through its configuration rather than into a shell, by
# attribute. These are the things the PipeWire daemon or the desktop has to
# find, and a `nix-shell` never reaches either. Kept as its own table because
# the answer is one declarative instruction for however many packages were
# asked for.
# Rendered per key, three missing plugins would repeat the same long sentence
# three times. `UNPACKAGED` is filled from it so a cell is still *spoken* when
# the fallback lists every family one by one.
_NIXOS_SYSTEM = {
    LSP_LV2: "pkgs.lsp-plugins",
    CALF_LV2: "pkgs.calf",
    EASYEFFECTS: "pkgs.easyeffects",
}

# Of those, the ones the *daemon* has to find — the reason a nix-shell is no
# use for them. EasyEffects is not one: it is an application the reader
# launches, and it wants to be in their environment permanently for the
# ordinary reason, not because of PipeWire.
_NIXOS_DAEMON_KEYS = (LSP_LV2, CALF_LV2)



def _nixos_bodies(keys, rebuild: str = "") -> list[str]:
    """The NixOS instructions for `keys`, one per destination.

    Plugins first, in one sentence, then EasyEffects in its own, so neither is
    told to go where only the other belongs. `rebuild` goes before the
    plugins' nix-shell reason, which holds for them alone.
    """
    out = []
    for body, restart, why, wanted in (
            (_NIX_LV2_BODY, _NIX_RESTART, _NIX_LV2_WHY, True),
            (_NIX_PLAIN_BODY, "", "", False)):
        group = [k for k in keys if (k in _NIXOS_DAEMON_KEYS) == wanted]
        if group:
            out.append(body.format(" and ".join(_NIXOS_SYSTEM[k]
                                                for k in group))
                       + (rebuild + restart if rebuild else "") + why)
    return out


UNPACKAGED.update({(key, NIXOS): _nixos_bodies([key], _NIX_REBUILD)[0]
                   for key in _NIXOS_SYSTEM})


# A name that resolves, and a command that still leaves the reader without the
# thing. Gentoo builds these behind USE flags that are not on by default, so
# the atom alone is the same trap as a wrong sub-package elsewhere — printed
# *before* the command rather than instead of it: the command is right as far
# as it goes, but a block read top to bottom is a block pasted top to bottom,
# and a caveat underneath arrives after the build it was meant to change.
CAVEATS = {
    (LSP_LV2, GENTOO): "first set USE=lv2 for media-libs/lsp-plugins — the "
                       "default build ships no .lv2 bundle",
    (CALF_LV2, GENTOO): "first set USE=lv2 for media-plugins/calf — the "
                        "default build ships no .lv2 bundle",
    (LV2INFO, GENTOO): "first set USE=tools for media-libs/lilv — lv2info is "
                       "not in the default build",
    (PW_LV2_LOADER, GENTOO): "first set USE=lv2 for media-video/pipewire — "
                             "the default build has no LV2 support",
}


# ID / ID_LIKE tokens from /etc/os-release. ID_LIKE is what makes the
# derivatives work without listing every one: Mint says `ID_LIKE=ubuntu
# debian`, EndeavourOS says `ID_LIKE=arch`.
_FAMILY_OF = {
    "debian": DEBIAN, "ubuntu": DEBIAN, "linuxmint": DEBIAN, "pop": DEBIAN,
    "raspbian": DEBIAN, "devuan": DEBIAN,
    "fedora": FEDORA, "rhel": FEDORA, "centos": FEDORA, "rocky": FEDORA,
    "almalinux": FEDORA,
    "opensuse": SUSE, "opensuse-leap": SUSE, "opensuse-tumbleweed": SUSE,
    "suse": SUSE, "sles": SUSE,
    "arch": ARCH, "archlinux": ARCH, "manjaro": ARCH, "endeavouros": ARCH,
    "cachyos": ARCH, "garuda": ARCH,
    "alpine": ALPINE, "postmarketos": ALPINE,
    "gentoo": GENTOO, "funtoo": GENTOO,
    "nixos": NIXOS,
    # FreeBSD 15.1's /etc/os-release carries ID=freebsd.
    "freebsd": FREEBSD,
}


def read_os_release(path=Path("/etc/os-release")) -> dict[str, str]:
    """The os-release keys, unquoted. ``{}`` when the file can't be read.

    Hand-parsed rather than `platform.freedesktop_os_release()`, which needs
    Python 3.10 — the README asks only for "Python 3", and a package hint is
    not worth narrowing that. Takes a path so the families below are testable
    without the machine the test runs on deciding the answer.
    """
    try:
        text = host.path(path).read_text()
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def family(path=Path("/etc/os-release")) -> str:
    """Which of `FAMILIES` this machine is, or "" when we can't tell.

    "" is a real answer and callers must handle it: Void, Solus, a container
    with no os-release, and anything new all land there, and a wrong install
    command is worse for them than none.
    """
    data = read_os_release(path)
    ident = data.get("ID", "").strip().lower()
    if ident in _FAMILY_OF:
        return _FAMILY_OF[ident]
    for token in data.get("ID_LIKE", "").lower().split():
        if token in _FAMILY_OF:
            return _FAMILY_OF[token]
    return ""


# Where FreeBSD's ports install interpreters. A `py312-*` package brings only
# `python3.12`; the unversioned `python3` is the separate `python3` package's
# link (15.1, read in a VM: docs/development.md "On FreeBSD, in a VM").
_FREEBSD_PYTHON_DIR = Path("/usr/local/bin")
_FREEBSD_PYTHON_RE = re.compile(r"python3\.(\d+)")


def _freebsd_ports_python(bindir: Path | None = None) -> Path | None:
    """FreeBSD's ports Python, or None: the `python3` link, else the running
    interpreter when it is a ports one, else the highest-numbered
    `python3.N`. Without the link nothing names the default, and the one this
    run is on is likelier to be it than a newer one installed beside it."""
    bindir = _FREEBSD_PYTHON_DIR if bindir is None else bindir
    if (bindir / "python3").exists():
        return bindir / "python3"
    running = Path(sys.executable or "").resolve()
    if (running.parent == bindir.resolve()
            and _FREEBSD_PYTHON_RE.fullmatch(running.name)):
        return bindir / running.name
    versioned = [p for p in bindir.glob("python3.*")
                 if _FREEBSD_PYTHON_RE.fullmatch(p.name)]
    return max(versioned, default=None,
               key=lambda p: int(p.name.partition(".")[2]))


def _freebsd_python_version() -> str:
    """The tag FreeBSD's Python packages carry, e.g. "312".

    The ports Python's when this is FreeBSD and one is installed, because the
    repository builds them for that one version; else the running
    interpreter's, the best guess left.
    """
    found = _freebsd_ports_python() if host.is_freebsd() else None
    match = found and _FREEBSD_PYTHON_RE.fullmatch(found.resolve().name)
    if match:
        return f"3{match.group(1)}"
    return f"{sys.version_info[0]}{sys.version_info[1]}"


def names(keys, fam: str) -> list[str]:
    """The package names for `keys` on `fam`, in the order given.

    Deduplicated, because two keys can share a package: `pw-dump` and
    `spa-json-dump` are separate keys precisely because openSUSE and Alpine
    split them, and on Debian both resolve to `pipewire-bin` — which listed
    twice makes a correct command look like a bug.

    FreeBSD names its Python packages for the interpreter ABI, so those cells
    are templates `_freebsd_python_version` fills.
    """
    out = []
    for key in keys:
        if fam not in _NAMES.get(key, {}):
            continue
        name = _NAMES[key][fam]
        if fam == FREEBSD and key in PYTHON_KEYS:
            name = name.format(version=_freebsd_python_version())
        out.append(name)
    return list(dict.fromkeys(out))


def _nixos_command(keys) -> str:
    """NixOS's one runnable line, or "" when it has none for these keys.

    A `nix-shell` is the right answer for what this process runs — its own
    modules, `lv2info`, `amixer` — and the wrong answer for everything else,
    because the PipeWire daemon lives outside that shell and would never see
    an LV2 plugin installed into it. Those keys are in `UNPACKAGED` instead,
    which says what to do with the attribute rather than pretending there is a
    command.

    Python modules need the `withPackages` form rather than a bare attribute,
    so a request spanning both kinds renders as one shell with two arguments.
    """
    modules = names([k for k in keys if k in PYTHON_KEYS], NIXOS)
    plain = names([k for k in keys
                   if k in NIX_SHELL_KEYS and k not in PYTHON_KEYS], NIXOS)
    if not (modules or plain):
        return ""
    parts = list(plain)
    if modules:
        parts.append('"python3.withPackages (ps: with ps; [ '
                     + " ".join(modules) + ' ])"')
    return "nix-shell -p " + " ".join(parts)


def install_command(keys, fam: str) -> str:
    """The one command to paste on `fam`, or "" when we don't know `fam`."""
    if not fam:
        return ""
    if fam == NIXOS:
        return _nixos_command(keys)
    wanted = names(keys, fam)
    if not wanted:
        return ""
    return f"{_INSTALL[fam]} {' '.join(wanted)}"


def install_commands(keys) -> list[tuple[str, str]]:
    """`(label, command)` for every family — for the reader we can't place."""
    return [(LABELS[f], install_command(keys, f)) for f in FAMILIES
            if install_command(keys, f)]


def _covered(keys, fam: str) -> list[str]:
    """The keys `fam`'s own command actually carries."""
    if fam == NIXOS:
        return [k for k in keys
                if k in NIX_SHELL_KEYS and NIXOS in _NAMES.get(k, {})]
    return [k for k in keys if fam in _NAMES.get(k, {})]


# How to ask a package manager what it *would* install, without installing it.
# Only where the answer is local and cheap — `apt-cache policy` is ~20 ms
# against the lists already on disk, and every entry here is pinned to
# whatever metadata the machine has rather than allowed to fetch. Gentoo and
# NixOS are absent because neither has a cheap offline query, and a caller
# that gets nothing back is expected to fall back to the answer that does not
# depend on the distribution.
#
# This exists instead of a table of which release ships which version: that
# table would be right today and wrong by the next distro release, and being
# wrong here means naming a package that installs an older version — which is
# the failure this whole module is about. Asking the machine cannot go stale.
_AVAILABLE_VERSION = {
    DEBIAN: ("apt-cache", "policy"),
    # One version per line: dnf5 adds no newline after a --qf format, and
    # runs a release's and its update's versions together without one.
    FEDORA: ("dnf", "-q", "--cacheonly", "repoquery", "--qf", "%{version}\n"),
    SUSE: ("zypper", "--non-interactive", "--no-refresh", "info"),
    ARCH: ("pacman", "-Si"),
    ALPINE: ("apk", "policy"),
    # The one row where the name is not the last word — hence the `{}`. Reads
    # the channel already on disk, so it needs no network, and `-A` forces
    # only that attribute rather than the whole of nixpkgs. A NixOS built from
    # flakes may have no `<nixpkgs>` at all; that errors, which the caller
    # treats like any other way of not knowing.
    NIXOS: ("nix-instantiate", "--eval", "-A", "{}.version", "<nixpkgs>"),
}


def available_version_cmd(key, fam: str) -> list[str] | None:
    """argv printing what `fam` would install for `key`, or None if we can't ask.

    Built from `_NAMES` (or `_NIXOS_SYSTEM`, whose attribute is what nixpkgs
    answers for) rather than taking a package name, so the thing asked about
    and the thing later named in the command cannot drift apart.

    A `{}` in any argument takes the name; otherwise it goes on the end, which
    is where every package manager but Nix wants it.
    """
    if fam not in _AVAILABLE_VERSION:
        return None
    if fam == NIXOS:
        attr = _NIXOS_SYSTEM.get(key) or (names([key], NIXOS) or [""])[0]
        # `pkgs.easyeffects` is how a configuration.nix names it; the eval
        # below is already inside that scope, so the prefix has to come off.
        # Sliced rather than `removeprefix`, which is 3.9+ — this module keeps
        # to what "Python 3" in the README can be relied on to mean.
        name = attr[len("pkgs."):] if attr.startswith("pkgs.") else attr
    else:
        name = (names([key], fam) or [""])[0]
    if not name:
        return None
    argv = [a.format(name) if "{}" in a else a
            for a in _AVAILABLE_VERSION[fam]]
    return argv if any("{}" in a for a in _AVAILABLE_VERSION[fam]) else [
        *argv, name]


# Per family, the keys `_NAMES` names right for its current release and
# wrong for a release it still supports. rich-argparse reached Debian in 13
# and Ubuntu in 25.04: Debian 12 and Ubuntu 22.04 and 24.04, and so Mint
# 21/22 and Pop!_OS built on them, have no python3-rich-argparse. RHEL, Rocky
# and Alma get python3-rich and python3-rich-argparse only from EPEL, and
# EPEL 8 has no rich-argparse. openSUSE Leap 16.0 has rich but no
# rich-argparse, and no scipy at all. On RHEL, Rocky and Alma, innoextract
# and msitools come from EPEL 8 and 9, 7zip from EPEL 9 and 10, and EL10 has
# no innoextract or msitools at all. No EPEL has Calf, and EPEL 9 has no LSP
# plugins either. apt and dnf abort the whole install
# over one name they cannot find. So the machine is asked before one of these
# names is printed, rather than given a per-release table that goes stale
# with the next release. Only these: an answer can be wrong in ways that cost
# nothing for an optional package and mislead for a required one, as an apt
# that never ran `apt update` saying it has no numpy.
_KNOWN_GAPS = {
    DEBIAN: (RICH_ARGPARSE, PW_LV2_LOADER),
    FEDORA: (RICH, RICH_ARGPARSE, PW_LV2_LOADER, INNOEXTRACT, SEVENZIP,
             MSITOOLS, LSP_LV2, CALF_LV2),
    SUSE: (RICH_ARGPARSE, SCIPY),
}

# How to ask, offline, whether a package manager would install anything for a
# name, keyed by family: the manager's own name, for a sentence about what it
# has, and the query, with the name going on the end. Each reads the
# provides, as `install` resolves them: openSUSE's python3-rich is a provide
# of python313-rich, which `zypper info` would miss. dnf's --whatprovides
# takes the name as its value, so it comes last: placed earlier, it swallows
# the next option and dnf5 prints nothing. dnf5 adds no newline after a --qf
# format, so the format carries its own.
_PRESENCE_QUERY = {
    DEBIAN: ("apt", ("apt-cache", "policy")),
    FEDORA: ("dnf", ("dnf", "-q", "--cacheonly", "repoquery",
                     "--qf", "%{version}\\n", "--whatprovides")),
    SUSE: ("zypper", ("zypper", "--non-interactive", "--no-refresh", "search",
                      "--match-exact", "--provides")),
}


def package_manager(fam: str) -> str:
    """The name of the package manager `unavailable` asks on `fam`, or ""."""
    return _PRESENCE_QUERY[fam][0] if fam in _PRESENCE_QUERY else ""


# zypper's exit code for "matched no package name or capability".
_ZYPPER_NOT_FOUND = 104


def _query(argv) -> subprocess.CompletedProcess | None:
    """`argv` run through `tool_env`, or None when it could not run."""
    try:
        return tool_env.run(argv, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None


def available_version_output(key, fam: str) -> str | None:
    """What `available_version_cmd` prints for `key` on `fam`, or None.

    None for every way of not getting an answer: no query for this family,
    the tool absent, a timeout, a non-zero exit. Reading the answer is the
    caller's, since each asks a different question of it.
    """
    argv = available_version_cmd(key, fam)
    proc = _query(argv) if argv else None
    if proc is None or proc.returncode != 0:
        return None
    return proc.stdout or ""


def unavailable(key, fam: str) -> bool:
    """True when `fam`'s package manager says it has nothing to install for
    `key`, so a command naming it would fail.

    False when it can't be asked or its answer is unclear, because naming
    the package is right on the family's current release. What counts as
    "nothing", per family:

    - apt prints nothing for a name it has never heard of, and
      ``Candidate: (none)`` for one it knows but cannot install. One that
      has never run ``apt update`` also prints nothing; the two can't be
      told apart, and the miss costs nothing, since without package lists
      apt installs nothing at all.
    - dnf repoquery prints nothing and exits 0. A cacheless repository
      under ``skip_if_unavailable=True`` is skipped the same way and reads
      as absent too.
    - zypper search exits 104. 106, a repository it skipped, is unclear.

    Each answer was run as a non-root user in a container on 2026-10-04:
    Ubuntu 24.04, Debian 12 and Ubuntu 26.04; Fedora 44 (dnf5), with and
    without a metadata cache; Rocky 9 (dnf4), with and without EPEL; and
    openSUSE Leap 16.0. The ``skip_if_unavailable=True`` case is from dnf's
    source: Rocky 9 ships it False.
    """
    if key not in _KNOWN_GAPS.get(fam, ()):
        return False
    name = (names([key], fam) or [""])[0]
    proc = _query([*_PRESENCE_QUERY[fam][1], name]) if name else None
    if proc is None:
        return False
    if fam == SUSE:
        return proc.returncode == _ZYPPER_NOT_FOUND
    if proc.returncode != 0:
        return False
    out = proc.stdout or ""
    return not out.strip() or (fam == DEBIAN and any(
        line.strip() == "Candidate: (none)" for line in out.splitlines()))


def installable(key, fam: str) -> bool:
    """Whether `fam` names a package for `key` that this machine can install.

    For a nudge that is optional, which is better left unsaid than printed
    with nothing to run. A hard requirement goes through `install_steps`
    instead, which says why a package is missing from the command.
    """
    return bool(names([key], fam)) and not unavailable(key, fam)


# The doc section that stays right for a distribution this table does not
# list. Named, not linked: these are terminal messages, and the one-link rule
# in .claude/rules/user-messages.md keeps URLs out of message bodies.
PLUGINS_SECTION = ('the "Plugin dependencies and validation" section of '
                   "docs/dolby-to-pipewire.md")
README_INSTALL_SECTION = "the README's Install section"


def install_steps(keys, see: str = PLUGINS_SECTION, indent: str = "",
                  restart: str = "") -> tuple[tuple[str, str], ...]:
    """How to install `keys` here, as ``(cprint style, text)`` pairs.

    Unindented: each consumer owns its own margin — ``print_install_hint``
    adds two spaces, ``doctor.emit_check`` prints a ``CheckResult``'s steps
    under a nine-space gutter, and ``console.run_guarded`` renders a raised
    failure's ``next_step``. One builder for all three, which is what stops
    the same remedy being worded three ways.

    One command when os-release places the reader, every family's when it
    doesn't: a reader on Void or Solus gets nothing from a `sudo apt` line,
    and everyone else gets a wall of commands to find themselves in.

    ``see`` names the doc section that stays right for a distribution this
    table does not list, and it is a parameter because the two kinds of
    dependency live in different sections — sending someone whose numpy is
    missing to the plugin section is the same wrong answer as naming the wrong
    package.

    ``indent`` is for the caller whose own printer already applies a margin
    and who still wants these lines to sit *under* a lead-in ("Install
    them:") rather than beside it. Left to the caller because the margin is a
    property of where the remedy is being printed, not of the remedy.

    ``restart`` is the PipeWire restart command, from a caller whose own
    lines don't end on one. On NixOS a plugin change reaches the running
    daemon only after it, so it follows the rebuild there; elsewhere, and for
    a caller that prints its own restart, it stays out.
    """
    out: list[tuple[str, str]] = []
    fam = family()
    if fam:
        command = install_command(keys, fam)
        covered = _covered(keys, fam)
        for key in keys:
            if key in covered and (key, fam) in CAVEATS:
                out.append(("dim", f"({CAVEATS[(key, fam)]})"))
        if command:
            # Just the command. A reader we could place needs no note about
            # the distributions they are not on, and the docs pointer earns
            # its line only where we have nothing better — here it would push
            # an actionable error screen further down for no one's benefit. A
            # wrong guess is self-announcing: `sudo apt` on a Fedora box needs
            # no caption.
            out.append(("cta", command))
        # Every key the command could not carry, so a shorter command than the
        # reader expected is explained rather than just shorter — and every
        # caveat on a key it did carry, so a command that resolves but does
        # not deliver says so.
        declarative = [k for k in keys if fam == NIXOS
                       and k not in covered and k in _NIXOS_SYSTEM]
        for key in keys:
            if key in declarative:
                continue        # folded into the one instruction below
            if key not in covered:
                out.append(("dim", f"({UNPACKAGED.get((key, fam), key)})"))
        if declarative:
            # One instruction per destination, and the rebuild on its own line
            # so it stays pasteable. Plugins and EasyEffects go to different
            # options: the daemon's plugin list is no place for an
            # application the reader launches themselves.
            # Not "NixOS installs these": the reader is on NixOS, since this
            # line only prints once os-release has placed them, and "these" is
            # wrong whenever the list holds one package.
            for body in _nixos_bodies(declarative):
                out.append(("dim", "(a configuration change, not an install"
                                   f" — {body})"))
            out.append(("cta", "sudo nixos-rebuild switch"))
            # Only for a caller whose own lines don't restart PipeWire: a
            # plugin change reaches the daemon after that (`_NIX_RESTART`).
            if restart and any(k in _NIXOS_DAEMON_KEYS for k in declarative):
                out.append(("cta", restart))
        if out:
            return tuple((style, f"{indent}{text}") for style, text in out)
    for label, alt in install_commands(keys):
        out.append(("cta", f"{label}: {alt}"))
    # Grouped by note rather than walked as a sorted dict: keyed on (key,
    # family) the lines interleave, openSUSE's Calf landing between two NixOS
    # ones. The same sentence also repeats per family and per package, so
    # "the pipewire package itself carries pw-cli and pw-dump" would print
    # three times over and read as three different facts.
    grouped: dict[str, list[str]] = {}

    def note(text, label):
        seen = grouped.setdefault(text, [])
        if label not in seen:
            seen.append(label)

    for gap_fam in FAMILIES:
        declarative = [k for k in keys if gap_fam == NIXOS
                       and k in _NIXOS_SYSTEM and (k, gap_fam) in UNPACKAGED]
        # Split like the placed path above, and for the same reason.
        for body in _nixos_bodies(declarative, _NIX_REBUILD):
            note(body, LABELS[gap_fam])
        for key in keys:
            if key in declarative:
                continue
            if (key, gap_fam) in UNPACKAGED:
                note(UNPACKAGED[(key, gap_fam)], LABELS[gap_fam])
    for text, labels in grouped.items():
        out.append(("dim", f"({', '.join(labels)}: {text})"))
    out.append(("dim", f"(on another distribution, see {see})"))
    return tuple((style, f"{indent}{text}") for style, text in out)


def system_python() -> str:
    """The interpreter this machine's system Python packages install for.

    ``/usr/bin/python3`` wherever a family names a system package, except on
    FreeBSD: python3 is a port there, and `_freebsd_ports_python` finds it
    under ``/usr/local``. NixOS has no such path, and the probe below then
    finds nothing to ask.

    Keyed on the running OS, not on `family()`: the probe runs on this
    machine even when ``ATMOS_HOST_ROOT`` re-roots ``/etc/os-release``.
    """
    if host.is_freebsd():
        return str(_freebsd_ports_python() or _FREEBSD_PYTHON_DIR / "python3")
    return "/usr/bin/python3"


# The oldest Python these scripts run on: RHEL, Rocky and Alma 9's.
MIN_PYTHON = (3, 9)


def system_python_has(modules) -> bool:
    """True when the distribution's own Python imports every one of
    `modules` and is new enough to run these scripts.

    Asked only after this process failed to import one of them, so a True
    means this run is on another interpreter, such as Homebrew's, pyenv's or
    a virtualenv's, which doesn't see the distribution's packages. Naming
    the install command to that reader is a loop, because the packages are
    already installed and the next run fails the same way (issue #111).

    This process's isolation flags go to the probe too. Without them,
    ``/usr/bin/python3 -s`` with numpy only in the user site would be told
    that the system Python has numpy.
    """
    flags = [flag for flag, on in (("-I", sys.flags.isolated),
                                   ("-E", sys.flags.ignore_environment),
                                   ("-s", sys.flags.no_user_site),
                                   ("-S", sys.flags.no_site)) if on]
    # Old enough a Python can have both and still not run these scripts:
    # RHEL 8's is 3.6. The check is written so 3.6 parses it.
    probe = (f"import sys, {', '.join(modules)}; "
             f"sys.exit(sys.version_info < {MIN_PYTHON!r})")
    try:
        proc = tool_env.run([system_python(), *flags, "-c", probe],
                            capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def lv2_loader_steps(built_without: bool = False, indent: str = "",
                     line: str = "", then=()
                     ) -> tuple[tuple[str, str], ...]:
    """How to get PipeWire's LV2 loader here, as ``(cprint style, text)``.

    ``line`` is PipeWire's own error, printed first and verbatim: it is the
    journal line a reader searches for, and wrapped prose would split it.
    ``then`` is the caller's follow-up (restart, or re-run), dropped when no
    package can help, since there is then nothing to follow up.

    Unlike `install_steps`, a reader we can't place gets no list of every
    family: here the families' rows are mostly "already installed", and the
    one sentence that holds everywhere says more. A row is printed only where
    `installable` says the package manager has it, so Debian, Ubuntu 24.04
    and EL readers get that sentence too, not a name apt or dnf would reject.
    ``built_without`` is a PipeWire whose filter-chain module says it was
    compiled without LV2, which no package changes. A restart belongs in
    ``then``: a conf PipeWire already skipped loads only on the next one.
    """
    said = (("dim", f"{indent}PipeWire said: {line}"),) if line else ()
    if built_without:
        return said + (("dim", f"{indent}(this PipeWire was built without LV2 "
                               "support, and no package adds it)"),)
    fam = family()
    # A family that needs a port rebuild has an answer no package name gives,
    # so say that instead of sending the reader to an index that has none.
    specific = UNPACKAGED.get((PW_LV2_LOADER, fam)) if fam else None
    if fam == FREEBSD:
        return said + (("dim", f"{indent}{specific}."),
                       ("dim", f"{indent}({_FREEBSD_LSP_TOO_OLD})"),
                       ("cta", f"{indent}{FREEBSD_USE_EASYEFFECTS}."))
    if specific and specific != LV2_LOADER_GENERIC:
        fix = (("cta", f"{indent}{specific}."),)
    elif fam and installable(PW_LV2_LOADER, fam):
        fix = install_steps([PW_LV2_LOADER], indent=indent)
    else:
        # The action itself here, not a note beside a command.
        fix = (("cta", f"{indent}{LV2_LOADER_GENERIC[0].upper()}"
                       f"{LV2_LOADER_GENERIC[1:]}."),)
    return said + fix + tuple((style, f"{indent}{text}")
                              for style, text in then)


def print_install_hint(keys, cprint, see: str = PLUGINS_SECTION,
                       restart: str = "") -> None:
    """Print `install_steps` at this project's two-space message margin.

    Takes the caller's `cprint` for the reason `lib.doctor`'s printers do —
    this module is stdlib-only and imported by both PipeWire scripts, and an
    `import console` here would close a cycle.
    """
    for style, text in install_steps(keys, see, restart=restart):
        cprint(style, f"  {text}")
