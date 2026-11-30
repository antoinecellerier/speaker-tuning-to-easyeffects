"""lib/packages.py: which package name a message may print.

A wrong package name is worse than none — it installs cleanly and leaves the
chain exactly as broken — so the tests that matter here are the ones about
*not* answering: an unplaceable machine, and a package a distribution splits
differently from the one we happen to develop on.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from lib import packages


def _os_release(tmp_path, body: str):
    path = tmp_path / "os-release"
    path.write_text(body)
    return path


def test_id_places_the_common_families(tmp_path):
    for ident, expected in (("debian", packages.DEBIAN),
                            ("ubuntu", packages.DEBIAN),
                            ("fedora", packages.FEDORA),
                            ("arch", packages.ARCH),
                            ("opensuse-tumbleweed", packages.SUSE),
                            ("alpine", packages.ALPINE),
                            ("gentoo", packages.GENTOO),
                            ("freebsd", packages.FREEBSD),
                            ("nixos", packages.NIXOS)):
        path = _os_release(tmp_path, f'ID={ident}\nPRETTY_NAME="x"\n')
        assert packages.family(path) == expected, ident


def test_id_like_places_the_derivatives(tmp_path):
    """The reason ID_LIKE is read at all: the derivative list is unbounded.

    Mint, Pop!_OS, EndeavourOS, CachyOS and the rest each ship their own ID,
    and enumerating them is a losing game — they all declare a parent.
    """
    path = _os_release(tmp_path, 'ID=linuxmint\nID_LIKE="ubuntu debian"\n')
    assert packages.family(path) == packages.DEBIAN

    path = _os_release(tmp_path, "ID=someneworkdistro\nID_LIKE=arch\n")
    assert packages.family(path) == packages.ARCH


def test_freebsd_python_names_follow_the_running_interpreter(monkeypatch):
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: False)
    assert packages._freebsd_python_version() == (
        f"{packages.sys.version_info[0]}{packages.sys.version_info[1]}")
    monkeypatch.setattr(packages, "_freebsd_python_version", lambda: "313")
    assert packages.names(packages.PYTHON_KEYS, packages.FREEBSD) == [
        "py313-numpy", "py313-scipy", "py313-rich",
        "py313-rich-argparse"]


def _ports_bin(tmp_path, *names, link=None):
    bindir = tmp_path / "ports-bin"
    bindir.mkdir()
    for name in names:
        (bindir / name).write_text("")
    if link:
        (bindir / "python3").symlink_to(link)
    return bindir


def test_freebsd_ports_python_is_the_versioned_one_without_the_link(
        tmp_path, monkeypatch):
    """What FreeBSD 15.1 has after the README's `pkg install py312-numpy …`:
    `python3.12` and its `-config`, and no `python3`."""
    bindir = _ports_bin(tmp_path, "python3.9", "python3.12",
                        "python3.12-config")
    assert packages._freebsd_ports_python(bindir) == bindir / "python3.12"
    monkeypatch.setattr(packages, "_FREEBSD_PYTHON_DIR", bindir)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: True)
    assert packages.system_python() == str(bindir / "python3.12")
    assert packages._freebsd_python_version() == "312"


def test_freebsd_ports_python_prefers_the_one_this_run_is_on(tmp_path,
                                                             monkeypatch):
    """python3.11 is the default and 3.13 sits beside it, with no link: a run
    on 3.11 names py311 packages, which the repository has."""
    bindir = _ports_bin(tmp_path, "python3.11", "python3.13")
    monkeypatch.setattr(packages.sys, "executable", str(bindir / "python3.11"))
    assert packages._freebsd_ports_python(bindir) == bindir / "python3.11"
    monkeypatch.setattr(packages.sys, "executable", "/home/u/venv/bin/python")
    assert packages._freebsd_ports_python(bindir) == bindir / "python3.13"


def test_freebsd_ports_python_prefers_the_python3_link(tmp_path, monkeypatch):
    """With the `python3` package too, its link names the default, and the
    package names follow what it points at, not the highest version."""
    bindir = _ports_bin(tmp_path, "python3.11", "python3.13",
                        link="python3.11")
    assert packages._freebsd_ports_python(bindir) == bindir / "python3"
    monkeypatch.setattr(packages, "_FREEBSD_PYTHON_DIR", bindir)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: True)
    assert packages._freebsd_python_version() == "311"


def test_freebsd_package_names_ignore_the_ports_dir_off_freebsd(tmp_path,
                                                                monkeypatch):
    """Another OS printing FreeBSD's command has no ports Python to read."""
    bindir = _ports_bin(tmp_path, "python3.7")
    monkeypatch.setattr(packages, "_FREEBSD_PYTHON_DIR", bindir)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: False)
    assert packages._freebsd_python_version() == (
        f"{sys.version_info[0]}{sys.version_info[1]}")
    assert packages._freebsd_ports_python(tmp_path / "absent") is None


