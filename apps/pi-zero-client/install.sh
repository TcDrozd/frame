#!/usr/bin/env bash
# Turn a fresh Raspberry Pi OS (Legacy, 32-bit) Lite install into a photo frame.
#
# Runs ON THE PI, as root. Normally provision.sh copies it there and runs it:
#   sudo bash install.sh --user tcd --manifest-file ./address [--reboot]
#
# Safe to re-run: it converges on the same state, and it leaves the cached
# photos, manifest and sync state in /opt/frame alone. Without --manifest-file
# an existing /opt/frame/.env is kept, so it also works as a code update.
#
# FRAME_INSTALL_ROOT prefixes every path it writes (tests only).
set -euo pipefail
umask 022

die() { echo "install.sh: $*" >&2; exit 1; }
step() { echo "==> $*"; }

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${FRAME_INSTALL_ROOT:-}"
APP="$ROOT/opt/frame"
UNITS="$ROOT/etc/systemd/system"
FRAME_USER="${SUDO_USER:-}"
MANIFEST_FILE=""
REBOOT=0

while [ $# -gt 0 ]; do
  case "$1" in
    --user) FRAME_USER="${2:?--user needs a name}"; shift 2 ;;
    --manifest-file) MANIFEST_FILE="${2:?--manifest-file needs a path}"; shift 2 ;;
    --reboot) REBOOT=1; shift ;;
    *) die "unknown option: $1" ;;
  esac
done

# --- check everything before changing anything ----------------------------
[ "$(id -u)" = 0 ] || die "run me with sudo"
[[ "$FRAME_USER" =~ ^[a-z_][a-z0-9_-]*$ ]] || die "pass --user with the Pi's login user"
[ "$FRAME_USER" != root ] || die "the frame must not run as root; pass --user"
id "$FRAME_USER" >/dev/null 2>&1 || die "no such user: $FRAME_USER"

CODENAME="$(. "$ROOT/etc/os-release" && echo "${VERSION_CODENAME:-unknown}")"
[ "$CODENAME" = bookworm ] ||
  die "this is '$CODENAME', but the frame is only proven on bookworm. Flash 'Raspberry Pi OS (Legacy, 32-bit) Lite'."

BOOT="$ROOT/boot/firmware"
[ -f "$BOOT/cmdline.txt" ] || die "no cmdline.txt in $BOOT; is this a Raspberry Pi?"

# Prepare the single boot line before changing the system. Drop our own
# settings here so re-running the installer never duplicates them.
boot_line="$(head -n 1 "$BOOT/cmdline.txt")"
[[ "$boot_line" =~ (^|[[:space:]])root=[^[:space:]] ]] ||
  die "cmdline.txt has no root=; leaving the boot config alone"
read -r -a words <<< "$boot_line"
cmdline=""
for word in "${words[@]}"; do
  case "$word" in
    consoleblank=*|vt.global_cursor_default=*) ;;
    *) cmdline="$cmdline$word " ;;
  esac
done

URL=""
if [ -n "$MANIFEST_FILE" ]; then
  [ -f "$MANIFEST_FILE" ] || die "no such manifest address file"
  URL="$(tr -d '\r' < "$MANIFEST_FILE")"
  # The address is a secret, so errors never echo it.
  [[ "$URL" =~ ^https://[A-Za-z0-9._~:/?\&=%+,@-]+$ ]] || die "the manifest address file does not hold one https:// address"
elif [ ! -f "$APP/.env" ]; then
  die "first install needs --manifest-file"
fi

# --- packages -------------------------------------------------------------
step "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
# fake-hwclock: the Pi has no clock battery, and an offline reboot without it
# would start in the past and show the wrong slide.
apt-get install -y -q --no-install-recommends -o DPkg::Lock::Timeout=300 python3 python3-pil ca-certificates fake-hwclock

# --- app ------------------------------------------------------------------
step "Installing the frame client for user $FRAME_USER"
usermod -aG video,tty "$FRAME_USER"
mkdir -p "$APP/images" "$APP/staging" "$UNITS/frame-fb.service.d"
for file in viewer.py frame_sync.py frame_cache.py; do
  # Rename into place: a power cut must not leave half a script.
  cp "$SRC/$file" "$APP/.$file.new"
  chmod 755 "$APP/.$file.new"
  mv -f "$APP/.$file.new" "$APP/$file"
done
if [ -n "$URL" ]; then
  (umask 077; printf 'FRAME_MANIFEST_URL=%s\n' "$URL" > "$APP/.env.new")
  mv -f "$APP/.env.new" "$APP/.env"
fi
chown -R "$FRAME_USER:$FRAME_USER" "$APP"

# --- systemd --------------------------------------------------------------
step "Installing services"
for unit in frame-fb.service frame-sync.service frame-sync.timer frame-fb.service.d/override.conf; do
  sed -e "s/^User=.*/User=$FRAME_USER/" -e "s/^Group=.*/Group=$FRAME_USER/" \
    "$SRC/systemd/$unit" > "$UNITS/$unit"
  chmod 644 "$UNITS/$unit"
done
systemctl daemon-reload
# A login prompt on tty1 would repaint over the photos.
systemctl mask getty@tty1.service
systemctl enable frame-fb.service frame-sync.service frame-sync.timer

# --- boot config ----------------------------------------------------------
# The stock config.txt already gives a working 1080p framebuffer (checked on
# frame-zero), so only the console needs quieting: no blanking, no cursor.
step "Configuring the display"
[ -f "$BOOT/cmdline.txt.before-frame" ] || cp "$BOOT/cmdline.txt" "$BOOT/cmdline.txt.before-frame"

printf '%s\n' "${cmdline}consoleblank=0 vt.global_cursor_default=0" > "$BOOT/cmdline.txt.new"
mv -f "$BOOT/cmdline.txt.new" "$BOOT/cmdline.txt"

sync

if [ "$REBOOT" = 1 ]; then
  step "Installed. Rebooting in 3 seconds"
  systemd-run --quiet --on-active=3 systemctl reboot
else
  step "Installed. Reboot to start the frame: sudo reboot"
fi
