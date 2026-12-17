"""Informazioni specifiche PS5 raccolte dopo la scansione:

* nomi dei giochi da ``/user/appmeta/<ID>/param.json`` (PS5) o ``param.sfo`` (PS4);
* collegamenti ShadowMount(Plus): ``/user/app/<ID>/mount.lnk`` (cartella
  sorgente del gioco montato) e ``mount_img.lnk`` (immagini .ffpkg/.exfat/...);
* spazio dei dischi (solo server che supportano XQUOTA/AVBL, es. plugin FTP onionHEN).

Tutto è "best effort": se qualcosa non si può leggere si va avanti.
"""

from __future__ import annotations

import json
import re
import struct
from typing import Optional

from .ftpclient import FTPError, PS5FTP, join, normpath
from .tree import Tree

GAME_ID_RE = re.compile(r"^(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS|LAPY|FAKE)\d{5}",
                        re.IGNORECASE)


def parse_param_json(data: bytes) -> Optional[str]:
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return None
    loc = obj.get("localizedParameters") if isinstance(obj, dict) else None
    if isinstance(loc, dict):
        for lang in ("it-IT", loc.get("defaultLanguage"), "en-US", "en-GB"):
            if lang and isinstance(loc.get(lang), dict) and loc[lang].get("titleName"):
                return str(loc[lang]["titleName"]).strip()
        for v in loc.values():
            if isinstance(v, dict) and v.get("titleName"):
                return str(v["titleName"]).strip()
    if isinstance(obj, dict) and obj.get("titleName"):
        return str(obj["titleName"]).strip()
    return None


def parse_param_sfo(data: bytes) -> Optional[str]:
    """Legge la chiave TITLE da un PARAM.SFO (formato PS4)."""
    try:
        if data[:4] != b"\x00PSF":
            return None
        _ver, key_off, data_off, count = struct.unpack_from("<IIII", data, 4)
        for i in range(count):
            k_off, _fmt, length, _maxlen, d_off = struct.unpack_from("<HHIII", data, 20 + i * 16)
            kstart = key_off + k_off
            key = data[kstart:data.index(b"\x00", kstart)].decode("ascii", "replace")
            if key == "TITLE":
                raw = data[data_off + d_off:data_off + d_off + length]
                return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip() or None
    except (struct.error, ValueError, IndexError):
        return None
    return None


def _first_line_paths(data: Optional[bytes]) -> list[str]:
    if not data:
        return []
    out = []
    for ln in data.decode("utf-8", "surrogateescape").splitlines():
        ln = ln.strip()
        if ln.startswith("/"):
            out.append(normpath(ln))
    return out


def collect(conn: PS5FTP, tree: Tree, storages: list[str], max_games: int = 400) -> dict:
    meta: dict = {"games": {}, "mounts": {}, "disks": {}}
    app = tree.get("/user/app")
    ids: list[str] = []
    if app is not None and app.is_dir:
        ids = [n for n in app.children if GAME_ID_RE.match(n)]  # type: ignore[union-attr]
    appmeta = tree.get("/user/appmeta")
    meta_ids = set(appmeta.children) if appmeta is not None and appmeta.is_dir else set()  # type: ignore[arg-type]
    for tid in sorted(set(ids) | {m for m in meta_ids if GAME_ID_RE.match(m)})[:max_games]:
        try:
            name = None
            node = tree.get(f"/user/appmeta/{tid}")
            files = set(node.children) if node is not None and node.is_dir else set()  # type: ignore[arg-type]
            if "param.json" in files:
                name = parse_param_json(conn.read_small(f"/user/appmeta/{tid}/param.json") or b"")
            if not name and "param.sfo" in files:
                name = parse_param_sfo(conn.read_small(f"/user/appmeta/{tid}/param.sfo") or b"")
            if not name:
                # giochi montati: param.json dentro la cartella sorgente sce_sys
                appnode = tree.get(f"/user/app/{tid}/sce_sys")
                if appnode is not None and appnode.is_dir and "param.json" in appnode.children:  # type: ignore[operator]
                    name = parse_param_json(conn.read_small(f"/user/app/{tid}/sce_sys/param.json") or b"")
            if name:
                meta["games"][tid.upper()] = name
        except FTPError:
            continue
    # Nomi mancanti (tipicamente giochi PS4, anche su memoria estesa/USB):
    # database delle app della console
    ext_ids: list[str] = []
    mnt = tree.get("/mnt")
    if mnt is not None and mnt.is_dir:
        for disk in list(mnt.children):  # type: ignore[union-attr]
            node = tree.get(f"/mnt/{disk}/user/app")
            if node is not None and node.is_dir:
                ext_ids += [n for n in node.children if GAME_ID_RE.match(n)]  # type: ignore[union-attr]
    missing = sorted({t.upper() for t in ids + ext_ids + list(meta_ids) if GAME_ID_RE.match(t)}
                     - set(meta["games"]))
    if missing:
        try:
            db = names_from_appdb(conn, tree)
        except Exception:  # noqa: BLE001 — facoltativo
            db = {}
        for t in missing:
            if db.get(t):
                meta["games"][t] = db[t]
    # ShadowMount
    for tid in ids:
        node = tree.get(f"/user/app/{tid}")
        if node is None or not node.is_dir:
            continue
        entry: dict = {}
        try:
            if "mount.lnk" in node.children:  # type: ignore[operator]
                src = _first_line_paths(conn.read_small(f"/user/app/{tid}/mount.lnk", 8192))
                if src:
                    entry["source"] = src[0]
            if "mount_img.lnk" in node.children:  # type: ignore[operator]
                imgs = _first_line_paths(conn.read_small(f"/user/app/{tid}/mount_img.lnk", 8192))
                if imgs:
                    entry["images"] = imgs
        except FTPError:
            pass
        if entry:
            meta["mounts"][tid.upper()] = entry
    # dischi
    for p in storages:
        try:
            di = conn.disk_info(p)
        except FTPError:
            di = None
        if di:
            meta["disks"][p] = di
    return meta


