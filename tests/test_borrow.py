"""Another model's tuning: listed when a source holds none of this laptop's,
and said when the XML passed is named for other hardware (`lib/dax/borrow.py`)."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import dolby_to_easyeffects
import dolby_to_pipewire
from lib import console, doctor, driver_package as dp
from lib.dax import borrow
from tests.conftest import write_synthetic_tuning_xml

_SPEAKER = ('<device_data><tuning_version value="{v}"/>'
            '<endpoint type="{type}"/></device_data>')
_CONDITION = "Don't use another model's tuning unless you know both"


def _xml(subsys: str, dev: str = "0285", prefix: str = "") -> str:
    return (f"{prefix}DEV_{dev}_SUBSYS_{subsys}_PCI_SUBSYS_"
            f"{subsys[4:]}{subsys[:4]}.xml")


@pytest.fixture
def laptop(fake_host, silence_console):
    """A laptop with an ALC285 whose subsystem is F111:000B, or as asked."""
    silence_console(console)

    def make(subsys="f111000b", vendor="10ec0285", name="Realtek ALC285"):
        fake_host("/proc/asound/card0/codec#0",
                  f"Codec: {name}\nVendor Id: 0x{vendor}\n"
                  f"Subsystem Id: 0x{subsys}\n")
    return make


def _store(tmp_path, *names, kind="internal_speaker", version=1):
    store = tmp_path / "store"
    store.mkdir(exist_ok=True)
    for name in names:
        (store / name).write_text(_SPEAKER.format(type=kind, v=version))
    return store


def _text(steps) -> str:
    return "\n".join(text for _style, text in steps)


# --- the list ----------------------------------------------------------------

def test_the_conditions_come_before_the_files_and_the_command_names_none(
        tmp_path, laptop):
    laptop()
    store = _store(tmp_path, _xml("F111000F"), _xml("F111010F"))
    text = _text(borrow.steps([store], store))
    assert text.index(_CONDITION) < text.index("F111:000F")
    assert text.index("F111:000F") < text.index("F111:010F")
    assert "dolby_to_easyeffects.py PATH_TO_XML" in text
    command = next(line for line in text.splitlines() if "python3" in line)
    assert "DEV_" not in command


def test_one_candidate_is_listed_never_picked(tmp_path, laptop):
    laptop()
    store = _store(tmp_path, _xml("F111000F"))
    with pytest.raises(FileNotFoundError, match="No matching DAX3") as exc:
        dolby_to_easyeffects.main(["--windows", str(store), "--dry-run",
                                   "--skip-ee-check"])
    assert "F111:000F" in _text(exc.value.next_step)


@pytest.mark.parametrize("name", [
    _xml("F111000F", dev="0257"),       # another chip
    _xml("17AA22E6"),                   # another vendor
    "SOUNDWIRE_MAN_025D_FUNC_1318_SUBSYS_000FF111.xml",
])
def test_only_the_same_chip_and_vendor_are_candidates(tmp_path, laptop, name):
    laptop()
    store = _store(tmp_path, name)
    assert borrow.steps([store], store) == ()


def test_a_tuning_for_another_endpoint_or_unreadable_is_no_candidate(
        tmp_path, laptop):
    laptop()
    store = _store(tmp_path, _xml("F111000F"), kind="headphone")
    (store / _xml("F111010F")).write_text("not xml")
    assert borrow.steps([store], store) == ()


def test_a_model_is_listed_once_by_its_newest_file(tmp_path, laptop):
    laptop()
    store = _store(tmp_path, _xml("F111000F"), version=3)
    newest = _xml("F111000F", prefix="INTELAUDIO_")
    _store(tmp_path, newest, version=9)
    text = _text(borrow.steps([store], store))
    assert text.count("F111:000F") == 1
    assert newest in text


@pytest.mark.parametrize("count,listed", [(8, True), (9, False)])
def test_a_long_list_is_counted_instead(tmp_path, laptop, count, listed):
    laptop()
    store = _store(tmp_path, *(_xml(f"F11101{i:02X}") for i in range(count)))
    text = _text(borrow.steps([store], store))
    assert _CONDITION in text
    assert ("F111:0100" in text) is listed
    assert (f"{count} tunings here" in text) is not listed


@pytest.mark.parametrize("hardware", ["none", "display", "soundwire"])
def test_nothing_is_offered_where_no_codec_can_be_matched(
        tmp_path, laptop, hardware, monkeypatch):
    if hardware != "none":
        laptop(**({"name": "Intel HDMI"} if hardware == "display" else {}))
    if hardware == "soundwire":
        monkeypatch.setattr(borrow.codecs, "get_soundwire_ids",
                            lambda: [("025D", "1318")])
    store = _store(tmp_path, _xml("F111000F"))
    assert borrow.steps([store], store) == ()
    assert borrow.mismatch(store / _xml("F111000F")) is None


@pytest.mark.parametrize("folders", [("a",), ("a", "b")])
def test_a_download_leads_with_the_wrong_download(tmp_path, laptop, folders):
    """One folder and several reach the error by different routes."""
    laptop()
    download = tmp_path / "bundle.zip"
    with zipfile.ZipFile(download, "w") as zf:
        for i, folder in enumerate(folders):
            zf.writestr(f"{folder}/{_xml(f'F111010{i}')}",
                        _SPEAKER.format(type="internal_speaker", v=1))
    tree = dp.unpack(download, cache_root=tmp_path / "cache")
    with pytest.raises(dp.NoTuningForThisDevice) as exc:
        dp.pick_xml(tree, download)
    assert "for this laptop (audio ID F111:000B)" in str(exc.value)
    assert "likely for another model" in str(exc.value)
    text = _text(exc.value.next_step)
    assert all(f"F111:010{i}" in text for i in range(len(folders)))


_EE, _PW = "dolby_to_easyeffects.py", "dolby_to_pipewire.py"


@pytest.mark.parametrize("argv,printed", [
    ([_EE], f"PY {_EE} PATH_TO_XML"),
    ([_PW, "dl.exe", "--no-activate"],
     f"PY {_PW} PATH_TO_XML --no-activate"),
    # A symlink to a checkout's script, with an installed command's name.
    (["/x/bin/dolby_to_pipewire", "dl.exe"],
     "PY /x/bin/dolby_to_pipewire PATH_TO_XML"),
    # --autoload takes an optional value, so the path can't follow it.
    ([_EE, "--autoload", "--windows", "DIR"],
     f"PY {_EE} PATH_TO_XML --autoload"),
    ([_EE, "--windows=DIR", "--profile", "music"],
     f"PY {_EE} PATH_TO_XML --profile music"),
    ([_EE, "--win", "DIR", "--prefix", "a b"],
     f"PY {_EE} PATH_TO_XML --prefix 'a b'"),
    # The fetcher takes no XML.
    (["tools/fetch_driver/get_lenovo_dax_xml.py", "--keep-exe"],
     f"python3 {_EE} PATH_TO_XML"),
])
def test_the_command_is_this_runs_own_with_the_xml_in_place(
        tmp_path, laptop, monkeypatch, argv, printed):
    laptop()
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "executable", "PY")
    store = _store(tmp_path, _xml("F111000F"))
    last = borrow.steps([store], store, Path("dl.exe"))[-1][1]
    assert last.strip() == printed


def test_an_installed_command_is_named_without_an_interpreter(
        tmp_path, laptop, monkeypatch):
    laptop()
    monkeypatch.setattr(borrow.invocation.paths, "is_checkout", lambda: False)
    monkeypatch.setattr(sys, "argv", ["/x/bin/dolby_to_pipewire", "dl.exe"])
    store = _store(tmp_path, _xml("F111000F"))
    last = borrow.steps([store], store, Path("dl.exe"))[-1][1]
    assert last.strip() == "/x/bin/dolby_to_pipewire PATH_TO_XML"


@pytest.mark.parametrize("folder", ["plain", "code$GetExtractPath$", "a b"])
def test_a_listed_path_on_a_mount_survives_a_paste(monkeypatch, folder):
    """The login is shown as `$USER`, which a shell expands only outside the
    quotes an innoextract tree needs for its `$`."""
    monkeypatch.setattr(doctor.getpass, "getuser", lambda: "ann")
    path = f"/run/media/ann/d/{folder}/a.xml"
    word = doctor.shell_word(path)
    assert "ann" not in word
    assert doctor.tilde(word) == word
    shown = subprocess.run(["sh", "-c", f"printf %s {word}"], text=True,
                           capture_output=True, env={"USER": "ann"})
    assert shown.stdout == path


# --- a passed XML ------------------------------------------------------------

def _run(main, tmp_path, capsys, name, *flags):
    xml = write_synthetic_tuning_xml(tmp_path / name)
    main([str(xml), "--dry-run", *flags])
    return capsys.readouterr().out


def _generate(*args):
    return _run(dolby_to_easyeffects.main, *args, "--skip-ee-check")


@pytest.mark.parametrize("name,said", [
    (_xml("F111000B"), None),
    (_xml("F111000B", prefix="HDAUDIO_"), None),
    (_xml("F111000F"), "(F111:000F; this laptop's is F111:000B)"),
    (_xml("F111000F", dev="0257"), "DEV_0257, SUBSYS_F111000F"),
    # The same subsystem under another chip is another model too (issue #33).
    (_xml("F111000B", dev="0257"), "DEV_0257, SUBSYS_F111000B"),
    ("renamed.xml", None),
    ("DEV_0285_SUBSYS_IDEA4002.xml", None),
    ("PCI_DEV_1803_SUBSYS_1880106B_PCI_SUBSYS_72708086.xml", None),
])
def test_a_passed_xml_named_for_other_hardware_is_said(
        tmp_path, laptop, capsys, name, said):
    laptop()
    out = " ".join(_generate(tmp_path, capsys, name).split())
    assert ("[borrowed-tuning]" in out) is (said is not None)
    if said:
        assert said in out
        assert ("different audio chip" in out) is ("DEV_0257" in name)


def test_the_warning_survives_the_pipewire_wrapper(tmp_path, laptop, capsys):
    laptop()
    out = _run(dolby_to_pipewire.main, tmp_path, capsys, _xml("F111000F"))
    assert "[borrowed-tuning]" in out


def test_a_tuning_the_run_matched_itself_is_never_called_borrowed(
        tmp_path, laptop, capsys):
    """A subsystem match under another chip's name is `find_tuning_xml`'s
    own fallback, not a file the reader chose."""
    laptop()
    store = tmp_path / "store"
    store.mkdir()
    write_synthetic_tuning_xml(store / _xml("F111000B", dev="0257"))
    dolby_to_easyeffects.main(["--windows", str(store), "--dry-run",
                               "--skip-ee-check"])
    assert "borrowed-tuning" not in capsys.readouterr().out
