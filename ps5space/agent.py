"""Client per l'agente PS5 Space Explorer (payload ``ps5space-agent.elf``).

L'agente gira sulla PS5 (porta 9314) e sostituisce il server FTP: la
scansione avviene direttamente sulla console (secondi invece di minuti),
fornisce lo spazio libero di ogni disco ed esegue eliminazioni e spostamenti
tra dischi sulla PS5 stessa.

``AgentClient`` espone gli stessi metodi di ``PS5FTP`` usati dal resto
dell'app (list_dir, stat, read_small, rename, …) più alcune operazioni
veloci (scan, delete_tree, move_tree, df).

Questo modulo sa anche inviare il payload al caricatore ELF della console
(porta 9021, come fa ps5upload).
"""

from __future__ import annotations

import errno as _errno
import os
import posixpath
import socket
import threading
import time
from typing import Callable, Iterable, Iterator, Optional

from .ftpclient import ConnectionLost, FTPError, normpath
from .listing import Entry

AGENT_PORT = 9314
ELFLDR_PORT = 9021
AGENT_PROTO = 1
AGENT_VERSION = "1.0.11"          # versione dell'ELF incluso (payload/agent.c)
PAYLOAD_NAME = "ps5space-agent.elf"

# errno che significano "non esiste" (Linux e FreeBSD hanno gli stessi valori)
_NOT_FOUND = {_errno.ENOENT, _errno.ENOTDIR}
_EXDEV = 18

_MESSAGES = {
    1: "operazione non permessa",
    2: "non esiste",
    13: "accesso negato",
    16: "risorsa occupata",
    17: "esiste già",
    18: "dischi diversi",
    20: "non è una cartella",
    21: "è una cartella",
    27: "file troppo grande",
    28: "spazio esaurito sul disco",
    30: "disco in sola lettura",
    39: "cartella non vuota",
    66: "cartella non vuota",
    63: "nome troppo lungo",
}


# Reinvio automatico dell'agente quando non risponde (impostazione "auto_agent").
AUTO_SEND = True
_resend_lock = threading.Lock()


def payload_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "payload", PAYLOAD_NAME)


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _unesc(s: str) -> str:
    if "\\" not in s:
        return s
    out = []
    it = iter(s)
    for ch in it:
        if ch == "\\":
            nx = next(it, "")
            out.append({"t": "\t", "n": "\n", "r": "\r"}.get(nx, nx))
        else:
            out.append(ch)
    return "".join(out)


class AgentError(FTPError):
    def __init__(self, err: int, message: str):
        human = _MESSAGES.get(err)
        super().__init__(f"{message} ({human})" if human and human not in message else message,
                         str(err))
        self.errno = err


