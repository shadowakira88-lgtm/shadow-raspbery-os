"""The TV side: the video player (mpv), pictures of the screen for remote control, and virtual input devices."""
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import quote

from . import config, files, sources
from .files import Err

try:
    import evdev
    from evdev import ecodes as e
except ImportError:  # development machine without evdev
    evdev = None

RUN = os.environ.get("XDG_RUNTIME_DIR", "/run/user/1000")
SOCK = os.path.join(config.DATA, "mpv.sock")
SUBS = ("srt", "ass", "ssa", "vtt", "sub")


def env():
    try:
        with open(os.path.join(RUN, "shadow-wayland")) as f:
            w = f.read().strip()
    except OSError:
        w = ""
    if not w or not os.path.exists(os.path.join(RUN, w)):
        raise Err("The screen is not running", 409)
    return {**os.environ, "XDG_RUNTIME_DIR": RUN, "WAYLAND_DISPLAY": w}


# ---- player ----

_mpv = None
_plock = threading.Lock()
now = {"title": None}


def _audio():
    """HDMI sound card of the connected port."""
    for n in (0, 1):
        for card in ("card0", "card1", "card2"):
            try:
                with open(f"/sys/class/drm/{card}-HDMI-A-{n + 1}/status") as f:
                    if f.read().strip() == "connected" and os.path.exists(f"/proc/asound/vc4hdmi{n}"):
                        return [f"--audio-device=alsa/sysdefault:CARD=vc4hdmi{n}"]
            except OSError:
                pass
    return []


def _url(sid, path):
    return f"http://127.0.0.1:{config.UI_PORT}/stream/{quote(sid)}?path={quote(path, safe='')}"


def _natural(s):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]


def _items(sid, path):
    """The chosen file and the ones after it in the same folder, each with the subtitles that carry its name."""
    folder, name = os.path.split(path)
    try:
        ents = [x["n"] for x in sources.get(sid).list(folder) if not x["d"]]
    except Err:
        ents = [name]
    kind = files.AUDIO if files.ext(name) in files.AUDIO else files.VIDEO
    row = sorted([n for n in ents if files.ext(n) in kind], key=_natural)
    row = row[row.index(name):] if name in row else [name]
    out = []
    for n in row[:200]:
        base = n.rpartition(".")[0]
        out.append((n, _url(sid, sources.join(folder, n)),
                    [_url(sid, sources.join(folder, s)) for s in ents if files.ext(s) in SUBS and s.startswith(base)]))
    return out


