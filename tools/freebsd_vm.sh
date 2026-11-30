#!/usr/bin/env bash
# A throwaway FreeBSD VM to run the test suite and the scripts on, under
# libvirt. docs/development.md "On FreeBSD, in a VM" says what it can and
# can't show.
#
#   tools/freebsd_vm.sh up              # download, create, boot, install packages
#   tools/freebsd_vm.sh test [ARGS]     # copy this checkout in, run pytest tests/ ARGS
#   tools/freebsd_vm.sh audio           # add PipeWire, WirePlumber and the LV2 plugins
#   tools/freebsd_vm.sh ssh [COMMAND]   # a shell, or one command, in the VM
#   tools/freebsd_vm.sh down [--purge]  # delete the VM and its disk (--purge: the download too)
#
# Needs virt-install, virsh, xorrisofs, xz, curl and ssh, and a libvirt
# connection whose QEMU can read ATMOS_FREEBSD_VM_DIR.
set -euo pipefail

RELEASE=${ATMOS_FREEBSD_RELEASE:-15.1}
NAME=atmos-freebsd-${RELEASE}
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DIR=${ATMOS_FREEBSD_VM_DIR:-$REPO/localresearch/freebsd-vm}
export LIBVIRT_DEFAULT_URI=${LIBVIRT_DEFAULT_URI:-qemu:///system}

IMAGE=FreeBSD-${RELEASE}-RELEASE-amd64-BASIC-CLOUDINIT-ufs.qcow2.xz
MIRROR=https://download.freebsd.org/releases/VM-IMAGES/${RELEASE}-RELEASE/amd64/Latest
DISK=$DIR/$NAME.qcow2
SEED=$DIR/$NAME-seed.iso
KEY=$DIR/id_vm
SSH_OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5
          -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$DIR/known_hosts")

need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || { echo "$tool not found" >&2; exit 1; }
  done
}

vm_ip() {
  virsh domifaddr "$NAME" 2>/dev/null |
    awk '/ipv4/ { sub(/\/.*/, "", $4); print $4; exit }'
}

vm_ssh() {
  local ip
  ip=$(vm_ip) || true
  [ -n "$ip" ] || { echo "$NAME has no address; is it running?" >&2; return 1; }
  ssh "${SSH_OPTS[@]}" "atmos@$ip" "$@"
}

# The image updates itself on first boot and then reboots, so the first
# answer on port 22 is not the last. Retry until a command gets through.
retry() {

  for _ in $(seq 1 60); do
    "$@" && return 0
    sleep 5
  done
  echo "gave up: $*" >&2
  return 1
}

# The image's root has an empty password, so a wheel member's `su` needs none.
as_root() {
  vm_ssh "su -m root -c 'env ASSUME_ALWAYS_YES=yes $*'"
}

fetch_image() {
  mkdir -p "$DIR"
  # Under a .part name until it is whole, so an interrupted download resumes
  # instead of failing its checksum on every later run.
  if [ ! -f "$DIR/$IMAGE" ]; then
    curl -fL -C - --progress-bar -o "$DIR/$IMAGE.part" "$MIRROR/$IMAGE"
    mv "$DIR/$IMAGE.part" "$DIR/$IMAGE"
  fi
  curl -fsS -o "$DIR/CHECKSUM.SHA256" "$MIRROR/CHECKSUM.SHA256"
  local want got
  want=$(awk -v f="($IMAGE)" '$2 == f { print $NF }' "$DIR/CHECKSUM.SHA256")
  got=$(sha256sum "$DIR/$IMAGE" | cut -d' ' -f1)
  [ -n "$want" ] && [ "$want" = "$got" ] ||
    { echo "checksum mismatch for $IMAGE" >&2; exit 1; }
}