class AgentClient:
    """Una connessione all'agente (non thread-safe: una per thread)."""

    is_agent = True

    def __init__(self, host: str, port: Optional[int] = None, timeout: float = 20.0):
        self.host = host.strip()
        self.port = int(port or AGENT_PORT)
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._f = None
        self.welcome = ""
        self.version = ""
        self.firmware = ""
        self.features: set[str] = {"AGENT"}
        self.mlsd_ok: Optional[bool] = True
        self.list_mode_used: Optional[str] = "agente"

    # ----------------------------------------------------------- connessione
    @property
    def _ftp(self):  # compatibilità con chi controlla se la connessione è aperta
        return self._sock

    def connect(self, timeout: Optional[float] = None) -> "AgentClient":
        self.close()
        try:
            s = self._open(timeout)
            s.settimeout(self.timeout)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            f = s.makefile("rb", buffering=65536)
            greet = f.readline().decode("utf-8", "replace").rstrip("\n")
        except OSError as e:
            raise ConnectionLost(f"Impossibile connettersi all'agente su {self.host}:{self.port}: {e}")
        parts = greet.split("\t")
        if parts[0] != "PS5SPACE":
            s.close()
            raise FTPError(f"Sulla porta {self.port} non risponde l'agente PS5 Space Explorer")
        self._sock, self._f = s, f
        self.version = parts[2] if len(parts) > 2 else "?"
        self.welcome = f"PS5 Space Explorer agente {self.version}"
        return self

    def _open(self, timeout: Optional[float]) -> socket.socket:
        """Apre il socket. Se l'agente non c'è (es. PS5 riavviata) ma la console
        risponde, lo reinvia tramite il caricatore e riprova una volta."""
        t = timeout or self.timeout
        try:
            return socket.create_connection((self.host, self.port), timeout=t)
        except ConnectionRefusedError:
            if not AUTO_SEND:
                raise
            with _resend_lock:
                ensure_agent(self.host, self.port)
            return socket.create_connection((self.host, self.port), timeout=t)

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(b"QUIT\n")
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._f = None

    def __enter__(self):
        return self if self._sock else self.connect()

    def __exit__(self, *exc):
        self.close()

    # ----------------------------------------------------------- protocollo
    def _send(self, *fields: str) -> None:
        if self._sock is None:
            self.connect()
        line = "\t".join(_esc(str(x)) for x in fields) + "\n"
        try:
            self._sock.sendall(line.encode("utf-8", "surrogateescape"))  # type: ignore[union-attr]
        except OSError as e:
            self.close()
            raise ConnectionLost(f"Connessione con l'agente persa: {e}")

    def _readline(self) -> str:
        try:
            raw = self._f.readline()  # type: ignore[union-attr]
        except OSError as e:
            self.close()
            raise ConnectionLost(f"Connessione con l'agente persa: {e}")
        if not raw:
            self.close()
            raise ConnectionLost("L'agente ha chiuso la connessione")
        return raw.decode("utf-8", "surrogateescape").rstrip("\n")

    def _status(self) -> str:
        first = self._readline()
        if first.startswith("ERR"):
            parts = first.split("\t", 2)
            err = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 0
            raise AgentError(err, _unesc(parts[2]) if len(parts) > 2 else "errore")
        if not first.startswith("OK"):
            self.close()
            raise ConnectionLost(f"Risposta inattesa dall'agente: {first[:80]}")
        return first

    def _records(self) -> Iterator[list[str]]:
        while True:
            ln = self._readline()
            if ln == ".":
                return
            yield [_unesc(x) for x in ln.split("\t")]

    def request(self, *fields: str, retry: bool = True) -> list[list[str]]:
        """Comando con risposta a righe. Riconnette e ripete una volta solo
        se ``retry`` (mai per i comandi che modificano)."""
        for attempt in (0, 1):
            try:
                self._send(*fields)
                self._status()
                return list(self._records())
            except ConnectionLost:
                if not retry or attempt:
                    raise
                self.connect()
        return []

    def stream(self, *fields: str) -> Iterator[list[str]]:
        self._send(*fields)
        self._status()
        yield from self._records()

    # ----------------------------------------------------------- lettura
    def hello(self) -> dict:
        info = {r[0]: r[1] for r in self.request("HELLO") if len(r) > 1}
        self.firmware = info.get("FW", "")
        return info

    @staticmethod
    def _entry(r: list[str]) -> Entry:
        # E  tipo  size  mtime  nome  [destinazione link]
        t = r[1]
        return Entry(name=r[4], is_dir=(t == "d"), size=int(r[2] or 0),
                     mtime=int(r[3]) if r[3] else None, is_link=(t == "l"),
                     link_target=r[5] if t == "l" and len(r) > 5 else None)

    def list_dir(self, path: str) -> list[Entry]:
        return [self._entry(r) for r in self.request("LIST", normpath(path)) if r and r[0] == "E"]

    def stat(self, path: str) -> Optional[Entry]:
        """None = non esiste. Solleva FTPError se non verificabile."""
        p = normpath(path)
        if p == "/":
            return Entry(name="/", is_dir=True)
        try:
            recs = self.request("STAT", p)
        except AgentError as e:
            if e.errno in _NOT_FOUND:
                return None
            raise FTPError(f"Impossibile verificare {p}: {e}", e.code)
        for r in recs:
            if r and r[0] == "E":
                return self._entry(r)
        return None

    def stat_many(self, paths: Iterable[str]) -> dict[str, Optional[Entry]]:
        return {normpath(p): self.stat(p) for p in paths}

    def walk(self, path: str, on_error: Optional[Callable[[str, str], None]] = None,
             should_stop: Optional[Callable[[], bool]] = None):
        files: list[tuple[str, int]] = []
        dirs: list[str] = []
        root = normpath(path)
        for r in self.scan(root, []):
            k = r[0]
            if k == "f":
                files.append((r[3], int(r[1])))
            elif k == "l":
                files.append((r[2], 0))
            elif k in "da":
                dirs.append(r[2])
            elif k == "x" and on_error:
                on_error(r[2], AgentError(int(r[1]), "non leggibile").args[0])
        dirs.sort(key=lambda d: d.count("/"), reverse=True)   # figli prima
        return files, dirs

    def scan(self, path: str, excludes: Iterable[str]) -> Iterator[list[str]]:
        """Scansione completa sulla console. Righe:
        d mtime path | f size mtime path | l mtime path target |
        x errno path | s mtime path (escluso) | a mtime path primo (stesso inode) | n totale"""
        return self.stream("SCAN", normpath(path), *[normpath(x) for x in excludes])

    def read_small(self, path: str, limit: int = 256 * 1024) -> Optional[bytes]:
        try:
            self._send("READ", normpath(path), str(limit))
            first = self._status()
            n = int(first.split("\t")[1])
            data = self._f.read(n)  # type: ignore[union-attr]
            if data is None or len(data) != n:
                self.close()
                raise ConnectionLost("Lettura interrotta")
            return data
        except ConnectionLost:
            raise
        except (FTPError, ValueError, IndexError):
            return None

    def df(self) -> list[dict]:
        out = []
        for r in self.request("DF"):
            if r and r[0] == "M" and len(r) >= 5:
                out.append({"mount": r[1], "fstype": r[2], "total": int(r[3]), "free": int(r[4]),
                            "from": r[5] if len(r) > 5 else ""})
        return out

    def disk_info(self, path: str, mounts: Optional[list[dict]] = None) -> Optional[dict]:
        """Spazio del disco che contiene ``path`` (punto di mount più specifico)."""
        p = normpath(path)
        best = None
        for m in mounts if mounts is not None else self.df():
            mp = m["mount"].rstrip("/") or "/"
            if (p == mp or p.startswith(mp + "/") or mp == "/") and m["total"] > 0:
                if best is None or len(mp) > len(best["mount"].rstrip("/")):
                    best = m
        if best is None:
            return None
        return {"total": best["total"], "free": best["free"],
                "used": max(0, best["total"] - best["free"]), "mount": best["mount"],
                "fstype": best["fstype"]}

    def size(self, path: str) -> Optional[int]:
        try:
            e = self.stat(path)
        except FTPError:
            return None
        return e.size if e and not e.is_dir else None

    def noop(self) -> None:
        self.request("PING")

    # ----------------------------------------------------------- modifiche
    def _simple(self, *fields: str) -> str:
        self.request(*fields, retry=False)
        return "250 OK"

    def delete_file(self, path: str) -> str:
        return self._simple("DELETE", normpath(path))

    def remove_dir(self, path: str) -> str:
        return self._simple("DELETE", normpath(path))

    def make_dir(self, path: str) -> str:
        return self._simple("MKDIR", normpath(path))

    def rename(self, src: str, dst: str) -> str:
        try:
            return self._simple("RENAME", normpath(src), normpath(dst))
        except AgentError as e:
            if e.errno == _EXDEV:
                raise AgentError(_EXDEV, "cross-device: dischi diversi")
            raise

    def delete_tree(self, path: str, progress: Optional[Callable[[int, int], None]] = None
                    ) -> dict:
        """Eliminazione ricorsiva fatta dalla console. Restituisce
        {files, dirs, errors, bytes, details}."""
        res = {"files": 0, "dirs": 0, "errors": 0, "bytes": 0, "details": []}
        for r in self.stream("DELETE", normpath(path)):
            if r[0] == "p" and progress:
                progress(int(r[1]), int(r[2]))
            elif r[0] == "e":
                res["details"].append(f"{r[2]}: {AgentError(int(r[1]), 'errore').args[0]}")
            elif r[0] == "r":
                res.update(files=int(r[1]), dirs=int(r[2]), errors=int(r[3]), bytes=int(r[4]))
        return res

    def move_tree(self, src: str, dst: str,
                  progress: Optional[Callable[[int, int], None]] = None) -> dict:
        """Spostamento tra dischi diversi: la console copia, verifica e poi
        elimina l'originale. {status: ok|copyfail|deletefail, bytes, error}."""
        res: dict = {"status": "?", "bytes": 0, "error": ""}
        for r in self.stream("MOVE", normpath(src), normpath(dst)):
            if r[0] == "p" and progress:
                progress(int(r[1]), int(r[2]))
            elif r[0] == "e":
                res["error"] = f"{r[2]}: {AgentError(int(r[1]), 'errore').args[0]}"
            elif r[0] == "r":
                res["status"] = r[1]
                res["bytes"] = int(r[2]) if len(r) > 2 else 0
        return res


