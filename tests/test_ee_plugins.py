"""The plugin packages EasyEffects needs for our presets (issue #194)."""

import subprocess
from types import SimpleNamespace

import pytest

import dolby_to_easyeffects

from lib import console, ee_paths, ee_plugins, host, packages, tool_env
from lib.doctor import DOCTOR_FAIL, DOCTOR_PASS, DOCTOR_WARN
from lib.report import doctor_run, environment
from tests.conftest import write_synthetic_tuning_xml

LSP, CALF = packages.LSP_LV2, packages.CALF_LV2
LSP_MANIFEST = """@prefix plug: <http://lsp-plug.in/plugins/lv2/> .
plug:para_equalizer_x32_lr
\ta lv2:Plugin ;
plug:sc_mb_compressor_stereo
\ta lv2:Plugin ;
plug:sc_limiter_stereo
\ta lv2:Plugin ;
"""
CALF_MANIFEST = "<http://calf.sourceforge.net/plugins/BassEnhancer> a lv2:Plugin ;\n"


def _bundle(root, name, text):
    (root / f"{name}.lv2").mkdir(parents=True)
    (root / f"{name}.lv2" / "manifest.ttl").write_text(text)


def test_missing_native_names_each_absent_package(tmp_path):
    every = set(ee_plugins.EFFECTS)
    assert ee_plugins.missing_native(every, [tmp_path / "absent"]) == (LSP, CALF)
    _bundle(tmp_path / "a", "lsp-plugins", LSP_MANIFEST)
    dirs = [tmp_path / "a", tmp_path / "b"]
    assert ee_plugins.missing_native(every, dirs) == (CALF,)
    assert ee_plugins.missing_native({"limiter"}, dirs) == ()
    _bundle(tmp_path / "b", "calf", CALF_MANIFEST)
    assert ee_plugins.missing_native(every, dirs) == ()


def test_a_longer_plugin_name_does_not_count(tmp_path):
    _bundle(tmp_path, "lsp-plugins",
            LSP_MANIFEST.replace("sc_limiter_stereo", "sc_limiter_stereo_x"))
    assert ee_plugins.missing_native({"limiter"}, [tmp_path]) == (LSP,)


def test_effects_in_reads_a_preset():
    preset = {"output": {"plugins_order": [], "blocklist": [], "convolver#0": {},
                         "multiband_compressor#1": {}, "limiter#0": {}}}
    assert ee_plugins.effects_in(preset) == {"multiband_compressor", "limiter"}
    # A damaged preset of ours still gets its own FAIL line, not a traceback.
    assert ee_plugins.effects_in({"output": None}) == set()


@pytest.fixture
def native(monkeypatch):
    """A native EasyEffects at the path the test sets, not running."""
    state = {"binary": "/usr/bin/easyeffects", "pids": ""}
    monkeypatch.setattr(host, "re_rooted", lambda: False)
    monkeypatch.delenv("LV2_PATH", raising=False)
    monkeypatch.setattr(tool_env, "which", lambda _name: state["binary"])
    monkeypatch.setattr(ee_plugins.os.path, "realpath", lambda p, **_k: p)
    monkeypatch.setattr(
        tool_env, "run", lambda argv, **_k: subprocess.CompletedProcess(
            argv, 0, state["pids"], ""))
    monkeypatch.setattr(ee_plugins.Path, "exists", lambda _self: False)
    return state


EE_DIRS = [ee_plugins.Path(d) for d in ee_plugins.EE_LV2_DIRS]


def test_native_dirs_are_easyeffects_own_plus_lv2_path(native, monkeypatch):
    assert ee_plugins.native_lv2_dirs() == EE_DIRS
    # An entry EasyEffects can't resolve is harmless, and "~" isn't expanded.
    monkeypatch.setenv("LV2_PATH", "~nosuchuser/lv2:/opt/lv2")
    assert ee_plugins.native_lv2_dirs() == EE_DIRS + [
        ee_plugins.Path("~nosuchuser/lv2"), ee_plugins.Path("/opt/lv2")]
    for elsewhere in ("/nix/store/x-easyeffects/bin/easyeffects", None):
        native["binary"] = elsewhere
        assert ee_plugins.native_lv2_dirs() is None


