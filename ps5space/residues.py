"""Rilevamento residui/doppioni tramite title ID.

Solo SEGNALAZIONE: questo modulo non cancella mai nulla.

1. Raccoglie i title ID dei giochi presenti in ``/user/app`` (e nelle
   memorie estese ``/mnt/extN/user/app``).
2. Cerca nelle cartelle di "deposito" (``/data/homebrew``, ``/data/etaHEN/games``,
   ``/mnt/usbN/homebrew``, …) file o cartelle col nome che contiene lo stesso ID.
3. Classifica ogni corrispondenza:

   * ``mounted``   – è la SORGENTE di un gioco montato da ShadowMount (letta da
     ``/user/app/<ID>/mount.lnk`` / ``mount_img.lnk``): il gioco gira da qui,
     NON è un residuo. Se mount.lnk non è leggibile si usa una stima sulle
     dimensioni (copia in /user/app minuscola → probabilmente montato).
   * ``installer`` – file tipico di installer/download (``.ava-part``, ``.pkg``,
     ``.part``, ``.zip`` …) di un gioco già installato → probabile residuo.
   * ``image``     – immagine di gioco (``.ffpkg``, ``.exfat``, ``.ffpfs``…) non
     montata, mentre il gioco risulta installato normalmente → possibile doppione.
   * ``duplicate`` – cartella completa di un gioco già installato normalmente
     → possibile doppione/residuo.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Iterable, Optional

from .ftpclient import join, normpath
from .tree import Node, Tree

TITLE_ID_RE = re.compile(
    r"(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS)[_-]?(\d{5})", re.IGNORECASE)
INSTALLER_EXT = (".ava-part", ".part", ".tmp", ".pkg", ".zip", ".rar", ".7z",
                 ".download", ".crdownload", ".partial")
IMAGE_EXT = (".ffpkg", ".exfat", ".ffpfs", ".ffpfsc", ".img", ".iso", ".ufs")

SAFE_TEST_HINT = ("Test sicuro prima di cancellare: rinomina l'elemento (es. aggiungi _OLD), "
                  "riavvia la PS5 e avvia il gioco. Se parte normalmente, la copia non serve "
                  "e puoi eliminarla.")


def title_ids(name: str) -> set[str]:
    return {(m.group(1) + m.group(2)).upper() for m in TITLE_ID_RE.finditer(name)}


def expand(tree: Tree, pattern: str) -> list[str]:
    """Espande un glob semplice (``*`` = un livello) sui percorsi dell'albero."""
    pattern = normpath(pattern)
    parts = [p for p in pattern.strip("/").split("/") if p]
    current = [("/", tree.root)]
    for part in parts:
        nxt = []
        for p, node in current:
            if not node.is_dir or node.children is None:
                continue
            if any(ch in part for ch in "*?["):
                for name, child in node.children.items():
                    if child.is_dir and fnmatch.fnmatchcase(name, part):
                        nxt.append((join(p, name), child))
            else:
                child = node.children.get(part)
                if child is not None and child.is_dir:
                    nxt.append((join(p, part), child))
        current = nxt
    return [p for p, n in current if not n.alias_of]


def installed_games(tree: Tree) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for app_dir in ["/user/app"] + expand(tree, "/mnt/ext*/user/app"):
        node = tree.get(app_dir)
        if node is None or not node.is_dir:
            continue
        for name, child in node.children.items():  # type: ignore[union-attr]
            for tid in title_ids(name):
                out.setdefault(tid, []).append(
                    {"path": join(app_dir, name), "size": child.size, "is_dir": child.is_dir})
    return out


def _source_match(path: str, sources: dict[str, str]) -> Optional[str]:
    """title ID se ``path`` è (o contiene, o sta dentro) una sorgente montata."""
    for src, tid in sources.items():
        if path == src or src.startswith(path + "/") or path.startswith(src + "/"):
            return tid
    return None


