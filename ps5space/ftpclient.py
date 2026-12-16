"""Client FTP robusto per i server homebrew della PS5.

Server presi in considerazione (comportamento verificato sul codice sorgente):

* ``ftpsrv`` originale (ps5-payload-dev, porta 2121):
  MLSD ignora il path (elenca la cartella corrente), DELE/RMD rispondono
  ``226``, solo PASV, USER -> 230 senza PASS, nessuna info sullo spazio libero.
* fork ``drakmor/ftpsrv`` 1.16-ng, usato dal **plugin FTP di onionHEN**
  (porta 1337) e da altri loader: risposte 250 standard, MLSD con
  ``unique``/``unix.*``, link simbolici visibili (``OS.unix=slink:<dest>``),
  AVBL/XQUOTA (spazio libero), cartella virtuale ``/proc``, e soprattutto
  **RNTO tra dischi diversi avvia una copia in background** e risponde
  subito ``250 Move started in background``.
* server senza MLSD (etaHEN e altri): si ripiega su LIST.

Regole che seguiamo per essere compatibili con tutti:

* sempre ``CWD <path>`` + MLSD/LIST *senza argomenti*;
* ogni risposta 2xx è un successo (``ftplib.delete`` accetterebbe solo 250/200);
* PASV IPv4 con l'IP della connessione di controllo;
* nomi non UTF-8 preservati con ``surrogateescape``;
* le operazioni che modificano NON vengono ripetute alla cieca dopo una
  disconnessione (potrebbero essere già avvenute): chi le chiama verifica.
"""

from __future__ import annotations

import concurrent.futures
import ftplib
import io
import ipaddress
import posixpath
import socket
import time
from typing import Callable, Iterable, Optional

from .listing import Entry, looks_like_mlsd, parse_listing

DEFAULT_TIMEOUT = 20.0
COMMON_PORTS = [1337, 2121, 21, 2122, 1338]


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
        # Lettura tollerante ai byte non UTF-8.
        self.file = self.sock.makefile("r", encoding=self.encoding,
                                       errors="surrogateescape")
        return welcome

    def putline(self, line):  # type: ignore[override]
        if "\r" in line or "\n" in line:
            raise ValueError("an illegal newline character should not be contained")
        line = line + ftplib.CRLF
        self.sock.sendall(line.encode(self.encoding, errors="surrogateescape"))

    def retrlines_raw(self, cmd: str) -> list[str]:
        # Nessun "TYPE A": un round-trip in meno per cartella; i server PS5
        # ignorano il tipo per LIST/MLSD.
        with self.transfercmd(cmd) as conn:
            data = bytearray()
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
        self.voidresp()
        text = bytes(data).decode(self.encoding, errors="surrogateescape")
        return [ln.rstrip("\r") for ln in text.split("\n") if ln.strip("\r")]


def _msg(e: BaseException) -> str:
    s = str(e).strip()
    if isinstance(e, socket.timeout) or "timed out" in s:
        return "tempo scaduto (la PS5 non risponde)"
    if isinstance(e, ConnectionRefusedError):
        return "connessione rifiutata (porta chiusa: il payload FTP è avviato? porta giusta?)"
    if isinstance(e, OSError) and getattr(e, "errno", None) in (113, 10065, 65):
        return "host non raggiungibile (IP sbagliato o PS5 non in rete)"
    return s or e.__class__.__name__


def is_ok(resp: str) -> bool:
    return bool(resp) and resp[:1] == "2"


def _is_not_found(msg: str) -> bool:
    m = msg.lower()
    return "no such" in m or "not found" in m or "not exist" in m or "non esiste" in m


