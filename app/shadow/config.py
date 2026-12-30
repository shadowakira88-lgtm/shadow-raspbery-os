"""Settings, identity and paired devices, kept in one JSON file."""
import base64
import hashlib
import json
import os
import secrets
import ssl
import subprocess
import threading
import uuid

DATA = os.environ.get("SHADOW_DATA", "/var/lib/shadow")
INTERNAL = os.environ.get("SHADOW_STORAGE", "/home/shadow/Storage")
MEDIA = os.environ.get("SHADOW_MEDIA", "/media/shadow")
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTL = os.environ.get("SHADOW_CTL", "/usr/local/sbin/shadow-ctl")
UI_PORT = int(os.environ.get("SHADOW_UI_PORT", "8080"))
FILE = os.path.join(DATA, "config.json")
CERT = os.path.join(DATA, "cert.pem")
KEY = os.path.join(DATA, "key.pem")

lock = threading.RLock()

DEFAULTS = {
    "name": "Shadow Pi NAS", "port": 8443, "readOnly": False, "remoteControl": True, "allowIntro": True,
    "wanPublish": False, "wanPort": 0, "ddns": "", "upnp": False,
    "peers": [], "favs": [], "hidden": [], "hiddenShare": [], "keymap": {}, "smb": False, "ssh": False,
}
cfg = {}


def version():
    try:
        with open(os.path.join(APP, "VERSION")) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return 0


def write_atomic(path, text, mode=0o600):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(os.path.join(INTERNAL, "Downloads"), exist_ok=True)
    os.makedirs(MEDIA, exist_ok=True)
    try:
        with open(FILE) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except ValueError:
        # never lose the identity silently: keep the damaged file for a look
        os.replace(FILE, FILE + ".damaged")
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, json.loads(json.dumps(v)))
    cfg.setdefault("id", uuid.uuid4().hex)
    cfg.setdefault("token", secrets.token_hex(24))
    cfg.setdefault("wanSecret", secrets.token_hex(24))
    seed = os.path.join(DATA, "name.txt")  # NAME= from shadow-setup.txt on the SD card
    if os.path.exists(seed):
        with open(seed) as f:
            n = f.read().strip()[:40]
        if n:
            cfg["name"] = n
        os.remove(seed)
    if not (os.path.exists(CERT) and os.path.exists(KEY)):
        old = os.umask(0o077)
        try:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-keyout", KEY, "-out", CERT, "-days", "10950",
                            "-subj", "/CN=Shadow Explorer Pi"], check=True, capture_output=True)
        finally:
            os.umask(old)
    save()


def save():
    with lock:
        write_atomic(FILE, json.dumps(cfg, indent=1))


def update(**kw):
    with lock:
        cfg.update(kw)
        save()


def fingerprint():
    with open(CERT) as f:
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()


# ---- paired devices ----

def peers():
    with lock:
        return [dict(p) for p in cfg["peers"]]


def peer(pid):
    return next((p for p in peers() if p["id"] == pid), None)


def save_peer(p):
    with lock:
        cfg["peers"] = [x for x in cfg["peers"] if x["id"] != p["id"]] + [p]
        save()


def update_peer(pid, **kw):
    with lock:
        for p in cfg["peers"]:
            if p["id"] == pid and any(p.get(k) != v for k, v in kw.items()):
                p.update(kw)
                save()


def remove_peer(pid):
    with lock:
        cfg["peers"] = [x for x in cfg["peers"] if x["id"] != pid]
        cfg["favs"] = [x for x in cfg["favs"] if x["src"] != pid]
        save()


def peer_from(j):
    """A peer from the fields of a pairing code / introduction. Raises ValueError when something is missing."""
    try:
        p = {"id": str(j["id"]), "name": str(j.get("n") or "Device")[:60], "token": str(j["t"]),
             "fp": str(j["f"]).lower(), "addrs": [str(a) for a in (j.get("a") or [])][:8], "share": True}
    except (KeyError, TypeError) as e:
        raise ValueError("That code is not valid") from e
    if not p["id"] or not p["token"] or len(p["fp"]) != 64:
        raise ValueError("That code is not valid")
    return p


def parse_code(raw):
    s = "".join(raw.split()).removeprefix("ELX1-")
    try:
        j = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
    except ValueError as e:
        raise ValueError("That code is not valid") from e
    if not isinstance(j, dict):
        raise ValueError("That code is not valid")
    return peer_from(j)


def make_code(addrs):
    j = {"v": 1, "id": cfg["id"], "n": cfg["name"], "t": cfg["token"], "f": fingerprint(), "a": addrs}
    return "ELX1-" + base64.urlsafe_b64encode(json.dumps(j, separators=(",", ":")).encode()).decode().rstrip("=")