def test_system_python_follows_the_os_not_the_os_release(monkeypatch):
    """A fake host tree re-roots /etc/os-release, but the interpreter the
    probe runs is this machine's: FreeBSD's stays under /usr/local."""
    monkeypatch.setattr(packages, "family", lambda: packages.DEBIAN)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: True)
    monkeypatch.setattr(packages, "_freebsd_ports_python", lambda: None)
    assert packages.system_python() == "/usr/local/bin/python3"
    monkeypatch.setattr(packages, "family", lambda: packages.FREEBSD)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: False)
    assert packages.system_python() == "/usr/bin/python3"


def test_an_unplaceable_machine_gets_no_command(tmp_path):
    """Void, Solus, a container with no os-release — the ones still unnamed.

    NixOS used to stand here, and can't any more: it has a row, a `nix-shell`
    line and a `systemPackages` note of its own now, so leaving it as the
    example would have left this test guarding nothing. The representatives
    have to be distributions we genuinely cannot place.

    `""` has to travel all the way to an empty command: a family we cannot
    name must not fall back to whichever one this file happens to list first,
    because the reader would paste a package manager they do not have.
    """
    assert packages.family(tmp_path / "does-not-exist") == ""
    assert packages.family(_os_release(tmp_path, "ID=void\n")) == ""
    assert packages.family(_os_release(tmp_path, "ID=solus\n")) == ""
    assert packages.install_command([packages.LSP_LV2], "") == ""
    # ...and every family with a command to offer offers it instead, so they
    # can still act. NixOS is not one of them — it is spoken in prose by
    # `test_print_install_hint_falls_back_to_every_family`.
    offered = packages.install_commands([packages.LSP_LV2])
    assert [label for label, _command in offered] == [
        packages.LABELS[fam] for fam in packages.COMMAND_FAMILIES]


def test_quoting_and_junk_lines_survive_the_parse(tmp_path):
    path = _os_release(
        tmp_path,
        '# a comment\n\nID="fedora"\nPRETTY_NAME=\'Fedora Linux 43\'\n'
        "MALFORMED\n")
    assert packages.family(path) == packages.FEDORA
    assert packages.read_os_release(path)["PRETTY_NAME"] == "Fedora Linux 43"


@pytest.mark.parametrize("key", packages.COMPLETE_KEYS)
def test_every_family_has_a_name_for_every_key(key):
    """A half-filled row is the failure mode this table exists to prevent: the
    message would name five distributions and silently drop the sixth.

    Checked against `COMMAND_FAMILIES`, not `FAMILIES`: NixOS is out of this
    sweep because it has no `<prefix> <names>` command at all — its Python
    keys go through one `nix-shell` line and everything else through a
    `systemPackages` note — not because a row was forgotten there.
    """
    for fam in packages.COMMAND_FAMILIES:
        assert packages.names([key], fam), f"{key} missing for {fam}"


@pytest.mark.parametrize("fam", packages.FAMILIES)
@pytest.mark.parametrize("key", packages.ALL_KEYS)
def test_every_cell_is_either_a_name_or_a_spoken_gap(key, fam):
    """What `COMPLETE_KEYS` cannot cover: every key against every family.

    `COMPLETE_KEYS` only holds the keys no family is exempt from, so it stops
    watching exactly where the interesting rows start — Calf on openSUSE,
    `pw-cli` on Arch, rich-argparse on Alpine, all of NixOS. Each of those
    still owes the reader the other half: a line saying where the thing comes
    from. A cell in neither table is a key that drops out of the command
    without a word, which is a command that installs less than the reader was
    told it would — and reports success doing it.
    """
    assert packages.names([key], fam) or (key, fam) in packages.UNPACKAGED, \
        f"{key} on {fam} is neither named nor explained"


def test_a_gap_is_spoken_not_silently_dropped():
    """The failure the openSUSE Calf row taught: a name that doesn't resolve.

    `lv2-calf` exists only in Packman, so `zypper install lv2-lsp-plugins
    lv2-calf` fails to resolve on a stock system — and because both names ride
    one transaction, the reader ends up with neither. Dropping the key silently
    is the other half of the trap: the command then installs one package and
    reports success, and the chain still won't load. So the gap has to print.
    """
    assert packages.names([packages.CALF_LV2], packages.SUSE) == []
    assert (packages.CALF_LV2, packages.SUSE) in packages.UNPACKAGED

    lines: list[tuple[str, str]] = []
    orig = packages.family
    packages.family = lambda *a, **k: packages.SUSE
    try:
        packages.print_install_hint(
            [packages.LSP_LV2, packages.CALF_LV2],
            lambda style, text="": lines.append((style, text)))
    finally:
        packages.family = orig
    assert [t for s, t in lines if s == "cta"] == [
        "  sudo zypper install lv2-lsp-plugins"]
    assert any("Packman" in t for s, t in lines if s == "dim"), lines