class PS5FTP:
    """Connessione FTP singola (non thread-safe: una per thread)."""

    def __init__(self, host: str, port: int, timeout: float = DEFAULT_TIMEOUT,
                 user: str = "anonymous", password: str = "anonymous@"):
        self.host = host.strip()
        self.port = int(port)
        self.timeout = timeout
        self.user = user or "anonymous"
        self.password = password or "anonymous@"
        self._ftp: Optional[_FTP] = None
        self.welcome = ""
        self.features: set[str] = set()
        self.feat_raw: list[str] = []
        self.mlsd_ok: Optional[bool] = None
        self.list_mode_used: Optional[str] = None

    # ----------------------------------------------------------- connessione
    def connect(self, timeout: Optional[float] = None) -> "PS5FTP":
        self.close()
        ftp = _FTP()
        try:
            self.welcome = ftp.connect(self.host, self.port,
                                       timeout=timeout or self.timeout)
            ftp.set_pasv(True)
            ftp.login(self.user, self.password)
        except (OSError, EOFError, ftplib.Error) as e:
            try:
                ftp.close()
            except Exception:
                pass
            raise ConnectionLost(f"Impossibile connettersi a {self.host}:{self.port}: {_msg(e)}")
        if timeout and timeout != self.timeout and ftp.sock:
            ftp.sock.settimeout(self.timeout)
        self._ftp = ftp
        if not self.features:
            self._probe_features()
        return self

    def _probe_features(self) -> None:
        try:
            resp = self._ftp.sendcmd("FEAT")  # type: ignore[union-attr]
            lines = resp.splitlines()[1:-1]
            self.feat_raw = [l.strip() for l in lines if l.strip()]
            for ln in self.feat_raw:
                tok = ln.split(" ")[0].upper()
                if tok == "SITE" and len(ln.split(" ")) > 1:
                    tok = ln.split(" ")[1].upper()
                self.features.add(tok)
        except (ftplib.Error, OSError, EOFError):
            pass
        if self.features and "MLSD" not in self.features and "MLST" not in self.features:
            self.mlsd_ok = False

    def close(self) -> None:
        if self._ftp is not None:
            try:
                self._ftp.sock.settimeout(3)  # type: ignore[union-attr]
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
        """Esegue fn(ftp). Se la connessione cade: riconnette e (se retry)
        riprova una volta; altrimenti solleva ConnectionLost."""
        try:
            return fn(self.ftp)
        except ftplib.error_perm as e:
            raise FTPError(_msg(e), code=str(e)[:3])
        except ftplib.error_temp as e:
            msg = _msg(e)
            if "background" in msg.lower():
                msg = ("La PS5 sta già eseguendo un'operazione in background "
                       "(copia/spostamento/eliminazione): riprova quando è finita. " + msg)
            raise FTPError(msg, code=str(e)[:3])
        except ftplib.error_reply as e:
            raise FTPError(f"Risposta inattesa dal server: {_msg(e)}", code=str(e)[:3])
        except (OSError, EOFError, ftplib.error_proto) as e:
            self.close()
            if not retry:
                raise ConnectionLost(f"Connessione persa: {_msg(e)}")
            self.connect()
            return self._run(fn, retry=False)

    def _cmd_ok(self, cmd: str, retry: bool = False) -> str:
        def f(ftp: _FTP):
            resp = ftp.sendcmd(cmd)
            if not is_ok(resp):
                raise ftplib.error_reply(resp)
            return resp
        return self._run(f, retry=retry)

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
                    self.mlsd_ok = False
                    return parse_listing(lines, "list")
            lines = ftp.retrlines_raw("LIST")
            self.list_mode_used = "LIST"
            return parse_listing(lines, "list")

        return self._run(do)

    def stat(self, path: str) -> Optional[Entry]:
        """Verifica dal vivo: elenca la cartella padre e cerca l'elemento.
        None = non esiste. Solleva FTPError se la verifica è impossibile
        (es. permessi): non bisogna mai concludere "non esiste" per errore."""
        return self.stat_many([path])[normpath(path)]

    def stat_many(self, paths: Iterable[str]) -> dict[str, Optional[Entry]]:
        out: dict[str, Optional[Entry]] = {}
        by_parent: dict[str, list[str]] = {}
        for p in paths:
            p = normpath(p)
            if p == "/":
                out[p] = Entry(name="/", is_dir=True)
                continue
            by_parent.setdefault(posixpath.dirname(p) or "/", []).append(p)
        for parent, items in by_parent.items():
            try:
                entries = {e.name: e for e in self.list_dir(parent)}
            except ConnectionLost:
                raise
            except FTPError as e:
                if _is_not_found(str(e)):
                    for p in items:
                        out[p] = None
                    continue
                raise FTPError(f"Impossibile verificare {parent}: {e}", e.code)
            for p in items:
                out[p] = entries.get(posixpath.basename(p))
        return out

    def walk(self, path: str, on_error: Optional[Callable[[str, str], None]] = None,
             should_stop: Optional[Callable[[], bool]] = None):
        """Visita ricorsiva dal vivo (i link simbolici NON vengono seguiti).
        Restituisce (files, dirs): files = [(path, size)] (link inclusi, da
        cancellare come file), dirs = [path] in post-order (figli prima)."""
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

    # ----------------------------------------------------------- lettura piccoli file
    def read_small(self, path: str, limit: int = 256 * 1024) -> Optional[bytes]:
        buf = io.BytesIO()

        class _Enough(Exception):
            pass

        def cb(chunk: bytes):
            buf.write(chunk)
            if buf.tell() > limit:
                raise _Enough()

        def do(ftp: _FTP):
            try:
                ftp.retrbinary("RETR " + normpath(path), cb)
            except _Enough:
                # chiudiamo la connessione: lo stato del canale dati è incerto
                self.close()
            return buf.getvalue()[:limit]
        try:
            return self._run(do)
        except FTPError:
            return None

    # ----------------------------------------------------------- spazio su disco
    def disk_info(self, path: str) -> Optional[dict]:
        """Spazio del disco che contiene ``path`` (solo server che lo supportano:
        XQUOTA/AVBL del fork drakmor/onionHEN). None se non disponibile."""
        info: dict = {}
        if "XQUOTA" in self.features:
            try:
                resp = self._run(lambda f: f.sendcmd("XQUOTA " + normpath(path)))
                for ln in resp.splitlines():
                    ln = ln.strip()
                    if ln.lower().startswith("disk usage:"):
                        info["used"] = int(ln.split(":", 1)[1])
                    elif ln.lower().startswith("disk limit:"):
                        info["total"] = int(ln.split(":", 1)[1])
            except (FTPError, ValueError):
                info = {}
        if "AVBL" in self.features or not self.features:
            try:
                resp = self._run(lambda f: f.sendcmd("AVBL " + normpath(path)))
                if resp[:3] == "213":
                    info["free"] = int(resp[3:].strip().split()[0])
            except (FTPError, ValueError, IndexError):
                pass
        return info or None

    # ----------------------------------------------------------- operazioni
    def delete_file(self, path: str) -> str:
        return self._cmd_ok("DELE " + normpath(path))

    def remove_dir(self, path: str) -> str:
        return self._cmd_ok("RMD " + normpath(path))

    def make_dir(self, path: str) -> str:
        return self._cmd_ok("MKD " + normpath(path))

    def rename(self, src: str, dst: str) -> str:
        """RNFR/RNTO. Restituisce la risposta del server: se contiene
        "background" il server sta spostando i dati in background
        (tra dischi diversi) e l'operazione NON è ancora finita."""
        src, dst = normpath(src), normpath(dst)

        def do(ftp: _FTP):
            resp = ftp.sendcmd("RNFR " + src)
            if resp[:1] != "3":
                raise ftplib.error_reply(resp)
            resp = ftp.sendcmd("RNTO " + dst)
            if not is_ok(resp):
                raise ftplib.error_reply(resp)
            return resp
        return self._run(do, retry=False)

    def size(self, path: str) -> Optional[int]:
        def do(ftp: _FTP):
            ftp.sendcmd("TYPE I")
            resp = ftp.sendcmd("SIZE " + normpath(path))
            if resp[:3] == "213":
                return int(resp[3:].strip())
            return None
        try:
            return self._run(do)
        except (FTPError, ValueError):
            return None

    def noop(self) -> None:
        self._cmd_ok("NOOP", retry=True)


