"""Operazioni sui file: elimina / sposta / rinomina.

REGOLA D'ORO: la cache serve solo a visualizzare. Ogni azione distruttiva
1. (prepare) verifica dal vivo sul filesystem della PS5 gli elementi scelti,
   ricalcola dimensione e numero di file, li confronta con la cache e, se
   qualcosa è cambiato, lo segnala e aggiorna la vista;
2. (execute) appena prima di agire ricontrolla dal vivo che ogni elemento
   esista ancora con lo stesso tipo/dimensione; se no, NON agisce su di esso.

Se la connessione cade a metà, un comando non viene ripetuto alla cieca:
prima si ricontrolla dal vivo se era già stato eseguito.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import threading
import time
import uuid
from typing import Callable, Optional

from . import ps5info
from .config import actions_log_path
from .agent import make_client
from .ftpclient import ConnectionLost, FTPError, PS5FTP, join, normpath
from .scanner import scan_subtree_live
from .tree import Node

# ------------------------------------------------------------ protezione

# Mai toccabili (salvo "unlock_system_paths" nel file di configurazione).
BLOCKED_TREES = [
    "/system", "/system_ex", "/system_data", "/system_tmp", "/dev", "/proc",
    "/preinst", "/preinst2", "/update", "/usr", "/eap_vsh", "/eap_user",
    "/adm", "/host", "/hostapp", "/mnt/sandbox", "/mnt/proc", "/mnt/shadowmnt",
    "/user/system", "/user/home", "/user/license", "/user/settings",
    "/original_system_data", "/system_data_ro",
]
# Avviso rafforzato: l'utente deve digitare ELIMINA/CONFERMO.
WARN_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^(?:/mnt/ext\d+)?/user/app/[^/]+"),
     "Cartella di un gioco/app installato. Cancellarla via FTP non lo disinstalla "
     "dal sistema: l'icona resterà e il gioco risulterà danneggiato. "
     "Se possibile disinstalla dalla console (o da ShadowMount)."),
    (re.compile(r"^(?:/mnt/ext\d+)?/user/(patch|addcont|appmeta|av_contents)(/|$)"),
     "Dati di sistema dei giochi installati (patch, DLC, metadati)."),
    (re.compile(r"^/(?:user/)?data/(etaHEN|OnionHEN|onionHEN|shadowmount|kstuff)(?:$|/(?!games(?:/|$)))"),
     "Configurazione di un payload (etaHEN / onionHEN / ShadowMount / kstuff)."),
    (re.compile(r"^/user/(savedata|savedata_prospero)(/|$)"),
     "Salvataggi di gioco."),
]


def protection(path: str, unlock: bool = False,
               mount_sources: Optional[dict[str, str]] = None) -> dict:
    """Restituisce {"level": "ok"|"warn"|"blocked", "reason": str}."""
    path = normpath(path)
    # /original_user è un'altra vista di /user (firmware recenti): stesse regole
    m = re.match(r"^/(?:original|orig)_user(/.*)?$", path)
    if m:
        path = "/user" + (m.group(1) or "")
    depth = 0 if path == "/" else path.count("/")
    if path == "/":
        return {"level": "blocked", "reason": "La radice del filesystem non può essere modificata."}
    if depth == 1:
        return {"level": "blocked",
                "reason": "Le cartelle principali del sistema non possono essere modificate."}
    if re.match(r"^/mnt/[^/]+$", path) or re.match(r"^/user/[^/]+$", path) \
            or re.match(r"^/mnt/ext\d+/user(/[^/]+)?$", path):
        return {"level": "blocked",
                "reason": "Disco o cartella principale di sistema: non modificabile."}
    if not unlock:
        for b in BLOCKED_TREES:
            if path == b or path.startswith(b + "/"):
                return {"level": "blocked",
                        "reason": f"Percorso di sistema protetto ({b}). Modificarlo può "
                                  f"rendere la console inutilizzabile."}
    for src, tid in (mount_sources or {}).items():
        if path == src or path.startswith(src + "/"):
            return {"level": "warn",
                    "reason": f"È il gioco {tid} montato da ShadowMount ed è IN USO: "
                              f"modificarlo o cancellarlo rompe il gioco."}
        if src.startswith(path + "/"):
            return {"level": "warn",
                    "reason": f"Contiene giochi montati da ShadowMount (es. {tid}): "
                              f"cancellarla li rende inutilizzabili."}
    for rx, reason in WARN_RULES:
        if rx.match(path):
            return {"level": "warn", "reason": reason}
    return {"level": "ok", "reason": ""}


def valid_name(name: str) -> Optional[str]:
    if not name or not name.strip() or name in (".", ".."):
        return "Nome vuoto o non valido."
    if "/" in name or "\x00" in name or "\r" in name or "\n" in name:
        return "Il nome non può contenere '/' o caratteri di controllo."
    if name != name.strip():
        return "Il nome non può iniziare o finire con uno spazio."
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        return "Nome troppo lungo (max 255 byte)."
    return None


def log_action(entry: dict) -> None:
    entry = dict(entry, ts=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        p = actions_log_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8", errors="replace") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------ piani e job

class Job:
    def __init__(self, kind: str):
        self.id = uuid.uuid4().hex
        self.kind = kind
        self.state = "running"   # running | done | failed | cancelled
        self.total = 0
        self.done = 0
        self.unit = "elementi"
        self.current = ""
        self.note = ""
        self.results: list[dict] = []
        self.started = time.time()
        self.finished: Optional[float] = None
        self.error: Optional[str] = None
        self.cancel = threading.Event()

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state,
                "total": self.total, "done": self.done, "unit": self.unit,
                "current": self.current, "note": self.note,
                "results": self.results, "error": self.error,
                "elapsed": round((self.finished or time.time()) - self.started, 1)}


class OpsManager:
    PLAN_TTL = 900

    def __init__(self, session):
        self.s = session
        self.plans: dict[str, dict] = {}
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._busy = threading.Lock()   # una sola operazione distruttiva alla volta

    def _conn(self) -> PS5FTP:
        p = self.s.profile
        return make_client(p["host"], p["port"], timeout=float(self.s.cfg["timeout"])).connect()

    def _protection(self, path: str, sources: Optional[dict] = None) -> dict:
        return protection(path, bool(self.s.cfg["unlock_system_paths"]),
                          sources if sources is not None else self.s.mount_sources())

    def _live_sources(self, conn: PS5FTP) -> dict:
        """Sorgenti ShadowMount: cache + lettura dal vivo dei mount.lnk."""
        sources = dict(self.s.mount_sources())
        try:
            live = ps5info.live_mounts(conn)
        except ConnectionLost:
            raise
        except FTPError:
            return sources
        for k, v in ps5info.mount_sources({"mounts": live}).items():
            sources[self.s.resolve(k)] = v
        return sources

    # ------------------------------------------------------------ prepare
    def prepare(self, action: str, paths: list[str], dest: str = "", new_name: str = "") -> dict:
        if action not in ("delete", "move", "rename"):
            raise ValueError("Azione sconosciuta")
        # percorsi reali (es. /data/... → /user/data/...): le protezioni e la
        # cache usano quelli
        paths = sorted({self.s.resolve(normpath(p)) for p in paths if p})
        # elimina i figli di elementi già selezionati
        paths = [p for p in paths if not any(p.startswith(q.rstrip("/") + "/") for q in paths if q != p)]
        if not paths:
            raise ValueError("Nessun elemento selezionato")
        if action == "rename":
            if len(paths) != 1:
                raise ValueError("Si può rinominare un elemento alla volta")
            new_name = (new_name or "").strip("\r\n")
            err = valid_name(new_name)
            if err:
                raise ValueError(err)
            if new_name == posixpath.basename(paths[0]):
                raise ValueError("Il nome è uguale a quello attuale.")
        items: list[dict] = []
        any_changed = False
        blocked = False
        needs_typed = False
        problems: list[str] = []
        warnings: list[str] = []
        dest_names: set[str] = set()

        if action == "move":
            if not dest:
                raise ValueError("Scegli la cartella di destinazione")
            dest = self.s.resolve(normpath(dest))
            pr = self._protection(join(dest, "x"))
            if pr["level"] == "blocked":
                problems.append(f"Destinazione non consentita: {pr['reason']}")
                blocked = True
            elif pr["level"] == "warn":
                needs_typed = True
                warnings.append(f"Destinazione delicata: {pr['reason']}")

        conn = self._conn()
        try:
            sources = self._live_sources(conn)
            if action == "move" and not blocked:
                d = conn.stat(dest)
                if d is None or not (d.is_dir or d.is_link):
                    problems.append(f"La cartella di destinazione {dest} non esiste (verificato dal vivo).")
                    blocked = True
                else:
                    dest_names = {e.name for e in conn.list_dir(dest)}
            lives = conn.stat_many(paths)
            for p in paths:
                item: dict = {"path": p, "name": posixpath.basename(p)}
                pr = self._protection(p, sources)
                item["protection"] = pr
                if pr["level"] == "blocked":
                    blocked = True
                elif pr["level"] == "warn":
                    needs_typed = True
                cached = self.s.tree.get(p) if self.s.tree else None
                item["cached"] = ({"is_dir": cached.is_dir, "size": cached.size,
                                   "files": cached.nfiles} if cached else None)
                live = lives.get(p)
                if live is None:
                    item["exists"] = False
                    item["changed"] = True
                    any_changed = True
                    self.s.apply_remove(p)
                    items.append(item)
                    continue
                item["exists"] = True
                item["is_dir"] = live.is_dir
                item["is_link"] = live.is_link
                if pr["level"] == "blocked":
                    item["size"] = cached.size if cached else (0 if live.is_dir else live.size)
                    item["files"] = cached.nfiles if cached else None
                    changed = False
                elif live.is_dir and action == "delete":
                    sub = scan_subtree_live(conn, p, self.s.cfg.data, self.s.meta.get("aliases"))
                    item["size"] = sub.size
                    item["files"] = sub.nfiles
                    item["dirs"] = sub.ndirs
                    item["unreadable"] = _count_errors(sub)
                    if item["unreadable"]:
                        warnings.append(f"{p}: {item['unreadable']} sottocartelle non leggibili: "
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
                        n.is_link = live.is_link
                        self.s.apply_live_subtree(p, n)
                item["live_sig"] = [live.is_dir, 0 if live.is_dir else live.size]
                item["changed"] = changed
                any_changed |= changed
                if action == "move" and not blocked:
                    if dest == (posixpath.dirname(p) or "/"):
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
            if action == "move" and not blocked and _disk_of(dest) != _disk_of(paths[0]):
                warnings.append("Sposti su un ALTRO disco: la PS5 deve copiare tutti i dati e poi "
                                "cancellare l'originale. Può richiedere molto tempo; con alcuni "
                                "server FTP non è supportato.")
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
            "warnings": warnings,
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
            plan = self.plans.get(plan_id)
        if plan is None:
            raise ValueError("Conferma scaduta o già usata: ripeti l'operazione.")
        if time.time() - plan["created"] > self.PLAN_TTL:
            raise ValueError("Conferma scaduta: ripeti l'operazione.")
        if plan["blocked"]:
            raise ValueError("Operazione bloccata: " + "; ".join(plan["problems"]))
        if plan["needs_typed_confirm"] and typed.strip().upper() != plan["confirm_word"]:
            raise ValueError(f"Per confermare devi digitare {plan['confirm_word']}.")
        if not self._busy.acquire(blocking=False):
            raise ValueError("C'è già un'operazione in corso: attendi che finisca.")
        with self._lock:
            self.plans.pop(plan_id, None)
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
                    sum(i.get("dirs") or 0 for i in items) + \
                    sum(1 for i in items if i.get("is_dir"))
            else:
                job.total = len(items)
            for item in items:
                if job.cancel.is_set():
                    break
                res = self._do_item(conn, job, plan, item)
                job.results.append(res)
                log_action({"action": plan["action"], "host": self.s.profile["host"],
                            **{k: v for k, v in res.items() if k != "details"}})
            job.state = "cancelled" if job.cancel.is_set() else "done"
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
        try:
            live = conn.stat(item["path"])
        except FTPError as e:
            return f"non verificabile ({e})"
        if live is None:
            return "non esiste più"
        sig = [live.is_dir, 0 if live.is_dir else live.size]
        if sig != item["live_sig"]:
            return "è cambiato dopo la conferma"
        return None

    @staticmethod
    def _safe(conn: PS5FTP, action: Callable[[], object], done: Callable[[], bool]):
        """Esegue un comando che modifica. Se la connessione cade, riconnette e
        controlla dal vivo se era già andato a buon fine prima di ripeterlo."""
        try:
            return action()
        except ConnectionLost:
            conn.connect()
            if done():
                return "ok (verificato dopo riconnessione)"
            return action()

    def _do_item(self, conn: PS5FTP, job: Job, plan: dict, item: dict) -> dict:
        path = item["path"]
        job.current = path
        res: dict = {"path": path, "ok": False}
        why = self._verify_again(conn, item)
        if why:
            res["error"] = f"Non eseguito: l'elemento {why}. Vista aggiornata."
            self.s.request_refresh(path)
            return res
        action = plan["action"]
        try:
            if action == "delete":
                self._delete(conn, job, path, bool(item.get("is_dir")), res)
            else:
                if action == "rename":
                    dst = join(posixpath.dirname(path) or "/", plan["new_name"])
                else:
                    dst = join(plan["dest"], item["name"])
                try:
                    resp = self._safe(conn, lambda: conn.rename(path, dst),
                                      lambda: conn.stat(path) is None and conn.stat(dst) is not None)
                except FTPError as e:
                    if getattr(conn, "is_agent", False) and action == "move" and \
                            getattr(e, "errno", None) == 18:
                        # dischi diversi: la PS5 copia, verifica e poi elimina
                        _move_agent_impl(self, conn, job, path, dst, item, res)
                        job.done = job.total
                        return res
                    raise
                if "background" in str(resp).lower():
                    self._wait_background_move(conn, job, path, dst, item, res)
                else:
                    self.s.apply_move(path, dst)
                    res.update(ok=True, dest=dst)
                job.done += 1
        except ConnectionLost as e:
            res["error"] = str(e)
            self.s.request_refresh(path)
            raise
        except FTPError as e:
            msg = str(e)
            if "cross-device" in msg.lower() or "exdev" in msg.lower():
                msg = ("Spostamento tra dischi diversi non supportato da questo server FTP "
                       "(funziona solo sullo stesso disco). Con il plugin FTP di onionHEN invece è supportato.")
            res["error"] = msg
            self.s.request_refresh(path)
        return res

    def _delete_agent(self, conn, job: Job, path: str, res: dict) -> None:
        _delete_agent_impl(self, conn, job, path, res)

    def _wait_background_move(self, conn: PS5FTP, job: Job, src: str, dst: str,
                              item: dict, res: dict) -> None:
        """Il server (fork drakmor/onionHEN) copia tra dischi in background:
        attendiamo che l'origine sparisca, mostrando l'avanzamento."""
        total = item.get("size") or 0
        job.note = ("La PS5 sta copiando i dati sull'altro disco in background. "
                    "Puoi chiudere questa finestra: lo spostamento continua sulla console.")
        job.unit = "byte"
        job.total, job.done = max(total, 1), 0
        last_change = time.time()
        last = -1
        while not job.cancel.is_set():
            time.sleep(3)
            try:
                gone = conn.stat(src) is None
                if gone:
                    break
                if item.get("is_dir"):
                    d = conn._run(lambda f: f.sendcmd("DSIZ " + dst)) if "DSIZ" in conn.features else ""
                    cur = int(d[3:].strip()) if str(d).startswith("213") else 0
                else:
                    cur = conn.size(dst) or 0
            except (FTPError, ValueError):
                try:
                    conn.connect()
                except FTPError:
                    pass
                continue
            if cur != last:
                last, last_change = cur, time.time()
            job.done = min(cur, job.total)
            job.current = f"{dst} ({_hsize(cur)} di {_hsize(total)})"
            if time.time() - last_change > 600:
                res["error"] = "Nessun avanzamento da 10 minuti: controlla la PS5 e poi fai Riscansiona."
                self.s.request_refresh(posixpath.dirname(src) or "/")
                return
        if job.cancel.is_set():
            res["error"] = ("Smesso di attendere: la PS5 potrebbe continuare lo spostamento in "
                            "background. Fai Riscansiona più tardi.")
            self.s.request_refresh(posixpath.dirname(src) or "/")
            return
        job.done = job.total
        self.s.apply_move(src, dst)
        self.s.request_refresh(dst)
        res.update(ok=True, dest=dst, note="spostato tra dischi (in background dalla PS5)")

    def _delete(self, conn: PS5FTP, job: Job, path: str, is_dir: bool, res: dict) -> None:
        if getattr(conn, "is_agent", False):
            return self._delete_agent(conn, job, path, res)
        if not is_dir:
            self._safe(conn, lambda: conn.delete_file(path), lambda: conn.stat(path) is None)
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
                self._safe(conn, lambda fp=fp: conn.delete_file(fp), lambda fp=fp: conn.stat(fp) is None)
            except ConnectionLost:
                raise
            except FTPError as e:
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
                self._safe(conn, lambda dp=dp: conn.remove_dir(dp), lambda dp=dp: conn.stat(dp) is None)
            except ConnectionLost:
                raise
            except FTPError as e:
                errors.append(f"{dp}: {e}")
                failed_dirs.add(dp)
            job.done += 1
        if job.cancel.is_set():
            res["error"] = "Interrotto: eliminazione parziale."
            self.s.request_refresh(path)
        elif errors:
            res["error"] = f"{len(errors)} elementi non eliminati"
            res["details"] = errors[:50]
            self.s.request_refresh(path)
        else:
            res["ok"] = True
            self.s.apply_remove(path)


class _Cancelled(Exception):
    pass


def _delete_agent_impl(ops: "OpsManager", conn, job: Job, path: str, res: dict) -> None:
    base = job.done

    def progress(count: int, _bytes: int) -> None:
        job.done = base + count
        if job.cancel.is_set():
            raise _Cancelled()
    try:
        r = conn.delete_tree(path, progress)
    except _Cancelled:
        conn.close()            # l'agente si ferma appena se ne accorge
        res["error"] = "Interrotto: eliminazione parziale."
        ops.s.request_refresh(path)
        return
    except ConnectionLost:
        # non sappiamo fin dove è arrivata: si ricontrolla dal vivo
        conn.connect()
        if conn.stat(path) is None:
            res["ok"] = True
            ops.s.apply_remove(path)
            return
        raise
    job.done = base + r["files"] + r["dirs"]
    if r["errors"]:
        res["error"] = f"{r['errors']} elementi non eliminati"
        res["details"] = r["details"][:50]
        ops.s.request_refresh(path)
    else:
        res["ok"] = True
        ops.s.apply_remove(path)


def _move_agent_impl(ops: "OpsManager", conn, job: Job, src: str, dst: str,
                     item: dict, res: dict) -> None:
    total = item.get("size") or 0
    job.note = ("La PS5 copia i dati sull'altro disco, controlla la copia e solo dopo "
                "elimina l'originale. Se interrompi, la copia parziale viene rimossa.")
    job.unit = "byte"
    job.total, job.done = max(total, 1), 0

    def progress(done: int, tot: int) -> None:
        if tot:
            job.total = tot
        job.done = min(done, job.total)
        job.current = f"{dst} ({_hsize(done)} di {_hsize(job.total)})"
        if job.cancel.is_set():
            raise _Cancelled()
    try:
        r = conn.move_tree(src, dst, progress)
    except _Cancelled:
        conn.close()
        res["error"] = "Interrotto: l'originale non è stato toccato (copia parziale rimossa)."
        ops.s.request_refresh(posixpath.dirname(dst) or "/")
        return
    if r["status"] == "ok":
        job.done = job.total
        ops.s.apply_move(src, dst)
        ops.s.request_refresh(dst)
        res.update(ok=True, dest=dst, note="spostato tra dischi dalla PS5")
    elif r["status"] == "deletefail":
        res["error"] = ("Copiato, ma l'originale non è stato eliminato del tutto: "
                        "controlla e cancellalo a mano.")
        ops.s.request_refresh(src)
        ops.s.request_refresh(dst)
    else:
        res["error"] = f"Copia non riuscita, originale intatto. {r.get('error', '')}".strip()
        ops.s.request_refresh(posixpath.dirname(dst) or "/")


def _disk_of(path: str) -> str:
    m = re.match(r"^/mnt/(ext\d+|usb\d+)", path)
    return m.group(1) if m else "internal"


def _hsize(n: int) -> str:
    v = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or u == "TB":
            return f"{v:.1f} {u}" if u != "B" else f"{int(v)} B"
        v /= 1024
    return str(n)


def _count_errors(node: Node) -> int:
    n = 0
    stack = [node]
    while stack:
        x = stack.pop()
        if x.err:
            n += 1
        if x.is_dir and x.children:
            stack.extend(c for c in x.children.values() if c.is_dir)
    return n
