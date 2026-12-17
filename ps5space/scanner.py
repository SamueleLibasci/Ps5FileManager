"""Scansione ricorsiva parallela via FTP.

Ogni worker usa una propria connessione FTP (ftpsrv crea un thread per
client, quindi più connessioni = scansione più veloce). Le cartelle non
leggibili vengono marcate con l'errore e la scansione prosegue.

Doppi conteggi evitati:
* esclusioni configurabili (``/dev``, ``/proc``, ``/mnt/sandbox``,
  ``/mnt/shadowmnt`` …, con ``*`` come jolly);
* ``/system_ex/app/<TITLE_ID>``: è un mount (nullfs) dei dati del gioco,
  creato dal sistema o da ShadowMount → marcato come "mount" e non contato;
* link simbolici: non seguiti, mostrati come collegamento alla destinazione;
* alias noti (``/data`` ↔ ``/user/data``) verificati confrontando i contenuti.
"""

from __future__ import annotations

import fnmatch
import queue
import re
import threading
import time
from typing import Callable, Optional

from . import ps5info
from .config import BUILTIN_EXCLUDE
from .agent import make_client
from .ftpclient import ConnectionLost, FTPError, PS5FTP, join, normpath
from .tree import Node, Tree, recompute

MIRROR_RE = re.compile(r"^/system_ex/app/(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS|LAPY|FAKE)\d{5}",
                       re.IGNORECASE)


# Coppie note "stessa cartella vista due volte" (verificate comunque confrontando
# il contenuto prima di considerarle alias).
BUILTIN_ALIASES = {
    "/data": "/user/data",
    "/original_user": "/user",
    "/original_system_data": "/system_data",
}


def _signature(entries) -> list:
    return sorted((e.name, e.is_dir, 0 if e.is_dir else e.size) for e in entries)


class Excluder:
    def __init__(self, patterns):
        self.plain: set[str] = set()
        self.globs: list[str] = []
        for p in patterns or []:
            p = str(p).strip()
            if not p:
                continue
            if any(ch in p for ch in "*?["):
                self.globs.append(normpath(p))
            else:
                self.plain.add(normpath(p))

    def __call__(self, path: str) -> bool:
        for p in self.plain:
            if path == p or path.startswith(p.rstrip("/") + "/"):
                return True
        for g in self.globs:
            if fnmatch.fnmatchcase(path, g):
                return True
        return False


def resolve_link(parent: str, target: Optional[str]) -> Optional[str]:
    if not target:
        return None
    if target.startswith("/"):
        return normpath(target)
    return normpath(join(parent, target))


