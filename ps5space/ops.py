"""Operazioni sui file: elimina / sposta / rinomina.

REGOLA D'ORO: la cache serve solo a visualizzare. Ogni azione distruttiva
1. (prepare) verifica dal vivo sul filesystem della PS5 gli elementi scelti,
   ricalcola dimensione e numero di file, li confronta con la cache e, se
   qualcosa è cambiato, lo segnala e aggiorna la vista;
2. (execute) appena prima di agire ricontrolla dal vivo che ogni elemento
   esista ancora con lo stesso tipo/dimensione; se no, NON agisce su di esso.
"""

from __future__ import annotations

import json
import posixpath
import re
import threading
import time
import uuid
from typing import Optional

from .config import actions_log_path
from .ftpclient import ConnectionLost, FTPError, PS5FTP, join, normpath
from .scanner import scan_subtree_live
from .tree import Node

# ------------------------------------------------------------ protezione

# Mai toccabili (salvo "unlock_system_paths" nel file di configurazione).
BLOCKED_TREES = [
    "/system", "/system_ex", "/system_data", "/system_tmp", "/dev", "/proc",
    "/preinst", "/preinst2", "/update", "/usr", "/eap_vsh", "/eap_user",
    "/adm", "/host", "/hostapp", "/mnt/sandbox", "/mnt/proc", "/user/system",
    "/user/home",
]
# Avviso rafforzato: l'utente deve digitare ELIMINA/CONFERMO.
WARN_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^(?:/mnt/ext\d+)?/user/app/[^/]+"),
     "Cartella di un gioco/app installato. Cancellarla via FTP non lo disinstalla "
     "dal sistema: l'icona resterà e il gioco risulterà danneggiato. "
     "Se possibile disinstalla dalla console."),
    (re.compile(r"^(?:/mnt/ext\d+)?/user/(patch|addcont|appmeta|license|av_contents)(/|$)"),
     "Dati di sistema di giochi installati (patch, DLC, metadati, licenze)."),
    (re.compile(r"^/(?:user/)?data/etaHEN(?:$|/(?!games(?:/|$)))"),
     "Cartella di configurazione di etaHEN."),
    (re.compile(r"^/user/(savedata|savedata_prospero)(/|$)"),
     "Salvataggi di gioco."),
]


def protection(path: str, unlock: bool = False) -> dict:
    """Restituisce {"level": "ok"|"warn"|"blocked", "reason": str}."""
    path = normpath(path)
    depth = 0 if path == "/" else path.count("/")
    if path == "/":
        return {"level": "blocked", "reason": "La radice del filesystem non può essere modificata."}
    if depth == 1:
        return {"level": "blocked",
                "reason": "Le cartelle di primo livello del sistema non possono essere modificate."}
    if re.match(r"^/mnt/[^/]+$", path) or re.match(r"^/user/[^/]+$", path) \
            or re.match(r"^/mnt/ext\d+/user(/[^/]+)?$", path):
        return {"level": "blocked",
                "reason": "Punto di mount o cartella principale di sistema: non modificabile."}
    if not unlock:
        for b in BLOCKED_TREES:
            if path == b or path.startswith(b + "/"):
                return {"level": "blocked",
                        "reason": f"Percorso di sistema protetto ({b}). Modificarlo può "
                                  f"rendere la console inutilizzabile."}
    for rx, reason in WARN_RULES:
        if rx.match(path):
            return {"level": "warn", "reason": reason}
    return {"level": "ok", "reason": ""}


def valid_name(name: str) -> Optional[str]:
    if not name or name in (".", ".."):
        return "Nome vuoto o non valido."
    if "/" in name or "\x00" in name or "\r" in name or "\n" in name:
        return "Il nome non può contenere '/' o caratteri di controllo."
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        return "Nome troppo lungo (max 255 byte)."
    return None


