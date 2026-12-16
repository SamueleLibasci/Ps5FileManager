"""Client FTP robusto per i server homebrew della PS5.

Differenze rispetto all'uso "ingenuo" di ``ftplib`` che qui gestiamo:

* ``ftpsrv`` risponde ``226`` a DELE (``ftplib.FTP.delete`` accetta solo
  250/200 e solleverebbe un errore): usiamo ``sendcmd`` e accettiamo ogni 2xx.
* MLSD ignora il path: facciamo sempre ``CWD <path>`` e poi MLSD/LIST senza
  argomenti (funziona su tutti i server).
* Solo modalità passiva IPv4 (PASV); l'indirizzo annunciato dal server viene
  ignorato e si usa quello della connessione di controllo (``ftplib`` lo fa
  già di default), utile quando il server annuncia 0.0.0.0 o un IP interno.
* USER restituisce subito 230 (nessun PASS): ``ftplib.login`` lo gestisce.
* Nomi file non UTF-8: decodifica con ``surrogateescape`` così da poter
  rimandare al server esattamente gli stessi byte.
"""

from __future__ import annotations

import ftplib
import posixpath
import socket
import threading
from typing import Callable, Iterable, Optional

from .listing import Entry, looks_like_mlsd, parse_listing

DEFAULT_TIMEOUT = 20.0


class FTPError(Exception):
    """Errore FTP con messaggio leggibile."""

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.code = code


class ConnectionLost(FTPError):
    pass


class _FTP(ftplib.FTP):
    encoding = "utf-8"

    def connect(self, *a, **kw):  # type: ignore[override]
        welcome = super().connect(*a, **kw)
        # Rimpiazza il file di lettura con uno tollerante ai byte non UTF-8.
        self.file = self.sock.makefile("r", encoding=self.encoding,
                                       errors="surrogateescape")
        return welcome

    def putline(self, line):  # type: ignore[override]
        if "\r" in line or "\n" in line:
            raise ValueError("an illegal newline character should not be contained")
        line = line + ftplib.CRLF
        self.sock.sendall(line.encode(self.encoding, errors="surrogateescape"))

    def retrlines_raw(self, cmd: str) -> list[str]:
        # Nessun "TYPE A" qui: un round-trip in meno per cartella; i server PS5
        # ignorano il tipo per LIST/MLSD.
        lines: list[str] = []
        with self.transfercmd(cmd) as conn:
            data = bytearray()
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
        resp = self.voidresp()
        text = bytes(data).decode(self.encoding, errors="surrogateescape")
        for ln in text.split("\n"):
            ln = ln.rstrip("\r")
            if ln:
                lines.append(ln)
        self.last_transfer_resp = resp
        return lines


def _msg(e: BaseException) -> str:
    s = str(e).strip()
    return s or e.__class__.__name__


def is_ok(resp: str) -> bool:
    return bool(resp) and resp[:1] == "2"


