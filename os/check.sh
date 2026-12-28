#!/bin/bash
# Starts the finished image in a container on the build machine and uses it the way a phone would.
# Usage: os/check.sh IMAGE OUTDIR
set -euxo pipefail
IMG=$1 OUT=$2; mkdir -p "$OUT"
L=$(losetup -Prf --show "$IMG") W=$(mktemp -d)
mkdir -p "$W"/{base,up,work,m}
mount -o ro,noload "${L}p2" "$W/base"
mount -t overlay overlay -o "lowerdir=$W/base,upperdir=$W/up,workdir=$W/work" "$W/m"
mkdir -p "$W/m/etc/systemd/system/shadow-ui.service.d"
# a container has no graphics chip and no console
cat > "$W/m/etc/systemd/system/shadow-ui.service.d/test.conf" <<'T'
[Service]
Environment=WLR_RENDERER=pixman SHADOW_BACKENDS=headless
TTYPath=
TTYReset=no
TTYVHangup=no
TTYVTDisallocate=no
StandardInput=null
UtmpIdentifier=
T
sed -i '/boot\/firmware/d' "$W/m/etc/fstab"; sed -i '/ \/ /d' "$W/m/etc/fstab"
systemd-nspawn -q -b -D "$W/m" -M shadowpi > "$OUT/boot.log" 2>&1 &
sleep 5
ok=
for _ in $(seq 90); do curl -sf http://127.0.0.1:8080/ui/state > "$OUT/state.json" && ok=1 && break; sleep 2; done
sh_() { systemd-run -q -M shadowpi --pipe --wait "$@"; }
for _ in $(seq 20); do sh_ test -e /run/user/1000/shadow-wayland && break; sleep 2; done
sleep 25
sh_ systemctl --no-pager --failed > "$OUT/failed.txt" || true
sh_ journalctl --no-pager -b -u shadow -u shadow-ui -u shadow-boot > "$OUT/journal.txt" || true
sh_ bash -c 'python3 --version; python3 -c "import libtorrent, evdev, PIL; print(libtorrent.version, PIL.__version__)"; chromium --version; mpv --version | head -1; cage -v; node --version; python3 /usr/local/share/shadow/yt-dlp --version; dpkg -l linux-image-rpi-v8 | tail -1; visudo -c; sudo -u shadow sudo -n /usr/local/sbin/shadow-ctl tidy && echo ctl-ok; ss -ltnp' > "$OUT/versions.txt" 2>&1 || true
[ -n "$ok" ] && python3 - "$W/m/var/lib/shadow/config.json" "$OUT" <<'P'
import http.client, json, ssl, sys
c = json.load(open(sys.argv[1]))
def api(ep):
    h = http.client.HTTPSConnection("127.0.0.1", c["port"], context=ssl._create_unverified_context(), timeout=40)
    h.request("GET", "/api/" + ep, headers={"X-Token": c["token"]}); r = h.getresponse(); return r.status, r.read()
print(api("info")); print(api("rc-info"))
s, d = api("rc-frame?w=1280&q=80")
print("picture", s, len(d)); open(sys.argv[2] + "/screen.jpg", "wb").write(d)
P
for u in ssh.service ssh.socket smbd.service; do
  if sh_ systemctl is-enabled $u || sh_ systemctl is-active $u; then echo "$u must be off"; ok=; fi
done
# switching them on and off from Settings
sh_ /usr/local/sbin/shadow-ctl smb on && sh_ systemctl is-active smbd && sh_ /usr/local/sbin/shadow-ctl smb off || ok=
sh_ /usr/local/sbin/shadow-ctl mount sda1 && ok= || true   # not a USB drive: must be refused
cat "$OUT/versions.txt" "$OUT/failed.txt"; tail -40 "$OUT/journal.txt"
machinectl poweroff shadowpi || true; sleep 6; machinectl terminate shadowpi || true; sleep 2
umount -R "$W/m" "$W/base" || true; losetup -d "$L" || true
[ -n "$ok" ] && [ -s "$OUT/screen.jpg" ]
