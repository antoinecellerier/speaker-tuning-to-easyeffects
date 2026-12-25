"""The FreeBSD route to the machine's audio ids.

No FreeBSD box is needed to run these: ``sysctl`` is replaced with the output
a ThinkPad L14 Gen 1 gave on FreeBSD 15.1. Each case reads the result back
through the same functions a converter calls, so it fails if a Linux path stops
working or a FreeBSD path stops being consulted.
"""

import json
import subprocess

import pytest

from lib import tool_env
from lib.dax import discover
from lib.hardware import codecs

_HDACC_NODES = ("dev.hdacc.1\ndev.hdacc.1.%parent\n"
                "dev.hdacc.0\ndev.hdacc.0.%parent\n")
_HDAA_NODES = ("dev.hdaa.1\ndev.hdaa.1.%parent\n"
               "dev.hdaa.0\ndev.hdaa.0.%parent\n")
_PCM_NODES = "".join(f"dev.pcm.{n}\n" for n in range(5))
_HDAC_NODES = "dev.hdac.1\ndev.hdac.1.%pnpinfo\n" \
              "dev.hdac.0\ndev.hdac.0.%pnpinfo\n"

# Captured from `sysctl dev.hdac dev.hdacc dev.hdaa dev.pcm`. hdac0 is the
# Radeon GPU's HDMI function and hdac1 is the AMD controller carrying the
# Realtek speaker codec: the display controller is not the lower unit number.
# Neither codec description says HDMI; the pcm devices do.
_REAL_SYSCTL = {
    ("sysctl", "-N", "dev.hdacc"): _HDACC_NODES,
    ("sysctl", "-b", "dev.hdacc.0.%parent"): "hdac0",
    ("sysctl", "-b", "dev.hdacc.0.%pnpinfo"):
        "vendor=0x1002 device=0xaa01 revision=0x07 stepping=0x00",
    ("sysctl", "-b", "dev.hdacc.0.%desc"): "ATI R6xx HDA CODEC",
    ("sysctl", "-b", "dev.hdacc.1.%parent"): "hdac1",
    ("sysctl", "-b", "dev.hdacc.1.%pnpinfo"):
        "vendor=0x10ec device=0x0257 revision=0x00 stepping=0x01",
    ("sysctl", "-b", "dev.hdacc.1.%desc"): "Realtek ALC257 HDA CODEC",
    ("sysctl", "-N", "dev.hdaa"): _HDAA_NODES,
    ("sysctl", "-b", "dev.hdaa.0.%parent"): "hdacc0",
    ("sysctl", "-b", "dev.hdaa.0.%pnpinfo"): "type=0x01 subsystem=0x00aa0100",
    ("sysctl", "-b", "dev.hdaa.1.%parent"): "hdacc1",
    ("sysctl", "-b", "dev.hdaa.1.%pnpinfo"): "type=0x01 subsystem=0x17aa507e",
    ("sysctl", "-N", "dev.pcm"): _PCM_NODES,
    ("sysctl", "-b", "dev.pcm.0.%parent"): "hdaa0",
    ("sysctl", "-b", "dev.pcm.0.%desc"): "ATI R6xx (HDMI)",
    ("sysctl", "-b", "dev.pcm.1.%parent"): "hdaa0",
    ("sysctl", "-b", "dev.pcm.1.%desc"): "ATI R6xx (HDMI)",
    ("sysctl", "-b", "dev.pcm.2.%parent"): "hdaa0",
    ("sysctl", "-b", "dev.pcm.2.%desc"): "ATI R6xx (HDMI)",
    ("sysctl", "-b", "dev.pcm.3.%parent"): "hdaa1",
    ("sysctl", "-b", "dev.pcm.3.%desc"):
        "Realtek ALC257 (Analog 2.0+HP/2.0)",
    ("sysctl", "-b", "dev.pcm.4.%parent"): "hdaa1",
    ("sysctl", "-b", "dev.pcm.4.%desc"): "Realtek ALC257 (Right Analog Mic)",
    ("sysctl", "-N", "dev.hdac"): _HDAC_NODES,
    ("sysctl", "-b", "dev.hdac.0.%pnpinfo"):
        "vendor=0x1002 device=0x1637 subvendor=0x17aa subdevice=0x0001 "
        "class=0x040300",
    ("sysctl", "-b", "dev.hdac.1.%pnpinfo"):
        "vendor=0x1022 device=0x15e3 subvendor=0x17aa subdevice=0x507e "
        "class=0x040300",
}


def _alter(changes):
    """The canned output with a few sysctl values replaced."""
    return {**_REAL_SYSCTL, **changes}


@pytest.fixture(autouse=True)
def _no_host_root_unless_faked(request, monkeypatch):
    """These cases stand for a live FreeBSD machine, which has no host root.

    The suite's own empty root still re-roots every path, so nothing here
    reads this machine. A case that takes ``fake_host`` keeps the real answer:
    it is about what a host root does to the sysctl route.
    """
    if "fake_host" not in request.fixturenames:
        monkeypatch.setattr(codecs.host, "re_rooted", lambda: False)