def test_a_placed_reader_never_gets_another_family_command(monkeypatch):
    """The fallback is for a machine we could not place, and only that one.

    When every requested key is unpackaged for a known family, the helper used
    to fall through to the all-families list — handing an Arch reader
    `sudo apt install pipewire-bin`. `PW_TOOLS` on Fedora no longer exercises
    that (Fedora has `pipewire-utils` now), so the pairs asked for here are
    ones whose row is still genuinely empty: `spa-json-dump` on Arch, where it
    ships inside pipewire itself, and Calf on openSUSE, where it ships nowhere.
    """
    managers = ("apt", "dnf", "zypper", "pacman", "apk", "emerge", "nix-shell")
    for fam, keys in ((packages.ARCH, [packages.SPA_TOOLS]),
                      (packages.SUSE, [packages.CALF_LV2])):
        lines: list[tuple[str, str]] = []
        monkeypatch.setattr(packages, "family", lambda *a, **k: fam)
        packages.print_install_hint(
            keys, lambda style, text="": lines.append((style, text)))
        assert not any(m in t for _s, t in lines for m in managers), lines
        # Not silence either: the reader still learns where the thing lives.
        assert [s for s, _t in lines] == ["dim"], lines


def test_a_partial_row_drops_the_families_it_cannot_name():
    """`PW_TOOLS` is the deliberate exception, and must degrade, not guess.

    Four families ship a separate package for `pw-cli`/`pw-dump`; on Arch and
    Gentoo it ships inside pipewire itself. There the key has to vanish from
    the command rather than borrow another family's name — `pipewire-bin` does
    not exist on Arch, and a command that fails to resolve is worse than one
    line of prose saying where the tool comes from.
    """
    assert packages.PW_TOOLS not in packages.COMPLETE_KEYS
    assert packages.CALF_LV2 not in packages.COMPLETE_KEYS
    for fam, expected in ((packages.DEBIAN, "pipewire-bin"),
                          (packages.FEDORA, "pipewire-utils"),
                          (packages.SUSE, "pipewire-tools"),
                          (packages.ALPINE, "pipewire-tools")):
        assert packages.names([packages.PW_TOOLS], fam) == [expected], fam
    for fam in (packages.ARCH, packages.GENTOO, packages.NIXOS):
        assert packages.names([packages.PW_TOOLS], fam) == [], fam
    # And it folds into one command beside a key the family does have.
    assert packages.install_command(
        [packages.LV2INFO, packages.PW_TOOLS], packages.DEBIAN
    ) == "sudo apt install lilv-utils pipewire-bin"
    assert packages.install_command(
        [packages.LV2INFO, packages.PW_TOOLS], packages.ARCH
    ) == "sudo pacman -S lilv-tools"


def test_spa_tools_is_not_pipewire_tools_where_the_spec_splits_them():
    """One key for both would have named a package that fixes nothing.

    openSUSE's pipewire.spec puts `pw-cli` and `pw-dump` in `%files tools`
    (`pipewire-tools`) and `spa-json-dump` in `%files spa-tools`
    (`pipewire-spa-tools`), and Alpine splits them the same way. Conflating
    the two told an openSUSE reader whose `spa-json-dump` is missing to
    install `pipewire-tools` — which resolves, installs cleanly, and changes
    nothing, the exact shape of the wrong-sub-package trap this module exists
    to stop.
    """
    for fam in (packages.SUSE, packages.ALPINE):
        assert packages.names([packages.SPA_TOOLS], fam) == [
            "pipewire-spa-tools"], fam
        assert packages.names([packages.PW_TOOLS], fam) == [
            "pipewire-tools"], fam
    # Where one package carries both, both keys must land on that one name —
    # the split is openSUSE's and Alpine's, not something to invent elsewhere.
    for fam, expected in ((packages.DEBIAN, "pipewire-bin"),
                          (packages.FEDORA, "pipewire-utils")):
        assert packages.names([packages.PW_TOOLS], fam) == [expected], fam
        assert packages.names([packages.SPA_TOOLS], fam) == [expected], fam