# ------------------------------------------------------------------ rete
def probe_agent(host: str, port: Optional[int] = None, timeout: float = 2.0) -> Optional[str]:
    """Versione dell'agente se risponde, altrimenti None."""
    port = port or AGENT_PORT
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            data = b""
            while b"\n" not in data and len(data) < 256:
                chunk = s.recv(256)
                if not chunk:
                    break
                data += chunk
    except OSError:
        return None
    parts = data.split(b"\n", 1)[0].decode("utf-8", "replace").split("\t")
    if parts[0] == "PS5SPACE":
        return parts[2] if len(parts) > 2 else "?"
    return None


def port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class LoaderUnavailable(FTPError):
    """Nessun caricatore ELF in ascolto (porta chiusa o PS5 irraggiungibile)."""


def send_payload(host: str, port: Optional[int] = None, path: Optional[str] = None,
                 timeout: float = 10.0) -> None:
    """Invia l'ELF al caricatore della PS5 (che lo esegue appena ricevuto)."""
    port = port or ELFLDR_PORT
    path = path or payload_path()
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF":
        raise ValueError("Il file dell'agente non è un ELF valido")
    try:
        s = socket.create_connection((host, port), timeout=min(timeout, 3.0))
    except OSError as e:
        raise LoaderUnavailable(f"Caricatore payload non raggiungibile ({host}:{port}): {e}")
    try:
        with s:
            s.settimeout(timeout)
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            s.settimeout(3)
            try:
                s.recv(64)
            except OSError:
                pass
    except OSError as e:
        raise FTPError(f"Invio dell'agente alla PS5 ({host}:{port}) non riuscito: {e}")