write_seed() {
  [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C "$NAME" -f "$KEY"
  local seed_dir=$DIR/seed
  mkdir -p "$seed_dir"
  printf '%s\n' "instance-id: $NAME" "local-hostname: ${NAME//./-}" \
    > "$seed_dir/meta-data"
  printf '%s\n' '#cloud-config' 'users:' '  - name: atmos' '    groups: wheel' \
    '    ssh_authorized_keys:' "      - $(cat "$KEY.pub")" > "$seed_dir/user-data"
  xorrisofs -quiet -o "$SEED" -V cidata -J -r \
    "$seed_dir/user-data" "$seed_dir/meta-data" 2>/dev/null
}

up() {
  need virt-install virsh xorrisofs xz curl ssh ssh-keygen qemu-img sha256sum
  if virsh dominfo "$NAME" >/dev/null 2>&1; then
    virsh domstate "$NAME" | grep -q running || virsh start "$NAME" >/dev/null
  else
    fetch_image
    xz -dc "$DIR/$IMAGE" > "$DISK"
    qemu-img resize -q -f qcow2 "$DISK" 16G
    write_seed
    # Two codecs on one controller plus a second controller: the layout that
    # tells a join by %parent from a join by unit number. The SMBIOS fields
    # are a ThinkPad's, for the Lenovo fetcher's machine type.
    virt-install --name "$NAME" --memory 4096 --vcpus 4 --import \
      --osinfo detect=on,require=off \
      --disk "path=$DISK,format=qcow2,bus=virtio" \
      --disk "path=$SEED,device=cdrom" \
      --network network=default,model=virtio \
      --sound model=ich9,codec0.type=duplex,codec1.type=output \
      --sound model=ich6,codec0.type=micro \
      --sysinfo "system.manufacturer=LENOVO,system.product=20U6S12200" \
      --graphics none --console pty,target.type=serial --noautoconsole
  fi
  echo "waiting for $NAME to finish its first boot…"
  retry vm_ssh 'test ! -e /firstboot' 2>/dev/null
  # `python3` is its own package; the py3XX-* ones bring only python3.XX.
  retry as_root pkg install -q python3 git-tiny
  local tag
  tag=$(vm_ssh 'python3 -c "import sys; print(\"py%d%d\" % sys.version_info[:2])"')
  as_root pkg install -q "$tag-numpy" "$tag-scipy" "$tag-rich" \
    "$tag-rich-argparse" "$tag-pytest" "$tag-pytest-xdist"
  echo "$NAME is up at $(vm_ip): tools/freebsd_vm.sh test"
}

# HEAD as a bundle, because the suite reads git history, then the uncommitted
# changes and the untracked files on top.
run_tests() {
  local bundle=$DIR/atmos.bundle ip
  ip=$(vm_ip) || true
  [ -n "$ip" ] || { echo "$NAME has no address; is it running?" >&2; return 1; }
  git -C "$REPO" bundle create -q "$bundle" HEAD
  scp -q "${SSH_OPTS[@]}" "$bundle" "atmos@$ip:atmos.bundle"
  vm_ssh 'rm -rf atmos && git clone -q atmos.bundle atmos'
  git -C "$REPO" diff --binary HEAD | vm_ssh 'cd atmos && git apply --allow-empty'
  git -C "$REPO" ls-files -z --others --exclude-standard |
    tar -C "$REPO" --null -T - -cf - | vm_ssh 'tar -C atmos -xf -'
  # shellcheck disable=SC2029  # the arguments are meant to expand here
  vm_ssh "cd atmos && python3 -m pytest tests/ -q -p no:cacheprovider $*"
}

# PipeWire with FreeBSD's OSS backend, and `~/audio-session CMD`, which runs
# CMD beside a PipeWire of its own: an ssh login has no session to start one.
# PipeWire starts WirePlumber itself there.
audio() {
  as_root pkg install -q pipewire wireplumber pipewire-spa-oss dbus lilv \
    lsp-plugins-lv2 calf-lv2
  vm_ssh 'cat > audio-session && chmod +x audio-session' <<'SESSION'
#!/bin/sh
export XDG_RUNTIME_DIR=/tmp/xdg-$(id -un)
mkdir -p -m 700 "$XDG_RUNTIME_DIR"
exec dbus-run-session -- sh -c '
  pipewire >/tmp/pipewire.log 2>&1 & daemon=$!
  sleep 5
  "$@"; status=$?
  kill $daemon
  exit $status' sh "$@"
SESSION
  echo "try: tools/freebsd_vm.sh ssh './audio-session atmos/dolby_to_pipewire.py --doctor'"
}

down() {
  virsh destroy "$NAME" >/dev/null 2>&1 || true
  virsh undefine "$NAME" >/dev/null 2>&1 || true
  rm -rf "$DISK" "$SEED" "$DIR/seed" "$DIR/known_hosts" "$DIR/atmos.bundle"
  if [ "${1:-}" = --purge ]; then
    rm -f "$DIR/$IMAGE" "$DIR/CHECKSUM.SHA256" "$KEY" "$KEY.pub"
  fi
}

case "${1:-}" in
  up) up ;;
  test) shift; run_tests "$@" ;;
  audio) audio ;;
  ssh) shift; vm_ssh "$@" ;;
  down) shift; down "$@" ;;
  *) sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
