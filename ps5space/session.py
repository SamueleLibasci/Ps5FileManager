"""Sessione attiva: profilo di connessione, albero in cache, scansione,
residui e operazioni. Tutto ciò che il server HTTP espone passa da qui."""

from __future__ import annotations

import re
import threading
import time
from typing import Optional

from . import ps5info
from . import residues as residues_mod
from .config import DEFAULTS, Config, cache_path
from .agent import make_client
from .ftpclient import FTPError, PS5FTP, join, normpath
from .ops import OpsManager, protection
from .scanner import Scanner, scan_subtree_live
from .tree import Node, Tree


class Session:
    def __init__(self, cfg: Config, profile: dict, auto_scan: bool = True):
        self.cfg = cfg
        self.profile = profile
        self.lock = threading.RLock()
        self.cache_file = cache_path(profile["host"], profile["port"])
        self.tree: Optional[Tree] = Tree.load(self.cache_file)
        self.from_cache = self.tree is not None
        self.scanner: Optional[Scanner] = None
        self.seq = 0                     # incrementa a ogni cambiamento della vista
        self.journal: list[tuple[float, str, tuple]] = []
        self.residues: list[dict] = []
        self.ops = OpsManager(self)
        self._save_timer: Optional[threading.Timer] = None
        self._compute_residues()
        if auto_scan:
            self.start_scan()

    # ------------------------------------------------------------ scansione
    def start_scan(self) -> bool:
        with self.lock:
            if self.scanner and self.scanner.running:
                return False
            self.journal = []
            self.scanner = Scanner(self.profile["host"], self.profile["port"],
                                   self.cfg.data, on_finish=self._scan_finished)
            self.scanner.start()
            return True

    def cancel_scan(self) -> None:
        with self.lock:
            if self.scanner:
                self.scanner.cancel()

    def _scan_finished(self, tree: Tree) -> None:
        with self.lock:
            if (tree.meta.get("partial") and self.tree is not None
                    and not self.tree.meta.get("partial")):
                return  # scansione interrotta: teniamo i dati completi precedenti
            started = (self.scanner.started_at if self.scanner else 0) or 0
            # Riapplica le modifiche fatte dall'app mentre la scansione era in corso.
            for ts, kind, args in self.journal:
                if ts < started:
                    continue
                if kind == "remove":
                    tree.remove(args[0])
                elif kind == "move":
                    if tree.get(args[0]) is not None and tree.get(args[1]) is None:
                        tree.move(args[0], args[1])
                elif kind == "put":
                    tree.put(args[0], _clone(args[1]))
            self.journal = []
            self.tree = tree
            self.from_cache = False
            self.seq += 1
            self._compute_residues()
        self._save_now()

    def _journal(self, kind: str, *args) -> None:
        if self.scanner and self.scanner.running:
            self.journal.append((time.time(), kind, args))

    # ------------------------------------------------------------ mutazioni
    def apply_remove(self, path: str) -> None:
        with self.lock:
            if self.tree:
                self.tree.remove(path)
            self._journal("remove", path)
            self.seq += 1

    def apply_move(self, src: str, dst: str) -> None:
        with self.lock:
            if self.tree:
                self.tree.move(src, dst)
            self._journal("move", src, dst)
            self.seq += 1

    def apply_live_subtree(self, path: str, node: Node) -> None:
        with self.lock:
            if self.tree:
                self.tree.put(path, _clone(node))
            self._journal("put", path, _clone(node))
            self.seq += 1

    def after_mutation(self) -> None:
        with self.lock:
            self._compute_residues()
            self.seq += 1
        self._schedule_save()

    def request_refresh(self, path: str) -> None:
        threading.Thread(target=self.refresh_path, args=(path,), daemon=True).start()

    def refresh_path(self, path: str) -> dict:
        """Rilegge dal vivo solo un percorso (e il suo contenuto)."""
        path = normpath(path)
        try:
            conn = make_client(self.profile["host"], self.profile["port"],
                               timeout=float(self.cfg["timeout"])).connect()
        except FTPError as e:
            return {"ok": False, "error": str(e)}
        try:
            target = path
            live = None
            while True:
                live = conn.stat(target)
                if live is not None or target == "/":
                    break
                self.apply_remove(target)
                target = normpath(target.rsplit("/", 1)[0] or "/")
            if live is not None and not live.is_dir:
                n = Node(live.name, False, live.size, live.mtime)
                n.is_link = live.is_link
                self.apply_live_subtree(target, n)
            else:
                sub = scan_subtree_live(conn, target, self.cfg.data, self.meta.get("aliases"))
                with self.lock:
                    if self.tree is None:
                        if target == "/":
                            self.tree = Tree(sub, scanned_at=time.time())
                    else:
                        self.apply_live_subtree(target, sub)
            self.after_mutation()
            return {"ok": True, "path": target}
        except FTPError as e:
            return {"ok": False, "error": str(e)}
        finally:
            conn.close()

    # ------------------------------------------------------------ cache su disco
    def _schedule_save(self) -> None:
        if self._save_timer:
            self._save_timer.cancel()
        self._save_timer = threading.Timer(1.5, self._save_now)
        self._save_timer.daemon = True
        self._save_timer.start()

    def _save_now(self) -> None:
        with self.lock:
            tree = self.tree
            if tree is None:
                return
            try:
                tree.save(self.cache_file)
            except OSError:
                pass

    def close(self) -> None:
        self.cancel_scan()
        if self._save_timer:
            self._save_timer.cancel()

    # ------------------------------------------------------------ PS5: giochi, mount, residui
    @property
    def meta(self) -> dict:
        return self.tree.meta if self.tree else {}

    def mount_sources(self) -> dict[str, str]:
        # ShadowMount scrive percorsi come /data/homebrew/...: li riportiamo al
        # percorso reale nell'albero (/data è un link a /user/data).
        return {self.resolve(k): v for k, v in ps5info.mount_sources(self.meta).items()}

    def game_names(self) -> dict[str, str]:
        return dict(self.meta.get("games") or {})

    def residue_roots(self) -> list[str]:
        roots = list(DEFAULTS["residue_roots"])
        for r in self.cfg["residue_roots"] or []:
            if r not in roots:
                roots.append(r)
        return roots

    def _compute_residues(self) -> None:
        if self.tree is None:
            self.residues = []
            return
        try:
            self.residues = residues_mod.find_residues(
                self.tree, self.residue_roots(), self.mount_sources(), self.game_names())
            if self.tree.meta.get("partial"):
                # dati incompleti (e senza info ShadowMount): solo segnalazioni,
                # niente "eliminabile" finché una scansione non va a buon fine
                for r in self.residues:
                    if r["reclaimable"]:
                        r["reclaimable"] = False
                        r["detail"] += (" (Scansione incompleta: verifica con una nuova"
                                        " scansione prima di intervenire.)")
        except Exception:  # noqa: BLE001
            self.residues = []

    def games(self) -> list[dict]:
        t = self.tree
        if not t:
            return []
        names = self.game_names()
        mounts = self.meta.get("mounts") or {}
        out = []
        for app_dir in ["/user/app"] + residues_mod.expand(t, "/mnt/ext*/user/app"):
            node = t.get(app_dir)
            if node is None or not node.is_dir:
                continue
            for name, child in node.children.items():  # type: ignore[union-attr]
                m = ps5info.GAME_ID_RE.match(name)
                if not m:
                    continue
                tid = name[:9].upper()
                g: dict = {"title_id": tid, "name": names.get(tid), "app_path": join(app_dir, name),
                           "app_size": child.size, "storage": _storage_label(app_dir)}
                mt = mounts.get(tid)
                data_size = 0
                if mt:
                    g["mount_source"] = mt.get("source")
                    g["mount_images"] = mt.get("images") or []
                    srcs = [s for s in [mt.get("source")] + (mt.get("images") or [])
                            if s and not s.startswith("/mnt/shadowmnt")]
                    for s in (self.resolve(x) for x in srcs):
                        sn = t.get(s)
                        if sn is not None:
                            data_size = max(data_size, sn.size)
                            g["data_path"] = s
                            g["storage"] = _storage_label(s) + " (ShadowMount)"
                    g["mode"] = "ShadowMount"
                else:
                    g["mode"] = "installato"
                extra = 0
                for sub in ("patch", "addcont"):
                    base = "/user" if app_dir == "/user/app" else app_dir[:-4]
                    pn = t.get(f"{base}/{sub}/{name}")
                    if pn is not None:
                        g[f"{sub}_size"] = pn.size
                        extra += pn.size
                g["data_size"] = data_size
                g["total"] = child.size + data_size + extra
                g["residues"] = sum(1 for r in self.residues
                                    if tid in r["title_ids"] and r["kind"] != "mounted")
                out.append(g)
        out.sort(key=lambda g: -g["total"])
        return out

    # ------------------------------------------------------------ viste
    def resolve(self, path: str) -> str:
        """Segue alias e link (es. /data → /user/data) per la navigazione."""
        path = normpath(path)
        if not self.tree:
            return path
        for _ in range(8):
            node = self.tree.root
            cur = "/"
            redirected = False
            for part in [p for p in path.strip("/").split("/") if p]:
                if not node.is_dir or not node.children or part not in node.children:
                    return path
                node = node.children[part]
                cur = join(cur, part)
                if node.alias_of and node.alias_of.startswith("/") and node.alias_of != cur:
                    rest = path[len(cur):]
                    path = normpath(node.alias_of + rest)
                    redirected = True
                    break
            if not redirected:
                return path
        return path

    def status(self) -> dict:
        with self.lock:
            sc = self.scanner.status() if self.scanner else None
            t = self.tree
            meta = dict(t.meta) if t else {}
            for k in ("games", "mounts", "disks"):
                meta.pop(k, None)
            return {
                "profile": self.profile,
                "seq": self.seq,
                "scan": sc,
                "has_data": t is not None,
                "scanned_at": t.scanned_at if t else None,
                "from_cache": self.from_cache,
                "meta": meta,
                "residues": len([r for r in self.residues if r["reclaimable"]]),
                "reclaimable": sum(r["size"] for r in self.residues if r["reclaimable"]),
                "games_count": len(residues_mod.installed_games(t)) if t else 0,
                "summary": self.summary(),
            }

    def summary(self) -> dict:
        t = self.tree
        if not t:
            return {}
        disks = t.meta.get("disks") or {}
        out = []
        for p in ps5info.storage_roots(t):
            n = t.get(p)
            if n is None or (n.size == 0 and p != "/user"):
                continue
            d = disks.get(p) or {}
            out.append({"path": p, "label": _storage_label(p), "size": n.size,
                        "files": n.nfiles, "free": d.get("free"), "total": d.get("total"),
                        "used": d.get("used")})
        return {"total": t.root.size, "files": t.root.nfiles, "dirs": t.root.ndirs,
                "storages": out}

    def listing(self, path: str) -> dict:
        req = normpath(path)
        path = self.resolve(req)
        with self.lock:
            t = self.tree
            if t is None:
                return {"path": path, "exists": False, "children": [], "no_data": True}
            node = t.get(path)
            if node is None or not node.is_dir:
                return {"path": path, "exists": False, "children": []}
            res_paths = {r["path"]: r for r in self.residues}
            res_prefixes = [r["path"] for r in self.residues if r["reclaimable"]]
            unlock = bool(self.cfg["unlock_system_paths"])
            sources = self.mount_sources()
            names = self.game_names()
            kids = []
            for name, c in (node.children or {}).items():
                cp = join(path, name)
                r = res_paths.get(cp)
                contains = 0 if r else sum(1 for rp in res_prefixes if rp.startswith(cp + "/"))
                m = residues_mod.TITLE_ID_RE.search(name) or ps5info.GAME_ID_RE.match(name)
                game = None
                if m:
                    game = names.get(re.sub(r"[_-]", "", m.group(0)).upper()[:9])
                kids.append({
                    "name": name,
                    "path": cp,
                    "is_dir": c.is_dir,
                    "size": c.size,
                    "files": c.nfiles if c.is_dir else None,
                    "mtime": c.mtime,
                    "err": c.err,
                    "excluded": c.excluded,
                    "alias_of": c.alias_of,
                    "is_link": c.is_link,
                    "game": game,
                    "mount_of": sources.get(cp),
                    "residue": ({"kind": r["kind"], "title": r["title"]} if r else None),
                    "contains_residues": contains,
                    "protection": protection(cp, unlock, sources)["level"],
                })
            return {
                "path": path,
                "requested": req,
                "exists": True,
                "size": node.size,
                "files": node.nfiles,
                "dirs": node.ndirs,
                "err": node.err,
                "excluded": node.excluded,
                "children": kids,
                "scanned_at": t.scanned_at,
                "seq": self.seq,
            }


def _storage_label(path: str) -> str:
    m = re.match(r"^/mnt/(ext|usb)(\d+)", path)
    if m:
        return ("Memoria estesa " if m.group(1) == "ext" else "USB ") + m.group(1) + m.group(2)
    return "SSD interno"


def _clone(node: Node) -> Node:
    if node.is_dir:
        return Node.from_obj(node.to_obj())
    n = Node(node.name, False, node.size, node.mtime)
    n.is_link = node.is_link
    n.alias_of = node.alias_of
    return n