def ensure_agent(host: str, port: Optional[int] = None, loader_port: Optional[int] = None,
                 wait: float = 15.0, send: bool = True) -> dict:
    """Garantisce che l'agente (aggiornato) sia in esecuzione: se non risponde,
    o è una versione vecchia, e il caricatore ELF è aperto, lo invia.
    Restituisce {version, sent, loader, error}."""
    port = port or AGENT_PORT
    loader_port = loader_port or ELFLDR_PORT
    out: dict = {"version": probe_agent(host, port), "sent": False, "loader": None, "error": None}
    if out["version"] == AGENT_VERSION or not send:
        return out
    if not os.path.exists(payload_path()):
        out["error"] = "File dell'agente mancante nell'app"
        return out
    # niente connessione "di prova" al caricatore: alcuni caricatori proverebbero
    # a eseguire anche un invio vuoto. Si tenta direttamente l'invio.
    try:
        send_payload(host, loader_port)
    except LoaderUnavailable:
        out["loader"] = False
        return out          # resta l'eventuale agente vecchio (va bene comunque)
    except FTPError as e:
        out["loader"] = True
        out["error"] = str(e)
        return out
    out["loader"] = True
    out["sent"] = True
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(0.6)
        v = probe_agent(host, port, timeout=1.5)
        if v == AGENT_VERSION or (v and not out["version"]):
            out["version"] = v
            return out
    out["error"] = ("Agente inviato, ma non risponde: forse il caricatore sulla porta "
                    f"{loader_port} non è quello dei payload PS5.")
    return out