def log_action(entry: dict) -> None:
    entry = dict(entry, ts=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        import os
        p = actions_log_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------ piani e job

class Job:
    def __init__(self, kind: str):
        self.id = uuid.uuid4().hex
        self.kind = kind
        self.state = "running"   # running | done | failed
        self.total = 0
        self.done = 0
        self.current = ""
        self.results: list[dict] = []
        self.started = time.time()
        self.finished: Optional[float] = None
        self.error: Optional[str] = None
        self.cancel = threading.Event()

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state,
                "total": self.total, "done": self.done, "current": self.current,
                "results": self.results, "error": self.error,
                "elapsed": round((self.finished or time.time()) - self.started, 1)}


class OpsManager:
    PLAN_TTL = 600

    def __init__(self, session):
        self.s = session
        self.plans: dict[str, dict] = {}
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._busy = threading.Lock()   # una sola operazione distruttiva alla volta

    def _conn(self) -> PS5FTP:
        p = self.s.profile
        return PS5FTP(p["host"], p["port"], timeout=float(self.s.cfg["timeout"])).connect()

    # ------------------------------------------------------------ prepare
    def prepare(self, action: str, paths: list[str], dest: str = "", new_name: str = "") -> dict:
        if action not in ("delete", "move", "rename"):
            raise ValueError("Azione sconosciuta")
        paths = [normpath(p) for p in paths if p]
        # elimina duplicati e figli di elementi già selezionati
        paths = sorted(set(paths))
        paths = [p for p in paths if not any(p.startswith(q.rstrip("/") + "/") for q in paths if q != p)]
        if not paths:
            raise ValueError("Nessun elemento selezionato")
        if action == "rename" and len(paths) != 1:
            raise ValueError("Si può rinominare un elemento alla volta")
        unlock = bool(self.s.cfg["unlock_system_paths"])
        items: list[dict] = []
        any_changed = False
        blocked = False
        needs_typed = False
        problems: list[str] = []
        dest_names: set[str] = set()

        if action == "move":
            dest = normpath(dest)
            pr = protection(join(dest, "x"), unlock)
            if pr["level"] == "blocked":
                problems.append(f"Destinazione non consentita: {pr['reason']}")
                blocked = True
            elif pr["level"] == "warn":
                needs_typed = True
                problems.append(f"Attenzione, destinazione delicata: {pr['reason']}")
        if action == "rename":
            err = valid_name(new_name)
            if err:
                raise ValueError(err)

        conn = self._conn()
        try:
            if action == "move" and not blocked:
                d = conn.stat(dest)
                if d is None or not d.is_dir:
                    problems.append(f"La cartella di destinazione {dest} non esiste (verifica dal vivo).")
                    blocked = True
                else:
                    dest_names = {e.name for e in conn.list_dir(dest)}
            for p in paths:
                item: dict = {"path": p, "name": posixpath.basename(p)}
                pr = protection(p, unlock)
                item["protection"] = pr
                if pr["level"] == "blocked":
                    blocked = True
                elif pr["level"] == "warn":
                    needs_typed = True
                cached = self.s.tree.get(p) if self.s.tree else None
                item["cached"] = ({"is_dir": cached.is_dir, "size": cached.size,
                                   "files": cached.nfiles} if cached else None)
                live = conn.stat(p)
                if live is None:
                    item["exists"] = False
                    item["changed"] = True
                    any_changed = True
                    self.s.apply_live_missing(p)
                    items.append(item)
                    continue
                item["exists"] = True
                item["is_dir"] = live.is_dir
                if pr["level"] == "blocked":
                    # bloccato: nessuna lettura ricorsiva inutile
                    item["size"] = cached.size if cached else (0 if live.is_dir else live.size)
                    item["files"] = cached.nfiles if cached else None
                    changed = False
                elif live.is_dir and action == "delete":
                    sub = scan_subtree_live(conn, p, self.s.cfg.data)
                    item["size"] = sub.size
                    item["files"] = sub.nfiles
                    item["dirs"] = sub.ndirs
                    item["unreadable"] = _count_errors(sub)
                    if item["unreadable"]:
                        problems.append(f"{p}: {item['unreadable']} sottocartelle non leggibili — "
                                        f"l'eliminazione potrebbe essere incompleta.")
                    changed = (cached is None or not cached.is_dir or cached.size != sub.size
                               or cached.nfiles != sub.nfiles)
                    if changed:
                        self.s.apply_live_subtree(p, sub)
                elif live.is_dir:
                    item["size"] = cached.size if cached else None
                    item["files"] = cached.nfiles if cached else None
                    changed = cached is None or not cached.is_dir
                else:
                    item["size"] = live.size
                    item["files"] = 1
                    changed = cached is None or cached.is_dir or cached.size != live.size
                    if changed:
                        n = Node(live.name, False, live.size, live.mtime)
                        self.s.apply_live_subtree(p, n)
                item["live_sig"] = [live.is_dir, 0 if live.is_dir else live.size]
                item["changed"] = changed
                any_changed |= changed
                if action == "move" and not blocked:
                    if dest == posixpath.dirname(p):
                        problems.append(f"{item['name']} è già in {dest}.")
                        blocked = True
                    elif dest == p or dest.startswith(p + "/"):
                        problems.append(f"Impossibile spostare {p} dentro se stesso.")
                        blocked = True
                    elif item["name"] in dest_names:
                        problems.append(f"In {dest} esiste già un elemento chiamato {item['name']}.")
                        blocked = True
                items.append(item)
            if action == "rename" and items and items[0].get("exists"):
                parent = posixpath.dirname(paths[0]) or "/"
                names = {e.name for e in conn.list_dir(parent)}
                if new_name in names:
                    problems.append(f"Esiste già un elemento chiamato {new_name}.")
                    blocked = True
        finally:
            conn.close()

        existing = [i for i in items if i.get("exists")]
        if not existing:
            blocked = True
            problems.append("Nessuno degli elementi esiste più sulla PS5: vista aggiornata.")
        plan = {
            "id": uuid.uuid4().hex,
            "action": action,
            "items": items,
            "dest": dest,
            "new_name": new_name,
            "changed": any_changed,
            "blocked": blocked,
            "problems": problems,
            "needs_typed_confirm": needs_typed,
            "confirm_word": "ELIMINA" if action == "delete" else "CONFERMO",
            "total_size": sum(i.get("size") or 0 for i in existing),
            "total_files": sum(i.get("files") or 0 for i in existing),
            "created": time.time(),
        }
        with self._lock:
            now = time.time()
            self.plans = {k: v for k, v in self.plans.items() if now - v["created"] < self.PLAN_TTL}
            self.plans[plan["id"]] = plan
        return plan

    # ------------------------------------------------------------ execute
    def execute(self, plan_id: str, typed: str = "") -> Job:
        with self._lock:
            plan = self.plans.pop(plan_id, None)
        if plan is None:
            raise ValueError("Conferma scaduta o già usata: ripeti l'operazione.")
        if time.time() - plan["created"] > self.PLAN_TTL:
            raise ValueError("Conferma scaduta: ripeti l'operazione.")
        if plan["blocked"]:
            raise ValueError("Operazione bloccata: " + "; ".join(plan["problems"]))
        if plan["needs_typed_confirm"] and typed.strip().upper() != plan["confirm_word"]:
            raise ValueError(f"Per confermare devi digitare {plan['confirm_word']}.")
        if not self._busy.acquire(blocking=False):
            raise ValueError("C'è già un'operazione in corso.")
        job = Job(plan["action"])
        self.jobs[job.id] = job
        threading.Thread(target=self._run_job, args=(job, plan), daemon=True).start()
        return job

    def job(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def _run_job(self, job: Job, plan: dict) -> None:
        conn: Optional[PS5FTP] = None
        try:
            conn = self._conn()
            items = [i for i in plan["items"] if i.get("exists")]
            if plan["action"] == "delete":
                job.total = sum(i.get("files") or 1 for i in items) + \
                    sum(i.get("dirs") or 0 for i in items)
            else:
                job.total = len(items)
            for item in items:
                if job.cancel.is_set():
                    break
                res = self._do_item(conn, job, plan, item)
                job.results.append(res)
                log_action({"action": plan["action"], "host": self.s.profile["host"],
                            **{k: v for k, v in res.items() if k != "details"}})
            job.state = "done"
        except FTPError as e:
            job.error = str(e)
            job.state = "failed"
        except Exception as e:  # noqa: BLE001
            job.error = f"Errore inatteso: {e!r}"
            job.state = "failed"
        finally:
            if conn:
                conn.close()
            job.finished = time.time()
            job.current = ""
            self._busy.release()
            self.s.after_mutation()

    def _verify_again(self, conn: PS5FTP, item: dict) -> Optional[str]:
        live = conn.stat(item["path"])
        if live is None:
            return "non esiste più"
        sig = [live.is_dir, 0 if live.is_dir else live.size]
        if sig != item["live_sig"]:
            return "è cambiato dopo la conferma"
        return None

    def _do_item(self, conn: PS5FTP, job: Job, plan: dict, item: dict) -> dict:
        path = item["path"]
        job.current = path
        res = {"path": path, "ok": False}
        why = self._verify_again(conn, item)
        if why:
            res["error"] = f"Non eseguito: l'elemento {why}. Vista aggiornata."
            self.s.request_refresh(path)
            return res
        action = plan["action"]
        try:
            if action == "delete":
                self._delete(conn, job, path, item["is_dir"], res)
            elif action == "rename":
                dst = join(posixpath.dirname(path) or "/", plan["new_name"])
                conn.rename(path, dst)
                self.s.apply_move(path, dst)
                res.update(ok=True, dest=dst)
                job.done += 1
            elif action == "move":
                dst = join(plan["dest"], item["name"])
                try:
                    conn.rename(path, dst)
                except FTPError as e:
                    if "cross-device" in str(e).lower() or "exdev" in str(e).lower():
                        raise FTPError("Spostamento tra dischi diversi non supportato "
                                       "(il comando FTP RNTO funziona solo sullo stesso disco).")
                    raise
                self.s.apply_move(path, dst)
                res.update(ok=True, dest=dst)
                job.done += 1
        except ConnectionLost as e:
            res["error"] = str(e)
            self.s.request_refresh(path)
            raise
        except FTPError as e:
            res["error"] = str(e)
            self.s.request_refresh(path)
        return res

    def _delete(self, conn: PS5FTP, job: Job, path: str, is_dir: bool, res: dict) -> None:
        if not is_dir:
            conn.delete_file(path)
            job.done += 1
            self.s.apply_remove(path)
            res["ok"] = True
            return
        errors: list[str] = []
        # Rilettura dal vivo dell'albero da cancellare (mai dalla cache).
        files, dirs_post = conn.walk(path, on_error=lambda p, m: errors.append(f"{p}: {m}"),
                                     should_stop=job.cancel.is_set)
        failed_dirs: set[str] = set()
        for fp, _size in files:
            if job.cancel.is_set():
                break
            job.current = fp
            try:
                conn.delete_file(fp)
            except FTPError as e:
                if isinstance(e, ConnectionLost):
                    raise
                errors.append(f"{fp}: {e}")
                failed_dirs.add(posixpath.dirname(fp))
            job.done += 1
        for dp in dirs_post:
            if job.cancel.is_set():
                break
            job.current = dp
            if any(fd == dp or fd.startswith(dp + "/") for fd in failed_dirs):
                failed_dirs.add(dp)
                continue
            try:
                conn.remove_dir(dp)
            except FTPError as e:
                if isinstance(e, ConnectionLost):
                    raise
                errors.append(f"{dp}: {e}")
                failed_dirs.add(dp)
            job.done += 1
        if errors:
            res["error"] = f"{len(errors)} elementi non eliminati"
            res["details"] = errors[:50]
            self.s.request_refresh(path)
        else:
            res["ok"] = True
            self.s.apply_remove(path)


def _count_errors(node: Node) -> int:
    n = 0
    stack = [node]
    while stack:
        x = stack.pop()
        if x.err:
            n += 1
        if x.is_dir:
            stack.extend(c for c in x.children.values() if c.is_dir)  # type: ignore[union-attr]
    return n
