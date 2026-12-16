"""Sessione attiva: profilo di connessione, albero in cache, scansione,
residui e operazioni. Tutto ciò che il server HTTP espone passa da qui."""

from __future__ import annotations

import threading
import time
from typing import Optional

from . import residues as residues_mod
from .config import Config, cache_path
from .ftpclient import FTPError, PS5FTP, join, normpath
from .ops import OpsManager, protection
from .scanner import Scanner, scan_subtree_live
from .tree import Node, Tree

STORAGE_ROOTS = [("/user", "SSD interno (/user)")]


class Session:
    def __init__(self, cfg: Config, profile: dict, auto_scan: bool = True):
        self.cfg = cfg
        self.profile = profile
        self.lock = threading.RLock()
        self.cache_file = cache_path(profile["host"], profile["port"])
        self.tree: Optional[Tree] = Tree.load(self.cache_file)
        self.from_cache = self.tree is not None
        self.scanner: Optional[Scanner] = None
        self.last_scan_status: Optional[dict] = None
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
            started = self.scanner.started_at if self.scanner else 0
            # Riapplica le modifiche fatte dall'app mentre la scansione era in corso.
            for ts, kind, args in self.journal:
                if ts < (started or 0):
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

    def apply_live_missing(self, path: str) -> None:
        self.apply_remove(path)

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
        """Riscansiona dal vivo solo un percorso (e il suo contenuto)."""
        path = normpath(path)
        try:
            conn = PS5FTP(self.profile["host"], self.profile["port"],
                          timeout=float(self.cfg["timeout"])).connect()
        except FTPError as e:
            return {"ok": False, "error": str(e)}
        try:
            target = path
            while True:
                live = conn.stat(target)
                if live is not None or target == "/":
                    break
                self.apply_remove(target)
                target = normpath(target.rsplit("/", 1)[0] or "/")
            if live is not None and not live.is_dir:
                self.apply_live_subtree(target, Node(live.name, False, live.size, live.mtime))
            else:
                sub = scan_subtree_live(conn, target, self.cfg.data)
                if self.tree is None and target == "/":
                    with self.lock:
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
            with self.lock:
                tree.save(self.cache_file)
        except OSError:
            pass

    def close(self) -> None:
        self.cancel_scan()
        if self._save_timer:
            self._save_timer.cancel()

    # ------------------------------------------------------------ residui
    def _compute_residues(self) -> None:
        if self.tree is None:
            self.residues = []
            return
        try:
            self.residues = residues_mod.find_residues(self.tree, self.cfg["residue_roots"])
        except Exception:  # noqa: BLE001
            self.residues = []

    # ------------------------------------------------------------ viste
    def resolve(self, path: str) -> str:
        """Segue gli alias (es. /data → /user/data) per la navigazione."""
        path = normpath(path)
        if not self.tree:
            return path
        for _ in range(8):
            node = self.tree.root
            cur = "/"
            redirected = False
            for part in [p for p in path.strip("/").split("/") if p]:
                if not node.is_dir or part not in node.children:  # type: ignore[operator]
                    return path
                node = node.children[part]  # type: ignore[index]
                cur = join(cur, part)
                if node.alias_of:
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
            return {
                "profile": self.profile,
                "seq": self.seq,
                "scan": sc,
                "has_data": t is not None,
                "scanned_at": t.scanned_at if t else None,
                "from_cache": self.from_cache,
                "meta": t.meta if t else {},
                "residues": len([r for r in self.residues if r["kind"] != "mounted"]),
                "summary": self.summary(),
            }

    def summary(self) -> dict:
        t = self.tree
        if not t:
            return {}
        out = []
        user = t.get("/user")
        if user:
            out.append({"path": "/user", "label": "SSD interno (/user)", "size": user.size,
                        "files": user.nfiles})
        mnt = t.get("/mnt")
        if mnt and mnt.is_dir:
            for name in sorted(mnt.children):  # type: ignore[arg-type]
                n = mnt.children[name]  # type: ignore[index]
                if not n.is_dir or n.excluded or n.alias_of or n.size == 0:
                    continue
                if name.startswith("ext"):
                    label = f"Memoria estesa ({'/mnt/' + name})"
                elif name.startswith("usb"):
                    label = f"USB ({'/mnt/' + name})"
                else:
                    continue
                out.append({"path": "/mnt/" + name, "label": label, "size": n.size,
                            "files": n.nfiles})
        return {"total": t.root.size, "files": t.root.nfiles, "dirs": t.root.ndirs,
                "storages": out, "free": None}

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
            res_prefixes = [r["path"] for r in self.residues if r["kind"] != "mounted"]
            unlock = bool(self.cfg["unlock_system_paths"])
            kids = []
            for name, c in node.children.items():  # type: ignore[union-attr]
                cp = join(path, name)
                r = res_paths.get(cp)
                contains = 0 if r else sum(1 for rp in res_prefixes if rp.startswith(cp + "/"))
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
                    "residue": ({"kind": r["kind"], "title": r["title"]} if r else None),
                    "contains_residues": contains,
                    "protection": protection(cp, unlock)["level"],
                })
            return {
                "path": path,
                "requested": req,
                "exists": True,
                "size": node.size,
                "files": node.nfiles,
                "dirs": node.ndirs,
                "err": node.err,
                "children": kids,
                "scanned_at": t.scanned_at,
                "seq": self.seq,
            }


def _clone(node: Node) -> Node:
    return Node.from_obj(node.to_obj()) if node.is_dir else _clone_file(node)


def _clone_file(node: Node) -> Node:
    n = Node(node.name, False, node.size, node.mtime)
    n.is_link = node.is_link
    return n