def test_the_lv2_split_packages_are_not_the_base_ones():
    """The trap that made this module necessary.

    The README used to say LSP is `lsp-plugins` on Fedora and Arch. It is
    `lsp-plugins-lv2` on both — the base package does not ship the .lv2 bundle
    PipeWire loads, so the old advice installed something and left the chain
    just as unloadable. openSUSE reverses the word order again, and Calf and
    lilv each split differently.
    """
    assert packages.names([packages.LSP_LV2], packages.FEDORA) == [
        "lsp-plugins-lv2"]
    assert packages.names([packages.LSP_LV2], packages.ARCH) == [
        "lsp-plugins-lv2"]
    assert packages.names([packages.LSP_LV2], packages.SUSE) == [
        "lv2-lsp-plugins"]
    assert packages.names([packages.CALF_LV2], packages.FEDORA) == [
        "lv2-calf-plugins"]
    # lv2info is in `lilv-tools` on Arch, not `lilv` as on Fedora/openSUSE.
    assert packages.names([packages.LV2INFO], packages.ARCH) == ["lilv-tools"]


def test_install_command_uses_each_family_package_manager():
    assert packages.install_command(
        [packages.LSP_LV2, packages.CALF_LV2], packages.DEBIAN
    ) == "sudo apt install lsp-plugins-lv2 calf-plugins"
    assert packages.install_command(
        [packages.LV2INFO], packages.ARCH) == "sudo pacman -S lilv-tools"


def test_install_steps_is_unindented_and_the_hint_owns_the_margin(monkeypatch):
    """The margin belongs to the caller, and there is more than one now.

    `install_steps` is the primitive: a `CheckResult`'s steps print under the
    doctor's gutter, a raised failure's `next_step` under none, and only
    `print_install_hint` under this project's two-space message margin. If the
    two drift apart the same remedy starts being worded — or indented — two
    ways, which is what having one builder was for. So the whole difference
    between them must stay exactly `"  "`, on every line, in every branch:
    placed with a command, placed with a gap, NixOS, and unplaceable.
    """
    keys = [packages.LSP_LV2, packages.CALF_LV2]
    for fam in (packages.DEBIAN, packages.SUSE, packages.NIXOS, ""):
        monkeypatch.setattr(packages, "family", lambda *a, **k: fam)
        lines: list[tuple[str, str]] = []
        packages.print_install_hint(
            keys, lambda style, text="": lines.append((style, text)))
        steps = packages.install_steps(keys)
        assert steps, fam
        assert all(text == text.lstrip() for _style, text in steps), fam
        assert lines == [(style, f"  {text}") for style, text in steps], fam


def test_a_gentoo_caveat_prints_after_the_command_not_instead_of_it(monkeypatch):
    """An atom that resolves and still builds without the .lv2 bundle.

    `media-plugins/calf` is the right atom and `emerge` installs it happily,
    but USE=lv2 is off by default — so the reader lands in the trap a wrong
    sub-package sets elsewhere: a clean install and a chain that still won't
    load. The command is right as far as it goes, which is why the caveat
    rides after it instead of replacing it; dropping the command would send a
    Gentoo reader looking for a package that is right there.
    """
    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.GENTOO)
    packages.print_install_hint(
        [packages.LSP_LV2, packages.CALF_LV2],
        lambda style, text="": lines.append((style, text)))
    assert [t for s, t in lines if s == "cta"] == [
        "  sudo emerge media-libs/lsp-plugins media-plugins/calf"]
    assert any("USE=lv2" in t for s, t in lines if s == "dim"), lines
    # And no caveat where the ebuild already answers: lsp-plugins has `+lv2`,
    # so a note there would be a warning about nothing.
    assert (packages.LSP_LV2, packages.GENTOO) not in packages.CAVEATS


def test_nixos_gets_a_shell_for_python_and_a_note_for_the_daemon(monkeypatch):
    """A `nix-shell` does not reach the PipeWire daemon.

    The script's own imports live inside the shell, so `nix-shell -p
    python3.withPackages` is a real, pasteable answer for numpy and scipy. An
    LV2 plugin installed into that same shell is invisible to the daemon that
    has to load it, so a command there would be confidently wrong — worse than
    the silence this module refuses elsewhere, because it looks like it worked.
    Those keys get the attribute name and the option to add it to instead,
    and the only command printed beside them is the `nixos-rebuild switch` that
    makes that edit take effect — never a `nix-shell` carrying the plugin.
    """
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.NIXOS)

    lines: list[tuple[str, str]] = []
    packages.print_install_hint(
        [packages.NUMPY, packages.SCIPY],
        lambda style, text="": lines.append((style, text)))
    assert [t for s, t in lines if s == "cta"] == [
        '  nix-shell -p "python3.withPackages (ps: with ps; '
        '[ numpy scipy ])"']

    lines.clear()
    packages.print_install_hint(
        [packages.LSP_LV2],
        lambda style, text="": lines.append((style, text)))
    assert [t for s, t in lines if s == "cta"] == ["  sudo nixos-rebuild switch"]
    assert not any("nix-shell" in t for s, t in lines if s == "cta"), lines
    assert any("services.pipewire.extraLv2Packages" in t
               for s, t in lines if s == "dim"), lines


