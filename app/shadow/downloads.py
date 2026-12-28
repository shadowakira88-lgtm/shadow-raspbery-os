"""Downloads that phones (or the screen) ask this Pi to do: links, video pages (yt-dlp) and torrents.
Same dl-* jobs as the Android and Windows apps; they continue after a pause, a lost connection or a restart."""
import http.client
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from email.message import Message
from urllib.parse import unquote, urlsplit

from . import config, files
from .files import Err


class Permanent(Exception):
    """Trying again will not help."""


class Stopped(Exception):
    """Paused or cancelled."""


FILE = os.path.join(config.DATA, "downloads.json")
MAX_RUNNING = 3
UA = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
SHOWN = ("id", "url", "dir", "title", "from", "st", "done", "total", "speed", "name", "hint", "err", "note", "path",
         "created", "kind", "fmt", "subs", "alang")

lock = threading.RLock()
jobs = []
_running = set()
_saved = 0.0


def save(force=True):
    global _saved
    with lock:
        if not force and time.time() - _saved < 5:
            return
        _saved = time.time()
        config.write_atomic(FILE, json.dumps(jobs))


def find(jid):
    with lock:
        return next((j for j in jobs if j["id"] == jid), None)


def active(j):
    return j["st"] in ("queued", "running", "waiting")


def check(j):
    """Called often by the workers: stops them when the job was paused or removed."""
    if j["st"] != "running" or find(j["id"]) is None:
        raise Stopped


def progress(j, **kw):
    with lock:
        if j["st"] == "running":
            j.update(kw)
    save(False)


def listing():
    with lock:
        return [{k: j.get(k) for k in SHOWN} for j in jobs]


def safe_name(n):
    s = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", n).strip().strip(".")
    while len(s.encode()) > 200:
        s = s[:-1]
    return s or "file"


def add(body, sender=""):
    files.writable()
    url = str(body.get("url") or "").strip()
    kind = body.get("kind") if body.get("kind") in ("yt", "torrent") else "http"
    if url.startswith("magnet:"):
        kind = "torrent"
    if kind == "torrent":
        if not re.search(r"btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})(?![0-9A-Za-z])", url):
            raise Err("That is not a valid magnet link")
    elif not re.match(r"https?://[^/]", url):
        raise Err("Not a web address")
    if not body.get("dir"):
        raise Err("Missing folder")
    folder = files.jail(str(body["dir"]))
    subs = body.get("subIdx")
    j = {"id": uuid.uuid4().hex[:12], "url": url, "dir": folder, "kind": kind, "from": sender,
         "title": str(body.get("title") or ""), "name": safe_name(str(body["name"])) if body.get("name") else None,
         "hint": str(body.get("hint") or "").lstrip(".") or None,
         "headers": {str(k): str(v) for k, v in (body.get("headers") or {}).items() if v},
         "fmt": str(body.get("fmt") or "best"), "subs": str(body.get("subs") or ""), "alang": str(body.get("alang") or ""),
         "fileIdx": int(body.get("fileIdx", -1) if body.get("fileIdx") is not None else -1),
         "subIdx": [int(x) for x in subs] if isinstance(subs, list) else [],
         "st": "queued", "done": 0, "total": 0, "speed": 0, "err": None, "note": None, "path": None, "etag": None,
         "created": int(time.time() * 1000)}
    with lock:
        jobs.insert(0, j)
        save()
    kick()
    return j


def pause(jid):
    with lock:
        j = find(jid)
        if not j:
            raise Err("Unknown download", 404)
        if active(j):
            j.update(st="paused", speed=0, note=None)
        save()


def resume(jid):
    files.writable()
    with lock:
        j = find(jid)
        if not j:
            raise Err("Unknown download", 404)
        if j["st"] in ("paused", "failed"):
            j.update(st="queued", err=None, note=None)
        save()
    kick()


def cancel(jid):
    with lock:
        j = find(jid)
        if not j:
            return
        jobs.remove(j)
        save()
        busy = jid in _running
    if not busy:
        _clean(j)


def clear():
    with lock:
        jobs[:] = [j for j in jobs if j["st"] != "done"]
        save()


def _clean(j):
    if j["st"] == "done":
        return
    for p in (f".shadow-{j['id']}.part", f".shadow-{j['id']}.work"):
        p = os.path.join(j["dir"], p)
        shutil.rmtree(p) if os.path.isdir(p) else os.path.exists(p) and os.remove(p)
    if j["kind"] == "torrent":
        from . import torrent
        torrent.forget(j)


def kick():
    with lock:
        for j in sorted(jobs, key=lambda x: x["created"]):
            if len(_running) >= MAX_RUNNING:
                break
            if j["st"] == "queued" and j["id"] not in _running:
                _running.add(j["id"])
                j["st"] = "running"
                threading.Thread(target=_worker, args=(j,), daemon=True).start()


def _worker(j):
    try:
        _run(j)
    except Stopped:
        pass
    except Exception as e:  # a bug here must not leave a job "running" for ever
        with lock:
            j.update(st="failed", err=f"{type(e).__name__}: {e}", speed=0, note=None)
    finally:
        with lock:
            _running.discard(j["id"])
            gone = find(j["id"]) is None
            save()
        if gone:
            try:
                _clean(j)
            except OSError:
                pass
        kick()


