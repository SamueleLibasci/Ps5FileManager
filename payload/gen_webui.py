#!/usr/bin/env python3
"""Genera payload/webui.h: l'interfaccia web (ps5space/static) inclusa nell'ELF
dell'agente, compressa con gzip. Così la PS5 serve da sola la pagina sulla
porta HTTP dell'agente, senza programmi sul PC.

Uso:  python3 payload/gen_webui.py [--check]
  --check  non scrive nulla: esce con 1 se webui.h non è aggiornato.

Differenze rispetto alla versione per PC (fatte qui, i file restano uguali):
  * index.html: token "payload" (nessun server Python) e versione dell'app;
  * index.html: carica local.js prima di app.js (la logica che sul PC fa
    Python, qui gira nel browser e parla con l'agente).

Scrive anche payload/icon.h con payload/icon0.png, l'icona che
ps5space-icona.elf installa nel menu "Contenuti multimediali" (vedi make_icon.py).
"""

from __future__ import annotations

import gzip
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "ps5space", "static")
OUT = os.path.join(HERE, "webui.h")
ICON_OUT = os.path.join(HERE, "icon.h")

FILES = [
    ("/index.html", "index.html", "text/html; charset=utf-8"),
    ("/style.css", "style.css", "text/css; charset=utf-8"),
    ("/app.js", "app.js", "application/javascript; charset=utf-8"),
    ("/local.js", "local.js", "application/javascript; charset=utf-8"),
]


def app_version() -> str:
    with open(os.path.join(HERE, "..", "ps5space", "__init__.py"), encoding="utf-8") as f:
        m = re.search(r'__version__\s*=\s*"([^"]+)"', f.read())
    return m.group(1) if m else "?"


def transform(name: str, data: bytes) -> bytes:
    if name != "index.html":
        return data
    text = data.decode("utf-8")
    text = text.replace("__TOKEN__", "payload").replace("__VERSION__", app_version())
    tag = '<script src="/app.js"></script>'
    if tag not in text:
        raise SystemExit("index.html: tag di app.js non trovato")
    text = text.replace(tag, '<script src="/local.js"></script>\n' + tag, 1)
    return text.encode("utf-8")


def gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    # mtime=0 e nessun nome file: uscita identica a ogni build
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=buf, mtime=0) as g:
        g.write(data)
    return buf.getvalue()


def render() -> str:
    out = ["/* GENERATO da payload/gen_webui.py: non modificare a mano. */",
           "/* Interfaccia web dell'agente (ps5space/static), compressa con gzip. */",
           "",
           "typedef struct webui_file {",
           "  const char          *path;",
           "  const char          *mime;",
           "  const unsigned char *data;",
           "  unsigned int         len;",
           "} webui_file_t;",
           ""]
    table = []
    for i, (url, name, mime) in enumerate(FILES):
        with open(os.path.join(STATIC, name), "rb") as f:
            data = gz(transform(name, f.read()))
        sym = f"webui_data_{i}"
        out.append(f"/* {name}: {len(data)} byte compressi */")
        out.append(f"static const unsigned char {sym}[] = {{")
        for k in range(0, len(data), 20):
            out.append("  " + ",".join(f"0x{b:02x}" for b in data[k:k + 20]) + ",")
        out.append("};")
        out.append("")
        table.append(f'  {{"{url}", "{mime}", {sym}, {len(data)}u}},')
    out.append("static const webui_file_t WEBUI_FILES[] = {")
    out += table
    out.append("};")
    out.append(f"#define WEBUI_COUNT {len(FILES)}")
    out.append("")
    return "\n".join(out)


def render_icon() -> str:
    """icon.h: l'icona del menu "Contenuti multimediali" per ps5space-icona.elf."""
    with open(os.path.join(HERE, "icon0.png"), "rb") as f:
        icon = f.read()
    out = ["/* GENERATO da payload/gen_webui.py: non modificare a mano. */",
           f"/* payload/icon0.png: {len(icon)} byte */",
           "static const unsigned char TILE_ICON0[] = {"]
    for k in range(0, len(icon), 20):
        out.append("  " + ",".join(f"0x{b:02x}" for b in icon[k:k + 20]) + ",")
    out.append("};")
    out.append(f"#define TILE_ICON0_LEN {len(icon)}u")
    out.append(f'#define APP_VERSION "{app_version()}"')
    out.append("")
    return "\n".join(out)


def main() -> int:
    outputs = [(OUT, render()), (ICON_OUT, render_icon())]
    if "--check" in sys.argv:
        stale = []
        for path, text in outputs:
            try:
                with open(path, encoding="utf-8") as f:
                    cur = f.read()
            except OSError:
                cur = ""
            if cur != text:
                stale.append(os.path.basename(path))
        if stale:
            print(f"payload/{', '.join(stale)} non aggiornato: esegui python3 payload/gen_webui.py")
            return 1
        return 0
    for path, text in outputs:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"scritto {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