def play(sid, path, title=None, pos=0):
    global _mpv
    ev = env()
    web = path.startswith(("http://", "https://"))
    items = [(title or path, path, [])] if web else _items(sid, path)
    a = ["mpv", "--fs", "--no-terminal", "--force-window=immediate", "--profile=fast", "--hwdec=auto-safe", "--cache=yes",
         "--demuxer-max-bytes=150MiB", "--osd-font-size=36", "--sub-auto=no", "--slang=ms,may,en,eng", "--no-ytdl",
         "--input-default-bindings=no", f"--input-conf={config.APP}/sys/mpv-input.conf", f"--input-ipc-server={SOCK}",
         "--save-position-on-quit", f"--watch-later-dir={config.DATA}/watch", "--image-display-duration=8"] + _audio()
    for i, (n, u, subs) in enumerate(items):
        a += ["--{", f"--force-media-title={title if title and i == 0 else n}"]
        if pos and i == 0:
            a.append(f"--start={pos / 1000:.1f}")
        a += [f"--sub-file={s}" for s in subs] + [u, "--}"]
    with _plock:
        stop()
        with open(os.path.join(config.DATA, "mpv.log"), "wb") as log:
            _mpv = subprocess.Popen(a, env=ev, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        now["title"] = title or items[0][0]
        threading.Thread(target=_wait, args=(_mpv,), daemon=True).start()


def _wait(p):
    p.wait()
    if p is _mpv:
        now["title"] = None


def stop():
    if _mpv and _mpv.poll() is None:
        try:
            command("quit-watch-later")
            _mpv.wait(3)
        except (Err, subprocess.TimeoutExpired):
            _mpv.kill()
            _mpv.wait()


def command(*args):
    if not _mpv or _mpv.poll() is not None:
        raise Err("Nothing is playing", 409)
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(SOCK)
            s.sendall(json.dumps({"command": list(args), "request_id": 7}).encode() + b"\n")
            buf = b""
            while True:
                b = s.recv(65536)
                if not b:
                    return None
                buf += b
                for line in buf.split(b"\n")[:-1]:
                    j = json.loads(line)
                    if j.get("request_id") == 7:
                        return j.get("data")
    except OSError as x:
        raise Err("The player does not answer", 409) from x


# ---- pictures for remote control ----

_shot = {"seq": 0, "hash": None, "jpg": None, "at": 0.0, "key": None}
_slock = threading.Lock()
_size = (1920, 1080, 0.0)


_cursor_on = [True]  # a controlling device in touch mode switches the pointer picture off


def set_cursor(on):
    _cursor_on[0] = bool(on)


def _grab(scale, cur=True):
    """One picture of the screen as (width, height, rgb bytes)."""
    try:
        cmd = ["grim"] + (["-c"] if cur and _cursor_on[0] else []) + ["-s", f"{scale:.4f}", "-t", "ppm", "-"]
        r = subprocess.run(cmd, env=env(), capture_output=True, timeout=8)
        kind, wh, _, data = r.stdout.split(b"\n", 3)
        w, h = map(int, wh.split())
        if kind != b"P6" or len(data) < w * h * 3:
            raise ValueError
    except (OSError, ValueError, subprocess.TimeoutExpired) as x:
        raise Err("No picture yet", 409) from x
    return w, h, data[:w * h * 3]


def size():
    global _size
    if time.time() - _size[2] > 10:
        try:
            _size = (*_grab(1)[:2], time.time())
        except Err:
            _size = (*_size[:2], time.time())
    return _size[:2]


def frame(w, q, since, cur=True):
    from PIL import Image
    cur = bool(cur and _cursor_on[0])
    with _slock:
        if time.time() - _shot["at"] > 0.08 or _shot["key"] != (w, q, cur):
            pw, ph, rgb = _grab(min(1, w / size()[0]), cur)
            h = hashlib.sha1(rgb).digest()
            if h != _shot["hash"] or _shot["key"] != (w, q, cur):
                out = io.BytesIO()
                Image.frombytes("RGB", (pw, ph), rgb).save(out, "JPEG", quality=q)
                _shot.update(seq=_shot["seq"] + 1, hash=h, jpg=out.getvalue())
            _shot.update(at=time.time(), key=(w, q, cur))
        return _shot["seq"], None if since == _shot["seq"] else _shot["jpg"]


# ---- virtual keyboard and pointer ----

_kb = _mouse = None
_cur = [0.5, 0.5]
_ilock = threading.Lock()

if evdev:
    ACTIONS = {"up": e.KEY_UP, "down": e.KEY_DOWN, "left": e.KEY_LEFT, "right": e.KEY_RIGHT, "ok": e.KEY_ENTER,
               "back": e.KEY_ESC, "menu": e.KEY_COMPOSE, "home": e.KEY_F9, "next": e.KEY_PAGEDOWN,
               "prev": e.KEY_PAGEUP, "play": e.KEY_PLAYPAUSE}
    ALIAS = {"backspace": e.KEY_BACKSPACE, "enter": e.KEY_ENTER, "forward": e.KEY_ENTER, "recents": e.KEY_COMPOSE, **ACTIONS}
    PLAIN = dict(zip("abcdefghijklmnopqrstuvwxyz1234567890", [getattr(e, "KEY_" + c.upper()) for c in "abcdefghijklmnopqrstuvwxyz1234567890"]))
    PLAIN.update({" ": e.KEY_SPACE, "-": e.KEY_MINUS, "=": e.KEY_EQUAL, "[": e.KEY_LEFTBRACE, "]": e.KEY_RIGHTBRACE,
                  "\\": e.KEY_BACKSLASH, ";": e.KEY_SEMICOLON, "'": e.KEY_APOSTROPHE, "`": e.KEY_GRAVE, ",": e.KEY_COMMA,
                  ".": e.KEY_DOT, "/": e.KEY_SLASH, "\n": e.KEY_ENTER, "\t": e.KEY_TAB})
    SHIFT = dict(zip('!@#$%^&*()_+{}|:"~<>?', "1234567890-=[]\\;'`,./"))


if evdev:
    # Windows virtual key numbers (what a PC sends) to Linux key codes
    VK = {8: e.KEY_BACKSPACE, 9: e.KEY_TAB, 13: e.KEY_ENTER, 16: e.KEY_LEFTSHIFT, 160: e.KEY_LEFTSHIFT, 161: e.KEY_RIGHTSHIFT,
          17: e.KEY_LEFTCTRL, 162: e.KEY_LEFTCTRL, 163: e.KEY_RIGHTCTRL, 18: e.KEY_LEFTALT, 164: e.KEY_LEFTALT, 165: e.KEY_RIGHTALT,
          20: e.KEY_CAPSLOCK, 27: e.KEY_ESC, 32: e.KEY_SPACE, 33: e.KEY_PAGEUP, 34: e.KEY_PAGEDOWN, 35: e.KEY_END, 36: e.KEY_HOME,
          37: e.KEY_LEFT, 38: e.KEY_UP, 39: e.KEY_RIGHT, 40: e.KEY_DOWN, 45: e.KEY_INSERT, 46: e.KEY_DELETE,
          91: e.KEY_LEFTMETA, 92: e.KEY_RIGHTMETA, 106: e.KEY_KPASTERISK, 107: e.KEY_KPPLUS, 109: e.KEY_KPMINUS, 110: e.KEY_KPDOT,
          111: e.KEY_KPSLASH, 144: e.KEY_NUMLOCK, 186: e.KEY_SEMICOLON, 187: e.KEY_EQUAL, 188: e.KEY_COMMA, 189: e.KEY_MINUS,
          190: e.KEY_DOT, 191: e.KEY_SLASH, 192: e.KEY_GRAVE, 219: e.KEY_LEFTBRACE, 220: e.KEY_BACKSLASH, 221: e.KEY_RIGHTBRACE,
          222: e.KEY_APOSTROPHE}
    for _i in range(10):
        VK[48 + _i] = getattr(e, f"KEY_{_i}")
        VK[96 + _i] = getattr(e, f"KEY_KP{_i}")
    for _i in range(26):
        VK[65 + _i] = getattr(e, "KEY_" + chr(65 + _i))
    for _i in range(12):
        VK[112 + _i] = getattr(e, f"KEY_F{_i + 1}")
_vdown = set()
_wacc = [0.0, 0.0]


def _open():
    global _kb, _mouse
    if not evdev:
        raise Err("No input device", 409)
    if not _kb:
        try:
            keys = sorted(set(PLAIN.values()) | set(ALIAS.values()) | set(VK.values()) | {e.KEY_LEFTSHIFT})
            _kb = evdev.UInput({e.EV_KEY: keys}, name="Shadow virtual keys")
            ax = evdev.AbsInfo(0, 0, 65535, 0, 0, 0)
            _mouse = evdev.UInput({e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE], e.EV_ABS: [(e.ABS_X, ax), (e.ABS_Y, ax)],
                                   e.EV_REL: [e.REL_WHEEL, e.REL_HWHEEL]}, name="Shadow virtual pointer")
            time.sleep(0.5)  # the compositor needs a moment to see new devices
        except Exception as x:  # UInputError is not an OSError
            _kb = None
            raise Err("Input is not available on this device", 409) from x