def test_agent(host: str, port: Optional[int] = None) -> dict:
    """Test di compatibilità tramite l'agente (stessa forma di test_connection)."""
    port = port or AGENT_PORT
    report: list[str] = []
    res: dict = {"ok": False, "host": host, "port": port, "checks": [], "agent": True}

    def check(name: str, ok: bool, detail: str = ""):
        res["checks"].append({"name": name, "ok": ok, "detail": detail})
        report.append(f"[{'OK' if ok else '!!'}] {name}: {detail}")

    t0 = time.time()
    c = AgentClient(host, port, timeout=10)
    try:
        c.connect()
        info = c.hello()
        check("Agente", True, f"{c.welcome}, firmware {info.get('FW', '?')}")
        if "KP" in info:
            check("Uscita sicura dell'agente", info["KP"] == "ok",
                  "pipe kernel rilasciata" if info["KP"] == "ok" else
                  "pipe kernel NON rilasciata: riavvia la PS5 prima di inviare di nuovo l'agente")
        if "PN" in info:
            check("Nome del processo", info["PN"] not in ("", "?"),
                  f"{info['PN']} (così lo vedi in PS5Upload e nei gestori di payload)")
        for p in ("/", "/user/app", "/user/data", "/data", "/mnt"):
            try:
                check(f"Lettura {p}", True, f"{len(c.list_dir(p))} voci")
            except FTPError as e:
                check(f"Lettura {p}", False, str(e))
        mounts = c.df()
        res["mounts"] = mounts
        main = [m for m in mounts if m["mount"] == "/user" or m["mount"].startswith(("/mnt/ext", "/mnt/usb"))]
        gb = 1024 ** 3
        check("Spazio libero", bool(main),
              "; ".join(f"{m['mount']}: liberi {m['free'] / gb:.1f} GB su {m['total'] / gb:.1f} GB"
                        for m in main) or f"{len(mounts)} mount, nessun disco riconosciuto")
        t1 = time.time()
        n = sum(1 for _ in c.scan("/user/app", []))
        check("Scansione veloce", True, f"/user/app: {n} voci in {int((time.time() - t1) * 1000)} ms")
        res["ok"] = True
    except FTPError as e:
        res["error"] = str(e)
        check("Errore", False, str(e))
    finally:
        c.close()
        res["elapsed_ms"] = int((time.time() - t0) * 1000)
        res["report"] = f"PS5 Space Explorer — test agente {host}:{port}\n" + "\n".join(report)
    return res


def is_agent_port(port: int) -> bool:
    return int(port) == AGENT_PORT


def make_client(host: str, port: int, timeout: float = 20.0):
    """Client giusto per la porta: agente (9314) oppure FTP."""
    if is_agent_port(port):
        return AgentClient(host, port, timeout=timeout)
    from .ftpclient import PS5FTP
    return PS5FTP(host, port, timeout=timeout)


def basename(p: str) -> str:
    return posixpath.basename(p)


def discover_all(timeout: float = 0.6) -> list[dict]:
    """Cerca la PS5 nella rete locale: agente (9314), caricatore payload (9021)
    e server FTP (1337, 2121). Un risultato per console, col modo migliore."""
    import concurrent.futures
    import ipaddress
    from .ftpclient import local_ipv4s, probe

    hosts: list[str] = []
    for ip in local_ipv4s():
        net = ipaddress.ip_network(ip + "/24", strict=False)
        hosts += [str(h) for h in net.hosts() if str(h) != ip]
    if not hosts:
        return []

    def check(h: str) -> Optional[dict]:
        if not port_open(h, AGENT_PORT, timeout) and not port_open(h, ELFLDR_PORT, timeout):
            ftp = None
            for p in (1337, 2121):
                b = probe(h, p, timeout)
                if b:
                    ftp = (p, b)
                    break
            if not ftp:
                return None
            return {"host": h, "port": ftp[0], "kind": "ftp", "likely_ps5": True,
                    "banner": "Server FTP: " + ftp[1].splitlines()[-1][:80]}
        v = probe_agent(h, AGENT_PORT, timeout=1.5)
        if v:
            return {"host": h, "port": AGENT_PORT, "kind": "agent", "likely_ps5": True,
                    "banner": f"Agente PS5 Space Explorer {v} attivo"}
        return {"host": h, "port": AGENT_PORT, "kind": "loader", "likely_ps5": True,
                "banner": "Caricatore payload attivo: l'agente verrà inviato in automatico"}

    found: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(96) as ex:
        for r in ex.map(check, hosts):
            if r:
                found.append(r)
    order = {"agent": 0, "loader": 1, "ftp": 2}
    found.sort(key=lambda x: (order[x["kind"]], x["host"]))
    return found
