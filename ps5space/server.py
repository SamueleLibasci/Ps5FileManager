"""Server HTTP locale (solo 127.0.0.1) che serve la UI e le API JSON.

Sicurezza: ogni chiamata /api richiede l'header ``X-Token`` col token
generato all'avvio e inserito nella pagina. Un sito esterno aperto nel
browser non può leggerlo (same-origin policy) e quindi non può ordinare
cancellazioni alla PS5. L'header Host viene validato contro il DNS rebinding.
"""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from . import __version__
from .config import APP_NAME, Config, cache_path
from . import agent as agentmod
from .ftpclient import discover, find_port, probe, test_connection
from .session import Session

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class App:
    def __init__(self, cfg: Config, auto_scan: bool = True):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(24)
        self.on_quit = None
        self.session: Optional[Session] = None
        self.lock = threading.Lock()
        self.auto_scan = auto_scan
        agentmod.AUTO_SEND = bool(cfg["auto_agent"])
        last = cfg.get_profile(cfg["last_profile"])
        if last:
            # All'apertura: mostra subito la cache e avvia la riscansione in background.
            self.session = Session(cfg, last, auto_scan=auto_scan)

    def connect(self, name: str, host: str, port: int) -> dict:
        """Verifica che la PS5 risponda (provando anche le porte comuni) prima
        di aprire la sessione. Se non risponde ma ci sono dati salvati, li mostra."""
        note = None
        reachable = True
        port = int(port or 0)
        ag = None
        if self.cfg["auto_agent"] or agentmod.is_agent_port(port):
            ag = agentmod.ensure_agent(host, send=bool(self.cfg["auto_agent"]))
        if ag and ag["version"]:
            port = agentmod.AGENT_PORT
            note = (f"Agente PS5 Space Explorer {ag['version']} "
                    f"{'inviato alla PS5 e ' if ag['sent'] else ''}attivo: niente server FTP necessario.")
        else:
            if agentmod.is_agent_port(port) or not port:
                port = int(self.cfg["default_port"])
            if ag and ag.get("error"):
                note = ag["error"] + " Provo con il server FTP."
        if not agentmod.is_agent_port(port) and probe(host, port, 4.0) is None:
            alt = find_port(host, None, 3.0)
            if alt:
                note = ((note + " ") if note else "") + (
                    f"Sulla porta {port} non risponde nessun server FTP, ma sulla porta "
                    f"{alt} sì: uso la porta {alt}.")
                port = alt
            else:
                reachable = False
        with self.lock:
            prev = self.cfg.get_profile(name) if name else None
            if not reachable:
                if not os.path.exists(cache_path(host, port)):
                    raise ValueError(
                        f"La PS5 ({host}) non risponde: né l'agente (porta 9314), né il "
                        f"caricatore di payload (porta 9021), né un server FTP (1337, 2121, 21). "
                        f"Controlla che: 1) il jailbreak sia attivo (Relapse + onionHEN/etaHEN: "
                        f"il caricatore sulla porta 9021 parte con loro); 2) l'IP sia giusto "
                        f"(PS5: Impostazioni → Rete → Stato connessione); 3) PC e PS5 siano "
                        f"sulla stessa rete.")
                note = "La PS5 non risponde: mostro gli ultimi dati salvati (senza scansione)."
            prof = self.cfg.upsert_profile(name or (prev or {}).get("name", ""), host, port)
            if self.session:
                self.session.close()
            self.session = Session(self.cfg, prof, auto_scan=self.auto_scan and reachable)
            return {"note": note, "port": port, "reachable": reachable}

    def state(self) -> dict:
        s = self.session
        return {
            "app": APP_NAME,
            "version": __version__,
            "profiles": self.cfg["profiles"],
            "active": s.profile if s else None,
            "session": s.status() if s else None,
            "settings": {k: self.cfg[k] for k in
                         ("scan_workers", "timeout", "exclude", "residue_roots", "aliases",
                          "default_port", "auto_agent")},
        }


