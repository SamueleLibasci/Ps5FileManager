"""Rilevamento residui/doppioni tramite title ID.

Solo SEGNALAZIONE: questo modulo non cancella mai nulla.

Logica:
1. raccoglie i title ID dei giochi installati in ``/user/app`` (e nelle
   memorie estese ``/mnt/extN/user/app``);
2. cerca nelle cartelle di "deposito" (``/data/homebrew``, ``/data/etaHEN/games``,
   ``/mnt/usbN/homebrew``, …) file o cartelle il cui nome contiene lo stesso
   title ID;
3. classifica ogni corrispondenza:
   * ``installer``  – file tipico di installer/archivio (``.ava-part``, ``.pkg``,
     ``.part``, ``.zip`` …) → probabile residuo;
   * ``mounted``    – la copia in /user/app è molto più piccola: il gioco
     probabilmente gira *da qui* (dump montato da ShadowMount/etaHEN/itemzflow)
     → NON è un residuo, da non toccare;
   * ``duplicate``  – copia completa presente sia qui sia installata → possibile
     doppione/residuo.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Iterable

from .ftpclient import join, normpath
from .tree import Node, Tree

TITLE_ID_RE = re.compile(r"(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS)[_-]?(\d{5})",
                         re.IGNORECASE)
INSTALLED_RE = re.compile(r"^(?:/mnt/ext\d+)?/user/app$")
INSTALLER_EXT = (".ava-part", ".part", ".tmp", ".pkg", ".zip", ".rar", ".7z",
                 ".exfat", ".ffpkg", ".ffpfs", ".img", ".iso", ".download")

SAFE_TEST_HINT = ("Test sicuro prima di cancellare: rinomina l'elemento (es. aggiungi _OLD), "
                  "riavvia la PS5 e avvia il gioco. Se parte normalmente, il residuo non serve "
                  "e puoi eliminarlo.")


def title_ids(name: str) -> set[str]:
    return {(m.group(1) + m.group(2)).upper() for m in TITLE_ID_RE.finditer(name)}


def _expand(tree: Tree, pattern: str) -> list[str]:
    """Espande un glob semplice (``*`` = un livello) sui percorsi dell'albero."""
    pattern = normpath(pattern)
    parts = [p for p in pattern.strip("/").split("/") if p]
    current = [("/", tree.root)]
    for part in parts:
        nxt = []
        for p, node in current:
            if not node.is_dir:
                continue
            if any(ch in part for ch in "*?["):
                for name, child in node.children.items():  # type: ignore[union-attr]
                    if child.is_dir and fnmatch.fnmatchcase(name, part):
                        nxt.append((join(p, name), child))
            else:
                child = node.children.get(part)  # type: ignore[union-attr]
                if child is not None and child.is_dir:
                    nxt.append((join(p, part), child))
        current = nxt
    return [p for p, n in current if not n.alias_of]


def installed_games(tree: Tree) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    app_dirs = ["/user/app"] + _expand(tree, "/mnt/ext*/user/app")
    for app_dir in app_dirs:
        node = tree.get(app_dir)
        if node is None or not node.is_dir:
            continue
        for name, child in node.children.items():  # type: ignore[union-attr]
            for tid in title_ids(name):
                out.setdefault(tid, []).append(
                    {"path": join(app_dir, name), "size": child.size, "is_dir": child.is_dir})
    return out


def find_residues(tree: Tree, roots: Iterable[str]) -> list[dict]:
    if tree is None:
        return []
    installed = installed_games(tree)
    if not installed:
        return []
    findings: list[dict] = []
    seen: set[str] = set()
    root_paths: list[str] = []
    for pat in roots:
        for p in _expand(tree, pat):
            if p not in root_paths:
                root_paths.append(p)
    for rp in root_paths:
        rnode = tree.get(rp)
        if rnode is None:
            continue
        stack: list[tuple[str, Node]] = [(rp, rnode)]
        while stack:
            p, node = stack.pop()
            for name, child in node.children.items():  # type: ignore[union-attr]
                cp = join(p, name)
                if cp in seen or child.alias_of:
                    continue
                tids = title_ids(name) & installed.keys()
                if tids:
                    seen.add(cp)
                    findings.append(_classify(cp, child, sorted(tids), installed))
                elif child.is_dir:
                    stack.append((cp, child))
    findings.sort(key=lambda f: -f["size"])
    return findings


def _classify(path: str, node: Node, tids: list[str], installed: dict) -> dict:
    inst = [i for t in tids for i in installed[t]]
    inst_size = max((i["size"] for i in inst), default=0)
    lname = node.name.lower()
    if not node.is_dir and lname.endswith(INSTALLER_EXT):
        kind = "installer"
        title = "Possibile residuo installer — gioco già installato"
        detail = ("File di installazione/archivio con lo stesso title ID di un gioco "
                  "già presente in /user/app.")
    elif node.is_dir and node.size > 0 and inst_size < node.size * 0.25:
        kind = "mounted"
        title = "Probabile gioco montato da qui — NON è un residuo"
        detail = ("La copia in /user/app è molto più piccola di questa: probabilmente "
                  "il gioco viene eseguito da questa cartella (dump montato da "
                  "ShadowMount/etaHEN/itemzflow). Non cancellare.")
    else:
        kind = "duplicate"
        title = "Possibile residuo/doppione — gioco già installato"
        detail = ("Lo stesso title ID è installato in /user/app con dimensione "
                  "paragonabile: questa copia potrebbe non servire più.")
    return {
        "path": path,
        "name": node.name,
        "is_dir": node.is_dir,
        "size": node.size,
        "title_ids": tids,
        "installed": inst,
        "kind": kind,
        "title": title,
        "detail": detail,
        "hint": SAFE_TEST_HINT,
    }
