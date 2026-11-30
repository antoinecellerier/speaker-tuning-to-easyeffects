# Running the tests

[README](../README.md) · [All docs](README.md)

The `pytest` suite under `tests/` covers the converter without requiring any
proprietary Dolby tuning data as input.

```bash
pytest tests/
```

The bulk of the suite needs no setup. It covers
DSP math, output schema, `--disable`/argparse behavior, and a dedicated
regression suite for every shipped-bug "trap". It uses synthetic, hand-built
inputs only. No real DAX3 XML is shipped or checked in.

The corpus tier under `tests/corpus/` runs the full pipeline against a corpus of
real DAX3 XMLs: parse → FIR → preset → IRS. It auto-discovers them the same way
the main script does. That means NTFS-family mountpoints whose DriverStore
contains `dax3_ext_*.inf_*`, plus a bounded walk of the current working
directory for any folder containing Dolby-shaped XMLs. To override, point it at
a specific directory:

```bash
ATMOS_CORPUS_DIR=/path/to/dax3/xmls pytest tests/corpus/
```

The corpus tier skips cleanly if no corpus is reachable and `ATMOS_CORPUS_DIR`
is unset.

The heaviest tiers walk every endpoint/profile/curve combination and validate
every distinct discovered XML's generated PipeWire conf through `lv2info`. Both
are gated behind `--run-slow` or `ATMOS_RUN_SLOW=1`. Every run fans across your
cores via [`pytest-xdist`](https://pypi.org/project/pytest-xdist/), which turns
the heavy tiers from tens of minutes into a few. `pyproject.toml` sets
`-n auto --dist worksteal`. Pass `-n 0` to force a serial run, which is what you
want alongside `-x`, `-s` or `--pdb`.

The suite catches structural regressions, such as a FIR that isn't
minimum-phase, convolver autogain accidentally re-enabled, MBC compression-mode
flipped to upward, or enums emitted as integers. It does not substitute for
listening tests after any change to the output path.

`requirements.txt` also includes `pytest` and `pytest-xdist`, so you can run the
test suite with `pytest tests/` from the same venv as the
[README](../README.md#install)'s Install section. pytest won't start without
xdist 3.2 or newer, because `pyproject.toml` passes `-n auto --dist worksteal`.
`pip install -e '.[test]'` installs the same packages from `pyproject.toml`,
plus the scripts as commands.

The `git-hooks/` directory holds this repository's git hooks. `commit-msg`
rejects a `Claude-Session:` trailer in a commit message. Install them once per
clone:

```bash
git config core.hooksPath git-hooks
```

## On FreeBSD, in a VM

[`tools/freebsd_vm.sh`](../tools/freebsd_vm.sh) builds a throwaway FreeBSD VM
under libvirt and runs the suite in it:

```bash
tools/freebsd_vm.sh up      # download the image, create the VM, install packages
tools/freebsd_vm.sh test    # copy this checkout in, uncommitted changes too, and run pytest
tools/freebsd_vm.sh audio   # add PipeWire, WirePlumber and the LV2 plugins
tools/freebsd_vm.sh ssh     # a shell in the VM
tools/freebsd_vm.sh down    # delete the VM and its disk; --purge also deletes the download
```

`up` downloads FreeBSD's cloud-init VM image, about 665 MB for 15.1, into
`localresearch/freebsd-vm/` and checks it against the published SHA-256.
`ATMOS_FREEBSD_VM_DIR` moves that folder, which libvirt's QEMU has to be able
to read, and `ATMOS_FREEBSD_RELEASE` picks another release.

The VM has two emulated HDA controllers, one of them carrying two codecs, and a
ThinkPad's SMBIOS fields. So it exercises what a Linux run only sees as canned
text: the `sysctl` and `kenv` output the FreeBSD readers parse, the `%parent`
links between controller, codec and function group, FreeBSD's package names
and where its ports install Python. It cannot show how real hardware names
itself. QEMU's codecs are analog, so no PCM device says HDMI, and their ids
are QEMU's own, so no codec carries a laptop's subsystem id. FreeBSD drives
them and prints `Generic (0x1af40022)`, the form it gives a codec from a vendor
it doesn't know. A known vendor's unlisted codec reads like `Realtek (0x0298)`.

After `test` and `audio`, `./audio-session COMMAND` in the VM runs a command
beside a PipeWire session of its own, such as
`./audio-session atmos/dolby_to_pipewire.py --doctor`. FreeBSD's default package
branch, `quarterly`, has no EasyEffects package and builds PipeWire without its
LV2 loader, so neither route installs a working chain there. Its LSP plugins are
1.2.5, which lack ports the PipeWire conf sets, so with the tools installed and
no PipeWire running `test_main_validate_runs_on_dry_run` fails on the conf's own
validation.
