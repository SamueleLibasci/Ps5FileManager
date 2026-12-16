"""Albero dei file scansionati, con dimensioni cartelle calcolate bottom-up.

La cache serve SOLO alla visualizzazione: nessuna operazione distruttiva
si basa su questi dati (vedi ops.py, "regola d'oro").
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Iterator, Optional

from .ftpclient import join, normpath

CACHE_VERSION = 2


class Node:
    __slots__ = ("name", "is_dir", "size", "mtime", "children", "nfiles",
                 "ndirs", "err", "excluded", "alias_of", "is_link")

    def __init__(self, name: str, is_dir: bool, size: int = 0,
                 mtime: Optional[int] = None):
        self.name = name
        self.is_dir = is_dir
        self.size = size              # file: dimensione; dir: totale ricorsivo
        self.mtime = mtime
        self.children: Optional[dict[str, Node]] = {} if is_dir else None
        self.nfiles = 0 if is_dir else 1   # file totali contenuti
        self.ndirs = 0                     # sottocartelle totali contenute
        self.err: Optional[str] = None     # cartella non leggibile
        self.excluded = False              # esclusa dalla scansione
        self.alias_of: Optional[str] = None  # duplicato di un altro percorso (link/mount)
        self.is_link = False

    # ---------------------------------------------------- (de)serializzazione
    def to_obj(self) -> list:
        flags = {}
        if self.err:
            flags["e"] = self.err
        if self.excluded:
            flags["x"] = 1
        if self.alias_of:
            flags["a"] = self.alias_of
        if self.is_link:
            flags["l"] = 1
        if self.is_dir:
            kids = [c.to_obj() for c in self.children.values()]  # type: ignore[union-attr]
            return [self.name, 1, self.mtime, kids, flags] if flags else [self.name, 1, self.mtime, kids]
        return [self.name, 0, self.mtime, self.size, flags] if flags else [self.name, 0, self.mtime, self.size]

    @staticmethod
    def from_obj(obj: list) -> "Node":
        # Iterativo per non sforare il limite di ricorsione su alberi profondi.
        root = Node._make(obj)
        stack = [(root, obj)]
        while stack:
            node, o = stack.pop()
            if node.is_dir:
                for co in o[3]:
                    child = Node._make(co)
                    node.children[child.name] = child  # type: ignore[index]
                    if child.is_dir:
                        stack.append((child, co))
        return root

    @staticmethod
    def _make(o: list) -> "Node":
        name, is_dir, mtime = o[0], bool(o[1]), o[2]
        n = Node(name, is_dir, 0 if is_dir else int(o[3]), mtime)
        if len(o) > 4 and o[4]:
            f = o[4]
            n.err = f.get("e")
            n.excluded = bool(f.get("x"))
            n.alias_of = f.get("a")
            n.is_link = bool(f.get("l"))
        return n


def recompute(node: Node) -> None:
    """Ricalcola size/nfiles/ndirs per tutto il sottoalbero (post-order iterativo)."""
    order: list[Node] = []
    stack = [node]
    while stack:
        n = stack.pop()
        if n.is_dir:
            order.append(n)
            stack.extend(c for c in n.children.values() if c.is_dir)  # type: ignore[union-attr]
    for n in reversed(order):
        size = nfiles = ndirs = 0
        for c in n.children.values():  # type: ignore[union-attr]
            if c.alias_of:   # i duplicati (link/mount) non contano nei totali
                continue
            if c.is_dir:
                size += c.size
                nfiles += c.nfiles
                ndirs += c.ndirs + 1
            else:
                size += c.size
                nfiles += 1
        n.size, n.nfiles, n.ndirs = size, nfiles, ndirs


class Tree:
    def __init__(self, root: Optional[Node] = None, scanned_at: Optional[float] = None,
                 meta: Optional[dict] = None):
        self.root = root or Node("/", True)
        self.scanned_at = scanned_at
        self.meta = meta or {}

    # ----------------------------------------------------------- accesso
    def get(self, path: str) -> Optional[Node]:
        path = normpath(path)
        node = self.root
        if path == "/":
            return node
        for part in path.strip("/").split("/"):
            if not node.is_dir or part not in node.children:  # type: ignore[operator]
                return None
            node = node.children[part]  # type: ignore[index]
        return node

    def chain(self, path: str) -> list[Node]:
        """Nodi dalla radice al path (incluso) — vuoto se non esiste."""
        path = normpath(path)
        out = [self.root]
        if path == "/":
            return out
        node = self.root
        for part in path.strip("/").split("/"):
            if not node.is_dir or part not in node.children:  # type: ignore[operator]
                return []
            node = node.children[part]  # type: ignore[index]
            out.append(node)
        return out

    def iter_dirs(self, start: str = "/") -> Iterator[tuple[str, Node]]:
        n = self.get(start)
        if n is None:
            return
        stack = [(normpath(start), n)]
        while stack:
            p, node = stack.pop()
            yield p, node
            if node.is_dir:
                for c in node.children.values():  # type: ignore[union-attr]
                    if c.is_dir:
                        stack.append((join(p, c.name), c))

    # ----------------------------------------------------------- mutazioni
    def _refresh_ancestors(self, path: str) -> None:
        nodes = self.chain(path)
        for n in reversed(nodes):
            if n.is_dir:
                size = nfiles = ndirs = 0
                for c in n.children.values():  # type: ignore[union-attr]
                    if c.alias_of:
                        continue
                    size += c.size
                    nfiles += c.nfiles if c.is_dir else 1
                    ndirs += (c.ndirs + 1) if c.is_dir else 0
                n.size, n.nfiles, n.ndirs = size, nfiles, ndirs

    def remove(self, path: str) -> bool:
        path = normpath(path)
        if path == "/":
            return False
        parent_path, name = path.rsplit("/", 1)
        parent_path = parent_path or "/"
        parent = self.get(parent_path)
        if parent is None or not parent.is_dir or name not in parent.children:  # type: ignore[operator]
            return False
        del parent.children[name]  # type: ignore[union-attr]
        self._refresh_ancestors(parent_path)
        return True

    def put(self, path: str, node: Node) -> bool:
        """Inserisce/sostituisce il nodo al path (la cartella padre deve esistere)."""
        path = normpath(path)
        if path == "/":
            recompute(node)
            node.name = "/"
            self.root = node
            return True
        parent_path, name = path.rsplit("/", 1)
        parent_path = parent_path or "/"
        parent = self.get(parent_path)
        if parent is None or not parent.is_dir:
            return False
        node.name = name
        if node.is_dir:
            recompute(node)
        parent.children[name] = node  # type: ignore[index]
        self._refresh_ancestors(parent_path)
        return True

    def move(self, src: str, dst: str) -> bool:
        node = self.get(src)
        if node is None:
            return False
        if not self.remove(src):
            return False
        return self.put(dst, node)

    # ----------------------------------------------------------- disco
    def to_json_obj(self) -> dict:
        return {"version": CACHE_VERSION, "scanned_at": self.scanned_at,
                "meta": self.meta, "root": self.root.to_obj()}

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
                json.dump(self.to_json_obj(), f, ensure_ascii=True, separators=(",", ":"))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def load(path: str) -> Optional["Tree"]:
        try:
            with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
                obj = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(obj, dict) or obj.get("version") != CACHE_VERSION:
            return None
        root = Node.from_obj(obj["root"])
        recompute(root)
        return Tree(root, obj.get("scanned_at"), obj.get("meta") or {})


def now() -> float:
    return time.time()
