"""One way to use files, whether they are on this Pi ("local") or on a paired device; and the copy/move queue."""
import json
import os
import threading
import time
import uuid

from . import config, files, peers
from .files import Err


class Local:
    id = "local"

    def roots(self): return files.roots()
    def list(self, p): return files.listdir(p)
    def stat(self, p): return files.stat(p)
    def mkdir(self, p): files.mkdir(p)
    def delete(self, p): files.delete(p, True)
    def rename(self, a, b): files.rename(a, b)
    def hide(self, p, on): files.set_hidden(p, on)

    def open(self, p):
        p = files.jail(p)
        return open(p, "rb"), os.path.getsize(p)

    def write(self, p, size, mtime, read):
        files.write(p, size, mtime, read)


class Remote:
    def __init__(self, pid):
        self.id = pid

    def _j(self, m, ep, **q): return peers.jcall(self.id, m, ep, q)
    def roots(self): return self._j("GET", "info").get("roots", [])
    def list(self, p): return self._j("GET", "list", path=p)["entries"]
    def stat(self, p): return self._j("GET", "stat", path=p)
    def mkdir(self, p): self._j("POST", "mkdir", path=p)
    def delete(self, p): self._j("POST", "delete", path=p, recursive="1")
    def rename(self, a, b): self._j("POST", "rename", path=a, to=b)
    def hide(self, p, on): self._j("POST", "hide", path=p, on="1" if on else "0")

    def open(self, p):
        r = peers.call(self.id, "GET", "get", {"path": p})
        return r, int(r.headers.get("Content-Length", 0))

    def write(self, p, size, mtime, read):
        def chunks():
            left = size
            while left > 0:
                b = read(min(262144, left))
                if not b:
                    raise OSError("The file ended early")
                left -= len(b)
                yield b
        with peers.call(self.id, "PUT", "put", {"path": p, "mtime": mtime}, chunks(),
                        {"Content-Length": str(size)}) as r:
            r.read()


def get(sid):
    if sid == "local":
        return Local()
    if not config.peer(sid):
        raise Err("That device was removed", 404)
    return Remote(sid)


def join(d, n):
    return d.rstrip("/") + "/" + n


class Cancelled(Exception):
    pass


jobs = []
_lock = threading.Lock()
_wake = threading.Event()


def add(src, paths, dst, folder, move):
    if move or dst == "local":
        files.writable()
    get(src), get(dst)
    j = {"id": uuid.uuid4().hex[:12], "src": src, "paths": paths, "dst": dst, "dir": folder, "move": move,
         "st": "queued", "done": 0, "total": 0, "speed": 0, "name": os.path.basename(paths[0].rstrip("/")),
         "count": len(paths), "err": None}
    with _lock:
        jobs.insert(0, j)
        del jobs[60:]
    _wake.set()
    return j


def cancel(jid):
    for j in jobs:
        if j["id"] == jid and j["st"] in ("queued", "running"):
            j["st"] = "cancelled"


def clear():
    with _lock:
        jobs[:] = [j for j in jobs if j["st"] in ("queued", "running")]


def _free(d, folder, name):
    taken = {e["n"].lower() for e in d.list(folder)}
    if name.lower() not in taken:
        return name
    base, dot, e = name.rpartition(".")
    if not dot or not base:
        base, e = name, ""
    i = 1
    while True:
        n = f"{base} ({i})" + (f".{e}" if e else "")
        if n.lower() not in taken:
            return n
        i += 1


def _run(j):
    s, d = get(j["src"]), get(j["dst"])
    same = j["src"] == j["dst"]
    for p in j["paths"]:
        if same and (j["dir"].rstrip("/") + "/").startswith(p.rstrip("/") + "/"):
            raise Err("A folder cannot go inside itself")
    todo = []  # (source, target, entry)

    def walk(p, t, e):
        if j["st"] == "cancelled":
            raise Cancelled
        todo.append((p, t, e))
        if e["d"]:
            for c in s.list(p):
                walk(join(p, c["n"]), join(t, c["n"]), c)
        else:
            j["total"] += e["s"]

    moved = []
    for p in j["paths"]:
        name = os.path.basename(p.rstrip("/"))
        if j["move"] and same:
            if os.path.dirname(p.rstrip("/")) == j["dir"].rstrip("/"):
                continue
            s.rename(p, join(j["dir"], _free(d, j["dir"], name)))
            continue
        walk(p, join(j["dir"], _free(d, j["dir"], name)), s.stat(p))
        moved.append(p)
    t0, b0 = time.time(), 0
    for p, t, e in todo:
        if e["d"]:
            d.mkdir(t)
            continue
        j["name"] = e["n"]
        f, size = s.open(p)
        try:
            def read(n):
                nonlocal t0, b0
                if j["st"] == "cancelled":
                    raise Cancelled
                b = f.read(n)
                j["done"] += len(b)
                now = time.time()
                if now - t0 > 0.8:
                    j["speed"] = int((j["done"] - b0) / (now - t0))
                    t0, b0 = now, j["done"]
                return b
            d.write(t, size, e["m"], read)
        finally:
            f.close()
        if j["move"] and d.stat(t)["s"] != size:
            raise Err(f"{e['n']} did not arrive complete, nothing was removed")
    if j["move"]:
        for p in moved:
            s.delete(p)


def _loop():
    while True:
        j = next((x for x in reversed(jobs) if x["st"] == "queued"), None)
        if not j:
            _wake.wait()
            _wake.clear()
            continue
        j["st"] = "running"
        try:
            _run(j)
            if j["st"] != "cancelled":
                j["st"], j["done"] = "done", j["total"]
        except Cancelled:
            pass
        except Exception as e:
            j["st"], j["err"] = "failed", str(e) or type(e).__name__
        j["speed"] = 0


def start():
    threading.Thread(target=_loop, daemon=True).start()