def test_the_running_easyeffects_answers_with_its_own_lv2_path(
        native, fake_host, monkeypatch):
    """nixpkgs' wrapper sets LV2_PATH, which the caller's shell doesn't know.
    A running one makes the shell's irrelevant, set or not."""
    monkeypatch.setenv("LV2_PATH", "/only/in/this/shell")
    native.update(binary="/nix/store/x/bin/easyeffects", pids="77\n")
    fake_host("/proc/77/environ", "A=1\0LV2_PATH=/nix/store/lsp/lib/lv2\0")
    assert ee_plugins.native_lv2_dirs() == EE_DIRS + [
        ee_plugins.Path("/nix/store/lsp/lib/lv2")]
    fake_host("/proc/77/environ", "A=1\0")
    assert ee_plugins.native_lv2_dirs() == EE_DIRS
    # A Flatpak's names paths inside its sandbox, so it is no answer here.
    fake_host("/proc/77/environ", "FLATPAK_ID=x\0LV2_PATH=/app/lib/lv2\0")
    assert ee_plugins.native_lv2_dirs() is None


def test_an_easyeffects_in_a_container_is_not_the_hosts(
        native, fake_host, monkeypatch, tmp_path):
    native.update(binary=None, pids="77\n")
    fake_host("/proc/77/environ", "LV2_PATH=/x\0")
    assert ee_plugins.native_lv2_dirs() is not None
    real = ee_plugins.os.stat
    monkeypatch.setattr(
        ee_plugins.os, "stat", lambda p, **k: real(
            tmp_path if str(p).endswith("/proc/77/root") else p, **k))
    assert ee_plugins.native_lv2_dirs() is None


def test_flatpak_extensions(tmp_path, monkeypatch):
    roots = (tmp_path / "sys" / "app", tmp_path / "user" / "app")
    monkeypatch.setattr(ee_paths, "flatpak_install_roots", lambda: roots)
    assert ee_plugins.missing({"limiter"}, flatpak=True) is None
    active = roots[1] / ee_paths.FLATPAK_APP_ID / "current" / "active"
    active.mkdir(parents=True)
    name = ee_plugins.FLATPAK_EXTENSIONS[LSP]
    assert ee_plugins.missing({"limiter"}, flatpak=True) == (LSP,)
    assert ee_plugins.flatpak_install_args(LSP) == f"flathub {name}"
    # A per-user app uses a system-wide extension.
    extension = tmp_path / "sys/runtime" / name / "x86_64"
    (extension / "24.08").mkdir(parents=True)
    assert ee_plugins.missing({"limiter"}, flatpak=True) == ()
    # Only the branch the app names is mounted.
    (active / "metadata").write_text(
        "[Application]\nname=x\n\n[Extension org.freedesktop.LinuxAudio."
        "Plugins.LSP]\ndirectory=extensions/Plugins/LSP\nversion=25.08\n")
    assert ee_plugins.missing({"limiter"}, flatpak=True) == (LSP,)
    assert ee_plugins.flatpak_install_args(LSP) == f"flathub {name}//25.08"
    (extension / "25.08").mkdir()
    assert ee_plugins.missing({"limiter"}, flatpak=True) == ()


def test_fedoras_flatpak_names_its_own_extensions(tmp_path, monkeypatch):
    """Flathub's extension beside it is one this build never mounts. Groups as
    in src.fedoraproject.org/flatpaks/easyeffects."""
    monkeypatch.setattr(ee_paths, "flatpak_install_roots",
                        lambda: (tmp_path / "app",))
    active = tmp_path / "app" / ee_paths.FLATPAK_APP_ID / "current/active"
    active.mkdir(parents=True)
    ours = "org.fedoraproject.LinuxAudio.Plugins"
    (active / "metadata").write_text("".join(
        f"[Extension {ours}{name}]\nversion=f45\n\n"
        for name in ("", ".Calf", ".LSP", ".MDA")))
    flathubs = tmp_path / "runtime" / ee_plugins.FLATPAK_EXTENSIONS[LSP]
    (flathubs / "x86_64/f45").mkdir(parents=True)
    wanted = {"limiter", "bass_enhancer"}
    assert ee_plugins.missing(wanted, flatpak=True) == (LSP, CALF)
    assert ee_plugins.flatpak_install_args(LSP) == f"{ours}.LSP//f45"
    for name in ("LSP", "Calf"):
        (tmp_path / "runtime" / f"{ours}.{name}" / "x86_64/f45").mkdir(
            parents=True)
    assert ee_plugins.missing(wanted, flatpak=True) == ()


