"""Files on this Pi. Everything is locked inside the internal storage folder and the mounted USB drives."""
import errno
import hashlib
import os
import shutil
import subprocess
import threading

from . import config
from .config import cfg


class Err(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


VIDEO = {"mkv", "mp4", "avi", "mov", "m4v", "webm", "ts", "m2ts", "wmv", "flv", "mpg", "mpeg", "3gp", "vob"}
AUDIO = {"mp3", "m4a", "flac", "ogg", "opus", "wav", "aac", "wma"}
IMAGE = {"jpg", "jpeg", "png", "gif", "bmp", "webp"}


def ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _gone(p):
    """True when the drive mounted at [p] was pulled out: its device node is gone, or the folder cannot be read."""
    try:
        with open("/proc/mounts") as f:
            for line in f:
                a = line.split()
                if len(a) > 1 and a[1].replace("\\040", " ") == p and a[0].startswith("/dev/") and not os.path.exists(a[0]):
                    return True
        os.listdir(p)
        return False
    except OSError:
        return True


def drives():
    out = []
    try:
        for n in sorted(os.listdir(config.MEDIA)):
            p = os.path.join(config.MEDIA, n)
            if os.environ.get("SHADOW_TEST") or (os.path.ismount(p) and not _gone(p)):
                out.append(p)
    except OSError:
        pass
    return out


def roots():
    out = []
    for p, label in [(config.INTERNAL, "Internal storage")] + [(d, os.path.basename(d)) for d in drives()]:
        try:
            s = os.statvfs(p)
            out.append({"p": p, "l": label, "t": s.f_blocks * s.f_frsize, "f": s.f_bavail * s.f_frsize})
        except OSError:
            pass
    return out


def jail(path, leaf=False):
    """Real path of [path]; refuses anything outside the shared places. leaf: the last part is not followed (links)."""
    if not path or "\0" in path or not path.startswith("/"):
        raise Err("Bad path")
    if leaf:
        path = path.rstrip("/")
        name = os.path.basename(path)
        if name in ("", ".", ".."):
            raise Err("Bad path")
        real = os.path.join(os.path.realpath(os.path.dirname(path)), name)
    else:
        real = os.path.realpath(path)
    for r in [config.INTERNAL] + drives():
        r = os.path.realpath(r)
        if real == r:
            if leaf:
                raise Err("The storage itself cannot be changed", 403)
            return real
        if real.startswith(r + "/"):
            return real
    raise Err("Not found", 404)


def writable():
    if cfg["readOnly"]:
        raise Err("This device is in read-only mode", 403)


def entry(name, st, is_dir):
    return {"n": name, "d": is_dir, "s": 0 if is_dir else st.st_size, "m": int(st.st_mtime * 1000)}


def listdir(path):
    p = jail(path)
    if not os.path.isdir(p):
        raise Err("Not found", 404)
    hidden = set(cfg["hidden"])
    out = []
    with os.scandir(p) as it:
        for e in it:
            if e.name.startswith((".shadow-", ".Trash-")) or e.name.endswith(".elxpart") or e.path in hidden:
                continue
            if e.name in ("lost+found", "System Volume Information", "$RECYCLE.BIN"):
                continue
            try:
                out.append(entry(e.name, e.stat(), e.is_dir()))
            except OSError:
                pass
    return out


def stat(path):
    p = jail(path)
    try:
        return entry(os.path.basename(p), os.stat(p), os.path.isdir(p))
    except FileNotFoundError as e:
        raise Err("Not found", 404) from e


def mkdir(path):
    writable()
    os.makedirs(jail(path, True), exist_ok=True)


def rename(a, b):
    writable()
    a, b = jail(a, True), jail(b, True)
    if not os.path.lexists(a):
        raise Err("Not found", 404)
    if os.path.lexists(b) and not (a.lower() == b.lower() and os.path.samefile(a, b)):
        raise Err("That name is already used", 409)
    if b.startswith(a + "/"):
        raise Err("A folder cannot go inside itself")
    try:
        os.rename(a, b)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        shutil.move(a, b)


def delete(path, recursive):
    writable()
    p = jail(path, True)
    if not os.path.lexists(p):
        raise Err("Not found", 404)
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p) if recursive else os.rmdir(p)
    else:
        os.remove(p)


def copy(a, b):
    writable()
    a, b = jail(a), jail(b, True)
    if os.path.lexists(b):
        raise Err("That name is already used", 409)
    if (b + "/").startswith(a + "/"):
        raise Err("A folder cannot go inside itself")
    if os.path.isdir(a):
        shutil.copytree(a, b, symlinks=True)
    else:
        shutil.copy2(a, b)


def write(path, size, mtime, read):
    """Saves exactly [size] bytes from read(n) under a temporary name first."""
    writable()
    p = jail(path, True)
    if os.path.isdir(p):
        raise Err("A folder has that name", 409)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".elxpart"
    try:
        with open(tmp, "wb") as f:
            left = size
            while left > 0:
                b = read(min(262144, left))
                if not b:
                    raise OSError("Upload interrupted")
                f.write(b)
                left -= len(b)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if mtime > 0:
        os.utime(p, (mtime / 1000, mtime / 1000))


def set_hidden(path, on):
    p = jail(path, True)
    with config.lock:
        s = set(cfg["hidden"])
        (s.add if on else s.discard)(p)
        config.update(hidden=sorted(s))


def set_share_hidden(path, on):
    p = jail(path, True)
    with config.lock:
        s = set(cfg.get("hiddenShare", []))
        (s.add if on else s.discard)(p)
        config.update(hiddenShare=sorted(s))


def unique(folder, name):
    p = os.path.join(folder, name)
    base, dot, e = name.rpartition(".")
    if not dot or not base:
        base, e = name, ""
    i = 1
    while os.path.lexists(p):
        p = os.path.join(folder, f"{base} ({i})" + (f".{e}" if e else ""))
        i += 1
    return p


_thumbs = threading.Semaphore(2)


def thumb(path):
    p = jail(path)
    e = ext(p)
    if not os.path.isfile(p) or e not in VIDEO | IMAGE:
        return None
    st = os.stat(p)
    d = os.path.join(config.DATA, "thumbs")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest() + ".jpg")
    if not os.path.exists(out):
        with _thumbs:
            tmp = out + f".{threading.get_ident()}.jpg"
            scale = "scale=w=320:h=320:force_original_aspect_ratio=decrease:force_divisible_by=2"
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"] + (["-ss", "20"] if e in VIDEO else [])
            tail = ["-i", p, "-frames:v", "1", "-vf", scale, "-q:v", "5", tmp]
            try:
                subprocess.run(cmd + tail, timeout=25, capture_output=True)
                if not os.path.exists(tmp) and e in VIDEO:  # shorter than 20 seconds
                    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y"] + tail, timeout=25, capture_output=True)
                os.replace(tmp, out)
            except (OSError, subprocess.TimeoutExpired):
                return None
    with open(out, "rb") as f:
        return f.read()


def trim_thumbs(limit=4000):
    d = os.path.join(config.DATA, "thumbs")
    try:
        l = sorted((e.stat().st_mtime, e.path) for e in os.scandir(d))
    except OSError:
        return
    for _, p in l[:-limit]:
        try:
            os.remove(p)
        except OSError:
            pass