APP_DB = "/system_data/priv/mms/app.db"


def parse_app_db(data: bytes) -> dict[str, str]:
    """title ID → nome, da app.db (SQLite). Lo schema cambia tra firmware: si
    cercano in tutte le tabelle colonne tipo titleId/titleName."""
    import os
    import sqlite3
    import tempfile
    out: dict[str, str] = {}
    fd, tmp = tempfile.mkstemp(suffix=".db")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables:
                cols = {r[1].lower(): r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}
                idc = next((cols[c] for c in ("titleid", "title_id") if c in cols), None)
                nmc = next((cols[c] for c in ("titlename", "title_name") if c in cols), None)
                if not idc or not nmc:
                    continue
                for tid, name in con.execute(f'SELECT "{idc}", "{nmc}" FROM "{t}"'):
                    if isinstance(tid, str) and isinstance(name, str) and name.strip() \
                            and GAME_ID_RE.match(tid) and tid.upper()[:9] not in out:
                        out[tid.upper()[:9]] = name.strip()
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return out
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return out


def names_from_appdb(conn: PS5FTP, tree: Tree, max_size: int = 64 * 1024 * 1024) -> dict[str, str]:
    node = tree.get(APP_DB)
    if node is None or node.is_dir or not node.size or node.size > max_size:
        return {}
    data = conn.read_small(APP_DB, node.size + 1)
    if not data or len(data) > node.size:
        return {}
    return parse_app_db(data)


def live_mounts(conn: PS5FTP, max_games: int = 400) -> dict:
    """Legge DAL VIVO i collegamenti ShadowMount di /user/app (per la regola
    d'oro: le protezioni prima di un'azione non si basano solo sulla cache)."""
    mounts: dict = {}
    for e in conn.list_dir("/user/app")[:max_games]:
        if not (e.is_dir and GAME_ID_RE.match(e.name)):
            continue
        try:
            names = {x.name for x in conn.list_dir(f"/user/app/{e.name}")}
        except FTPError:
            continue
        entry: dict = {}
        if "mount.lnk" in names:
            src = _first_line_paths(conn.read_small(f"/user/app/{e.name}/mount.lnk", 8192))
            if src:
                entry["source"] = src[0]
        if "mount_img.lnk" in names:
            imgs = _first_line_paths(conn.read_small(f"/user/app/{e.name}/mount_img.lnk", 8192))
            if imgs:
                entry["images"] = imgs
        if entry:
            mounts[e.name.upper()] = entry
    return mounts


def storage_roots(tree: Tree) -> list[str]:
    out = []
    if tree.get("/user") is not None:
        out.append("/user")
    mnt = tree.get("/mnt")
    if mnt is not None and mnt.is_dir:
        for name in sorted(mnt.children):  # type: ignore[arg-type]
            n = mnt.children[name]  # type: ignore[index]
            if n.is_dir and not n.excluded and not n.alias_of and re.match(r"^(ext|usb)\d+$", name):
                out.append("/mnt/" + name)
    return out


def mount_sources(meta: dict) -> dict[str, str]:
    """path sorgente -> title ID, per tutti i giochi montati da ShadowMount."""
    out: dict[str, str] = {}
    for tid, m in (meta.get("mounts") or {}).items():
        src = m.get("source")
        if src and not src.startswith("/mnt/shadowmnt"):
            out[src] = tid
        for img in m.get("images") or []:
            out[img] = tid
    return out
