"""Avvio: ``python -m ps5space`` (apre il browser su http://127.0.0.1:8765)."""

from __future__ import annotations

import argparse
import sys
import threading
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
    cfg = Config()
    app = App(cfg, auto_scan=not args.no_autoscan)
    httpd = serve(app, port=args.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"{APP_NAME} {__version__}")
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
