"""Where this Pi can be reached: LAN addresses, mDNS, the internet address directory and UPnP."""
import json
import re
import socket
import subprocess
import threading
import time
import urllib.request

from . import config
from .config import cfg

# the same address directory the phones and the PC use; the key is the publishable one of the Android app
SUPA = "https://iymtwfportqhexgymvsl.supabase.co/rest/v1/rpc/"
SUPA_KEY = "sb_publishable_blDMxiY0SMSCApi7_1Hbyw_2ug13F90"

found = {}  # first 8 characters of a device id -> "host:port"
state = {"webIp": None, "wan": "Off", "upnp": "Off"}
_wan_cache = {}
_pub = None


def lan_ips():
    try:
        j = json.loads(subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=5).stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    out = []
    for i in j:
        if re.match(r"(eth|en|wlan|wl|usb|br)", i.get("ifname", "")):
            out += [a["local"] for a in i.get("addr_info", []) if not a["local"].startswith("169.254.")]
    return out


def outside_port():
    return cfg["wanPort"] or cfg["port"]


def addresses():
    out = [f"{ip}:{cfg['port']}" for ip in lan_ips()]
    d = cfg["ddns"].strip()
    if d:
        out.append(d if ":" in d else f"{d}:{outside_port()}")
    if state["webIp"]:
        out.append(f"{state['webIp']}:{outside_port()}")
    return list(dict.fromkeys(out))


def _rpc(fn, body):
    r = urllib.request.Request(SUPA + fn, json.dumps(body).encode(), {
        "apikey": SUPA_KEY, "Authorization": "Bearer " + SUPA_KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=10) as f:
        return json.loads(f.read() or b"null")


def wan_lookup(pid):
    hit = _wan_cache.get(pid)
    if hit and time.time() - hit[1] < 60:
        return hit[0]
    try:
        j = _rpc("shadow_device_lookup", {"p_id": pid}) or {}
    except (OSError, ValueError):
        return None
    hp = f"{j['ip']}:{j['port']}" if j.get("ip") and j.get("port") else None
    _wan_cache[pid] = (hp, time.time())
    return hp


def _publish():
    try:
        j = _rpc("shadow_device_ping", {"p_id": cfg["id"], "p_name": cfg["name"], "p_port": outside_port(),
                                        "p_secret": cfg["wanSecret"]}) or {}
        state["wan"] = f"Published {j.get('ip')}:{j.get('port')}"
    except (OSError, ValueError) as e:
        state["wan"] = f"Could not publish ({e})"


def _upnp():
    ips = lan_ips()
    if not ips:
        state["upnp"] = "No network"
        return
    try:
        r = subprocess.run(["upnpc", "-e", "Shadow Explorer", "-a", ips[0], str(cfg["port"]), str(outside_port()), "TCP"],
                           capture_output=True, text=True, timeout=40)
        ok = "is redirected to internal" in r.stdout
        state["upnp"] = "Port opened on the router" if ok else "The router refused. Forward the port by hand"
    except (OSError, subprocess.TimeoutExpired):
        state["upnp"] = "The router did not answer"


def _web_ip():
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=6) as f:
            s = f.read(64).decode().strip()
        state["webIp"] = s if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", s) else None
    except (OSError, ValueError):
        state["webIp"] = None


wake = threading.Event()


def _wan_loop():
    while True:
        wake.clear()
        _web_ip()
        if cfg["upnp"]:
            _upnp()
        else:
            state["upnp"] = "Off"
        if cfg["wanPublish"]:
            _publish()
        else:
            state["wan"] = "Off"
        wake.wait(300)


def republish():
    """Announces this Pi on the local network (again after the port changed)."""
    global _pub
    if _pub:
        _pub.terminate()
        _pub.wait()
    try:
        _pub = subprocess.Popen(["avahi-publish-service", "ElenaExplorer-" + cfg["id"][:8], "_elenaexp._tcp",
                                 str(cfg["port"])], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        _pub = None


def _browse_loop():
    while True:
        try:
            p = subprocess.Popen(["avahi-browse", "-rpk", "_elenaexp._tcp"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True)
            for line in p.stdout:
                f = line.rstrip("\n").split(";")
                if len(f) < 4 or not f[3].startswith("ElenaExplorer-"):
                    continue
                k = f[3][14:22]
                if f[0] == "=" and len(f) > 8 and f[2] == "IPv4" and k != cfg["id"][:8]:
                    found[k] = f"{f[7]}:{f[8]}"
                elif f[0] == "-" and f[2] == "IPv4":
                    found.pop(k, None)
            p.wait()
        except OSError:
            pass
        time.sleep(20)


def boot_card():
    """Writes the pairing code to the SD card's boot partition, so a Pi without a monitor can still be paired."""
    code = config.make_code(addresses())
    try:
        subprocess.run(["sudo", "-n", config.CTL, "bootinfo"], input=code, text=True, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _card_loop():
    last = None
    while True:
        a = (lan_ips(), cfg["port"], cfg["name"])
        if a != last and a[0]:
            last = a
            boot_card()
            wake.set()
        time.sleep(15)


def start():
    republish()
    for f in (_wan_loop, _browse_loop, _card_loop):
        threading.Thread(target=f, daemon=True).start()


def split(hp):
    h, _, p = hp.rpartition(":")
    return (h, int(p)) if h and p.isdigit() else (hp, 8443)


def reachable(hp, timeout=3):
    try:
        socket.create_connection(split(hp), timeout).close()
        return True
    except OSError:
        return False
