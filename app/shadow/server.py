"""Two servers: the paired-device API (HTTPS, all networks) and the screen's own page (this machine only)."""
import hmac
import json
import mimetypes
import os
import re
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import config, downloads, files, net, peers, screen, sources, system
from .config import cfg
from .files import Err


class Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 75

    def log_message(self, *a):
        pass

    def parse(self):
        u = urlsplit(self.path)
        self.p = u.path
        self.q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
        self.left = 0
        try:
            self.left = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            pass

    def need(self, k):
        if k not in self.q:
            raise Err("Missing parameter: " + k)
        return self.q[k]

    def take(self, n):
        b = self.rfile.read(min(n, self.left)) if self.left else b""
        self.left -= len(b)
        return b

    def body(self, limit=262144):
        if self.headers.get("Content-Length") is None:
            raise Err("Length required", 411)
        if self.left > limit:
            raise Err("Request too large")
        b = b""
        while self.left:
            x = self.take(self.left)
            if not x:
                raise OSError("Request interrupted")
            b += x
        try:
            j = json.loads(b or b"{}")
        except ValueError as e:
            raise Err("Bad request") from e
        if not isinstance(j, dict):
            raise Err("Bad request")
        return j

    def send(self, code, ctype, data, extra=()):
        self.send_response_only(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, j, code=200):
        self.send(code, "application/json; charset=utf-8", json.dumps(j).encode())

    def fail(self, e):
        """Answers with the reason; first swallows an upload so the sender gets to read it."""
        code = e.status if isinstance(e, Err) else 403 if isinstance(e, PermissionError) else 404 if isinstance(e, FileNotFoundError) else 500
        msg = str(e) if isinstance(e, Err) else "This device has no permission for that item" if isinstance(e, PermissionError) \
            else (e.strerror or str(e)) if isinstance(e, OSError) else f"{type(e).__name__}: {e}"
        self.close_connection = True
        try:
            while self.left and self.take(262144):
                pass
            self.json({"error": msg}, code)
        except OSError:
            pass

    def send_range(self, f, total, ctype, start_f=None):
        """Sends a whole file or the asked part of it."""
        a, b, part = 0, total - 1, False
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
        if m and total and (m[1] or m[2]):
            part = True
            if m[1]:
                a = int(m[1])
                b = min(int(m[2]), b) if m[2] else b
            else:
                a = max(0, total - int(m[2]))
            if a > b:
                raise Err("Range not satisfiable", 416)
        n = b - a + 1 if total else 0
        self.send_response_only(206 if part else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if part:
            self.send_header("Content-Range", f"bytes {a}-{b}/{total}")
        self.send_header("Content-Length", str(n))
        self.end_headers()
        if self.command == "HEAD":
            return
        f.seek(a)
        try:
            while n > 0:
                x = f.read(min(262144, n))
                if not x:
                    raise OSError("the file got shorter")
                self.wfile.write(x)
                n -= len(x)
        except (OSError, ValueError):
            self.close_connection = True  # the header is out: all that is left is to hang up


# ---- for paired devices ----

_fails = {}


class Api(Base):
    def setup(self):
        self.request.settimeout(15)
        self.request.do_handshake()
        super().setup()
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def do_GET(self):
        self.parse()
        ip = self.client_address[0]
        n, until = _fails.get(ip, (0, 0))
        if until > time.time():
            return self.fail(Err("Too many wrong attempts, try later", 429))
        if not hmac.compare_digest((self.headers.get("X-Token") or "").encode(), cfg["token"].encode()):
            n += 1
            if len(_fails) > 5000:
                _fails.clear()
            _fails[ip] = (0, time.time() + 300) if n >= 8 else (n, 0)
            time.sleep(0.4)
            self.left = min(self.left, 0)
            return self.fail(Err("Bad token", 401))
        _fails.pop(ip, None)
        try:
            who = self.headers.get("X-Peer")
            if who and self.p not in ("/api/info", "/api/pair"):
                p = config.peer(who)
                if p and not p.get("share", True):
                    raise Err("Sharing is off for this device on " + cfg["name"], 403)
            fn = getattr(self, "a_" + self.p.removeprefix("/api/").replace("-", "_"), None) if self.p.startswith("/api/") else None
            if not fn:
                raise Err("Unknown endpoint", 404)
            r = fn()
            if r is not False:
                self.json({"ok": True, **(r or {})} if self.command != "GET" else r or {"ok": True})
        except (ConnectionError, socket.timeout, ssl.SSLError):
            self.close_connection = True
        except Exception as e:
            self.fail(e)
        while self.left and not self.close_connection and self.take(65536):
            pass

    do_POST = do_PUT = do_GET

    def put(self):
        if self.command != "PUT":
            raise Err("Use PUT", 405)
        if self.headers.get("Content-Length") is None:
            raise Err("Length required", 411)

    def post(self):
        """Changes are never made by a plain GET."""
        if self.command == "GET":
            raise Err("Use POST", 405)

    def a_info(self):
        return {"id": cfg["id"], "name": cfg["name"], "ver": 4, "dl": 1, "yt": 1, "torrent": 1, "platform": "linux",
                "ro": cfg["readOnly"], "roots": [r for r in files.roots() if r["p"] not in cfg.get("hiddenShare", [])], "addrs": net.addresses()}

    def a_pair(self):
        self.post()
        try:
            p = config.peer_from(self.body(65536))
        except ValueError as e:
            raise Err(str(e)) from e
        if p["id"] == cfg["id"]:
            raise Err("That is this device")
        who = self.headers.get("X-Peer")
        if who and who != p["id"] and not cfg.get("allowIntro", True):
            raise Err("This device does not accept devices added by others", 403)
        old = config.peer(p["id"])
        if not old:
            config.save_peer(p)
        elif old["fp"] == p["fp"]:
            config.update_peer(p["id"], addrs=list(dict.fromkeys(p["addrs"] + old["addrs"]))[:8])
        return {"name": cfg["name"]}

    def a_list(self):
        hs = set(cfg.get("hiddenShare", []))
        return {"entries": [e for e in files.listdir(self.need("path")) if not (e.get("d") and os.path.join(files.jail(self.need("path")), e["n"]) in hs)]}
    def a_stat(self): return files.stat(self.need("path"))

    def a_get(self):
        p = files.jail(self.need("path"))
        if not os.path.isfile(p):
            raise Err("Not a file", 404)
        with open(p, "rb") as f:
            self.send_range(f, os.fstat(f.fileno()).st_size, "application/octet-stream")
        return False

    def a_thumb(self):
        t = files.thumb(self.need("path"))
        if not t:
            raise Err("No preview", 404)
        self.send(200, "image/jpeg", t)
        return False

    def a_put(self):
        self.put()
        files.write(self.need("path"), self.left, int(self.q.get("mtime") or 0), self.take)

    def a_mkdir(self): self.post(); files.mkdir(self.need("path"))
    def a_rename(self): self.post(); files.rename(self.need("path"), self.need("to"))
    def a_copy(self): self.post(); files.copy(self.need("path"), self.need("to"))
    def a_delete(self): self.post(); files.delete(self.need("path"), self.q.get("recursive") == "1")
    def a_hide(self):
        self.post()
        if self.q.get("mode") == "share": files.set_share_hidden(self.need("path"), self.q.get("on") != "0")
        else: files.set_hidden(self.need("path"), self.q.get("on") != "0")

    def a_apps(self):
        v = config.version()
        return {"platform": "linux", "canInstall": False,
                "apps": [{"n": "Shadow Explorer", "p": "com.elena.explorer", "v": f"1.0.{v}", "c": v, "s": False}]}

    def a_install(self): raise Err("Android apps cannot be installed on a Raspberry Pi. It updates itself in Settings", 403)
    def a_install_status(self): return {"state": "idle", "msg": ""}
    def a_launch(self): raise Err("Opening apps is not supported on a Raspberry Pi", 404)

    def a_dl_add(self):
        self.put()
        return {"id": downloads.add(self.body(), self.q.get("from", ""))["id"]}

    def a_dl_list(self): return {"jobs": downloads.listing()}
    def a_dl_pause(self): self.post(); downloads.pause(self.need("id"))
    def a_dl_resume(self): self.post(); downloads.resume(self.need("id"))
    def a_dl_cancel(self): self.post(); downloads.cancel(self.need("id"))
    def a_dl_clear(self): self.post(); downloads.clear()

    def a_cast(self):
        self.put()
        j = self.body(65536)
        path, src = str(j.get("path") or ""), str(j.get("from") or "")
        if not path:
            raise Err("Nothing to play")
        if not path.startswith(("http://", "https://")):
            if src and src != cfg["id"]:
                sources.get(src)
            else:
                src, path = "local", files.jail(path)
                if not os.path.isfile(path):
                    raise Err("The file is not on this device", 404)
        screen.play(src, path, str(j.get("name") or "") or None, max(0, int(j.get("pos") or 0)))

    def rc(self):
        if not cfg["remoteControl"]:
            raise Err("Remote control is off on the Pi. Turn it on in its Settings", 409)
        if self.command == "GET" and self.p != "/api/rc-frame":
            raise Err("Use POST", 405)

    def num(self, k):
        try:
            v = float(self.need(k))
        except ValueError as e:
            raise Err("Bad number: " + k) from e
        if v != v or abs(v) > 1e6:
            raise Err("Bad number: " + k)
        return v

    def a_rc_info(self):
        w, h = screen.size()
        on = cfg["remoteControl"] and screen.available()
        return {"active": on, "input": on, "w": w, "h": h, "platform": "linux"}

    def a_rc_request(self): pass
    def a_rc_stop(self): pass

    def a_rc_frame(self):
        self.rc()
        w = min(1920, max(160, int(self.q.get("w") or 720)))
        seq, jpg = screen.frame(w, min(90, max(20, int(self.q.get("q") or 55))), int(self.q.get("since") or -1), self.q.get("cur") != "0")
        self.send(200 if jpg else 204, "image/jpeg", jpg or b"", [("X-Seq", str(seq))])
        return False

    def a_rc_tap(self): self.rc(); screen.tap(self.num("x"), self.num("y"), float(self.q.get("ms") or 50))
    def a_rc_swipe(self): self.rc(); screen.swipe(self.num("x1"), self.num("y1"), self.num("x2"), self.num("y2"), float(self.q.get("ms") or 300))
    def a_rc_mouse(self): self.rc(); screen.mouse(self.num("x"), self.num("y"), self.q.get("a") or "move", self.q.get("b") or "l")
    def a_rc_wheel(self): self.rc(); screen.wheel(int(float(self.q.get("v") or 0)), int(float(self.q.get("h") or 0)))
    def a_rc_vkey(self): self.rc(); screen.vkey(int(self.num("vk")), self.q.get("a") == "up")
    def a_rc_cursor(self): self.rc(); screen.set_cursor(self.q.get("on") != "0")
    def a_rc_key(self): self.rc(); screen.key(self.need("k"))
    def a_rc_dpad(self): self.rc(); screen.key(self.need("k"))
    def a_rc_text(self): self.rc(); screen.text(self.need("t"))
    def a_rc_move(self): self.rc(); screen.move(self.num("dx"), self.num("dy"))
    def a_rc_scroll(self): self.rc(); screen.scroll(self.num("dx"), self.num("dy"))
    def a_rc_click(self): self.rc(); screen.click(self.need("b"))


class TlsServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, port):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ctx.load_cert_chain(config.CERT, config.KEY)
        self.room = threading.BoundedSemaphore(128)
        super().__init__(("0.0.0.0", port), Api)

    def get_request(self):
        s, a = super().get_request()
        s.settimeout(15)
        # the handshake happens in the connection's own thread, so a silent visitor blocks nobody
        return self.ctx.wrap_socket(s, server_side=True, do_handshake_on_connect=False), a

    def process_request(self, r, a):
        if not self.room.acquire(blocking=False):
            return self.shutdown_request(r)
        super().process_request(r, a)

    def process_request_thread(self, r, a):
        try:
            super().process_request_thread(r, a)
        finally:
            self.room.release()

    def handle_error(self, r, a):
        pass