def press(code, shift=False):
    with _ilock:
        _open()
        if shift:
            _kb.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
        for v in (1, 0):
            _kb.write(e.EV_KEY, code, v)
            _kb.syn()
        if shift:
            _kb.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
            _kb.syn()


def key(name):
    if not evdev or name not in ALIAS:
        raise Err("Unknown key")
    press(ALIAS[name])


def text(t):
    for c in t[:2000]:
        if c in PLAIN:
            press(PLAIN[c])
        elif c.lower() in PLAIN:
            press(PLAIN[c.lower()], True)
        elif c in SHIFT:
            press(PLAIN[SHIFT[c]], True)


def _to(x, y):
    _cur[:] = [min(1, max(0, x)), min(1, max(0, y))]
    _mouse.write(e.EV_ABS, e.ABS_X, int(_cur[0] * 65535))
    _mouse.write(e.EV_ABS, e.ABS_Y, int(_cur[1] * 65535))
    _mouse.syn()


def _btn(b):
    for v in (1, 0):
        _mouse.write(e.EV_KEY, b, v)
        _mouse.syn()
        time.sleep(0.02)


def move(dx, dy):
    with _ilock:
        _open()
        _to(_cur[0] + dx, _cur[1] + dy)


def tap(x, y, ms):
    with _ilock:
        _open()
        _to(x, y)
        time.sleep(0.02)
        _btn(e.BTN_RIGHT if ms >= 450 else e.BTN_LEFT)


