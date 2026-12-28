"""Magnet links through libtorrent. The pieces live in a hidden folder next to the target; only the wanted video
(and its subtitles) come out of it, straight into the chosen folder. Several jobs can share one torrent."""
import os
import re
import shutil
import threading
import time

import libtorrent as lt

from . import config, files
from .downloads import Permanent, check, finished, jobs, progress

_ses = None
_lock = threading.RLock()
_live = {}  # job id -> (hash, wanted file indexes)
META = os.path.join(config.DATA, "torrents")


def _session():
    global _ses
    with _lock:
        if _ses is None:
            _ses = lt.session({"listen_interfaces": "0.0.0.0:6881,[::]:6881", "enable_dht": True, "enable_lsd": True,
                               "enable_upnp": False, "enable_natpmp": False, "connections_limit": 150,
                               "user_agent": "libtorrent/" + lt.__version__,
                               "dht_bootstrap_nodes": "router.bittorrent.com:6881,dht.transmissionbt.com:6881,dht.libtorrent.org:25401"})
        return _ses


def _hash(j):
    return str(lt.parse_magnet_uri(j["url"]).info_hashes.v1)


def _others(j, h):
    return [x for x in jobs if x["id"] != j["id"] and x["kind"] == "torrent" and x["st"] not in ("done",) and x.get("hash") == h]


def _handle(h):
    return next((t for t in _session().get_torrents() if str(t.info_hashes().v1) == h), None)


def _refresh(t, h):
    """Downloads the files of the running jobs on this torrent and nothing else; stops it when there are none."""
    ti = t.torrent_file()
    if not ti:
        return
    want = set().union(*[w for hh, w in _live.values() if hh == h] or [set()])
    t.prioritize_files([4 if i in want else 0 for i in range(ti.files().num_files())])
    t.resume() if want else t.pause()


def _drop(h, work):
    t = _handle(h) if _ses else None
    if t:
        _ses.remove_torrent(t)
        for _ in range(50):
            if not _handle(h):
                break
            time.sleep(0.1)
        time.sleep(0.5)
    shutil.rmtree(work, ignore_errors=True)
    try:
        os.remove(os.path.join(META, h + ".torrent"))
    except OSError:
        pass


def forget(j):
    """The job was cancelled: remove what it downloaded unless another job uses the same torrent."""
    with _lock:
        _live.pop(j["id"], None)
        h = j.get("hash")
        if not h or not j.get("work"):
            return
        if _others(j, h):
            t = _handle(h)
            if t:
                _refresh(t, h)
        else:
            _drop(h, j["work"])


def _best(fs):
    return max(range(fs.num_files()), key=lambda i: (files.ext(fs.file_path(i)) in files.VIDEO, fs.file_size(i)))


def _lang(n):
    n = n.lower()
    for code, pat in (("eng", "eng|english|en"), ("may", "may|malay|melayu|msa|ms|bm"), ("ind", "ind|indo|indonesian")):
        if re.search(rf"(^|[^a-z])({pat})([^a-z]|$)", n):
            return code
    return "sub"


def _take(src, dst, shared):
    """Moves a finished file out; when others still use the torrent, its copy stays for them."""
    if shared:
        try:
            os.link(src, dst)
        except OSError:
            shutil.copyfile(src, dst + ".elxpart")
            os.replace(dst + ".elxpart", dst)
    else:
        os.replace(src, dst)


