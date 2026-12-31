"""The machine itself: USB drives, Wi-Fi, updates and power. Everything that needs root goes through shadow-ctl."""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

from . import config
from .files import Err

REPO = "shadowakira88-lgtm/shadow-raspbery-os"
state = {"drives": [], "update": {"latest": None, "checked": 0, "busy": False, "err": None}}
_ejected, _failed = set(), {}
FS = {"ext4", "ext3", "ext2", "exfat", "vfat", "ntfs", "btrfs", "hfsplus"}


def ctl(*args, data=None, timeout=60):
    try:
        r = subprocess.run(["sudo", "-n", config.CTL, *args], input=data, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise Err("That took too long", 504) from e
    except OSError as e:
        raise Err("System control is not available", 500) from e
    if r.returncode:
        raise Err((r.stderr.strip().splitlines() or ["It did not work"])[-1][:300], 500)
    return r.stdout.strip()


def _lsblk():
    r = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,TYPE,FSTYPE,LABEL,SIZE,MOUNTPOINTS,TRAN,MODEL"],
                       capture_output=True, text=True, timeout=10)
    return json.loads(r.stdout)["blockdevices"]


def scan():
    out = []
    for d in _lsblk():
        kids = d.get("children") or [d]
        mounts = [m for k in kids for m in (k.get("mountpoints") or []) if m]
        if d.get("tran") != "usb" or "/" in mounts or "/boot/firmware" in mounts:
            continue
        for k in kids:
            if k.get("fstype") not in FS:
                continue
            at = next((m for m in (k.get("mountpoints") or []) if m), None)
            out.append({"dev": k["name"], "label": k.get("label") or (d.get("model") or "").strip() or k["name"],
                        "fs": k["fstype"], "size": int(k["size"]), "at": at, "err": _failed.get(k["name"])})
    return out


def _disk_loop():
    while True:
        try:
            l = scan()
            names = {x["dev"] for x in l}
            _ejected.intersection_update(names)
            for n in [n for n in _failed if n not in names]:
                del _failed[n]
            changed = False
            for x in l:
                if x["at"] or x["dev"] in _ejected or x["dev"] in _failed or (x["fs"] == "vfat" and x["label"] == "EFI"):
                    continue
                try:
                    ctl("mount", x["dev"])
                    changed = True
                except Err as e:
                    _failed[x["dev"]] = str(e)
            ctl_clean = [n for n in os.listdir(config.MEDIA) if not os.path.ismount(os.path.join(config.MEDIA, n))]
            from . import files
            ctl_clean += [n for n in os.listdir(config.MEDIA) if os.path.ismount(os.path.join(config.MEDIA, n)) and files._gone(os.path.join(config.MEDIA, n))]
            if ctl_clean or changed:
                ctl("tidy")
            state["drives"] = scan() if changed else l
        except (OSError, ValueError, KeyError, Err, subprocess.SubprocessError):
            pass
        time.sleep(3)


def eject(dev):
    x = next((x for x in state["drives"] if x["dev"] == dev), None)
    if not x:
        raise Err("That drive is not connected", 404)
    _ejected.add(dev)
    try:
        ctl("eject", dev)
    except Err:
        _ejected.discard(dev)
        raise


def wifi():
    rows, seen = [], set()
    for line in ctl("wifi-scan", timeout=30).splitlines():
        f = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(f) < 4 or not f[3]:
            continue
        ssid = re.sub(r"\\(.)", r"\1", f[3])
        if ssid not in seen:
            seen.add(ssid)
            rows.append({"ssid": ssid, "on": f[0] == "*", "signal": int(f[1] or 0), "lock": f[2] not in ("", "--")})
    return rows


def check_update():
    u = state["update"]
    try:
        r = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers={"User-Agent": "shadow-pi"})
        with urllib.request.urlopen(r, timeout=10) as f:
            u["latest"] = int(json.load(f)["tag_name"].rsplit(".", 1)[-1])
        u.update(err=None, checked=int(time.time()))
    except (OSError, ValueError, KeyError) as e:
        u["err"] = f"Could not check for updates ({e})"


def do_update():
    u = state["update"]
    if u["busy"]:
        return
    u.update(busy=True, err=None)

    def go():
        try:
            ctl("update", timeout=600)  # restarts this program when it worked
        except Err as e:
            u["err"] = str(e)
        u["busy"] = False
    threading.Thread(target=go, daemon=True).start()


def health():
    out = {"temp": None, "up": 0, "mem": 0, "lowPower": False}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            out["temp"] = round(int(f.read()) / 1000)
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/uptime") as f:
            out["up"] = int(float(f.read().split()[0]))
        with open("/proc/meminfo") as f:
            m = dict(re.findall(r"(\w+):\s+(\d+)", f.read()))
        out["mem"] = round(100 - 100 * int(m["MemAvailable"]) / int(m["MemTotal"]))
    except (OSError, KeyError):
        pass
    out["lowPower"] = _low
    return out


_low = False


def _slow_loop():
    global _low
    n = 0
    while True:
        try:
            r = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5)
            _low = bool(int(r.stdout.strip().split("=")[1], 16) & 1)
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            _low = False
        if n % 360 == 1:
            check_update()
        n += 1
        time.sleep(60 if n > 2 else 15)


def start():
    if not os.environ.get("SHADOW_TEST"):
        threading.Thread(target=_disk_loop, daemon=True).start()
    threading.Thread(target=_slow_loop, daemon=True).start()