def mouse(x, y, a, b):
    """A PC controlling this screen: put the pointer at a spot and press or release a button (a = move, down, up; b = l, r, m)."""
    btn = {"l": e.BTN_LEFT, "r": e.BTN_RIGHT, "m": e.BTN_MIDDLE}.get(b) if evdev else None
    if a not in ("move", "down", "up") or btn is None:
        raise Err("Unknown action")
    with _ilock:
        _open()
        _to(x, y)
        if a != "move":
            _mouse.write(e.EV_KEY, btn, 1 if a == "down" else 0)
            _mouse.syn()


def wheel(v, h):
    """Smooth scrolling in wheel units (120 = one notch): v > 0 = up, h > 0 = right."""
    with _ilock:
        _open()
        _wacc[0] += v / 120
        _wacc[1] += h / 120
        for axis, i in ((e.REL_WHEEL, 0), (e.REL_HWHEEL, 1)):
            n = int(_wacc[i])
            if n:
                _wacc[i] -= n
                _mouse.write(e.EV_REL, axis, max(-10, min(10, n)))
                _mouse.syn()


def vkey(vk, up):
    """One real key press or release from a PC keyboard."""
    code = VK.get(vk) if evdev else None
    if code is None:
        raise Err("Unknown key")
    with _ilock:
        _open()
        if up:
            _vdown.discard(code)
            val = 0
        else:
            val = 2 if code in _vdown else 1  # a key that is already down repeats
            _vdown.add(code)
        _kb.write(e.EV_KEY, code, val)
        _kb.syn()


def click(b):
    with _ilock:
        _open()
        if b not in ("l", "r"):
            raise Err("Unknown button")
        _btn(e.BTN_RIGHT if b == "r" else e.BTN_LEFT)


def scroll(dx, dy):
    with _ilock:
        _open()
        for axis, n in ((e.REL_WHEEL, -dy), (e.REL_HWHEEL, dx)):
            if n:
                _mouse.write(e.EV_REL, axis, max(-10, min(10, int(n))))
                _mouse.syn()


def swipe(x1, y1, x2, y2, ms):
    if ms < 700:  # a quick swipe scrolls, a slow one drags
        with _ilock:
            _open()
            _to(x1, y1)
        n = round((y2 - y1) * 20)
        return scroll(0, -n if n else 0)
    with _ilock:
        _open()
        _to(x1, y1)
        _mouse.write(e.EV_KEY, e.BTN_LEFT, 1)
        _mouse.syn()
        for i in range(1, 13):
            _to(x1 + (x2 - x1) * i / 12, y1 + (y2 - y1) * i / 12)
            time.sleep(0.015)
        _mouse.write(e.EV_KEY, e.BTN_LEFT, 0)
        _mouse.syn()


# ---- keypads and gamepads ----

learned = {"on": False, "key": None, "name": None}
_held = {}  # (device path, source) -> next repeat time

if evdev:
    PAD = {f"k{e.BTN_SOUTH}": "ok", f"k{e.BTN_EAST}": "back", f"k{e.BTN_NORTH}": "menu", f"k{e.BTN_WEST}": "play",
           f"k{e.BTN_START}": "home", f"k{e.BTN_SELECT}": "menu", f"k{e.BTN_TL}": "prev", f"k{e.BTN_TR}": "next",
           f"k{e.BTN_DPAD_UP}": "up", f"k{e.BTN_DPAD_DOWN}": "down", f"k{e.BTN_DPAD_LEFT}": "left", f"k{e.BTN_DPAD_RIGHT}": "right",
           f"k{e.BTN_TRIGGER}": "ok", f"k{e.BTN_THUMB}": "back",
           f"a{e.ABS_HAT0X}-": "left", f"a{e.ABS_HAT0X}+": "right", f"a{e.ABS_HAT0Y}-": "up", f"a{e.ABS_HAT0Y}+": "down",
           f"a{e.ABS_X}-": "left", f"a{e.ABS_X}+": "right", f"a{e.ABS_Y}-": "up", f"a{e.ABS_Y}+": "down"}