def make_handler(app: App, port_ref: dict):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PS5SpaceExplorer"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # silenzioso
            pass

        # ------------------------------------------------------- helpers
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            p = port_ref.get("port")
            return host in (f"127.0.0.1:{p}", f"localhost:{p}", "127.0.0.1", "localhost")

        def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict] = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8", "surrogateescape")
            self._send(code, body, "application/json; charset=utf-8")

        def _err(self, msg: str, code: int = 400):
            self._json({"error": msg}, code)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 1_000_000:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8", "surrogateescape"))
            except ValueError:
                return {}

        def _auth(self) -> bool:
            if not self._host_ok():
                self._err("Host non consentito", 403)
                return False
            if not secrets.compare_digest(self.headers.get("X-Token", ""), app.token):
                self._err("Token mancante o non valido", 403)
                return False
            return True

        def _session(self) -> Optional[Session]:
            if app.session is None:
                self._err("Nessuna PS5 collegata", 409)
            return app.session

        # ------------------------------------------------------- GET
        def do_GET(self):
            url = urlparse(self.path)
            if not url.path.startswith("/api/"):
                return self._static(url.path)
            if not self._auth():
                return
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path == "/api/state":
                    return self._json(app.state())
                s = self._session()
                if s is None:
                    return
                if url.path == "/api/list":
                    return self._json(s.listing(q.get("path", "/")))
                if url.path == "/api/residues":
                    return self._json({"residues": s.residues})
                if url.path == "/api/games":
                    return self._json({"games": s.games()})
                if url.path == "/api/job":
                    job = s.ops.job(q.get("id", ""))
                    if not job:
                        return self._err("Job sconosciuto", 404)
                    return self._json(job.to_dict())
                if url.path == "/api/scan_errors":
                    st = s.scanner.status() if s.scanner else None
                    return self._json({"errors": st["recent_errors"] if st else []})
                return self._err("Not found", 404)
            except Exception as e:  # noqa: BLE001
                return self._err(f"Errore interno: {e}", 500)

        # ------------------------------------------------------- POST
        def do_POST(self):
            url = urlparse(self.path)
            if not self._auth():
                return
            b = self._body()
            try:
                if url.path == "/api/quit":
                    # chiesto da una nuova copia dell'app che si sta avviando
                    if app.on_quit:
                        threading.Timer(0.3, app.on_quit).start()
                    return self._json({"ok": True, "version": __version__})
                if url.path == "/api/connect":
                    host = str(b.get("host", "")).strip()
                    try:
                        port = int(b.get("port") or app.cfg["default_port"])
                    except ValueError:
                        return self._err("Porta non valida")
                    if not host:
                        return self._err("Inserisci l'indirizzo IP della PS5")
                    res = app.connect(str(b.get("name", "")), host, port)
                    return self._json(dict(app.state(), connect=res))
                if url.path == "/api/test":
                    host = str(b.get("host", "")).strip()
                    if not host:
                        return self._err("Inserisci l'indirizzo IP della PS5")
                    port = int(b.get("port") or 0)
                    if agentmod.probe_agent(host) or agentmod.is_agent_port(port):
                        return self._json(agentmod.test_agent(host))
                    res = test_connection(host, port or int(app.cfg["default_port"]))
                    if agentmod.port_open(host, agentmod.ELFLDR_PORT):
                        res["checks"].insert(0, {"name": "Caricatore payload (9021)", "ok": True,
                                                 "detail": "attivo: premendo Collega l'app invia "
                                                           "da sola l'agente, senza bisogno dell'FTP"})
                        res["report"] = ("[OK] Caricatore payload (9021): attivo\n" + res.get("report", ""))
                        if not res["ok"]:
                            res["ok"] = True
                            res["error"] = None
                    return self._json(res)
                if url.path == "/api/discover":
                    return self._json({"found": agentmod.discover_all()})
                if url.path == "/api/profile/delete":
                    app.cfg.delete_profile(str(b.get("name", "")))
                    return self._json(app.state())
                if url.path == "/api/settings":
                    for k in ("scan_workers", "timeout"):
                        if k in b:
                            app.cfg[k] = max(1, min(int(b[k]), 60 if k == "timeout" else 16))
                    if "auto_agent" in b:
                        app.cfg["auto_agent"] = bool(b["auto_agent"])
                        agentmod.AUTO_SEND = app.cfg["auto_agent"]
                    for k in ("exclude", "residue_roots"):
                        if k in b and isinstance(b[k], list):
                            app.cfg[k] = [str(x).strip() for x in b[k] if str(x).strip()]
                    app.cfg.save()
                    if app.session:
                        app.session._compute_residues()
                    return self._json(app.state())
                s = self._session()
                if s is None:
                    return
                if url.path == "/api/scan":
                    if b.get("action") == "cancel":
                        s.cancel_scan()
                    else:
                        s.start_scan()
                    return self._json(app.state())
                if url.path == "/api/refresh":
                    return self._json(s.refresh_path(str(b.get("path", "/"))))
                if url.path == "/api/prepare":
                    plan = s.ops.prepare(str(b.get("action")), list(b.get("paths") or []),
                                         dest=str(b.get("dest") or ""),
                                         new_name=str(b.get("new_name") or ""))
                    return self._json(plan)
                if url.path == "/api/execute":
                    job = s.ops.execute(str(b.get("plan_id")), str(b.get("typed") or ""))
                    return self._json(job.to_dict())
                if url.path == "/api/job/cancel":
                    job = s.ops.job(str(b.get("id")))
                    if job:
                        job.cancel.set()
                    return self._json({"ok": True})
                return self._err("Not found", 404)
            except ValueError as e:
                return self._err(str(e))
            except Exception as e:  # noqa: BLE001
                return self._err(f"Errore: {e}", 500)

        # ------------------------------------------------------- static
        def _static(self, path: str):
            if not self._host_ok():
                return self._send(403, b"Host non consentito", "text/plain")
            if path in ("", "/"):
                path = "/index.html"
            rel = os.path.normpath(path.lstrip("/"))
            if rel.startswith("..") or os.path.isabs(rel):
                return self._send(404, b"not found", "text/plain")
            full = os.path.join(STATIC_DIR, rel)
            if not os.path.isfile(full):
                return self._send(404, b"not found", "text/plain")
            with open(full, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if rel == "index.html":
                data = data.replace(b"__TOKEN__", app.token.encode())
                data = data.replace(b"__VERSION__", __version__.encode())
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            extra = {"Content-Security-Policy":
                     "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"}
            return self._send(200, data, ctype, extra)

    return Handler


def serve(app: App, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    port_ref: dict = {}
    httpd = None
    for p in [port] + list(range(port + 1, port + 20)):
        try:
            port_ref["port"] = p
            httpd = ThreadingHTTPServer((host, p), make_handler(app, port_ref))
            break
        except OSError:
            continue
    if httpd is None:
        raise OSError(f"Nessuna porta libera tra {port} e {port + 19}")
    httpd.daemon_threads = True
    return httpd
