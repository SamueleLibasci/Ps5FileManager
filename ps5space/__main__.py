"""Avvio: ``python -m ps5space`` (apre il browser su http://127.0.0.1:8765)."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

from . import __version__
from .config import APP_NAME, Config, data_dir
from .ftpclient import find_port, test_connection


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ps5space", description=f"{APP_NAME} {__version__}")
    ap.add_argument("--port", type=int, default=8765, help="porta della UI locale (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="non aprire il browser")
    ap.add_argument("--no-autoscan", action="store_true",
                    help="non avviare la scansione automatica all'apertura")
    ap.add_argument("--test", metavar="IP[:PORTA]",
                    help="test di compatibilità del server FTP della PS5 ed esci (porta automatica se omessa)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:  # console di Windows: niente crash su caratteri non rappresentabili
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    if args.test:
        host, _, port = args.test.partition(":")
        if not port:
            port = find_port(host, None, 3.0) or 1337
        res = test_connection(host, int(port))
        print(res.get("report", ""))
        print()
        print("RISULTATO:", "OK" if res["ok"] else "ERRORE — " + str(res.get("error", "")))
        return 0 if res["ok"] else 1

    from .server import App, serve
    print(f"{APP_NAME} {__version__}")
    _close_previous(args.port)
    cfg = Config()
    app = App(cfg, auto_scan=not args.no_autoscan)
    httpd = serve(app, port=args.port)
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    app.on_quit = lambda: threading.Thread(target=httpd.shutdown, daemon=True).start()
    _write_instance(port, app.token)
    if port != args.port:
        print()
        print("!" * 70)
        print(f"ATTENZIONE: la porta {args.port} è occupata, forse da una copia VECCHIA")
        print("di questa app ancora aperta. Chiudi la sua finestra nera e usa")
        print(f"questa pagina: {url}")
        print("!" * 70)
        print()
    print(f"Interfaccia: {url}")
    print(f"Dati locali: {data_dir()}")
    print("Premi Ctrl+C per chiudere.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.session:
            app.session.close()
            app.session._save_now()
        httpd.server_close()
        _remove_instance(port)
    return 0


def _instance_path() -> str:
    return os.path.join(data_dir(), "instance.json")


def _write_instance(port: int, token: str) -> None:
    try:
        with open(_instance_path(), "w", encoding="utf-8") as f:
            json.dump({"port": port, "token": token, "pid": os.getpid(), "version": __version__}, f)
    except OSError:
        pass


def _remove_instance(port: int) -> None:
    try:
        with open(_instance_path(), encoding="utf-8") as f:
            if json.load(f).get("port") == port:
                os.remove(_instance_path())
    except (OSError, ValueError):
        pass


def _port_free(port: int) -> bool:
    s = socket.socket()
    if os.name != "nt":  # su Windows SO_REUSEADDR ha un altro significato
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _close_previous(port: int) -> None:
    """Se è ancora aperta una copia precedente dell'app, le chiede di chiudersi
    (altrimenti la nuova partirebbe su un'altra porta e il browser
    continuerebbe a mostrare quella vecchia)."""
    try:
        with open(_instance_path(), encoding="utf-8") as f:
            info = json.load(f)
        old_port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return
    if _port_free(old_port):
        return
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{old_port}/api/quit", data=b"{}",
                                     headers={"X-Token": token, "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:  # noqa: BLE001
        return
    for _ in range(30):
        if _port_free(old_port):
            print(f"Chiusa la copia precedente dell'app (versione {info.get('version', '?')}).")
            return
        time.sleep(0.2)


if __name__ == "__main__":
    sys.exit(main())