def action_for(src, pad):
    for act, s in config.cfg["keymap"].items():
        if s == src:
            # a normal keyboard already sends this very key by itself
            return None if not pad and src == f"k{ACTIONS[act]}" else act
    return PAD.get(src) if pad else None


def _fire(src, pad, down, dev):
    if down and learned["on"]:
        learned.update(on=False, key=src, name=key_name(src))
        return
    act = action_for(src, pad)
    if not act:
        return
    if down:
        try:
            press(ACTIONS[act])
        except Err:
            return
        if act in ("up", "down", "left", "right"):
            _held[(dev, src)] = (time.time() + 0.42, ACTIONS[act])
    else:
        _held.pop((dev, src), None)


def key_name(src):
    if not evdev or not src:
        return ""
    if src[0] == "a":
        n = e.ABS.get(int(src[1:-1]), src)
        return f"{n if isinstance(n, str) else n[0]} {src[-1]}".replace("ABS_", "Axis ").replace("HAT0", "pad ")
    n = e.keys.get(int(src[1:]), src)
    return (n if isinstance(n, str) else n[0]).replace("KEY_", "").replace("BTN_", "Button ").replace("_", " ").capitalize()


def _read(d, pad):
    axes = {}
    if pad:
        for a, i in d.capabilities().get(e.EV_ABS, []):
            axes[a] = (i.min, i.max)
    pos = {}
    try:
        for ev in d.read_loop():
            if ev.type == e.EV_KEY and ev.value in (0, 1):
                _fire(f"k{ev.code}", pad, ev.value == 1, d.path)
            elif ev.type == e.EV_ABS and ev.code in axes and ev.code in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY, e.ABS_HAT0X, e.ABS_HAT0Y):
                lo, hi = axes[ev.code]
                v = (ev.value - (lo + hi) / 2) / max(1, (hi - lo) / 2)
                new = "+" if v > 0.6 else "-" if v < -0.6 else ""
                old = pos.get(ev.code, "")
                if new != old:
                    pos[ev.code] = new
                    if old:
                        _fire(f"a{ev.code}{old}", pad, False, d.path)
                    if new:
                        _fire(f"a{ev.code}{new}", pad, True, d.path)
    except OSError:  # unplugged
        pass
    finally:
        for k in [k for k in list(_held) if k[0] == d.path]:
            _held.pop(k, None)


def _watch():
    threads = {}
    while True:
        for p in evdev.list_devices():
            if p in threads and threads[p].is_alive():
                continue
            try:
                d = evdev.InputDevice(p)
            except OSError:
                continue
            if d.name.startswith("Shadow virtual"):
                d.close()
                continue
            ks = set(d.capabilities().get(e.EV_KEY, []))
            pad = bool(ks & {e.BTN_SOUTH, e.BTN_TRIGGER, e.BTN_DPAD_UP}) and e.BTN_LEFT not in ks
            if not ks or (not pad and ks <= set(range(e.BTN_MOUSE, e.BTN_MOUSE + 8))):
                d.close()
                continue
            threads[p] = threading.Thread(target=_read, args=(d, pad), daemon=True)
            threads[p].start()
        time.sleep(2)


def _repeat():
    while True:
        t = time.time()
        for k, (at, code) in list(_held.items()):
            if t >= at and k in _held:
                _held[k] = (t + 0.1, code)
                try:
                    press(code)
                except Err:
                    pass
        time.sleep(0.03)


def start():
    if evdev and os.path.exists("/dev/uinput"):
        try:
            _open()
        except Err:
            pass
        threading.Thread(target=_watch, daemon=True).start()
        threading.Thread(target=_repeat, daemon=True).start()


def available():
    try:
        env()
        return bool(shutil.which("grim"))
    except Err:
        return False
