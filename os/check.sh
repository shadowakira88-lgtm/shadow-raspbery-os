#!/bin/bash
# Starts the finished image in a container on the build machine and uses it the way a phone would.
# Usage: os/check.sh IMAGE OUTDIR
set -euxo pipefail
IMG=$1 OUT=$2; mkdir -p "$OUT"
# Ubuntu blocks the browser's own sandbox by default, the Raspberry Pi kernel does not
sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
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
sleep 10
[ -n "$ok" ] && python3 - "$W/m/var/lib/shadow/config.json" "$OUT" <<'P'
import http.client, json, ssl, sys
c = json.load(open(sys.argv[1]))
def api(ep):
    h = http.client.HTTPSConnection("127.0.0.1", c["port"], context=ssl._create_unverified_context(), timeout=40)
    h.request("GET", "/api/" + ep, headers={"X-Token": c["token"]}); r = h.getresponse(); return r.status, r.read()
print(api("info")); print(api("rc-info"))
import io, subprocess, time
for i in range(40):
    s, d = api("rc-frame?w=1280&q=80")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x36", "-"], input=d, capture_output=True).stdout if s == 200 else b""
    if len(set(raw)) > 20:
        open(sys.argv[2] + "/screen.jpg", "wb").write(d)
        print("picture after", i, "tries", len(d))
        break
    time.sleep(2)
else:
    print("the screen stays empty", s, len(d))
P
sh_ systemctl --no-pager --failed > "$OUT/failed.txt" || true
sh_ journalctl --no-pager -b -u shadow -u shadow-ui -u shadow-boot > "$OUT/journal.txt" || true
sh_ bash -c 'journalctl --no-pager -b -o short-monotonic | tail -400; ps aux' > "$OUT/all.txt" || true
sh_ bash -c 'python3 --version; python3 -c "import libtorrent, evdev, PIL; print(libtorrent.version, PIL.__version__)"; chromium --version; mpv --version | head -1; cage -v; node --version; python3 /usr/local/share/shadow/yt-dlp --version; dpkg -l linux-image-rpi-v8 | tail -1; visudo -c; sudo -u shadow sudo -n /usr/local/sbin/shadow-ctl tidy && echo ctl-ok; ss -ltnp' > "$OUT/versions.txt" 2>&1 || true
for u in ssh.service ssh.socket smbd.service; do
  if sh_ systemctl is-enabled $u || sh_ systemctl is-active $u; then echo "$u must be off"; ok=; fi
done
# switching them on and off from Settings
sh_ /usr/local/sbin/shadow-ctl smb on && sh_ systemctl is-active smbd && sh_ /usr/local/sbin/shadow-ctl smb off || ok=
sh_ /usr/local/sbin/shadow-ctl mount sda1 && ok= || true   # not a USB drive: must be refused
# the update button: installs the newest published version over this one and must come back by itself
ver() { curl -sf http://127.0.0.1:8080/ui/state | python3 -c 'import json, sys; print(json.load(sys.stdin)["version"])'; }
if curl -sfIL -o /dev/null https://github.com/shadowakira88-lgtm/shadow-raspbery-os/releases/latest/download/shadow-explorer.tar.gz; then
  was=$(ver); new=$was
  sh_ sudo -u shadow sudo -n /usr/local/sbin/shadow-ctl update || ok=
  for _ in $(seq 40); do sleep 2; new=$(ver || echo $was); [ "$new" != "$was" ] && break; done
  echo "update test: $was to $new"
  [ "$new" != "$was" ] || ok=
  t=$SECONDS; back=
  for _ in $(seq 20); do sleep 1; [ "$(sh_ systemctl is-active shadow shadow-ui | xargs)" = "active active" ] && back=1 && break; done
  echo "screen back after $((SECONDS - t)) s"; [ -n "$back" ] || ok=
fi
cat "$OUT/versions.txt" "$OUT/failed.txt"; tail -40 "$OUT/journal.txt"
machinectl poweroff shadowpi || true; sleep 6; machinectl terminate shadowpi || true; sleep 2
umount -R "$W/m" "$W/base" || true; losetup -d "$L" || true
[ -n "$ok" ] && [ -s "$OUT/screen.jpg" ]