def test_a_nixos_plugin_change_ends_on_the_restart_its_caller_asks_for(
        monkeypatch):
    """The running daemon keeps its LV2_PATH until PipeWire restarts, so a
    caller whose own lines don't restart it passes `restart`. On NixOS it
    follows the rebuild, for plugins only; elsewhere it isn't printed."""
    restart = "systemctl --user restart pipewire pipewire-pulse"
    lines: list[tuple[str, str]] = []
    note = lambda style, text="": lines.append((style, text))
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.NIXOS)
    packages.print_install_hint([packages.LSP_LV2], note, restart=restart)
    assert [t for s, t in lines if s == "cta"] == [
        "  sudo nixos-rebuild switch", f"  {restart}"], lines

    lines.clear()
    packages.print_install_hint([packages.EASYEFFECTS], note, restart=restart)
    assert not any(restart in t for _s, t in lines), lines

    lines.clear()
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.DEBIAN)
    packages.print_install_hint([packages.LSP_LV2], note, restart=restart)
    assert not any(restart in t for _s, t in lines), lines


def test_a_nixos_plugin_goes_where_the_daemon_looks(monkeypatch):
    """An LV2 plugin and EasyEffects go to different NixOS options.

    The PipeWire user service's LV2_PATH is built from
    `services.pipewire.extraLv2Packages` alone, so the daemon never sees a
    plugin in `environment.systemPackages`, and the lv2info checks search the
    daemon's path too. EasyEffects is an application, so the daemon's plugin
    list is no place for it, even when one request asks for both.
    """
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.NIXOS)
    lines: list[tuple[str, str]] = []
    packages.print_install_hint(
        [packages.LSP_LV2, packages.EASYEFFECTS],
        lambda style, text="": lines.append((style, text)))
    dims = [t for s, t in lines if s == "dim"]
    plugin = [t for t in dims if "pkgs.lsp-plugins" in t]
    app = [t for t in dims if "pkgs.easyeffects" in t]
    assert len(plugin) == 1 and len(app) == 1, dims
    assert "services.pipewire.extraLv2Packages" in plugin[0], dims
    assert "environment.systemPackages" not in plugin[0], dims
    assert "environment.systemPackages" in app[0], dims
    assert "extraLv2Packages" not in app[0], dims
    # One rebuild for both destinations.
    assert [t for s, t in lines if s == "cta"] == [
        "  sudo nixos-rebuild switch"], lines

    # The unplaced fallback says the same per destination.
    monkeypatch.setattr(packages, "family", lambda *a, **k: "")
    lines.clear()
    packages.print_install_hint(
        [packages.LSP_LV2, packages.EASYEFFECTS],
        lambda style, text="": lines.append((style, text)))
    dims = [t for s, t in lines if s == "dim"]
    assert any("extraLv2Packages" in t and "pkgs.lsp-plugins" in t
               and "pkgs.easyeffects" not in t for t in dims), dims
    assert any("pkgs.easyeffects" in t and "extraLv2Packages" not in t
               for t in dims), dims


def test_the_daemon_reason_is_given_only_where_it_is_the_reason():
    """NixOS's note explains itself, and the explanation has to be true.

    An LV2 plugin installed into a `nix-shell` is invisible to the PipeWire
    daemon that has to load it — that is why the route is declarative. It is
    not why EasyEffects is: that is an application the reader launches, and it
    wants to be in their environment for the ordinary reason. One sentence
    covering both would be a reason that is only half a reason, on the family
    where this tool is otherwise most careful to say why.
    """
    lines: list[tuple[str, str]] = []
    orig = packages.family
    packages.family = lambda *a, **k: packages.NIXOS
    try:
        packages.print_install_hint(
            [packages.LSP_LV2],
            lambda style, text="": lines.append((style, text)))
        assert any("PipeWire daemon" in t for _s, t in lines), lines
        assert any("a nix-shell doesn't reach" in t for _s, t in lines), lines

        lines.clear()
        packages.print_install_hint(
            [packages.EASYEFFECTS],
            lambda style, text="": lines.append((style, text)))
        assert any("environment.systemPackages" in t for _s, t in lines), lines
        assert not any("PipeWire daemon" in t for _s, t in lines), lines
        assert not any("nix-shell" in t for _s, t in lines), lines
        assert not any("restart pipewire" in t for _s, t in lines), lines
    finally:
        packages.family = orig


