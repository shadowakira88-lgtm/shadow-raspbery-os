"""Starts two copies of the program ("Pi" and "Other") and uses them the way a paired phone does."""
import base64
import hashlib
import http.client
import http.server
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import quote, urlencode

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
TMP = tempfile.mkdtemp(prefix="shadowtest")


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Device:
    def __init__(self, name):
        self.dir = os.path.join(TMP, name)
        self.data, self.store, self.media = (os.path.join(self.dir, x) for x in ("data", "Storage", "media"))
        for d in (self.data, self.store, os.path.join(self.media, "Movies HDD")):
            os.makedirs(d)
        self.port, self.ui = port(), port()
        with open(os.path.join(self.data, "config.json"), "w") as f:
            json.dump({"name": name, "port": self.port}, f)
        self.start()

    def start(self):
        env = {**os.environ, "SHADOW_DATA": self.data, "SHADOW_STORAGE": self.store, "SHADOW_MEDIA": self.media, "SHADOW_TEST": "1",
               "SHADOW_UI_PORT": str(self.ui), "SHADOW_DL_DELAY": "0", "OPENSSL_CONF": os.path.join(APP, "sys/openssl.cnf")}
        self.p = subprocess.Popen([sys.executable, "-m", "shadow"], cwd=APP, env=env)
        for _ in range(80):
            try:
                if self.get("state")["name"]:
                    break
            except OSError:
                time.sleep(0.1)
        with open(os.path.join(self.data, "config.json")) as f:
            self.cfg = json.load(f)

    def stop(self):
        self.p.terminate()
        self.p.wait()

    # the page on the Pi
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.ui, timeout=30)
        c.request("GET", "/ui/" + path)
        return json.loads(c.getresponse().read())

    def post(self, path, **j):
        c = http.client.HTTPConnection("127.0.0.1", self.ui, timeout=30)
        c.request("POST", "/ui/" + path, json.dumps(j), {"X-Shadow": "1"})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    # a paired phone
    def api(self, m, ep, q=None, body=None, headers=None, token=None):
        ctx = ssl._create_unverified_context()
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=30)
        c.request(m, f"/api/{ep}" + ("?" + urlencode(q) if q else ""), body, {"X-Token": token or self.cfg["token"], **(headers or {})})
        r = c.getresponse()
        d = r.read()
        return r.status, json.loads(d) if (r.headers["Content-Type"] or "").startswith("application/json") else d, r.headers

    def code(self):
        c = json.loads(base64.urlsafe_b64decode(self.get("code")["code"][5:] + "==="))
        c["a"] = [f"127.0.0.1:{self.port}"]
        return "ELX1-" + base64.urlsafe_b64encode(json.dumps(c).encode()).decode().rstrip("=")


def wait(f, sec=40):
    end = time.time() + sec
    while time.time() < end:
        x = f()
        if x:
            return x
        time.sleep(0.2)
    raise AssertionError("took too long")


BIG = os.urandom(3_000_000)


class Site(http.server.BaseHTTPRequestHandler):
    """A download site: resumes, drops the first connection half way, refuses one link."""
    protocol_version = "HTTP/1.1"
    drops, ranges = 0, []

    def log_message(self, *a): pass

    def do_GET(self):
        if self.path == "/gone":
            self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
        if self.path == "/slow":
            self.send_response(200); self.send_header("Content-Length", "50000000"); self.end_headers()
            try:
                while True:
                    self.wfile.write(b"x" * 20000); time.sleep(0.05)
            except OSError:
                return
        r = re.match(r"bytes=(\d+)-", self.headers.get("Range") or "")
        a = int(r[1]) if r else 0
        Site.ranges.append(a)
        self.send_response(206 if r else 200)
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(BIG) - a))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''Hari%20Raya%202026.mp4")
        if r:
            self.send_header("Content-Range", f"bytes {a}-{len(BIG) - 1}/{len(BIG)}")
        self.end_headers()
        if not r:
            self.wfile.write(BIG[:1_000_000]); self.wfile.flush(); self.close_connection = True
            return
        self.wfile.write(BIG[a:])


class Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pi, cls.other = Device("Pi"), Device("Other")
        cls.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.url = f"http://127.0.0.1:{cls.site.server_address[1]}"
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        s, r = cls.pi.post("pair", code=cls.other.code())
        assert s == 200, r

    @classmethod
    def tearDownClass(cls):
        cls.pi.stop(); cls.other.stop(); cls.site.shutdown()

    def test_01_identity(self):
        s, j, _ = self.pi.api("GET", "info")
        self.assertEqual((s, j["name"], j["ro"], j["torrent"]), (200, "Pi", False, 1))
        self.assertEqual([r["l"] for r in j["roots"]], ["Internal storage", "Movies HDD"])
        ctx = ssl._create_unverified_context()
        with ctx.wrap_socket(socket.create_connection(("127.0.0.1", self.pi.port))) as t:
            fp = hashlib.sha256(t.getpeercert(True)).hexdigest()
            print("cipher", t.cipher())
            self.assertIn("CHACHA20", t.cipher()[0])
        code = json.loads(base64.urlsafe_b64decode(self.pi.get("code")["code"][5:] + "==="))
        self.assertEqual((code["f"], code["t"], code["id"], code["v"]), (fp, self.pi.cfg["token"], j["id"], 1))

    def test_02_pairing_both_ways(self):
        self.assertEqual([p["name"] for p in self.pi.get("state")["peers"]], ["Other"])
        self.assertEqual([p["id"] for p in self.other.get("state")["peers"]], [self.pi.cfg["id"]])

    def test_03_files(self):
        r = self.pi.store
        p = r + "/Kucing & anjing/fail 100%.txt"
        s, j, _ = self.pi.api("PUT", "put", {"path": p, "mtime": 1700000000000}, b"hello world")
        self.assertEqual(s, 200, j)
        self.assertEqual(self.pi.api("GET", "stat", {"path": p})[1], {"n": "fail 100%.txt", "d": False, "s": 11, "m": 1700000000000})
        s, d, h = self.pi.api("GET", "get", {"path": p}, headers={"Range": "bytes=6-"})
        self.assertEqual((s, d, h["Content-Range"]), (206, b"world", "bytes 6-10/11"))
        self.assertEqual(self.pi.api("GET", "get", {"path": p}, headers={"Range": "bytes=50-"})[0], 416)
        self.assertEqual(self.pi.api("POST", "copy", {"path": r + "/Kucing & anjing", "to": r + "/B"})[0], 200)
        self.assertEqual(self.pi.api("POST", "copy", {"path": r + "/B", "to": r + "/B/C"})[0], 400)
        self.assertEqual(self.pi.api("POST", "rename", {"path": r + "/B", "to": self.pi.media + "/Movies HDD/B"})[0], 200)
        self.assertEqual(self.pi.api("POST", "rename", {"path": p, "to": self.pi.media + "/Movies HDD/B"})[0], 409)
        self.assertEqual([e["n"] for e in self.pi.api("GET", "list", {"path": self.pi.media + "/Movies HDD/B"})[1]["entries"]], ["fail 100%.txt"])
        self.assertEqual(self.pi.api("POST", "delete", {"path": self.pi.media + "/Movies HDD/B", "recursive": "1"})[0], 200)
        self.assertEqual(self.pi.api("GET", "delete", {"path": p})[0], 405)
        self.pi.api("POST", "hide", {"path": r + "/Kucing & anjing", "on": "1"})
        self.assertNotIn("Kucing & anjing", [e["n"] for e in self.pi.api("GET", "list", {"path": r})[1]["entries"]])

    def test_04_locked_in(self):
        os.symlink("/etc", self.pi.store + "/link")
        for p in ("/etc/passwd", self.pi.store + "/../data/config.json", self.pi.store + "/link/passwd", "/", "", "etc", self.pi.store + "2"):
            self.assertIn(self.pi.api("GET", "get", {"path": p})[0], (400, 404), p)
        self.assertEqual(self.pi.api("PUT", "put", {"path": self.pi.store + "/link/x"}, b"x")[0], 404)
        self.assertEqual(self.pi.api("POST", "delete", {"path": self.pi.store, "recursive": "1"})[0], 403)
        self.assertEqual(self.pi.api("POST", "delete", {"path": self.pi.store + "/x/..", "recursive": "1"})[0], 400)
        self.assertEqual(self.pi.api("POST", "delete", {"path": self.pi.store + "/link"})[0], 200)
        self.assertTrue(os.path.exists("/etc/passwd"))

    def test_05_share_switch_and_read_only(self):
        pid = self.other.cfg["id"]
        self.pi.post("share", id=pid, on=False)
        self.assertEqual(self.pi.api("GET", "list", {"path": self.pi.store}, headers={"X-Peer": pid})[0], 403)
        self.assertEqual(self.pi.api("GET", "info", headers={"X-Peer": pid})[0], 200)
        self.pi.post("share", id=pid, on=True)
        self.pi.post("set", k="readOnly", v=True)
        self.assertEqual(self.pi.api("PUT", "put", {"path": self.pi.store + "/no"}, b"x" * 700000)[0], 403)
        self.assertEqual(self.pi.api("PUT", "dl-add", None, json.dumps({"url": self.url, "dir": self.pi.store}))[0], 403)
        self.pi.post("set", k="readOnly", v=False)

    def test_06_page_is_for_the_pi_only(self):
        for h in ({"Host": "evil.example"}, {"Host": f"127.0.0.1:{self.pi.ui}"}):
            c = http.client.HTTPConnection("127.0.0.1", self.pi.ui)
            c.request("POST", "/ui/power", '{"what":"off"}', h)
            self.assertEqual(c.getresponse().status, 403)
        c.close()

    def test_07_transfer_between_devices(self):
        os.makedirs(self.other.store + "/Trip/Day 1")
        for n in ("a.bin", "Day 1/b.bin"):
            with open(f"{self.other.store}/Trip/{n}", "wb") as f:
                f.write(BIG)
        oid = self.other.cfg["id"]
        self.assertEqual({e["n"] for e in self.pi.get(f"list?src={oid}&path={quote(self.other.store + '/Trip')}")["entries"]}, {"a.bin", "Day 1"})
        done = lambda i: next((t for t in self.pi.get("state")["transfers"] if t["id"] == i and t["st"] in ("done", "failed")), None)
        s, r = self.pi.post("transfer", src=oid, paths=[self.other.store + "/Trip"], dst="local", dir=self.pi.store, move=True)
        self.assertEqual(wait(lambda: done(r["id"]))["st"], "done")
        with open(self.pi.store + "/Trip/Day 1/b.bin", "rb") as f:
            self.assertEqual(f.read(), BIG)
        self.assertFalse(os.path.exists(self.other.store + "/Trip"))
        for want in ("Trip", "Trip (1)"):
            s, r = self.pi.post("transfer", src="local", paths=[self.pi.store + "/Trip"], dst=oid, dir=self.other.store, move=False)
            self.assertEqual(wait(lambda: done(r["id"]))["st"], "done")
            self.assertEqual(os.path.getsize(f"{self.other.store}/{want}/a.bin"), len(BIG))
        s, r = self.pi.post("transfer", src="local", paths=[self.pi.store + "/Trip"], dst="local", dir=self.pi.store + "/Trip/Day 1", move=True)
        self.assertEqual(wait(lambda: done(r["id"]))["st"], "failed")
        self.assertTrue(os.path.exists(self.pi.store + "/Trip/a.bin"))
        # the player reads a file of the other device through this address
        c = http.client.HTTPConnection("127.0.0.1", self.pi.ui)
        c.request("GET", f"/stream/{oid}?path={quote(self.other.store + '/Trip/a.bin')}", headers={"Range": "bytes=1000000-1000099"})
        x = c.getresponse()
        self.assertEqual((x.status, x.read()), (206, BIG[1000000:1000100]))

    def job(self, i):
        return next((j for j in self.pi.api("GET", "dl-list")[1]["jobs"] if j["id"] == i), None)

    def add(self, **b):
        s, j, _ = self.pi.api("PUT", "dl-add", {"from": "Phone"}, json.dumps({"dir": self.pi.store + "/Downloads", **b}))
        self.assertEqual(s, 200, j)
        return j["id"]

    def test_08_download_resumes(self):
        i = self.add(url=self.url + "/file")
        j = wait(lambda: (self.job(i)["st"] == "done") and self.job(i))
        self.assertEqual((j["name"], j["from"]), ("Hari Raya 2026.mp4", "Phone"))
        with open(j["path"], "rb") as f:
            self.assertEqual(f.read(), BIG)
        self.assertGreater(max(Site.ranges), 0)
        i = self.add(url=self.url + "/gone")
        self.assertIn("no longer there", wait(lambda: self.job(i)["st"] == "failed" and self.job(i))["err"])

    def test_09_pause_restart_cancel(self):
        i = self.add(url=self.url + "/slow", name="slow.bin")
        wait(lambda: self.job(i)["done"] > 100000)
        self.pi.api("POST", "dl-pause", {"id": i})
        time.sleep(1)
        self.assertEqual(self.job(i)["st"], "paused")
        self.pi.stop(); self.pi.start()
        self.assertEqual(self.job(i)["st"], "paused")
        self.pi.api("POST", "dl-resume", {"id": i})
        wait(lambda: self.job(i)["st"] == "running")
        self.pi.api("POST", "dl-cancel", {"id": i})
        wait(lambda: not [n for n in os.listdir(self.pi.store + "/Downloads") if i in n])
        self.assertIsNone(self.job(i))

    def test_10_torrent(self):
        import libtorrent as lt
        seed = os.path.join(TMP, "seed")
        os.makedirs(seed + "/Avatar/Subs")
        for n, d in (("Avatar.mkv", BIG), ("Subs/English.srt", b"1\n" * 300), ("Subs/Malay.srt", b"2\n" * 300), ("sample.txt", b"no" * 9000)):
            with open(f"{seed}/Avatar/{n}", "wb") as f:
                f.write(d)
        fs = lt.file_storage()
        lt.add_files(fs, seed + "/Avatar")
        t = lt.create_torrent(fs)
        lt.set_piece_hashes(t, seed)
        ti = lt.torrent_info(t.generate())
        ses = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "allow_multiple_connections_per_ip": True})
        ses.add_torrent({"ti": ti, "save_path": seed})
        names = [ti.files().file_path(i) for i in range(ti.files().num_files())]
        time.sleep(1)
        magnet = f"magnet:?xt=urn:btih:{ti.info_hashes().v1}&x.pe=127.0.0.1:{ses.listen_port()}"
        subs = [i for i, n in enumerate(names) if n.endswith(".srt")]
        hdd = self.pi.media + "/Movies HDD"
        a = self.add(url=magnet, kind="torrent", subIdx=subs, dir=hdd)
        b = self.add(url=magnet, kind="torrent", fileIdx=next(i for i, n in enumerate(names) if n.endswith("sample.txt")))
        for i in (a, b):
            j = wait(lambda: self.job(i)["st"] in ("done", "failed") and self.job(i), 90)
            self.assertEqual(j["st"], "done", j)
        self.assertEqual(sorted(os.listdir(hdd)), ["Avatar.eng.srt", "Avatar.may.srt", "Avatar.mkv"])
        with open(hdd + "/Avatar.mkv", "rb") as f:
            self.assertEqual(f.read(), BIG)
        self.assertTrue(os.path.exists(self.pi.store + "/Downloads/sample.txt"))
        self.assertFalse([n for n in os.listdir(self.pi.store + "/Downloads") if n.startswith(".shadow")])

    def test_11_port_change(self):
        new = port()
        self.assertEqual(self.pi.post("set", k="port", v=str(new))[0], 200)
        self.pi.port = new
        self.assertEqual(self.pi.api("GET", "info")[0], 200)
        self.assertEqual(self.pi.post("set", k="port", v="80")[0], 400)

    def test_99_wrong_token(self):
        for _ in range(8):
            self.assertEqual(self.pi.api("GET", "info", token="x")[0], 401)
        self.assertEqual(self.pi.api("GET", "info")[0], 429)


if __name__ == "__main__":
    unittest.main(verbosity=2)
