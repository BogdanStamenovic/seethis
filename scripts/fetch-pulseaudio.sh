#!/bin/bash
# Put a PulseAudio daemon into bin/pa/root (user space, nothing installed system-wide) for
# `seethis run --audio`. Arch only: pulseaudio conflicts with pipewire-pulse as a system package,
# but the daemon alone runs fine from here with the system's libpulse (same version required).
# Usage: scripts/fetch-pulseaudio.sh [--check]   Exit 0 ok, 1 failed.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd); DST=$ROOT/bin/pa
want=$(pacman -Q libpulse 2>/dev/null | awk '{print $2}') || true
[ -n "$want" ] || { echo "fetch-pulseaudio: libpulse not installed; --audio unavailable" >&2; exit 1; }
if [ -x "$DST/root/usr/bin/pulseaudio" ] && [ "$(cat "$DST/version" 2>/dev/null)" = "$want" ]; then
  echo "pulseaudio $want present"; exit 0; fi
[ "${1:-}" = --check ] && { echo "pulseaudio $want missing"; exit 1; }
mirror=$(sed -n 's/^Server *= *//p' /etc/pacman.d/mirrorlist | head -1)
url=$(echo "$mirror" | sed 's/\$repo/extra/; s/\$arch/x86_64/')/pulseaudio-$(echo "$want" | sed 's/:/%3A/')-x86_64.pkg.tar.zst
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/pa.pkg" "${url//+/%2B}"
rm -rf "$DST/root"; mkdir -p "$DST/root"
tar -C "$DST/root" --zstd -xf "$tmp/pa.pkg" usr/bin/pulseaudio usr/lib/pulseaudio
echo "$want" > "$DST/version"
echo "pulseaudio $want fetched into $DST/root"