def test_alpine_has_no_rich_argparse_and_the_command_drops_it(monkeypatch):
    """`apk add` fails the whole transaction on one unknown name.

    There is no `py3-rich-argparse` in Alpine's repositories. Naming it beside
    the packages that do exist would not cost the reader one nicety — it would
    abort the install and leave them with none of them. That is the openSUSE
    Calf trap again, on a different package manager, which is why the row is
    short and the gap is spoken.
    """
    assert packages.names([packages.RICH_ARGPARSE], packages.ALPINE) == []
    assert (packages.RICH_ARGPARSE, packages.ALPINE) in packages.UNPACKAGED
    assert packages.install_command(
        [packages.RICH, packages.RICH_ARGPARSE], packages.ALPINE
    ) == "sudo apk add py3-rich"

    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.ALPINE)
    packages.print_install_hint(
        [packages.RICH, packages.RICH_ARGPARSE],
        lambda style, text="": lines.append((style, text)))
    assert [t for s, t in lines if s == "cta"] == ["  sudo apk add py3-rich"]
    assert any("rich-argparse" in t for s, t in lines if s == "dim"), lines


def test_print_install_hint_forwards_the_readme_section_it_was_given(monkeypatch):
    """The pointer is a parameter for a reason, and nothing was checking it.

    Two kinds of dependency live in two different README sections — the LV2
    plugins in one, the Python modules in another — and `print_install_hint`
    only passes the caller's `see` through. Crossed, the two would still print
    a plausible line: someone whose numpy is missing gets sent to the plugin
    section, reads about lsp-plugins, and finds nothing about the thing that
    actually stopped the run. That is the wrong-package trap one layer up, and
    it would be as silent.

    Stubbed to an unplaceable machine because that is the only branch that
    prints the pointer at all: a reader we could place gets the command and
    nothing else.
    """
    monkeypatch.setattr(packages, "family", lambda *a, **k: "")
    sections = (packages.PLUGINS_SECTION, packages.README_INSTALL_SECTION)
    for keys, see in (([packages.LSP_LV2], packages.PLUGINS_SECTION),
                      ([packages.NUMPY], packages.README_INSTALL_SECTION)):
        lines: list[tuple[str, str]] = []
        packages.print_install_hint(
            keys, lambda style, text="": lines.append((style, text)), see)
        pointer = [t for _s, t in lines if "another distribution" in t]
        assert len(pointer) == 1, lines
        assert see in pointer[0]
        assert not any(other in pointer[0] for other in sections
                       if other != see), pointer

    # And the default is the plugin section, so the callers that don't say
    # keep pointing where they always did.
    lines = []
    packages.print_install_hint([packages.LSP_LV2],
                                lambda style, text="": lines.append((style, text)))
    assert any(packages.PLUGINS_SECTION in t for _s, t in lines), lines


def test_print_install_hint_falls_back_to_every_family(monkeypatch):
    """No `cprint` line may carry a command for a machine we couldn't place.

    The count is one per *command* family, not one per family: NixOS has no
    `<prefix> <names>` line for an LV2 plugin at all, so `len(FAMILIES)` would
    demand a command this module is deliberately not inventing. It owes the
    NixOS reader prose instead, and that still has to be there.
    """
    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(packages, "family", lambda *a, **k: "")
    packages.print_install_hint([packages.LSP_LV2],
                                lambda style, text="": lines.append((style, text)))
    commands = [t for s, t in lines if s == "cta"]
    assert len(commands) == len(packages.COMMAND_FAMILIES)
    assert any("zypper" in c for c in commands)
    assert not any(packages.LABELS[packages.NIXOS] in c for c in commands)
    assert any("services.pipewire.extraLv2Packages" in t
               for s, t in lines if s == "dim"), lines

    lines.clear()
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.FEDORA)
    packages.print_install_hint([packages.LSP_LV2],
                                lambda style, text="": lines.append((style, text)))
    commands = [t for s, t in lines if s == "cta"]
    assert commands == ["  sudo dnf install lsp-plugins-lv2"]
    # And nothing else. A reader we placed does not need a caption naming the
    # distributions they are not on, and this prints on an error screen where
    # every extra line pushes the next step further down.
    assert [t for s, t in lines if s == "dim"] == []