def test_of_two_flatpaks_the_per_user_one_answers(tmp_path, monkeypatch):
    """`flatpak run` starts that one, whichever build the other is."""
    roots = (tmp_path / "sys" / "app", tmp_path / "user" / "app")
    monkeypatch.setattr(ee_paths, "flatpak_install_roots", lambda: roots)
    flathub = (ee_plugins.FLATPAK_EXTENSIONS[LSP], "25.08")
    fedora = ("org.fedoraproject.LinuxAudio.Plugins.LSP", "f45")
    actives = [r / ee_paths.FLATPAK_APP_ID / "current/active" for r in roots]
    for active in actives:
        active.mkdir(parents=True)
    name, branch = flathub
    (tmp_path / "sys/runtime" / name / "x86_64" / branch).mkdir(parents=True)
    for system, user, absent in ((fedora, flathub, ()),
                                 (flathub, fedora, (LSP,))):
        for active, (name, branch) in zip(actives, (system, user)):
            (active / "metadata").write_text(
                f"[Extension {name}]\nversion={branch}\n")
        assert ee_plugins.missing({"limiter"}, flatpak=True) == absent


def test_status_and_steps(monkeypatch):
    monkeypatch.setattr(packages, "family", lambda: packages.ARCH)
    assert environment.missing_plugins_status(None, False) is None
    assert environment.missing_plugins_status((), False).status == DOCTOR_PASS
    check = environment.missing_plugins_status((LSP,), False)
    assert check.status == DOCTOR_FAIL and "Calf" not in check.detail
    steps = [text for _style, text in check.steps]
    assert "sudo pacman -S lsp-plugins-lv2" in steps
    assert "easyeffects --quit" in steps
    flat = [t for _s, t in environment.missing_plugins_steps((CALF,), True)]
    assert flat[0].endswith("org.freedesktop.LinuxAudio.Plugins.Calf")
    assert any("Bass Enhancer" in t for t in flat)


def test_nixos_is_not_sent_to_the_pipewire_daemons_option(monkeypatch):
    monkeypatch.setattr(packages, "family", lambda: packages.NIXOS)
    text = " ".join(t for _s, t in environment.missing_plugins_steps((LSP,), False))
    assert "extraLv2Packages" not in text and "easyeffects package" in text
    # Its UNPACKAGED rows don't make the run go on, either.
    assert environment.unpackaged_plugins((LSP, CALF), False) == ()


def test_the_command_leaves_out_what_the_distro_lacks(monkeypatch):
    """dnf installs nothing at all when it can't find one name."""
    monkeypatch.setattr(packages, "family", lambda: packages.FEDORA)
    monkeypatch.setattr(packages, "unavailable", lambda key, _fam: key == CALF)
    steps = [t for _s, t in environment.missing_plugins_steps((LSP, CALF), False)]
    assert "sudo dnf install lsp-plugins-lv2" in steps
    assert "(Your distribution has no package for Calf)" in steps


def test_no_quit_command_without_its_condition(monkeypatch):
    """With none running, `easyeffects --quit` starts it and doesn't return."""
    monkeypatch.setattr(packages, "family", lambda: packages.ARCH)
    for build in (environment.missing_plugins_steps,
                  environment.missing_plugins_error_steps):
        for flatpak in (False, True):
            texts = [t for _s, t in build((LSP,), flatpak)]
            quit_at = next(i for i, t in enumerate(texts) if "--quit" in t)
            assert "If EasyEffects is running" in texts[quit_at - 1]


def _missing(monkeypatch, family, absent, no_package=()):
    """EasyEffects can't find ``absent``, on a distribution whose package
    manager has none of ``no_package``."""
    monkeypatch.setattr(packages, "family", lambda: family)
    monkeypatch.setattr(packages, "unavailable",
                        lambda key, _fam: key in no_package)
    monkeypatch.setattr(ee_plugins, "missing", lambda *_: absent)
    monkeypatch.setattr(doctor_run, "_probe_ee_version", lambda **_:
                        doctor_run.EEProbe((8, 3, 3), True, None, False))


@pytest.mark.parametrize("family, absent, no_package", [
    (packages.SUSE, (CALF,), ()),               # by the UNPACKAGED table
    (packages.FEDORA, (CALF,), (CALF,)),        # by asking, as on RHEL
    (packages.FEDORA, (LSP, CALF), (LSP, CALF)),
])
def test_a_package_the_distro_lacks_only_warns(
        family, absent, no_package, monkeypatch):
    _missing(monkeypatch, family, absent, no_package)
    finding = doctor_run.require_effect_plugins(_args(), {"limiter"})
    assert finding.slug == "effects-skipped" and finding.ask
    assert environment.missing_plugins_status(absent, False).status == DOCTOR_WARN


