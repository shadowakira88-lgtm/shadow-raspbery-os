"""Video pages through yt-dlp. The program refreshes itself every 3 days because sites change often."""
import hashlib
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
from urllib.parse import urlsplit

from . import config, files
from .downloads import Permanent, check, finished, progress

BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
BIN = os.path.join(config.DATA, "yt-dlp")
SHIPPED = "/usr/local/share/shadow/yt-dlp"
_lock = threading.Lock()


def engine():
    with _lock:
        if not os.path.exists(BIN) and os.path.exists(SHIPPED):
            shutil.copyfile(SHIPPED, BIN)
            os.utime(BIN, (0, 0))
        if not os.path.exists(BIN) or time.time() - os.path.getmtime(BIN) > 3 * 86400:
            try:
                with urllib.request.urlopen(BASE + "SHA2-256SUMS", timeout=20) as f:
                    sums = f.read().decode()
                with urllib.request.urlopen(BASE + "yt-dlp", timeout=60) as f:
                    data = f.read()
                if f"{hashlib.sha256(data).hexdigest()}  yt-dlp\n" not in sums:
                    raise OSError("yt-dlp download is damaged")
                with open(BIN + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(BIN + ".tmp", BIN)
            except OSError:
                if not os.path.exists(BIN):
                    raise
        return BIN


def _host(u):
    return (urlsplit(u).hostname or "").lower()


def _cookies(work, page, header):
    if not header:
        return None
    host = _host(page).removeprefix("www.").removeprefix("m.").removeprefix("mobile.")
    out = ["# Netscape HTTP Cookie File"]
    for part in header.split(";"):
        k, eq, v = part.strip().partition("=")
        if k and eq:
            out.append("\t".join(["." + host, "TRUE", "/", "TRUE", "2147483647", k, v]))
    p = os.path.join(work, "cookies.txt")
    config.write_atomic(p, "\n".join(out) + "\n")
    return p


def _message(log):
    m = log.lower()
    line = next((l for l in reversed(log.splitlines()) if "ERROR" in l), "").split("ERROR:")[-1].split("; please report")[0].strip()[:220]
    if "unsupported url" in m:
        return "No downloadable video was found on this page"
    if any(s in m for s in ("login required", "sign in", "log in", "private video", "requiring login", "rate-limit reached", "empty media")):
        return "This needs a login. Log in to the site in Shadow Browser, keep 'Use my login' on, and start the download again"
    if "http error 403" in m or "forbidden" in m:
        return "The site refused the downloader (403)"
    if any(s in m for s in ("video unavailable", "not available", "has been removed", "no video formats", "is not a valid url",
                            "unable to extract", "extractor error")):
        return line or "The site does not offer this video"
    return None


def run(j, folder):
    work = os.path.join(folder, f".shadow-{j['id']}.work")
    os.makedirs(work, exist_ok=True)
    page = j["headers"].get("Cookie-Page") or j["url"]
    youtube = "youtube." in _host(page) or "youtu.be" in _host(page)
    ba = f"ba[language={j['alang']}]/ba" if re.fullmatch(r"[A-Za-z0-9-]+", j["alang"]) else "ba"
    a = ["python3", engine(), "--ignore-config", "--no-playlist", "--newline", "--no-mtime", "--windows-filenames",
         "--retries", "10", "--fragment-retries", "10", "--socket-timeout", "30", "-N", "4",
         "--cache-dir", os.path.join(config.DATA, "ytcache"),
         "--progress-template", "download:@@%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s",
         "-o", os.path.join(work, "%(title).100B [%(id)s].%(ext)s")]
    if shutil.which("node"):
        a += ["--js-runtimes", "node"]
    if j["fmt"] == "audio":
        a += ["-f", f"{ba}/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        m = re.fullmatch(r"h:(\d+)", j["fmt"])
        a += ["-f", f"bv*[height<={m[1]}]+{ba}/b[height<={m[1]}]/b" if m else f"bv*+{ba}/b",
              "-S", "res,vcodec:h264,acodec:m4a", "--merge-output-format", "mp4"]
    if j["subs"]:
        a += ["--write-subs", "--write-auto-subs", "--sub-langs", j["subs"], "--convert-subs", "srt"]
    if j["headers"].get("Referer"):
        a += ["--referer", j["headers"]["Referer"]]
    if j["headers"].get("User-Agent") and not youtube:
        a += ["--user-agent", j["headers"]["User-Agent"]]
    ck = _cookies(work, page, j["headers"].get("Cookie"))
    if ck:
        a += ["--cookies", ck]
    p = subprocess.Popen(a + ["--", j["url"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         start_new_session=True)
    over = threading.Event()

    def guard():  # stops yt-dlp even while it prints nothing
        while not over.wait(0.5):
            try:
                check(j)
            except Exception:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                return
    threading.Thread(target=guard, daemon=True).start()
    log = []
    try:
        for line in p.stdout:
            if line.startswith("@@"):
                d, t, e, s = [float(x) if re.match(r"[\d.]", x) else 0 for x in line[2:].strip().split("|")]
                progress(j, done=int(d), total=int(t or e), speed=int(s), note=None)
            else:
                log = log[-80:] + [line]
                if re.match(r"\[(Merger|ExtractAudio|VideoConvertor|Fixup)", line):
                    progress(j, note="Merging", speed=0)
        p.wait()
    finally:
        over.set()
    check(j)
    if ck:
        os.remove(ck)
    if p.returncode:
        text = "".join(log)
        m = _message(text)
        if m:
            raise Permanent(m)
        raise OSError((log[-1].strip() if log else "") or "yt-dlp failed")
    outs = sorted(n for n in os.listdir(work) if not n.endswith((".part", ".ytdl", ".temp", ".tmp", ".txt"))
                  and not re.search(r"\.f\d+\.", n))
    if not outs:
        raise Permanent("The downloader did not produce a file for this link")
    saved = []
    for n in outs:
        dst = files.unique(folder, re.sub(r" \[[^\]]+\](\.[A-Za-z0-9.-]+)$", r"\1", n))
        os.replace(os.path.join(work, n), dst)
        saved.append(dst)
    shutil.rmtree(work)
    main = next((s for s in saved if files.ext(s) != "srt"), saved[0])
    finished(j, main, sum(os.path.getsize(s) for s in saved))