class Scanner:
    def __init__(self, host: str, port: int, settings: dict,
                 on_finish: Optional[Callable[[Tree], None]] = None,
                 root_path: str = "/"):
        self.host = host
        self.port = int(port)
        self.workers_n = max(1, min(int(settings.get("scan_workers", 4)), 16))
        self.timeout = float(settings.get("timeout", 20))
        self.max_depth = int(settings.get("max_depth", 48))
        self.is_excluded = Excluder(BUILTIN_EXCLUDE + list(settings.get("exclude") or []))
        self.alias_candidates = {normpath(k): normpath(v)
                                 for k, v in (settings.get("aliases") or {}).items()}
        self.root_path = normpath(root_path)
        self.on_finish = on_finish

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._q: "queue.Queue[tuple[Node, str, int, int]]" = queue.Queue()
        self._pending = 0
        self._alive = 0
        self.aliases: dict[str, str] = {}

        self.state = "idle"        # idle | running | done | failed | cancelled
        self.phase = ""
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
        self.connections = 0
        self.tree: Optional[Tree] = None

    # ----------------------------------------------------------------- API
    def start(self) -> None:
        self.state = "running"
        self.phase = "connessione"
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
                "phase": self.phase,
                "files": self.files,
                "dirs": self.dirs,
                "bytes": self.bytes,
                "errors": self.error_count,
                "recent_errors": self.errors[-200:],
                "current": self.current,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "fatal": self.fatal,
                "workers": self.connections or self.workers_n,
                "listing_mode": self.listing_mode,
            }

    # ------------------------------------------------------------ internals
    def _add_error(self, path: str, msg: str) -> None:
        with self._lock:
            self.error_count += 1
            if len(self.errors) < 500:
                self.errors.append({"path": path, "error": msg})

    def _detect_aliases(self, conn: PS5FTP, root_entries=None) -> None:
        cands = dict(BUILTIN_ALIASES)
        cands.update(self.alias_candidates)
        for alias, target in cands.items():
            if self.is_excluded(alias):
                continue
            try:
                a = conn.list_dir(alias)
                b = conn.list_dir(target)
            except FTPError:
                continue
            if a and _signature(a) == _signature(b):
                self.aliases[alias] = target
        if self.root_path == "/" and root_entries:
            self._detect_root_duplicates(conn, root_entries)

    def _detect_root_duplicates(self, conn: PS5FTP, root_entries) -> None:
        """Alcuni ambienti (es. payload su firmware recenti) mostrano la stessa
        partizione due volte nella radice, come /user e /original_user: due
        cartelle con contenuto identico sono la stessa cosa e vanno contate una
        volta sola."""
        groups: dict = {}
        for e in root_entries:
            p = "/" + e.name
            if not e.is_dir or e.is_link or p in self.aliases or self.is_excluded(p):
                continue
            try:
                entries = conn.list_dir(p)
            except FTPError:
                continue
            if len(entries) < 2:
                continue  # cartelle vuote o quasi: il confronto non dice nulla
            groups.setdefault(tuple(_signature(entries)), []).append((p, entries))
        for members in groups.values():
            if len(members) < 2:
                continue
            # conferma un livello più in basso: le sottocartelle devono coincidere
            sub = [e.name for e in members[0][1] if e.is_dir][:8]
            sigs = {}
            for p, _ in members:
                sig = []
                for n in sub:
                    try:
                        sig.append(tuple(_signature(conn.list_dir(f"{p}/{n}"))))
                    except FTPError:
                        sig.append(None)
                sigs[p] = sig
            first_p = members[0][0]
            paths = [p for p, _ in members if sigs[p] == sigs[first_p]]
            if len(paths) < 2:
                continue
            # la "vera" è quella senza prefissi tipo original_/old_, poi la più corta
            paths.sort(key=lambda x: (bool(re.match(r"/(original|orig|old|backup)_", x)), len(x), x))
            for other in paths[1:]:
                self.aliases[other] = paths[0]

    def _open_extra(self, n: int) -> list[PS5FTP]:
        """Apre connessioni aggiuntive in parallelo con timeout breve: se il
        server ne accetta meno, non perdiamo tempo."""
        out: list[PS5FTP] = []
        lock = threading.Lock()

        def one():
            c = make_client(self.host, self.port, timeout=self.timeout)
            try:
                c.connect(timeout=6)
                with lock:
                    out.append(c)
            except FTPError:
                pass
        ts = [threading.Thread(target=one, daemon=True) for _ in range(n)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        return out

    def _run(self) -> None:
        conns: list[PS5FTP] = []
        try:
            first = make_client(self.host, self.port, timeout=self.timeout)
            try:
                first.connect()
            except FTPError as e:
                self.fatal = str(e)
                self.state = "failed"
                return
            conns.append(first)
            if getattr(first, "is_agent", False):
                self.connections = 1
                self.listing_mode = "agente"
                self.phase = "scansione (agente sulla PS5)"
                try:
                    root = self._agent_scan(first)
                except FTPError as e:
                    self.fatal = f"Scansione tramite agente non riuscita: {e}"
                    self.state = "failed"
                    return
                if self._stop.is_set():
                    self.state = "cancelled"
                    return
                self._finish(first, root, False, conns)
                return
            # prima lettura con una sola connessione: capisce MLSD/LIST
            try:
                root_entries = first.list_dir(self.root_path)
            except FTPError as e:
                self.fatal = f"Impossibile leggere {self.root_path}: {e}"
                self.state = "failed"
                return
            conns.extend(self._open_extra(self.workers_n - 1))
            for c in conns[1:]:
                c.mlsd_ok = first.mlsd_ok
            self.connections = len(conns)

            self._detect_aliases(first, root_entries)

            self.phase = "scansione"
            root = Node("/" if self.root_path == "/" else self.root_path.rsplit("/", 1)[1], True)
            self._pending = 1
            self._alive = len(conns)
            self._q.put((root, self.root_path, 0, 0))
            threads = [threading.Thread(target=self._worker, args=(c,), daemon=True,
                                        name=f"scan-{i}") for i, c in enumerate(conns)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            if self._stop.is_set():
                self.state = "cancelled"
                return
            partial = self._pending > 0
            if partial:
                # Tutte le connessioni sono cadute: teniamo comunque quanto letto
                # (meglio dati parziali, segnalati come tali, che niente).
                lost = 0
                while True:
                    try:
                        node, path, _d, _a = self._q.get_nowait()
                    except queue.Empty:
                        break
                    node.err = "non letta: connessione con la PS5 persa"
                    lost += 1
                self.fatal = ("Connessione con la PS5 persa durante la scansione "
                              f"({lost} cartelle non lette).")

            self._finish(first, root, partial, conns)
        except Exception as e:  # noqa: BLE001 — la scansione non deve mai far crashare l'app
            self.fatal = f"Errore inatteso durante la scansione: {e!r}"
            self.state = "failed"
        finally:
            for c in conns:
                c.close()
            if self.finished_at is None:
                self.finished_at = time.time()
            if self.state in ("done", "failed") and self.on_finish and self.tree is not None:
                self.on_finish(self.tree)


    # ------------------------------------------------------------- agente
    def _agent_scan(self, conn) -> Node:
        """Scansione completa fatta dalla PS5 in un'unica richiesta."""
        name = "/" if self.root_path == "/" else self.root_path.rsplit("/", 1)[1]
        root = Node(name, True)
        dirs: dict[str, Node] = {self.root_path: root}
        # all'agente solo le esclusioni semplici; quelle con * ? [ le applichiamo qui
        simple = [p for p in self.is_excluded.plain] if hasattr(self.is_excluded, "plain") else []
        n = 0
        for r in conn.scan(self.root_path, simple):
            if self._stop.is_set():
                conn.close()        # interrompe lo stream
                break
            kind = r[0]
            if kind == "n":
                continue
            path = r[2] if kind in "dlsax" else r[3]
            if kind == "x":     # cartella (già elencata con "d") non leggibile
                node = dirs.get(path)
                if node is not None:
                    node.err = f"non leggibile (errore {r[1]})"
                    self._add_error(path, node.err)
                continue
            if path == self.root_path:
                continue
            parent_path, _, nm = path.rpartition("/")
            parent = dirs.get(parent_path or "/")
            if parent is None:
                continue        # dentro una cartella saltata (mount, esclusa…)
            n += 1
            if kind == "f":
                node = Node(nm, False, int(r[1]), int(r[2]) or None)
                with self._lock:
                    self.files += 1
                    self.bytes += node.size
            else:
                is_dir = kind in "dsa"
                node = Node(nm, is_dir, 0, int(r[1]) or None)
                if kind == "l":
                    node.is_link = True
                    node.alias_of = resolve_link(parent_path or "/", r[3] if len(r) > 3 else "") or "?"
                elif kind == "s":
                    node.excluded = True
                elif kind == "a":
                    node.alias_of = r[3]
                elif path in self.aliases:
                    node.alias_of = self.aliases[path]
                elif MIRROR_RE.match(path):
                    node.alias_of = "(mount)"
                elif self.is_excluded(path):
                    node.excluded = True
                else:
                    dirs[path] = node
                    with self._lock:
                        self.dirs += 1
                        if n % 200 == 0:
                            self.current = path
            parent.children[nm] = node  # type: ignore[index]
        self._detect_aliases_tree(root)
        return root

    @staticmethod
    def _node_sig(node: Node) -> tuple:
        return tuple(sorted((k, c.is_dir, 0 if c.is_dir else c.size)
                            for k, c in (node.children or {}).items()))

    def _detect_aliases_tree(self, root: Node) -> None:
        """Come _detect_aliases ma sui dati già letti (nessuna richiesta in più)."""
        def get(path: str) -> Optional[Node]:
            node = root
            for part in [x for x in path.split("/") if x]:
                if not node.children or part not in node.children:
                    return None
                node = node.children[part]
            return node

        def mark(path: str, target: str) -> None:
            node = get(path)
            if node is not None and not node.alias_of:
                node.alias_of = target
                node.children = {}
                self.aliases[path] = target

        cands = dict(BUILTIN_ALIASES)
        cands.update(self.alias_candidates)
        for alias, target in cands.items():
            a, b = get(alias), get(target)
            if a is None or b is None or a.alias_of or not a.is_dir or not b.is_dir:
                continue
            if a.children and self._node_sig(a) == self._node_sig(b):
                mark(alias, target)
        if self.root_path != "/":
            return
        groups: dict = {}
        for nm, c in (root.children or {}).items():
            if c.is_dir and not c.alias_of and not c.excluded and len(c.children or {}) >= 2:
                groups.setdefault(self._node_sig(c), []).append("/" + nm)
        for paths in groups.values():
            if len(paths) < 2:
                continue
            first = get(paths[0])
            subs = [k for k, c in (first.children or {}).items() if c.is_dir][:8]  # type: ignore[union-attr]

            def deep(p: str) -> list:
                n = get(p)
                return [self._node_sig(n.children[k]) if n and k in (n.children or {}) else None
                        for k in subs]
            ref = deep(paths[0])
            same = [p for p in paths if deep(p) == ref]
            if len(same) < 2:
                continue
            same.sort(key=lambda x: (bool(re.match(r"/(original|orig|old|backup)_", x)), len(x), x))
            for other in same[1:]:
                mark(other, same[0])

    def _finish(self, first, root: Node, partial: bool, conns: list) -> None:
        recompute(root)
        tree = Tree(root)
        self.listing_mode = first.list_mode_used or self.listing_mode
        # informazioni extra: nomi giochi, ShadowMount, spazio dischi
        self.phase = "giochi e dischi"
        extra = {}
        try:
            if partial:
                raise FTPError("scansione incompleta")
            if first._ftp is None:
                first.connect()
            extra = ps5info.collect(first, tree, ps5info.storage_roots(tree))
        except Exception:  # noqa: BLE001 — informazioni facoltative
            extra = {}
        self.finished_at = time.time()
        tree.scanned_at = self.finished_at
        tree.meta = {
            "host": self.host, "port": self.port,
            "listing_mode": self.listing_mode,
            "workers": len(conns),
            "features": sorted(first.features),
            "duration": round(self.finished_at - (self.started_at or self.finished_at), 1),
            "errors": self.error_count,
            "aliases": self.aliases,
            "partial": partial,
            **extra,
        }
        self.tree = tree
        self.state = "failed" if partial else "done"

    def _worker(self, conn: PS5FTP) -> None:
        try:
            while not self._stop.is_set():
                try:
                    item = self._q.get(timeout=0.2)
                except queue.Empty:
                    with self._lock:
                        if self._pending == 0:
                            return
                    continue
                node, path, depth, attempts = item
                try:
                    self._scan_dir(conn, node, path, depth)
                except ConnectionLost as e:
                    # la connessione di questo worker è morta: rimettiamo in coda
                    # la cartella (la prenderà un altro worker o questo dopo la
                    # riconnessione) e ci riproviamo.
                    if attempts < 3:
                        self._q.put((node, path, depth, attempts + 1))
                        if not self._reconnect(conn):
                            return  # pending resta >0 finché un altro worker la prende
                        continue
                    node.err = str(e)
                    self._add_error(path, node.err)
                with self._lock:
                    self._pending -= 1
        finally:
            # Se tutti i worker muoiono con cartelle ancora in coda, il thread
            # principale vede _pending > 0 e segnala la scansione incompleta.
            with self._lock:
                self._alive -= 1

    def _reconnect(self, conn: PS5FTP) -> bool:
        for delay in (1, 3, 6):
            if self._stop.is_set():
                return False
            time.sleep(delay)
            try:
                conn.connect()
                return True
            except FTPError:
                continue
        return False

    def _scan_dir(self, conn: PS5FTP, node: Node, path: str, depth: int) -> None:
        with self._lock:
            self.current = path
        if depth > self.max_depth:
            node.err = "profondità massima raggiunta (possibile ciclo di link)"
            self._add_error(path, node.err)
            return
        try:
            entries = conn.list_dir(path)
        except ConnectionLost:
            raise
        except FTPError as e:
            node.err = str(e)
            self._add_error(path, node.err)
            return
        if self.listing_mode is None and conn.list_mode_used:
            self.listing_mode = conn.list_mode_used

        children: dict = {}
        new_dirs: list[tuple[Node, str]] = []
        nfiles = nbytes = 0
        for e in entries:
            child = Node(e.name, e.is_dir, e.size, e.mtime)
            child.is_link = e.is_link
            children[e.name] = child
            cpath = join(path, e.name)
            if e.is_link:
                child.alias_of = resolve_link(path, e.link_target) or "?"
                child.size = 0
                continue
            if e.is_dir:
                if cpath in self.aliases:
                    child.alias_of = self.aliases[cpath]
                elif MIRROR_RE.match(cpath):
                    child.alias_of = "(mount)"
                elif self.is_excluded(cpath):
                    child.excluded = True
                else:
                    new_dirs.append((child, cpath))
            else:
                nfiles += 1
                nbytes += e.size
        node.children = children
        with self._lock:
            self.files += nfiles
            self.bytes += nbytes
            self.dirs += 1
            self._pending += len(new_dirs)
        for child, cpath in new_dirs:
            self._q.put((child, cpath, depth + 1, 0))


def scan_subtree_live(conn: PS5FTP, path: str, settings: dict,
                      aliases: Optional[dict] = None) -> Node:
    """Scansione sincrona (1 connessione) di un sottoalbero: usata per la
    verifica dal vivo prima delle azioni e per "Aggiorna cartella".
    ``aliases``: cartelle già riconosciute come doppioni (es. /data →
    /user/data, /original_user → /user), da non contare di nuovo."""
    path = normpath(path)
    aliases = aliases or {}
    excluded = Excluder(BUILTIN_EXCLUDE + list(settings.get("exclude") or []))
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
            if e.is_link:
                child.alias_of = resolve_link(p, e.link_target) or "?"
                child.size = 0
            elif e.is_dir:
                if cp in aliases and cp != path:
                    child.alias_of = aliases[cp]
                elif MIRROR_RE.match(cp):
                    child.alias_of = "(mount)"
                elif excluded(cp) and cp != path:
                    child.excluded = True
                else:
                    stack.append((child, cp))
    recompute(root)
    return root