def _sysctl(monkeypatch, outputs):
    """Serve *outputs* from ``tool_env.run``; return the argv list it saw."""
    seen = []

    def run(argv, **kwargs):
        seen.append(tuple(argv))
        text = outputs.get(tuple(argv))
        return subprocess.CompletedProcess(argv, 0 if text is not None else 1,
                                          text or "", "")

    monkeypatch.setattr(tool_env, "run", run)
    return seen


def _codec_dump(fake_host, vendor="10ec0285", subsys="103c860f"):
    fake_host("/proc/asound/card0/codec#0",
              f"Codec: fake codec {vendor}\nVendor Id: 0x{vendor}\n"
              f"Subsystem Id: 0x{subsys}\n")


def test_freebsd_codec_ids_follow_parent_links(monkeypatch):
    seen = _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids() == [
        ("1002AA01", "00AA0100", "ATI R6xx (HDMI)"),
        ("10EC0257", "17AA507E", "Realtek ALC257"),
    ]
    # Numeric order, not the order sysctl -N happened to list the nodes in.
    assert seen[0] == ("sysctl", "-N", "dev.hdacc")
    assert ("sysctl", "-b", "dev.hdaa.1.%pnpinfo") in seen


def test_freebsd_tuning_ids_exclude_the_hdmi_codec(monkeypatch):
    _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids_without_display() == [
        ("10EC0257", "17AA507E")]


def test_freebsd_group_subsystem_follows_its_parent(monkeypatch):
    # Equal unit numbers are not a relationship: give hdacc1 the first audio
    # function group and hdacc0 the second, leaving everything else alone.
    outputs = _alter({
        ("sysctl", "-b", "dev.hdaa.0.%parent"): "hdacc1",
        ("sysctl", "-b", "dev.hdaa.1.%parent"): "hdacc0",
    })
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids() == [
        ("1002AA01", "17AA507E", "ATI R6xx"),
        ("10EC0257", "00AA0100", "Realtek ALC257 (HDMI)"),
    ]


def test_freebsd_codec_without_an_afg_subsystem_is_skipped(monkeypatch):
    outputs = dict(_REAL_SYSCTL)
    del outputs[("sysctl", "-b", "dev.hdaa.1.%pnpinfo")]
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids() == [
        ("1002AA01", "00AA0100", "ATI R6xx (HDMI)")]


def test_freebsd_with_no_sysctl_sees_no_codecs(monkeypatch):
    # The suite's ATMOS_NO_LIVE_TOOLS is still on: the real tool isn't run.
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids() == []


def test_a_host_root_codec_dump_is_read_on_freebsd(monkeypatch, fake_host):
    _codec_dump(fake_host)
    seen = _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids() == [
        ("10EC0285", "103C860F", "fake codec 10ec0285")]
    assert seen == [], "sysctl was read under a host root"


def test_a_host_root_without_codecs_keeps_freebsd_sysctls_out(monkeypatch,
                                                              fake_host):
    # A tree for a SoundWire-only device holds no HDA codec dump. The real
    # machine's codecs and controller must not show up beside it.
    fake_host("/etc/os-release", "ID=freebsd\n")
    seen = _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.host.re_rooted()
    assert codecs.get_hda_codec_ids() == []
    assert codecs.get_pci_audio_subsystem() is None
    assert seen == [], "sysctl was read beside the host root's tree"


def test_linux_never_reads_freebsd_sysctls(monkeypatch, fake_host):
    _codec_dump(fake_host)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: False)
    monkeypatch.setattr(codecs, "_freebsd_sysctl_nodes",
                        lambda *_: pytest.fail("Linux path read sysctl"))
    assert codecs.get_hda_codec_ids() == [
        ("10EC0285", "103C860F", "fake codec 10ec0285")]


def test_freebsd_pci_subsystem_prefers_the_analog_controller(monkeypatch):
    _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    # hdac0 is the GPU's HDMI function, whose subsystem is 17AA:0001.
    assert codecs.get_pci_audio_subsystem() == ("17AA", "507E")


def test_freebsd_pci_subsystem_uses_codec_parents_not_unit_numbers(monkeypatch):
    # Move the HDMI codec to hdac1 and the analog one to hdac0: the answer
    # must follow the codec, not the controller with the lower unit number.
    outputs = _alter({
        ("sysctl", "-b", "dev.hdacc.0.%parent"): "hdac1",
        ("sysctl", "-b", "dev.hdacc.1.%parent"): "hdac0",
    })
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_pci_audio_subsystem() == ("17AA", "0001")