def run(j, folder):
    s = _session()
    with _lock:
        h = j["hash"] = _hash(j)
        t = _handle(h)
        mate = next((x for x in _others(j, h) if x.get("work")), None)
        work = j["work"] = t.status().save_path if t else (mate["work"] if mate else j.get("work") or os.path.join(folder, f".shadow-{h}.torrent"))
        if not t:
            p = lt.parse_magnet_uri(j["url"])
            meta = os.path.join(META, h + ".torrent")
            if os.path.exists(meta):
                try:
                    p.ti = lt.torrent_info(meta)
                except RuntimeError:
                    os.remove(meta)
            os.makedirs(work, exist_ok=True)
            p.save_path = work
            p.flags |= lt.torrent_flags.default_dont_download
            p.flags &= ~(lt.torrent_flags.paused | lt.torrent_flags.auto_managed)
            t = s.add_torrent(p)
        elif not t.torrent_file():
            t.resume()
    mine = None
    try:
        t0 = time.time()
        while not t.torrent_file():
            check(j)
            progress(j, note=f"Finding peers, {t.status().num_peers} so far")
            if time.time() - t0 > 180:
                raise OSError("No peers found")
            time.sleep(0.5)
        ti = t.torrent_file()
        fs = ti.files()
        n = fs.num_files()
        os.makedirs(META, exist_ok=True)
        with open(os.path.join(META, h + ".torrent"), "wb") as f:
            f.write(lt.bencode(lt.create_torrent(ti).generate()))
        idx = j["fileIdx"] if 0 <= j["fileIdx"] < n else _best(fs)
        subs = [i for i in dict.fromkeys(j["subIdx"]) if 0 <= i < n and i != idx]
        size, name = fs.file_size(idx), os.path.basename(fs.file_path(idx))
        here = os.path.join(work, fs.file_path(idx))
        have = os.stat(here).st_blocks * 512 if os.path.exists(here) else 0
        if size - have > shutil.disk_usage(work).free:
            raise Permanent("Not enough space on this drive")
        mine = {idx, *subs}
        with _lock:
            _live[j["id"]] = (h, mine)
            _refresh(t, h)
        progress(j, total=size, name=name, title=j["title"] or name, note=None)
        t1, b1, late = time.time(), None, 0
        while True:
            check(j)
            st = t.status()
            if st.errc.value():
                raise OSError(st.errc.message())
            if st.state in (lt.torrent_status.checking_files, lt.torrent_status.checking_resume_data):
                progress(j, note="Checking what is already here", speed=0)
                time.sleep(1)
                continue
            fp = t.file_progress()
            now = time.time()
            sp = int(max(0, fp[idx] - b1) / max(0.5, now - t1)) if b1 is not None else 0
            t1, b1 = now, fp[idx]
            progress(j, done=fp[idx], speed=sp, note=f"Seeds {st.num_seeds}, peers {st.num_peers}")
            if fp[idx] >= size:
                late = late or now
                if all(fp[i] >= fs.file_size(i) for i in subs) or now - late > 120:
                    break
            time.sleep(1)
        with _lock:
            _live.pop(j["id"], None)
            shared = bool(_others(j, h))
            t.flush_cache()
            if shared:
                _refresh(t, h)
            else:
                s.remove_torrent(t)
                for _ in range(100):
                    if not _handle(h):
                        break
                    time.sleep(0.1)
            time.sleep(1.5)
            src = os.path.join(work, fs.file_path(idx))
            if os.path.getsize(src) != size:
                raise OSError("The file is not complete yet")
            dst = files.unique(folder, name)
            _take(src, dst, shared)
            base, got = dst.rpartition(".")[0] or dst, 0
            ready = [i for i in subs if fp[i] >= fs.file_size(i)]
            for i in ready:
                p = fs.file_path(i)
                e = files.ext(p)
                alone = sum(files.ext(fs.file_path(k)) == e for k in ready) == 1
                _take(os.path.join(work, p), files.unique(folder, os.path.basename(base) + ("" if alone else "." + _lang(os.path.basename(p))) + "." + e), shared)
                got += 1
            finished(j, dst, note=f"{got} subtitle file(s) saved next to the video" if subs else None)
            if not shared:
                _drop(h, work)
    finally:
        with _lock:
            _live.pop(j["id"], None)
            if mine and j["st"] != "done":
                x = _handle(h)
                if x:
                    _refresh(x, h)