def test_a_package_the_distro_has_still_stops_the_run(monkeypatch):
    """And the error names only what the reader can install."""
    _missing(monkeypatch, packages.SUSE, (LSP, CALF))
    with pytest.raises(RuntimeError) as stopped:
        doctor_run.require_effect_plugins(_args(), {"limiter", "bass_enhancer"})
    assert "Calf" not in str(stopped.value) + str(stopped.value.next_step)
    assert environment.missing_plugins_status(
        (LSP, CALF), False).status == DOCTOR_FAIL


def _args(**moved):
    return SimpleNamespace(**{"output_dir": ee_paths.DEFAULT_OUTPUT_DIR,
                              "irs_dir": ee_paths.DEFAULT_IRS_DIR, **moved})


@pytest.mark.parametrize("ours, here, answered, expected", [
    (True, True, False, True),      # both installed: the presets' own
    (False, True, True, False),     # ... a silent native one included
    (True, False, False, False),    # ours is gone: whichever answered
    (True, False, None, True),
])
def test_the_checked_install_is_the_one_that_reads_the_presets(
        ours, here, answered, expected, monkeypatch):
    monkeypatch.setattr(ee_paths, "USE_FLATPAK", ours)
    monkeypatch.setattr(ee_paths, "flatpak_app_installed", lambda: here)
    monkeypatch.setattr(tool_env, "which", lambda _n: here or None)
    monkeypatch.setattr(doctor_run, "_probe_ee_version", lambda **_:
                        doctor_run.EEProbe((8, 3, 3), True, None, answered))
    asked = []
    monkeypatch.setattr(
        ee_plugins, "missing",
        lambda effects, flatpak: asked.append((effects, flatpak)) or (LSP,))
    with pytest.raises(RuntimeError, match="LSP plugins.*no presets were"):
        doctor_run.require_effect_plugins(_args(), {"limiter"})
    assert asked == [({"limiter"}, expected)]


@pytest.mark.parametrize("answer", [(), None])
def test_present_or_unknown_plugins_never_stop_a_run(answer, monkeypatch):
    monkeypatch.setattr(ee_plugins, "missing", lambda *_: answer)
    monkeypatch.setattr(doctor_run, "_probe_ee_version", lambda **_:
                        doctor_run.EEProbe((8, 3, 3), True, None, False))
    doctor_run.require_effect_plugins(_args(), {"limiter"})


def test_presets_for_elsewhere_are_not_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_MISSING_PLUGINS", "lsp")
    doctor_run.require_effect_plugins(
        _args(output_dir=tmp_path, irs_dir=tmp_path), {"limiter"})


@pytest.mark.parametrize("name, flags, absent, refused", [
    ("DEV_SYNTH_SUBSYS_TEST.xml", [], "lsp", True),
    ("DEV_SYNTH_SUBSYS_TEST.xml", ["--skip-ee-check"], "lsp", False),
    # Only SoundWire presets carry the one effect Calf provides.
    ("DEV_SYNTH_SUBSYS_TEST.xml", [], "calf", False),
    ("SOUNDWIRE_SYNTH.xml", [], "calf", True),
    ("SOUNDWIRE_SYNTH.xml", ["--disable", "bass-enhancer"], "calf", False),
])
def test_a_refused_run_exits_1_and_writes_nothing(
        name, flags, absent, refused, monkeypatch, tmp_path, silence_console,
        capsys):
    silence_console(console)
    monkeypatch.setenv("DEMO_MISSING_PLUGINS", absent)
    monkeypatch.setattr(packages, "family", lambda: packages.ARCH)
    monkeypatch.setattr(doctor_run, "_probe_ee_version", lambda **_:
                        doctor_run.EEProbe((8, 3, 3), True, None, False))
    out, irs = tmp_path / "out", tmp_path / "irs"
    monkeypatch.setattr(ee_paths, "DEFAULT_OUTPUT_DIR", out)
    monkeypatch.setattr(ee_paths, "DEFAULT_IRS_DIR", irs)
    xml = write_synthetic_tuning_xml(tmp_path / name)
    rc = dolby_to_easyeffects.run_cli(
        [str(xml), "--no-reload", "--output-dir", str(out),
         "--irs-dir", str(irs), *flags])
    text = capsys.readouterr()
    assert bool(rc) is refused
    assert out.exists() is not refused and irs.exists() is not refused
    if refused:
        package = {"lsp": "lsp-plugins-lv2", "calf": "calf"}[absent]
        assert f"sudo pacman -S {package}" in text.out + text.err
        # The way past a wrong answer, which the case above shows works.
        assert "--skip-ee-check" in text.out + text.err