def normpath(path: str) -> str:
    if not path:
        return "/"
    p = posixpath.normpath("/" + str(path).replace("\\", "/").lstrip("/"))
    if p.startswith("//"):
        p = "/" + p.lstrip("/")
    return p


def join(parent: str, name: str) -> str:
    if parent == "/":
        return "/" + name
    return parent + "/" + name


# ======================================================================
# Diagnostica, ricerca porta e ricerca della PS5 in rete
# ======================================================================

def probe(host: str, port: int, timeout: float = 3.0) -> Optional[str]:
    """Verifica rapida: c'è un server FTP? Restituisce il saluto 220 o None."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            data = b""
            t0 = time.time()
            while b"\n" not in data and time.time() - t0 < timeout:
                chunk = s.recv(1024)
                if not chunk:
                    break
                data += chunk
            text = data.decode("utf-8", "replace")
            if text.startswith("220"):
                return text.strip()
    except OSError:
        return None
    return None


def find_port(host: str, preferred: Optional[int] = None, timeout: float = 3.0) -> Optional[int]:
    ports = ([int(preferred)] if preferred else []) + [p for p in COMMON_PORTS if p != preferred]
    with concurrent.futures.ThreadPoolExecutor(len(ports)) as ex:
        results = dict(zip(ports, ex.map(lambda p: probe(host, p, timeout), ports)))
    for p in ports:
        if results.get(p):
            return p
    return None


def local_ipv4s() -> list[str]:
    ips: set[str] = set()
    for target in ("10.255.255.255", "192.168.255.255", "172.31.255.255"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 1))  # UDP: nessun pacchetto inviato
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except OSError:
        pass
    out = []
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
            if a.is_private and not a.is_loopback and not a.is_link_local:
                out.append(ip)
        except ValueError:
            pass
    return sorted(out)


def discover(ports: Iterable[int] = (1337, 2121), timeout: float = 0.6) -> list[dict]:
    """Cerca server FTP nella rete locale (/24 di ogni scheda di rete del PC)."""
    targets: list[tuple[str, int]] = []
    for ip in local_ipv4s():
        net = ipaddress.ip_network(ip + "/24", strict=False)
        for h in net.hosts():
            if str(h) != ip:
                for p in ports:
                    targets.append((str(h), p))
    found: list[dict] = []
    if not targets:
        return found
    with concurrent.futures.ThreadPoolExecutor(96) as ex:
        futs = {ex.submit(probe, h, p, timeout): (h, p) for h, p in targets}
        for f in concurrent.futures.as_completed(futs):
            banner = f.result()
            if banner:
                h, p = futs[f]
                found.append({"host": h, "port": p, "banner": banner.splitlines()[-1][:120],
                              "likely_ps5": _looks_ps5(banner, p)})
    found.sort(key=lambda x: (not x["likely_ps5"], x["host"], x["port"]))
    return found


def _looks_ps5(banner: str, port: int) -> bool:
    b = banner.lower()
    return any(k in b for k in ("ftpsrv", "ps5", "prospero", "etahen", "onion")) or port in (1337, 2121)


def test_connection(host: str, port: int, timeout: float = 8.0) -> dict:
    """Test di compatibilità completo. Restituisce anche un report testuale
    da copiare in caso di problemi."""
    report: list[str] = []
    res: dict = {"ok": False, "host": host, "port": port, "checks": []}

    def check(name: str, ok: bool, detail: str = ""):
        res["checks"].append({"name": name, "ok": ok, "detail": detail})
        report.append(f"[{'OK' if ok else '!!'}] {name}: {detail}")

    t0 = time.time()
    c = PS5FTP(host, port, timeout=timeout)
    try:
        try:
            c.connect()
        except FTPError as e:
            alt = find_port(host, None, 2.0)
            res["error"] = str(e)
            if alt and alt != int(port):
                res["suggested_port"] = alt
                res["error"] += f" — ma sulla porta {alt} risponde un server FTP: usa quella."
            check("Connessione", False, res["error"])
            return res
        res["welcome"] = c.welcome
        check("Connessione", True, f"{int((time.time() - t0) * 1000)} ms — "
              f"{c.welcome.splitlines()[0] if c.welcome else ''}")
        res["features"] = sorted(c.features)
        check("FEAT", True, ", ".join(sorted(c.features)) or "(nessuna: server minimale)")
        t1 = time.time()
        entries = c.list_dir("/")
        res["listing_mode"] = c.list_mode_used
        res["root_entries"] = sorted(e.name for e in entries)
        check("Elenco di /", bool(entries),
              f"{c.list_mode_used}, {len(entries)} voci in {int((time.time() - t1) * 1000)} ms: "
              + " ".join(res["root_entries"]))
        for p in ("/user/app", "/data", "/user/data", "/data/homebrew", "/mnt"):
            try:
                n = len(c.list_dir(p))
                check(f"Lettura {p}", True, f"{n} voci")
            except FTPError as e:
                check(f"Lettura {p}", False, str(e))
        try:
            apps = [e.name for e in c.list_dir("/user/app") if e.is_dir]
            links = 0
            for a in apps[:40]:
                names = {e.name for e in c.list_dir("/user/app/" + a)}
                links += "mount.lnk" in names
            res["games"] = len(apps)
            check("Giochi in /user/app", True, f"{len(apps)} (di cui {links} montati da ShadowMount, sui primi 40)")
        except FTPError as e:
            check("Giochi in /user/app", False, str(e))
        di = c.disk_info("/user")
        res["disk"] = di
        def _gb(v):
            return f"{v / 1024 ** 3:.1f} GB" if isinstance(v, (int, float)) else "?"
        check("Spazio libero", bool(di),
              f"liberi {_gb(di.get('free'))} su {_gb(di.get('total'))}" if di
              else "non fornito da questo server (normale con ftpsrv originale)")
        # connessioni parallele
        extra = []
        try:
            for _ in range(3):
                extra.append(PS5FTP(host, port, timeout=5).connect(timeout=5))
            check("Connessioni parallele", True, f"{len(extra) + 1} accettate")
        except FTPError as e:
            check("Connessioni parallele", len(extra) > 0, f"solo {len(extra) + 1}: {e}")
        finally:
            for x in extra:
                x.close()
        res["ok"] = True
        return res
    except FTPError as e:
        res["error"] = str(e)
        check("Errore", False, str(e))
        return res
    finally:
        c.close()
        res["elapsed_ms"] = int((time.time() - t0) * 1000)
        res["report"] = f"PS5 Space Explorer — test {host}:{port}\n" + "\n".join(report)