_api = None


def start_api():
    """Starts (or, after the port changed, restarts) the server for paired devices."""
    global _api
    new = TlsServer(cfg["port"])
    old, _api = _api, new
    threading.Thread(target=new.serve_forever, daemon=True).start()
    if old:
        old.shutdown()
        old.server_close()


# ---- the page on the Pi's own screen ----

WEB = os.path.join(config.APP, "web")


class RemoteFile:
    """A seekable view of a file on a paired device, for the player."""

    def __init__(self, sid, path):
        self.sid, self.path, self.r = sid, path, None

    def seek(self, a):
        self.r = peers.call(self.sid, "GET", "get", {"path": self.path}, headers={"Range": f"bytes={a}-"} if a else None)

    def read(self, n):
        return self.r.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if self.r:
            self.r.close()


class Ui(Base):
    def do_GET(self):
        self.parse()
        try:
            # only this machine's own page: refuses other names (DNS tricks) and other pages' requests
            if self.headers.get("Host") not in (f"127.0.0.1:{config.UI_PORT}", f"localhost:{config.UI_PORT}"):
                raise Err("Not here", 403)
            if self.command == "POST":
                if self.headers.get("X-Shadow") != "1":
                    raise Err("Not allowed", 403)
                fn = getattr(self, "p_" + self.p.removeprefix("/ui/").replace("-", "_"), None)
                if not self.p.startswith("/ui/") or not fn:
                    raise Err("Not found", 404)
                j = self.body()
                try:
                    r = fn(j)
                except (KeyError, TypeError) as e:
                    raise Err("Bad request") from e
                return self.json(r if r is not None else {"ok": True})
            if self.p.startswith("/stream/"):
                return self.stream()
            if self.p.startswith("/ui/"):
                fn = getattr(self, "g_" + self.p[4:].replace("-", "_"), None)
                if not fn:
                    raise Err("Not found", 404)
                r = fn()
                return self.json(r) if r is not False else None
            self.static()
        except (ConnectionError, socket.timeout):
            self.close_connection = True
        except Exception as e:
            self.fail(e)

    do_POST = do_HEAD = do_GET

    def static(self):
        p = os.path.realpath(os.path.join(WEB, unquote(self.p).lstrip("/") or "index.html"))
        if not p.startswith(os.path.realpath(WEB) + "/") or not os.path.isfile(p):
            raise Err("Not found", 404)
        with open(p, "rb") as f:
            self.send(200, mimetypes.guess_type(p)[0] or "application/octet-stream", f.read(), [("Cache-Control", "no-cache")])

    def stream(self):
        sid, path = unquote(self.p[8:]), self.need("path")
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if sid == "local":
            with open(files.jail(path), "rb") as f:
                return self.send_range(f, os.fstat(f.fileno()).st_size, ctype)
        with RemoteFile(sid, path) as f:
            self.send_range(f, sources.get(sid).stat(path)["s"], ctype)

    def g_state(self):
        on = peers.online
        return {
            "name": cfg["name"], "version": config.version(), "addrs": net.addresses(), "lan": net.lan_ips(), "net": net.state,
            "roots": files.roots(), "drives": system.state["drives"], "health": system.health(), "update": system.state["update"],
            "peers": [{"id": p["id"], "name": p["name"], "share": p.get("share", True), "online": on.get(p["id"], (None,))[0],
                       "msg": (on.get(p["id"]) or (0, 0, ""))[2], "platform": ((on.get(p["id"]) or (0, 0, 0, None))[3] or {}).get("platform")}
                      for p in config.peers()],
            "hiddenShare": cfg.get("hiddenShare", []), "favs": cfg["favs"], "downloads": downloads.listing(), "transfers": sources.jobs, "playing": screen.now["title"],
            "set": {k: cfg[k] for k in ("port", "readOnly", "remoteControl", "allowIntro", "wanPublish", "wanPort", "ddns", "upnp", "smb", "ssh")},
            "downloadsDir": os.path.join(config.INTERNAL, "Downloads"),
        }

    def g_roots(self): return {"roots": sources.get(self.need("src")).roots()}
    def g_list(self): return {"entries": sources.get(self.need("src")).list(self.need("path"))}

    def g_thumb(self):
        sid, path = self.need("src"), self.need("path")
        if sid == "local":
            t = files.thumb(path)
        else:
            with peers.call(sid, "GET", "thumb", {"path": path}) as r:
                t = r.read()
        if not t:
            raise Err("No preview", 404)
        self.send(200, "image/jpeg", t, [("Cache-Control", "max-age=3600")])
        return False

    def g_code(self):
        a = net.addresses()
        code = config.make_code(a)
        svg = subprocess.run(["qrencode", "-t", "SVG", "-l", "L", "-m", "2", "--svg-path", "-o", "-"], input=code.encode(),
                             capture_output=True, timeout=10, check=True).stdout.decode()
        return {"code": code, "svg": svg[svg.index("<svg"):], "addrs": a}

    def g_wifi(self): return {"networks": system.wifi()}

    def g_keys(self):
        acts = [("up", "Up"), ("down", "Down"), ("left", "Left"), ("right", "Right"), ("ok", "OK"), ("back", "Back"),
                ("menu", "Menu"), ("home", "Home"), ("prev", "Previous video"), ("next", "Next video"), ("play", "Play or pause")]
        return {"learning": screen.learned["on"], "got": screen.learned["key"], "gotName": screen.learned["name"],
                "keys": [{"id": i, "name": n, "key": screen.key_name(cfg["keymap"].get(i))} for i, n in acts]}

    def p_learn(self, j):
        screen.learned.update(on=bool(j.get("on")), key=None, name=None)

    def p_keymap(self, j):
        m = dict(cfg["keymap"])
        if j.get("reset"):
            m = {}
        elif j["key"]:
            if j["id"] not in screen.ACTIONS or not re.fullmatch(r"k\d+|a\d+[+-]", j["key"]):
                raise Err("Unknown key")
            m = {k: v for k, v in m.items() if v != j["key"]}
            m[j["id"]] = j["key"]
        config.update(keymap=m)

    def p_op(self, j):
        s = sources.get(j["src"])
        if j["op"] == "mkdir":
            s.mkdir(j["path"])
        elif j["op"] == "rename":
            s.rename(j["path"], j["to"])
        elif j["op"] == "delete":
            for p in j["paths"]:
                s.delete(p)
        else:
            raise Err("Unknown action")

    def p_transfer(self, j): return {"id": sources.add(j["src"], [str(p) for p in j["paths"]], j["dst"], j["dir"], bool(j["move"]))["id"]}
    def p_transfer_cancel(self, j): sources.cancel(j["id"])
    def p_transfer_clear(self, j): sources.clear()
    def p_play(self, j): screen.play(j["src"], files.jail(j["path"]) if j["src"] == "local" else j["path"])
    def p_dl_add(self, j): return {"id": downloads.add(j)["id"]}
    def p_dl_pause(self, j): downloads.pause(j["id"])
    def p_dl_resume(self, j): downloads.resume(j["id"])
    def p_dl_cancel(self, j): downloads.cancel(j["id"])
    def p_dl_clear(self, j): downloads.clear()

    def p_fav(self, j):
        l = [f for f in cfg["favs"] if (f["src"], f["path"]) != (j["src"], j["path"])]
        if j["on"]:
            l.append({"src": j["src"], "path": j["path"], "name": str(j["name"])})
        config.update(favs=l)

    def p_pair(self, j):
        try:
            return {"name": peers.pair(j["code"])["name"]}
        except ValueError as e:
            raise Err(str(e)) from e

    def p_unpair(self, j): config.remove_peer(j["id"])
    def p_link(self, j): return {"msg": peers.link(j["a"], j["b"])}
    def p_unhide_share(self, j): files.set_share_hidden(j["path"], False)
    def p_share(self, j): config.update_peer(j["id"], share=bool(j["on"]))

    def p_set(self, j):
        k, v = j["k"], j["v"]
        if k in ("readOnly", "remoteControl", "allowIntro", "wanPublish", "upnp"):
            config.update(**{k: bool(v)})
        elif k == "name":
            v = str(v).strip()[:40]
            if not v:
                raise Err("The name cannot be empty")
            config.update(name=v)
        elif k == "ddns":
            config.update(ddns=re.sub(r"^\w+://|/.*$", "", str(v).strip()))
        elif k in ("port", "wanPort"):
            v = int(v) if str(v).isdigit() else 0
            if not (1024 <= v <= 65535 or (k == "wanPort" and v == 0)) or (k == "port" and v == config.UI_PORT):
                raise Err("Use a port from 1024 to 65535")
            old = cfg[k]
            if v != old:
                config.update(**{k: v})
                if k == "port":
                    try:
                        start_api()
                    except OSError as e:
                        config.update(port=old)
                        raise Err(f"Port {v} is already used") from e
                    net.republish()
        else:
            raise Err("Unknown setting")
        net.wake.set()

    def p_smb(self, j):
        out = system.ctl("smb", "on" if j["on"] else "off")
        config.update(smb=bool(j["on"]))
        return {"password": out}

    def p_ssh(self, j):
        out = system.ctl("ssh", "on" if j["on"] else "off")
        config.update(ssh=bool(j["on"]))
        return {"password": out}

    def p_wifi(self, j):
        if "radio" in j:
            system.ctl("wifi-radio", "on" if j["radio"] else "off")
        else:
            system.ctl("wifi-connect", data=json.dumps({"ssid": j["ssid"], "password": j.get("password") or ""}), timeout=70)
        net.wake.set()

    def p_eject(self, j): system.eject(j["dev"])

    def p_power(self, j):
        if j["what"] not in ("off", "restart"):
            raise Err("Unknown action")
        downloads.save()
        system.ctl("power", j["what"])

    def p_check_update(self, j): system.check_update()
    def p_update(self, j): system.do_update()


class UiServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, r, a):
        pass


def start_ui():
    UiServer(("127.0.0.1", config.UI_PORT), Ui).serve_forever()
