#!/usr/bin/env bash
# Set up a freshly flashed Pi as a photo frame. Runs on your Mac (or Linux):
#
#   apps/pi-zero-client/provision.sh tcd@frame-zero.local
#
# The host is anything `ssh` accepts, including an alias. Run it again at any
# time to update the frame's code or address; cached photos are kept.
# See README.md, "Set up a Pi", for flashing the card first.
#
# Options:
#   --manifest-file PATH   file holding the manifest address
#                          (default ~/.frame-manifest/address.txt)
#   --keep-address         leave the address already on the Pi unchanged
#
# Must stay compatible with the bash 3.2 that macOS ships.
set -euo pipefail

die() { echo "provision.sh: $*" >&2; exit 1; }
step() { echo "==> $*"; }

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST_FILE="$HOME/.frame-manifest/address.txt"
KEEP_ADDRESS=0
HOST=""
# How long to wait for the reboot and first photo download (tests shorten it).
TRIES="${FRAME_PROVISION_TRIES:-120}"
PAUSE="${FRAME_PROVISION_PAUSE:-10}"

while [ $# -gt 0 ]; do
  case "$1" in
    --manifest-file) MANIFEST_FILE="${2:?--manifest-file needs a path}"; shift 2 ;;
    --keep-address) KEEP_ADDRESS=1; shift ;;
    -h|--help) sed -n '2,/^set /{/^set /!s/^# \{0,1\}//p;}' "${BASH_SOURCE[0]}"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) [ -z "$HOST" ] || die "give one host"; HOST="$1"; shift ;;
  esac
done
[ -n "$HOST" ] || die "usage: provision.sh [--manifest-file PATH | --keep-address] user@host"
[ "$KEEP_ADDRESS" = 1 ] || [ -s "$MANIFEST_FILE" ] || die "no manifest address in $MANIFEST_FILE"

SSH_OPTS="-o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new"
# shellcheck disable=SC2086  # SSH_OPTS is a list
pi() { ssh $SSH_OPTS "$HOST" "$@"; }

step "Connecting to $HOST"
before="$(pi 'cat /proc/sys/kernel/random/boot_id')" || die "cannot reach $HOST.
If ssh warned that the host identification changed, that is expected after a
wipe. Run: ssh-keygen -R <the name or IP in that warning>   and try again."

step "Copying the frame client"
dir="$(COPYFILE_DISABLE=1 tar -C "$SRC" -cf - install.sh viewer.py frame_sync.py frame_cache.py systemd |
  pi 'umask 077; d=$(mktemp -d /tmp/frame.XXXXXXXXXX) && tar -xf - -C "$d" && echo "$d"')"
case "$dir" in /tmp/*) ;; *) die "unexpected upload directory from the Pi" ;; esac

args="--reboot"
if [ "$KEEP_ADDRESS" = 0 ]; then
  # Over stdin, so the secret address never appears in a process list.
  pi "umask 077; cat > '$dir/address'" < "$MANIFEST_FILE"
  args="$args --manifest-file '$dir/address'"
fi

step "Installing (a Pi Zero takes several minutes)"
# -t lets sudo ask for a password if this image needs one.
# shellcheck disable=SC2086
ssh -t $SSH_OPTS "$HOST" "sudo bash '$dir/install.sh' --user \"\$(id -un)\" $args; s=\$?; rm -rf '$dir'; exit \$s" ||
  die "the install failed; see the messages above. It is safe to run again."

step "Waiting for the reboot and the first photo sync"
status="the Pi has not come back after its reboot"
i=0
while [ "$i" -lt "$TRIES" ]; do
  i=$((i + 1))
  sleep "$PAUSE"
  now="$(pi 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null)" || continue
  [ "$now" != "$before" ] || continue
  # is-active succeeds for ANY listed unit. Require both independently.
  # A changed window needs failed=0 and at least one downloaded or reused
  # photo. Otherwise frame_sync.py can leave the old manifest in place.
  if pi 'systemctl is-active --quiet frame-fb.service &&
      systemctl is-active --quiet frame-sync.timer &&
      test -s /opt/frame/manifest.json &&
      journalctl -b -u frame-sync.service -o cat --no-pager |
        grep -E "^Sync done: .* failed=0 |^Manifest (content signature )?unchanged[.; ]" |
        grep -Eq "^Manifest | (downloaded|skipped)=[1-9][0-9]* "' 2>/dev/null; then
    step "Done. The frame is showing photos: $(pi 'ls /opt/frame/images | wc -l' | tr -d ' ') cached."
    exit 0
  fi
  status="the Pi is up, but the viewer, sync timer, or first sync is not ready"
done

echo "provision.sh: gave up waiting: $status. Recent log:" >&2
pi 'systemctl --no-pager --lines=0 status frame-fb.service frame-sync.timer;
    journalctl -b -u frame-sync.service -u frame-fb.service -n 20 --no-pager' >&2 || true
exit 1
