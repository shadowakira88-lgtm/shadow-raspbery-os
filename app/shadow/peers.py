"""Talks to a paired device's Shadow Explorer (HTTPS, pinned certificate, X-Token header)."""
import concurrent.futures as cf
import hashlib
import http.client
import json
import ssl
import threading
import time
from urllib.parse import urlencode

from . import config, net
from .config import cfg
from .files import Err

_pool = cf.ThreadPoolExecutor(32, "peer")
_good = {}
_idle = {}
_lock = threading.Lock()
online = {}  # id -> (bool, when, message, info)


def _connect(p, hp, timeout):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the exact certificate is checked below, before the token is sent
    c = http.client.HTTPSConnection(*net.split(hp), timeout=timeout, context=ctx, blocksize=262144)
    c.connect()
    if hashlib.sha256(c.sock.getpeercert(True)).hexdigest() != p["fp"]:
        c.close()
        raise Err("The certificate does not match the paired device", 502)
    return c


def _headers(p, extra=None):
    return {"X-Token": p["token"], "X-Peer": cfg["id"], **(extra or {})}


def _fail(r):
    try:
        m = json.loads(r.read(65536)).get("error")
    except (ValueError, AttributeError, OSError):
        m = None
    return Err("Access denied. Pair this device again" if r.status == 401 else m or f"HTTP {r.status}",
               r.status if r.status in (403, 404, 409) else 502)


def ping(p, hp):
    c = _connect(p, hp, 5)
    try:
        c.request("GET", "/api/info", headers=_headers(p))
        r = c.getresponse()
        if r.status != 200:
            raise _fail(r)
        return hp, json.loads(r.read())
    finally:
        c.close()


def resolve(p, force=False):
    if not force and p["id"] in _good:
        return _good[p["id"]]
    cands = list(dict.fromkeys([v for k, v in list(net.found.items()) if p["id"].startswith(k)] + p["addrs"]))

    def wan():
        hp = net.wan_lookup(p["id"])
        if not hp or hp in cands:
            raise OSError("no internet address")
        return ping(p, hp)

    fs = [_pool.submit(ping, p, c) for c in cands] + [_pool.submit(wan)]
    denied = None
    try:
        for f in cf.as_completed(fs, timeout=12):
            try:
                hp, info = f.result()
            except Err as e:
                denied = e
                continue
            except (OSError, ValueError, http.client.HTTPException):
                continue
            _good[p["id"]] = hp
            addrs = list(dict.fromkeys([hp] + [str(a) for a in info.get("addrs", [])] + p["addrs"]))[:8]
            config.update_peer(p["id"], addrs=addrs, name=str(info.get("name") or p["name"])[:60])
            online[p["id"]] = (True, time.time(), "", info)
            return hp
    except cf.TimeoutError:
        pass
    online[p["id"]] = (False, time.time(), str(denied or "Offline"), None)
    raise denied or Err(f"Cannot reach {p['name']}", 504)


class Reply:
    """An answer whose connection goes back to the pool once the body was read to the end."""

    def __init__(self, r, c, key):
        self.r, self.c, self.key = r, c, key
        self.status, self.headers = r.status, r.headers

    def read(self, n=None):
        return self.r.read(n) if n is not None else self.r.read()

    def close(self):
        if self.r.isclosed() and not self.r.will_close:
            with _lock:
                l = _idle.setdefault(self.key, [])
                if len(l) < 4:
                    l.append((self.c, time.time()))
                    return
        self.c.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def call(pid, method, ep, q=None, body=None, headers=None, retry=True):
    p = config.peer(pid)
    if not p:
        raise Err("That device was removed", 404)
    hp = resolve(p)
    key = (pid, hp)
    c = None
    with _lock:
        l = _idle.get(key, [])
        while l and body is None:
            x, t = l.pop()
            if time.time() - t < 20:
                c = x
                break
            x.close()
    try:
        c = c or _connect(p, hp, 60)
        h = _headers(p, headers)
        if body is None and method != "GET":
            h["Content-Length"] = "0"
        c.request(method, f"/api/{ep}" + ("?" + urlencode(q) if q else ""), body=body, headers=h)
        r = c.getresponse()
    except (OSError, http.client.HTTPException) as e:
        if c:
            c.close()
        _good.pop(pid, None)
        if retry and body is None:
            return call(pid, method, ep, q, None, headers, False)
        raise Err(f"Connection to {p['name']} failed: {e}", 502) from e
    if r.status >= 400:
        e = _fail(r)
        c.close()
        raise e
    return Reply(r, c, key)


def jcall(pid, method, ep, q=None, body=None):
    with call(pid, method, ep, q, body) as r:
        return json.loads(r.read() or b"{}")


def pair(code):
    p = config.parse_code(code)
    if p["id"] == cfg["id"]:
        raise Err("That is this device's own code")
    hp, info = None, None
    for a in p["addrs"]:
        try:
            hp, info = ping(p, a)
            break
        except (OSError, ValueError, http.client.HTTPException):
            continue
    if not hp:
        raise Err("Could not reach that device. Open Shadow Explorer on it and check that both are on the same network", 504)
    p["name"] = str(info.get("name") or p["name"])[:60]
    config.save_peer(p)
    _good[p["id"]] = hp
    introduce(p["id"])
    return p


def introduce(pid):
    """Lets the other device list this Pi too, so nothing has to be scanned there."""
    body = json.dumps({"id": cfg["id"], "n": cfg["name"], "t": cfg["token"], "f": config.fingerprint(),
                       "a": net.addresses()}).encode()
    try:
        jcall(pid, "POST", "pair", None, body)
    except (Err, ValueError):
        pass


def link(a_id, b_id):
    """Makes two paired devices list each other (each is told about the other). Returns a short result text."""
    a, b = config.peer(a_id), config.peer(b_id)
    if not a or not b or a_id == b_id:
        raise Err("Pick two different paired devices")

    def tell(to, who):
        body = json.dumps({"id": who["id"], "n": who["name"], "t": who["token"], "f": who["fp"], "a": who["addrs"]}).encode()
        try:
            jcall(to["id"], "POST", "pair", None, body)
            return None
        except Err as e:
            return f"{to['name']}: {e}"
        except (OSError, ValueError, http.client.HTTPException):
            return f"{to['name']} cannot be reached"

    errs = [e for e in (tell(a, b), tell(b, a)) if e]
    if errs:
        raise Err(". ".join(errs))
    return f"{a['name']} and {b['name']} now list each other"


def watch():
    """Keeps the online dots of the Home screen fresh."""
    while True:
        def one(p):
            try:
                resolve(p, True)
            except Exception:
                _good.pop(p["id"], None)
        for p in config.peers():
            threading.Thread(target=one, args=(p,), daemon=True).start()
        time.sleep(25)
