"""Scansione ricorsiva parallela via FTP.

Ogni worker usa una propria connessione FTP (ftpsrv crea un thread per
client, quindi più connessioni = scansione più veloce). Le cartelle non
leggibili vengono marcate con l'errore e la scansione prosegue.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable, Optional

from .ftpclient import ConnectionLost, FTPError, PS5FTP, join, normpath
from .tree import Node, Tree, recompute


def _signature(entries) -> list:
    return sorted((e.name, e.is_dir, 0 if e.is_dir else e.size) for e in entries)


def _is_under(path: str, prefixes: set[str]) -> bool:
    for p in prefixes:
        if path == p or path.startswith(p.rstrip("/") + "/"):
            return True
    return False


class Scanner:
    def __init__(self, host: str, port: int, settings: dict,
                 on_finish: Optional[Callable[[Tree], None]] = None,
                 root_path: str = "/"):
        self.host = host
        self.port = int(port)
        self.workers_n = max(1, min(int(settings.get("scan_workers", 4)), 16))
        self.timeout = float(settings.get("timeout", 20))
        self.max_depth = int(settings.get("max_depth", 48))
        self.exclude = {normpath(p) for p in settings.get("exclude", [])}
        self.alias_candidates = {normpath(k): normpath(v)
                                 for k, v in (settings.get("aliases") or {}).items()}
        self.root_path = normpath(root_path)
        self.on_finish = on_finish

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._q: "queue.Queue[tuple[Node, str, int]]" = queue.Queue()
        self._pending = 0
        self.aliases: dict[str, str] = {}

        self.state = "idle"        # idle | running | done | failed | cancelled
        self.files = 0
        self.dirs = 0
        self.bytes = 0
        self.errors: list[dict] = []
        self.error_count = 0
        self.current = ""
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.fatal: Optional[str] = None
        self.listing_mode: Optional[str] = None
        self.tree: Optional[Tree] = None

    # ----------------------------------------------------------------- API
    def start(self) -> None:
        self.state = "running"
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._run, name="scanner", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self.state == "running"

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "files": self.files,
                "dirs": self.dirs,
                "bytes": self.bytes,
                "errors": self.error_count,
                "recent_errors": self.errors[-20:],
                "current": self.current,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "fatal": self.fatal,
                "workers": self.workers_n,
                "listing_mode": self.listing_mode,
            }

    # ------------------------------------------------------------ internals
    def _add_error(self, path: str, msg: str) -> None:
        with self._lock:
            self.error_count += 1
            if len(self.errors) < 500:
                self.errors.append({"path": path, "error": msg})

    def _detect_aliases(self, conn: PS5FTP) -> None:
        for alias, target in self.alias_candidates.items():
            if _is_under(alias, self.exclude):
                continue
            try:
                a = conn.list_dir(alias)
                b = conn.list_dir(target)
            except FTPError:
                continue
            if a and _signature(a) == _signature(b):
                self.aliases[alias] = target

    def _run(self) -> None:
        conns: list[PS5FTP] = []
        try:
            first = PS5FTP(self.host, self.port, timeout=self.timeout)
            try:
                first.connect()
            except FTPError as e:
                self.fatal = str(e)
                self.state = "failed"
                return
            conns.append(first)
            for _ in range(self.workers_n - 1):
                c = PS5FTP(self.host, self.port, timeout=self.timeout)
                try:
                    c.connect()
                    conns.append(c)
                except FTPError:
                    break  # il server accetta meno connessioni: usiamo quelle che ci sono

            self._detect_aliases(first)

            root = Node("/" if self.root_path == "/" else self.root_path.rsplit("/", 1)[1], True)
            self._pending = 1
            self._q.put((root, self.root_path, 0))
            threads = [threading.Thread(target=self._worker, args=(c,), daemon=True,
                                        name=f"scan-{i}") for i, c in enumerate(conns)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            if self._stop.is_set():
                self.state = "cancelled"
                return
            if self.error_count and self.dirs == 0 and root.err:
                self.fatal = f"Impossibile leggere {self.root_path}: {root.err}"
                self.state = "failed"
                return

            recompute(root)
            self.listing_mode = first.list_mode_used or (conns[1].list_mode_used if len(conns) > 1 else None)
            self.finished_at = time.time()
            self.tree = Tree(root, scanned_at=self.finished_at, meta={
                "host": self.host, "port": self.port,
                "listing_mode": self.listing_mode,
                "workers": len(conns),
                "duration": round(self.finished_at - (self.started_at or self.finished_at), 1),
                "errors": self.error_count,
                "aliases": self.aliases,
                "excluded": sorted(self.exclude),
            })
            self.state = "done"
        except Exception as e:  # noqa: BLE001 — la scansione non deve mai far crashare l'app
            self.fatal = f"Errore inatteso durante la scansione: {e!r}"
            self.state = "failed"
        finally:
            for c in conns:
                c.close()
            if self.finished_at is None:
                self.finished_at = time.time()
            if self.state == "done" and self.on_finish and self.tree is not None:
                self.on_finish(self.tree)

    def _worker(self, conn: PS5FTP) -> None:
        while not self._stop.is_set():
            try:
                node, path, depth = self._q.get(timeout=0.2)
            except queue.Empty:
                with self._lock:
                    if self._pending == 0:
                        return
                continue
            try:
                self._scan_dir(conn, node, path, depth)
            finally:
                with self._lock:
                    self._pending -= 1

    def _scan_dir(self, conn: PS5FTP, node: Node, path: str, depth: int) -> None:
        with self._lock:
            self.current = path
        if depth > self.max_depth:
            node.err = "profondità massima raggiunta (possibile ciclo di link)"
            self._add_error(path, node.err)
            return
        try:
            entries = conn.list_dir(path)
        except ConnectionLost as e:
            # list_dir ha già riprovato una volta; riprova con una connessione nuova
            try:
                conn.connect()
                entries = conn.list_dir(path)
            except FTPError as e2:
                node.err = str(e2) or str(e)
                self._add_error(path, node.err)
                return
        except FTPError as e:
            node.err = str(e)
            self._add_error(path, node.err)
            return
        if self.listing_mode is None and conn.list_mode_used:
            self.listing_mode = conn.list_mode_used

        children = node.children
        assert children is not None
        new_dirs: list[tuple[Node, str]] = []
        nfiles = nbytes = 0
        for e in entries:
            child = Node(e.name, e.is_dir, e.size, e.mtime)
            child.is_link = e.is_link
            children[e.name] = child
            cpath = join(path, e.name)
            if e.is_dir:
                if cpath in self.aliases:
                    child.alias_of = self.aliases[cpath]
                elif _is_under(cpath, self.exclude):
                    child.excluded = True
                else:
                    new_dirs.append((child, cpath))
            elif not e.is_link:
                nfiles += 1
                nbytes += e.size
        with self._lock:
            self.files += nfiles
            self.bytes += nbytes
            self.dirs += 1
            self._pending += len(new_dirs)
        for child, cpath in new_dirs:
            self._q.put((child, cpath, depth + 1))


def scan_subtree_live(conn: PS5FTP, path: str, settings: dict) -> Node:
    """Scansione sincrona (1 connessione) di un sottoalbero: usata per la
    verifica dal vivo prima delle azioni."""
    path = normpath(path)
    exclude = {normpath(p) for p in settings.get("exclude", [])}
    name = "/" if path == "/" else path.rsplit("/", 1)[1]
    root = Node(name, True)
    stack = [(root, path)]
    while stack:
        node, p = stack.pop()
        try:
            entries = conn.list_dir(p)
        except ConnectionLost:
            raise
        except FTPError as e:
            node.err = str(e)
            continue
        for e in entries:
            child = Node(e.name, e.is_dir, e.size, e.mtime)
            child.is_link = e.is_link
            node.children[e.name] = child  # type: ignore[index]
            cp = join(p, e.name)
            if e.is_dir:
                if _is_under(cp, exclude):
                    child.excluded = True
                else:
                    stack.append((child, cp))
    recompute(root)
    return root