def test_freebsd_pci_subsystem_keeps_a_mixed_codec_controller(monkeypatch):
    # Put both codecs on hdac0: it still carries the Realtek speaker codec,
    # so it must not be ranked last like an HDMI-only GPU controller. This
    # matches Linux's "every codec is HDMI" display-only rule.
    outputs = _alter({
        ("sysctl", "-b", "dev.hdacc.1.%parent"): "hdac0",
    })
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_pci_audio_subsystem() == ("17AA", "0001")


def test_freebsd_pci_subsystem_ranks_a_codecless_controller_below_speakers(
        monkeypatch):
    # Put both codecs on hdac1, leaving hdac0 with none. hdac0 has the lower
    # unit number, but a controller with no codec can't be the speakers'.
    outputs = _alter({
        ("sysctl", "-b", "dev.hdacc.0.%parent"): "hdac1",
    })
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_pci_audio_subsystem() == ("17AA", "507E")


def test_freebsd_pci_subsystem_ranks_a_codecless_controller_above_hdmi(
        monkeypatch):
    # The Realtek codec's parent can't be read, so hdac1 has no codec. It is
    # still a better answer than hdac0, which is known to be the GPU's.
    outputs = _alter({("sysctl", "-b", "dev.hdacc.1.%parent"): ""})
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_pci_audio_subsystem() == ("17AA", "507E")


def test_freebsd_display_tag_is_read_past_an_unnamed_codecs_id(monkeypatch):
    # hdacc prints a codec it has no name for with its id in parentheses, so
    # the PCM description carries two groups and the tag is the last one.
    outputs = _alter({
        ("sysctl", "-b", "dev.hdacc.0.%desc"): "NVIDIA (0x0080) HDA CODEC",
        **{("sysctl", "-b", f"dev.pcm.{n}.%desc"):
           "NVIDIA (0x0080) (HDMI/DP 8ch)" for n in range(3)},
    })
    _sysctl(monkeypatch, outputs)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_hda_codec_ids_without_display() == [
        ("10EC0257", "17AA507E")]
    assert codecs.get_pci_audio_subsystem() == ("17AA", "507E")


def test_freebsd_pci_subsystem_with_no_controller(monkeypatch):
    _sysctl(monkeypatch, {})
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert codecs.get_pci_audio_subsystem() is None


def test_freebsd_sysctls_select_the_matching_tuning(tmp_path, monkeypatch):
    xml = tmp_path / "DEV_0257_SUBSYS_17AA507E_PCI_SUBSYS_507E17AA.xml"
    xml.write_text("<device_data/>")
    _sysctl(monkeypatch, _REAL_SYSCTL)
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    assert discover.find_tuning_xml(tmp_path) == xml


def test_freebsd_detection_is_shared(monkeypatch):
    monkeypatch.setattr(codecs.host.platform, "system", lambda: "FreeBSD")
    assert codecs.host.is_freebsd()
    monkeypatch.setattr(codecs.host.platform, "system", lambda: "Linux")
    assert not codecs.host.is_freebsd()


# `mount --libxo json` on FreeBSD 15.1, with an NTFS partition under ntfs-3g
# and an sshfs mount. One mount was listed twice there.
def _mounted(node):
    ntfs = {"special": "/dev/md0", "node": str(node), "fstype": "fusefs"}
    return {("mount", "--libxo", "json"): json.dumps({"mount": {"mounted": [
        {"special": "/dev/gpt/rootfs", "node": "/", "fstype": "ufs",
         "opts": ["local", "noatime", "soft-updates"]},
        ntfs, ntfs,
        {"special": "atmos@localhost:/home/atmos", "node": "/mnt/net",
         "fstype": "fusefs.sshfs"}]}})}


def test_freebsd_finds_a_mounted_windows_partition(monkeypatch, tmp_path):
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    partition = tmp_path / "my win"
    (partition / "Windows/System32/DriverStore/FileRepository"
     / "dax3_ext_rtk.inf_amd64_0").mkdir(parents=True)
    _sysctl(monkeypatch, _mounted(partition))
    assert discover._ntfs_family_mountpoints() == [partition]
    assert discover.autoprobe_dolby_source() == partition


@pytest.mark.parametrize("outputs", [
    {}, {("mount", "--libxo", "json"): "/dev/md0 on /mnt (fusefs)\n"}])
def test_a_freebsd_mount_that_cant_answer_finds_nothing(
        outputs, monkeypatch, tmp_path):
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    monkeypatch.chdir(tmp_path)
    _sysctl(monkeypatch, outputs)
    with pytest.raises(FileNotFoundError, match="mounted through FUSE"):
        discover.autoprobe_dolby_source()


def test_a_host_root_is_not_asked_for_freebsds_mounts(fake_host, monkeypatch):
    monkeypatch.setattr(codecs.host, "is_freebsd", lambda: True)
    fake_host("/proc/mounts", "/dev/sda1 /mnt/c ntfs3 rw 0 0\n")
    seen = _sysctl(monkeypatch, _mounted("/mnt/win"))
    assert [str(p) for p in discover._ntfs_family_mountpoints()] == ["/mnt/c"]
    assert seen == []
