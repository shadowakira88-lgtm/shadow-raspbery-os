#!/bin/bash
# Builds Shadow Pi OS from the newest official Raspberry Pi OS Lite (64-bit). Needs root on an arm64 machine.
# Usage: os/build.sh VERSION OUTPUT.img
set -euxo pipefail
cd "$(dirname "$0")/.."
VERSION=$1 IMG=$2 W=$(mktemp -d)
URL=$(curl -fsSIL -o /dev/null -w '%{url_effective}' https://downloads.raspberrypi.com/raspios_lite_arm64_latest)
echo "Base: $URL"
curl -fsSL -o "$W/base.img.xz" "$URL"
echo "$(curl -fsSL "$URL.sha256" | cut -d' ' -f1)  $W/base.img.xz" | sha256sum -c
xz -dc "$W/base.img.xz" > "$IMG"; rm "$W/base.img.xz"
curl -fsSL -o "$W/yt-dlp" https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp
curl -fsSL https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS | grep ' yt-dlp$' | (cd "$W" && sha256sum -c)

truncate -s 6G "$IMG"
parted -s "$IMG" resizepart 2 100%
L=$(losetup -Pf --show "$IMG") M=$W/mnt
done_() { umount -R "$M" 2>/dev/null || true; losetup -d "$L" 2>/dev/null || true; }
trap done_ EXIT
udevadm settle || true
e2fsck -fy "${L}p2" || [ $? -le 1 ]
resize2fs "${L}p2"
mkdir -p "$M"; mount "${L}p2" "$M"; mount "${L}p1" "$M/boot/firmware"
for d in dev dev/pts proc sys; do mount --bind /$d "$M/$d"; done
mkdir -p "$M/tmp/build"; cp -r app os "$W/yt-dlp" "$M/tmp/build/"
rm -rf "$M/tmp/build/app/shadow/__pycache__"
mv "$M/etc/resolv.conf" "$M/etc/resolv.conf.keep" 2>/dev/null || true
cat /etc/resolv.conf > "$M/etc/resolv.conf"
chroot "$M" bash /tmp/build/os/setup.sh "$VERSION"
rm -rf "$M/tmp/build" "$M/etc/resolv.conf"
mv "$M/etc/resolv.conf.keep" "$M/etc/resolv.conf" 2>/dev/null || true
sync
fstrim -v "$M" || true
done_; trap - EXIT