def _run(j):
    fails, last = 0, -1
    while True:
        with lock:
            j.update(st="running", err=None, note=None)
        try:
            try:
                folder = files.jail(j["dir"])
                os.makedirs(folder, exist_ok=True)
            except (Err, OSError) as e:
                raise Permanent("The folder is not there. Is the drive connected?") from e
            if j["kind"] == "yt":
                from . import yt
                yt.run(j, folder)
            elif j["kind"] == "torrent":
                from . import torrent
                torrent.run(j, folder)
            else:
                fetch(j, folder)
            return
        except Permanent as e:
            with lock:
                if active(j):
                    j.update(st="failed", err=str(e), speed=0, note=None)
            return
        except (OSError, http.client.HTTPException) as e:
            msg = str(getattr(e, "reason", "") or e) or type(e).__name__
            if j["done"] > last:
                fails, last = 0, j["done"]
            fails += 1
            if fails > 20:
                raise Permanent("Stopped after many failed tries: " + msg) from e
            wait = min(60, 2 << min(fails, 5))
            with lock:
                if j["st"] != "running":
                    raise Stopped from e
                j.update(st="waiting", err=msg, speed=0, note=f"Connection problem, trying again in {wait}s")
            end = time.time() + wait
            while time.time() < end:
                if j["st"] != "waiting" or find(j["id"]) is None:
                    raise Stopped from e
                time.sleep(0.3)


def _name(j, headers, url):
    if j["name"]:
        return j["name"]
    m = Message()
    m["Content-Disposition"] = headers.get("Content-Disposition") or ""
    raw = m.get_filename()
    if raw:
        try:  # servers often send UTF-8 bytes that were read as Latin-1
            raw = raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    else:
        raw = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    n = safe_name(raw or j["title"])
    if not 1 <= len(files.ext(n)) <= 5:
        base = safe_name(j["title"]) if j["title"] else n
        mime = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
        e = {"video/x-matroska": "mkv", "image/jpeg": "jpg", "audio/mpeg": "mp3",
             "application/vnd.android.package-archive": "apk"}.get(mime)
        if not e and mime not in ("", "application/octet-stream", "text/html"):
            e = (mimetypes.guess_extension(mime) or "").lstrip(".")
        e = e or j["hint"]
        n = f"{base}.{e}" if e else base
    return n


def _refused(code):
    if code in (401, 403):
        return f"The site refused the download ({code}). The link may only work on the phone that opened the page, or it has expired"
    if code in (404, 410):
        return f"The file is no longer there ({code}). The link has expired"
    return f"The site answered with error {code}"


def fetch(j, folder):
    part = os.path.join(folder, f".shadow-{j['id']}.part")
    have = os.path.getsize(part) if os.path.exists(part) else 0
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update({k: v for k, v in j["headers"].items()
              if k.lower() not in ("cookie-page", "range", "host", "ext-hint", "accept-encoding")})
    if have:
        h["Range"] = f"bytes={have}-"
        if j["etag"]:
            h["If-Range"] = j["etag"]
    try:
        r = urllib.request.urlopen(urllib.request.Request(j["url"], headers=h), timeout=45)
    except urllib.error.HTTPError as e:
        if e.code == 416:
            if have and (e.headers.get("Content-Range") or "").endswith(f"/{have}"):
                return _finish(j, folder, part, _name(j, e.headers, e.url))
            os.path.exists(part) and os.remove(part)
            raise OSError("The file changed on the server, starting again") from e
        if 400 <= e.code < 500 and e.code not in (408, 429):
            raise Permanent(_refused(e.code)) from e
        raise OSError(f"HTTP {e.code}") from e
    with r:
        mime = (r.headers.get("Content-Type") or "").split(";")[0].lower()
        if mime == "text/html" and (j["hint"] == "mp4" or (j["name"] and "." in j["name"])):
            raise Permanent("The link gave a web page, not a file. It has probably expired")
        if r.status != 206:
            have = 0
            total = int(r.headers.get("Content-Length") or 0)
        else:
            total = int((r.headers.get("Content-Range") or "/0").rsplit("/", 1)[-1].replace("*", "0"))
        tag = r.headers.get("ETag")
        name = _name(j, r.headers, r.url)
        with lock:
            j["etag"] = tag if tag and not tag.startswith("W/") else r.headers.get("Last-Modified")
            j["title"] = j["title"] or name
        room = shutil.disk_usage(folder).free
        if total and total - have > room:
            raise Permanent("Not enough space on this drive")
        progress(j, done=have, total=total)
        done, t0, b0 = have, time.time(), have
        with open(part, "ab" if have else "wb") as f:
            while True:
                check(j)
                b = r.read(262144)
                if not b:
                    break
                f.write(b)
                done += len(b)
                now = time.time()
                if now - t0 > 0.7:
                    progress(j, done=done, speed=int((done - b0) / (now - t0)))
                    t0, b0 = now, done
        progress(j, done=done, speed=0)
    if total and done != total:
        raise OSError("The connection closed early")
    _finish(j, folder, part, name)


def _finish(j, folder, part, name):
    dst = files.unique(folder, name)
    os.replace(part, dst)
    finished(j, dst)


def finished(j, dst, size=None, note=None):
    n = size or os.path.getsize(dst)
    with lock:
        j.update(st="done", done=n, total=n, speed=0, path=dst, name=os.path.basename(dst), note=note, err=None)
        save()


def start():
    try:
        with open(FILE) as f:
            jobs.extend(json.load(f))
    except (OSError, ValueError):
        pass
    for j in jobs:
        if active(j):
            j.update(st="queued", speed=0, note=None)

    def go():
        time.sleep(float(os.environ.get("SHADOW_DL_DELAY", "20")))  # USB drives and the network come up first
        kick()
    threading.Thread(target=go, daemon=True).start()