def find_residues(tree: Optional[Tree], roots: Iterable[str],
                  mount_sources: Optional[dict[str, str]] = None,
                  game_names: Optional[dict[str, str]] = None) -> list[dict]:
    if tree is None:
        return []
    sources = mount_sources or {}
    names = game_names or {}
    installed = installed_games(tree)
    if not installed and not sources:
        return []
    findings: list[dict] = []
    seen: set[str] = set()
    root_paths: list[str] = []
    for pat in roots:
        for p in expand(tree, pat):
            if p not in root_paths and not any(p.startswith(r + "/") for r in root_paths):
                root_paths.append(p)
    for rp in root_paths:
        rnode = tree.get(rp)
        if rnode is None or not rnode.is_dir:
            continue
        stack: list[tuple[str, Node]] = [(rp, rnode)]
        while stack:
            p, node = stack.pop()
            for name, child in node.children.items():  # type: ignore[union-attr]
                cp = join(p, name)
                if cp in seen or child.alias_of:
                    continue
                src_tid = _source_match(cp, sources)
                tids = title_ids(name) & installed.keys()
                if src_tid and (cp in sources or cp.startswith(tuple(s + "/" for s in sources))):
                    # sorgente (o dentro la sorgente) di un gioco montato
                    seen.add(cp)
                    findings.append(_finding(cp, child, [src_tid], installed, names, "mounted_sure"))
                elif tids and not (child.is_dir and src_tid):
                    seen.add(cp)
                    findings.append(_classify(cp, child, sorted(tids), installed, names))
                elif child.is_dir:
                    stack.append((cp, child))
    findings.sort(key=lambda f: (f["kind"] == "mounted", -f["size"]))
    return findings


def _classify(path: str, node: Node, tids: list[str], installed: dict,
              names: dict) -> dict:
    inst = [i for t in tids for i in installed.get(t, [])]
    inst_size = max((i["size"] for i in inst), default=0)
    lname = node.name.lower()
    if not node.is_dir and lname.endswith(INSTALLER_EXT):
        kind = "installer"
    elif node.size > 0 and inst_size < node.size * 0.25:
        kind = "mounted"          # stima: installazione minuscola = gioco montato da qui
    elif not node.is_dir and lname.endswith(IMAGE_EXT):
        kind = "image"
    else:
        kind = "duplicate"
    return _finding(path, node, tids, installed, names, kind)


_TEXT = {
    "mounted_sure": ("Gioco montato da ShadowMount: è in uso, NON è un residuo",
                     "ShadowMount esegue il gioco da qui (lo indica /user/app/{tid}/mount.lnk). "
                     "Se lo cancelli il gioco smette di funzionare."),
    "mounted": ("Probabile gioco montato da qui: NON è un residuo",
                "La copia in /user/app è molto più piccola di questa: probabilmente il gioco "
                "viene eseguito da qui (ShadowMount/etaHEN). Non cancellare."),
    "installer": ("Possibile residuo di installazione: il gioco è già installato",
                  "File di installazione/download con lo stesso title ID di un gioco già "
                  "installato in /user/app."),
    "image": ("Immagine del gioco non montata: possibile doppione",
              "Il gioco risulta installato normalmente in /user/app, quindi questa immagine "
              "potrebbe non servire più. Se usi ShadowMount, controlla prima che il gioco non giri da qui."),
    "duplicate": ("Possibile doppione: il gioco è già installato",
                  "Lo stesso title ID è installato in /user/app con dimensione paragonabile: "
                  "questa copia potrebbe non servire più."),
}


def _finding(path: str, node: Node, tids: list[str], installed: dict, names: dict,
             kind: str) -> dict:
    inst = [i for t in tids for i in installed.get(t, [])]
    title, detail = _TEXT[kind]
    detail = detail.format(tid=tids[0] if tids else "?")
    safe = kind not in ("mounted", "mounted_sure")
    return {
        "path": path,
        "name": node.name,
        "is_dir": node.is_dir,
        "size": node.size,
        "title_ids": tids,
        "game": next((names[t] for t in tids if t in names), None),
        "installed": inst,
        "kind": "mounted" if kind == "mounted_sure" else kind,
        "certain": kind == "mounted_sure",
        "reclaimable": safe,
        "title": title,
        "detail": detail,
        "hint": SAFE_TEST_HINT if safe else "",
    }