class PS5FTP:
    """Connessione FTP singola (non thread-safe: una per thread)."""

    def __init__(self, host: str, port: int, timeout: float = DEFAULT_TIMEOUT,
                 user: str = "anonymous", password: str = "anonymous@"):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.user = user or "anonymous"
        self.password = password or "anonymous@"
        self._ftp: Optional[_FTP] = None
        self.welcome = ""
        self.features: set[str] = set()
        # None = non ancora noto, True/False dopo il primo tentativo
        self.mlsd_ok: Optional[bool] = None
        self.list_mode_used: Optional[str] = None

    # ----------------------------------------------------------- connessione
    def connect(self) -> "PS5FTP":
        self.close()
        ftp = _FTP()
        try:
            self.welcome = ftp.connect(self.host, self.port, timeout=self.timeout)
            ftp.set_pasv(True)
            ftp.login(self.user, self.password)
        except (OSError, EOFError, ftplib.Error) as e:
            try:
                ftp.close()
            except Exception:
                pass
            raise ConnectionLost(f"Impossibile connettersi a {self.host}:{self.port} — {_msg(e)}")
        self._ftp = ftp
        if not self.features:
            self._probe_features()
        return self

    def _probe_features(self) -> None:
        try:
            resp = self._ftp.sendcmd("FEAT")  # type: ignore[union-attr]
            for ln in resp.splitlines()[1:-1]:
                tok = ln.strip().split(" ")[0].upper()
                if tok:
                    self.features.add(tok)
        except (ftplib.Error, OSError, EOFError):
            pass
        if self.features and "MLSD" not in self.features and "MLST" not in self.features:
            self.mlsd_ok = False

    def close(self) -> None:
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except Exception:
                try:
                    self._ftp.close()
                except Exception:
                    pass
        self._ftp = None

    def __enter__(self):
        if self._ftp is None:
            self.connect()
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def ftp(self) -> _FTP:
        if self._ftp is None:
            self.connect()
        return self._ftp  # type: ignore[return-value]

    def _run(self, fn: Callable, retry: bool = True):
        """Esegue fn(ftp); in caso di connessione persa riconnette e riprova una volta."""
        try:
            return fn(self.ftp)
        except ftplib.error_perm as e:
            raise FTPError(_msg(e), code=str(e)[:3])
        except ftplib.error_temp as e:
            raise FTPError(_msg(e), code=str(e)[:3])
        except ftplib.error_reply as e:
            raise FTPError(f"Risposta inattesa dal server: {_msg(e)}", code=str(e)[:3])
        except (OSError, EOFError, ftplib.error_proto) as e:
            self.close()
            if not retry:
                raise ConnectionLost(f"Connessione persa: {_msg(e)}")
            try:
                self.connect()
            except ConnectionLost:
                raise
            return self._run(fn, retry=False)

    def _cmd_ok(self, cmd: str) -> str:
        def f(ftp: _FTP):
            resp = ftp.sendcmd(cmd)
            if not is_ok(resp):
                raise ftplib.error_reply(resp)
            return resp
        return self._run(f)

    # ----------------------------------------------------------- listing
    def list_dir(self, path: str) -> list[Entry]:
        """Elenca il contenuto di ``path`` (assoluto). Solleva FTPError se non leggibile."""
        path = normpath(path)

        def do(ftp: _FTP):
            ftp.voidcmd("CWD " + path)
            if self.mlsd_ok is not False:
                try:
                    lines = ftp.retrlines_raw("MLSD")
                except ftplib.error_perm as e:
                    code = str(e)[:3]
                    if code in ("500", "501", "502", "504"):
                        self.mlsd_ok = False
                    else:
                        raise
                else:
                    if not lines or any(looks_like_mlsd(l) for l in lines[:5]):
                        self.mlsd_ok = True
                        self.list_mode_used = "MLSD"
                        return parse_listing(lines, "mlsd")
                    # Il server ha risposto a MLSD con un formato non MLSD.
                    self.mlsd_ok = False
                    return parse_listing(lines, "list")
            lines = ftp.retrlines_raw("LIST")
            self.list_mode_used = "LIST"
            return parse_listing(lines, "list")

        return self._run(do)

    def stat(self, path: str) -> Optional[Entry]:
        """Verifica dal vivo: elenca la cartella padre e cerca l'elemento.

        Restituisce None se non esiste. Per la radice restituisce una dir.
        """
        path = normpath(path)
        if path == "/":
            return Entry(name="/", is_dir=True)
        parent, name = posixpath.split(path)
        try:
            entries = self.list_dir(parent)
        except ConnectionLost:
            raise
        except FTPError:
            return None
        for e in entries:
            if e.name == name:
                return e
        return None

    def walk(self, path: str, on_error: Optional[Callable[[str, str], None]] = None,
             should_stop: Optional[Callable[[], bool]] = None):
        """Visita ricorsiva dal vivo. Restituisce (files, dirs) dove
        files = [(path, size)], dirs = [path] in ordine post-order (figli prima)."""
        files: list[tuple[str, int]] = []
        dirs_post: list[str] = []
        stack: list[tuple[str, bool]] = [(normpath(path), False)]
        while stack:
            if should_stop and should_stop():
                break
            p, visited = stack.pop()
            if visited:
                dirs_post.append(p)
                continue
            try:
                entries = self.list_dir(p)
            except ConnectionLost:
                raise
            except FTPError as e:
                if on_error:
                    on_error(p, str(e))
                dirs_post.append(p)
                continue
            stack.append((p, True))
            for e in entries:
                cp = join(p, e.name)
                if e.is_dir:
                    stack.append((cp, False))
                else:
                    files.append((cp, e.size))
        return files, dirs_post

    # ----------------------------------------------------------- operazioni
    def delete_file(self, path: str) -> str:
        return self._cmd_ok("DELE " + normpath(path))

    def remove_dir(self, path: str) -> str:
        return self._cmd_ok("RMD " + normpath(path))

    def make_dir(self, path: str) -> str:
        return self._cmd_ok("MKD " + normpath(path))

    def rename(self, src: str, dst: str) -> str:
        src, dst = normpath(src), normpath(dst)

        def do(ftp: _FTP):
            resp = ftp.sendcmd("RNFR " + src)
            if resp[:1] != "3":
                raise ftplib.error_reply(resp)
            resp = ftp.sendcmd("RNTO " + dst)
            if not is_ok(resp):
                raise ftplib.error_reply(resp)
            return resp
        return self._run(do)

    def size(self, path: str) -> Optional[int]:
        def do(ftp: _FTP):
            ftp.sendcmd("TYPE I")
            resp = ftp.sendcmd("SIZE " + normpath(path))
            if resp[:3] == "213":
                return int(resp[3:].strip())
            return None
        try:
            return self._run(do)
        except FTPError:
            return None

    def noop(self) -> None:
        self._cmd_ok("NOOP")


def normpath(path: str) -> str:
    if not path:
        return "/"
    p = posixpath.normpath("/" + path.lstrip("/"))
    if p.startswith("//"):
        p = "/" + p.lstrip("/")
    return p


def join(parent: str, name: str) -> str:
    if parent == "/":
        return "/" + name
    return parent + "/" + name


def test_connection(host: str, port: int, timeout: float = 8.0) -> dict:
    """Test di compatibilità: connessione, FEAT, listing di / ."""
    import time as _t
    t0 = _t.time()
    c = PS5FTP(host, port, timeout=timeout)
    try:
        c.connect()
        entries = c.list_dir("/")
        return {
            "ok": True,
            "welcome": c.welcome,
            "features": sorted(c.features),
            "listing_mode": c.list_mode_used,
            "root_entries": sorted(e.name for e in entries),
            "elapsed_ms": int((_t.time() - t0) * 1000),
        }
    except FTPError as e:
        return {"ok": False, "error": str(e)}
    finally:
        c.close()