@pytest.mark.parametrize("apt_says,absent", [
    ("", True),
    ("python3-rich-argparse:\n  Installed: (none)\n  Candidate: (none)\n"
     "  Version table:\n", True),
    ("python3-rich-argparse:\n  Installed: (none)\n  Candidate: 1.6.0-2\n",
     False),
], ids=["unknown-name", "no-candidate", "installable"])
def test_apt_decides_whether_rich_argparse_is_installable(
        monkeypatch, apt_says, absent):
    """Debian 12 and Ubuntu 24.04 and older have no python3-rich-argparse
    (#111), and apt aborts the whole install over one name it cannot find.
    Debian 13 and Ubuntu 25.04 and later have it.

    apt says "absent" two ways: nothing at all for a name it has never
    heard of, and `Candidate: (none)` for one it knows but cannot install.
    """
    from lib import tool_env
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, apt_says, "")

    monkeypatch.setattr(tool_env, "run", fake_run)
    assert packages.unavailable(packages.RICH_ARGPARSE,
                                packages.DEBIAN) is absent
    assert packages.installable(packages.RICH_ARGPARSE,
                                packages.DEBIAN) is not absent
    assert seen == [["apt-cache", "policy", "python3-rich-argparse"]] * 2


def test_installable_is_false_where_the_family_has_no_package():
    assert not packages.installable(packages.RICH_ARGPARSE, packages.ALPINE)
    assert packages.installable(packages.RICH, packages.ALPINE)


@pytest.mark.parametrize("fam,key,returncode,stdout,absent", [
    ("fedora", "rich", 0, "", True),
    ("fedora", "rich", 0, "14.3.2\n", False),
    ("fedora", "rich", 1, "", False),
    ("suse", "scipy", 104, "No matching items found.\n", True),
    ("suse", "scipy", 0, "S | Name | ...\n", False),
    ("suse", "scipy", 106, "", False),
], ids=["dnf-empty", "dnf-match", "dnf-no-cache", "zypper-104",
        "zypper-match", "zypper-skipped-repo"])
def test_dnf_and_zypper_answers_read_as_their_source_says(
        monkeypatch, fam, key, returncode, stdout, absent):
    """dnf aborts the whole install over one unknown name, as apt does, and
    RHEL, Rocky and Alma have python3-rich and python3-rich-argparse only
    from EPEL. zypper run by hand installs the rest, but a tip naming a
    package it can't find is still a line with nothing to run.

    Each asks for providers, as `install` resolves them: openSUSE's
    python3-rich is a provide of python313-rich. dnf repoquery says "none"
    as empty output with exit 0, and exit 1 when it has no cache. zypper
    says it with exit 104, and 106 when it skipped a repository.
    """
    from lib import tool_env
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    monkeypatch.setattr(tool_env, "run", fake_run)
    assert packages.unavailable(key, fam) is absent
    name = packages.names([key], fam)[0]
    assert seen[0][-1] == name
    # dnf's --whatprovides takes the name as its value. Anywhere but last it
    # swallows the next option, and dnf5 then prints nothing for a package
    # it has (seen on Fedora 44).
    assert seen[0][-2] == ("--whatprovides" if fam == "fedora"
                           else "--provides")


def test_only_known_gaps_are_asked_about(monkeypatch):
    """Arch, Alpine, Gentoo and NixOS have no known gap, and each says "not
    found" in words nobody here has checked. Where a family is asked, only
    about the packages some release of it lacks: an apt that never ran
    `apt update` prints nothing for any name, which for a required package
    would read as "this distribution has no numpy".
    """
    from lib import tool_env

    def fake_run(argv, **kwargs):
        raise AssertionError(f"asked the machine: {argv}")

    monkeypatch.setattr(tool_env, "run", fake_run)
    for fam in (packages.ARCH, packages.ALPINE, packages.GENTOO,
                packages.NIXOS):
        for key in packages.PYTHON_KEYS:
            assert not packages.unavailable(key, fam), (key, fam)
    for fam, key in ((packages.DEBIAN, packages.NUMPY),
                     (packages.DEBIAN, packages.SCIPY),
                     (packages.DEBIAN, packages.RICH),
                     (packages.FEDORA, packages.NUMPY),
                     (packages.FEDORA, packages.SCIPY),
                     (packages.SUSE, packages.NUMPY),
                     (packages.SUSE, packages.RICH)):
        assert not packages.unavailable(key, fam), (key, fam)


def test_an_unanswered_apt_query_keeps_the_package(monkeypatch):
    """Not knowing is not "absent". The name is right on the family's
    current release, so a missing or failing apt-cache keeps it."""
    from lib import tool_env

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(tool_env, "run", missing)
    assert not packages.unavailable(packages.RICH_ARGPARSE, packages.DEBIAN)
    monkeypatch.setattr(tool_env, "run", lambda argv, **kwargs:
                        subprocess.CompletedProcess(argv, 100, "", "E: x"))
    assert not packages.unavailable(packages.RICH_ARGPARSE, packages.DEBIAN)


@pytest.mark.parametrize("returncode,has", [(0, True), (1, False)])
@pytest.mark.parametrize("freebsd,python", [
    (False, "/usr/bin/python3"), (True, "/usr/local/bin/python3")])
def test_system_python_has_asks_the_system_interpreter(monkeypatch, freebsd,
                                                       python, returncode, has):
    from lib import tool_env
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, returncode, b"", b"")

    monkeypatch.setattr(tool_env, "run", fake_run)
    monkeypatch.setattr(packages.host, "is_freebsd", lambda: freebsd)
    monkeypatch.setattr(packages, "_freebsd_ports_python", lambda: None)
    assert packages.system_python_has(("numpy", "scipy")) is has
    assert seen == [[python, "-c",
                     "import sys, numpy, scipy; "
                     "sys.exit(sys.version_info < (3, 9))"]]


def test_system_python_has_is_false_without_a_system_interpreter(monkeypatch):
    """NixOS has no /usr/bin/python3, and a missing interpreter is a no."""
    from lib import tool_env

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(tool_env, "run", missing)
    assert not packages.system_python_has(("numpy",))


def test_system_python_has_forwards_this_process_isolation_flags(monkeypatch):
    """`/usr/bin/python3 -s` with numpy only in the user site must not be
    told that /usr/bin/python3 has numpy: the probe drops the user site too.
    """
    import sys
    from types import SimpleNamespace
    from lib import tool_env
    seen = []
    monkeypatch.setattr(sys, "flags", SimpleNamespace(
        isolated=0, ignore_environment=0, no_user_site=1, no_site=1))
    monkeypatch.setattr(tool_env, "run", lambda argv, **kwargs: (
        seen.append(argv) or subprocess.CompletedProcess(argv, 1)))
    assert not packages.system_python_has(("numpy",))
    assert seen[0][1:3] == ["-s", "-S"]


# --- PipeWire's LV2 loader (issue #123) -------------------------------------

def _steps_text(steps):
    return [text for _style, text in steps]


def test_the_freebsd_loader_remedy_does_not_end_on_run_again(monkeypatch):
    """Rebuilding PipeWire with LV2 is not the whole fix on FreeBSD, whose
    LSP plugins lack controls the chain sets, so no "then run this again"."""
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.FREEBSD)
    text = _steps_text(packages.lv2_loader_steps(
        then=(("cta", "Then run this command again."),)))
    assert "rebuild multimedia/pipewire with the LV2 option" in text[0]
    assert "lsp-plugins-lv2" in text[1]
    assert "use dolby_to_easyeffects.py instead" in text[2]
    assert "Then run this command again." not in text


def test_the_loader_name_prints_only_where_the_package_manager_has_it(
        monkeypatch):
    """Debian's apt has no libspa-0.2-modules-extra (the loader is in a
    package libpipewire depends on), and Ubuntu 24.04's PipeWire has no LV2
    support at all. The name is asked of apt before it is printed."""
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.DEBIAN)
    asked = []
    monkeypatch.setattr(packages, "unavailable",
                        lambda key, fam: asked.append(key) or True)
    text = " ".join(_steps_text(packages.lv2_loader_steps()))
    assert asked == [packages.PW_LV2_LOADER]
    assert "libspa-0.2-modules-extra" not in text
    assert "libspa-filter-graph-plugin-lv2.so" in text

    monkeypatch.setattr(packages, "unavailable", lambda key, fam: False)
    assert _steps_text(packages.lv2_loader_steps()) == [
        "sudo apt install libspa-0.2-modules-extra"]


def test_an_unplaced_machine_gets_one_sentence_not_every_familys_command(
        monkeypatch):
    """Most families' rows are "already installed", so the per-family list
    would be mostly wrong for the reader; the file names hold everywhere."""
    monkeypatch.setattr(packages, "family", lambda *a, **k: "")
    steps = packages.lv2_loader_steps()
    assert len(steps) == 1 and steps[0][0] == "cta"
    assert "dnf" not in steps[0][1] and "apt" not in steps[0][1]


def test_gentoo_is_told_the_use_flag_before_the_rebuild(monkeypatch):
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.GENTOO)
    text = _steps_text(packages.lv2_loader_steps())
    assert "USE=lv2" in text[0]
    assert text[-1] == "sudo emerge media-video/pipewire"


def test_a_pipewire_built_without_lv2_is_told_no_package_helps(monkeypatch):
    monkeypatch.setattr(packages, "family", lambda *a, **k: packages.FEDORA)
    monkeypatch.setattr(packages, "unavailable", lambda key, fam: False)
    text = " ".join(_steps_text(packages.lv2_loader_steps(built_without=True)))
    assert "no package adds it" in text
    assert "dnf" not in text
