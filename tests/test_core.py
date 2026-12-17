"""Test (stdlib unittest): python -m unittest discover -s tests -v

I test di scansione e operazioni girano contro tre server finti:
ftpsrv originale, plugin FTP di onionHEN (fork drakmor) e un server solo-LIST.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

_HOME = tempfile.mkdtemp(prefix="ps5space_home_")
os.environ["PS5SPACE_HOME"] = _HOME

from fake_ps5_ftp import FakeFtpServer, build_sample_ps5  # noqa: E402
from ps5space.config import Config  # noqa: E402
from ps5space.ftpclient import ConnectionLost, FTPError, PS5FTP, find_port, probe  # noqa: E402
from ps5space.listing import parse_list_line, parse_mlsd_line  # noqa: E402
from ps5space.ops import protection  # noqa: E402
from ps5space.ps5info import parse_param_json, parse_param_sfo  # noqa: E402
from ps5space.residues import title_ids  # noqa: E402
from ps5space.scanner import Scanner  # noqa: E402
from ps5space.session import Session  # noqa: E402
from ps5space.tree import Tree  # noqa: E402

GB = 1024 ** 3


class ListingTests(unittest.TestCase):
    def test_mlsd_ftpsrv(self):
        e = parse_mlsd_line("type=file;size=1234;modify=20251201103000; nome con spazi;e punto.txt")
        self.assertEqual(e.name, "nome con spazi;e punto.txt")
        self.assertFalse(e.is_dir)
        self.assertEqual(e.size, 1234)
        self.assertIsNotNone(e.mtime)
        self.assertIsNone(parse_mlsd_line("type=dir;size=4096;modify=20251201103000; ."))
        self.assertIsNone(parse_mlsd_line("type=dir;size=4096;modify=20251201103000; .."))
        d = parse_mlsd_line("type=dir;size=4096;modify=20251201103000; app")
        self.assertTrue(d.is_dir)
        self.assertEqual(d.size, 0)
        self.assertIsNone(parse_mlsd_line("type=cdir;modify=20251201103000; /user"))

    def test_mlsd_onionhen_fork(self):
        l = parse_mlsd_line("type=OS.unix=slink:/user/data;unique=5.2;size=10;modify=20250101000000;"
                            "unix.mode=0777;unix.uid=0;unix.gid=0; data")
        self.assertTrue(l.is_link)
        self.assertEqual(l.link_target, "/user/data")
        self.assertFalse(l.is_dir)
        f = parse_mlsd_line("type=file;unique=5.3;size=99;modify=20250101000000;unix.mode=0644;"
                            "unix.uid=0;unix.gid=0; a.txt")
        self.assertEqual((f.name, f.size), ("a.txt", 99))
        self.assertIsNone(parse_mlsd_line("type=pdir;unique=1.1;size=0;modify=20250101000000; .."))

    def test_list_formats(self):
        e = parse_list_line("-rw-rw-rw- 1 0 0 103079215104 Dec 01 10:30 app.pkg")
        self.assertEqual((e.name, e.size, e.is_dir), ("app.pkg", 103079215104, False))
        d = parse_list_line("drwxrwxrwx 3 0 0 4096 Jan  5 08:00 PPSA38500")
        self.assertTrue(d.is_dir)
        self.assertEqual(d.name, "PPSA38500")
        y = parse_list_line("-rw-r--r-- 1 0 0 512 Jan  5  2024 vecchio.txt")
        self.assertEqual(y.name, "vecchio.txt")
        self.assertIsNone(parse_list_line("drwxr-xr-x 2 0 0 4096 Jan 05 08:00 ."))
        e = parse_list_line("-rw-r--r--   1 root  wheel   7340032 Mar 14  2024 brano à è.mp3")
        self.assertEqual(e.name, "brano à è.mp3")
        l = parse_list_line("lrwxr-xr-x 1 root wheel 11 Jan 01 00:00 data -> /user/data")
        self.assertTrue(l.is_link)
        self.assertEqual((l.name, l.link_target), ("data", "/user/data"))
        n = parse_list_line("-rw-r--r-- 1 user 512 Jan 01 2020 senza_gruppo")
        self.assertEqual((n.name, n.size), ("senza_gruppo", 512))
        dos = parse_list_line("12-01-25  10:30AM       <DIR>          homebrew")
        self.assertTrue(dos.is_dir)
        self.assertIsNone(parse_list_line("total 12"))


class MiscTests(unittest.TestCase):
    def test_protection(self):
        self.assertEqual(protection("/")["level"], "blocked")
        self.assertEqual(protection("/user")["level"], "blocked")
        self.assertEqual(protection("/user/app")["level"], "blocked")
        self.assertEqual(protection("/system/common/lib/x.sprx")["level"], "blocked")
        self.assertEqual(protection("/system_ex/app/PPSA04264")["level"], "blocked")
        self.assertEqual(protection("/user/home/1000/savedata")["level"], "blocked")
        self.assertEqual(protection("/mnt/usb0")["level"], "blocked")
        self.assertEqual(protection("/mnt/shadowmnt/x")["level"], "blocked")
        self.assertEqual(protection("/user/app/PPSA38500")["level"], "warn")
        self.assertEqual(protection("/mnt/ext1/user/app/CUSA00001")["level"], "warn")
        self.assertEqual(protection("/data/homebrew/x.ava-part")["level"], "ok")
        self.assertEqual(protection("/mnt/usb0/film/film.mkv")["level"], "ok")
        self.assertEqual(protection("/systemfoo/x")["level"], "ok")
        self.assertEqual(protection("/data/etaHEN/config.ini")["level"], "warn")
        self.assertEqual(protection("/data/etaHEN/games/x")["level"], "ok")
        self.assertEqual(protection("/data/OnionHEN/plugins/x.elf")["level"], "warn")
        self.assertEqual(protection("/data/shadowmount/config.ini")["level"], "warn")
        src = {"/user/data/homebrew/GAME": "PPSA04264"}
        self.assertEqual(protection("/user/data/homebrew/GAME", False, src)["level"], "warn")
        self.assertEqual(protection("/user/data/homebrew/GAME/eboot.bin", False, src)["level"], "warn")
        self.assertEqual(protection("/user/data/homebrew", False, src)["level"], "warn")
        self.assertEqual(protection("/user/data/homebrew/ALTRO", False, src)["level"], "ok")

    def test_title_ids_and_params(self):
        self.assertEqual(title_ids("GTA6_PPSA38500_v1.00.ava-part"), {"PPSA38500"})
        self.assertEqual(title_ids("cusa-00001 backup"), {"CUSA00001"})
        self.assertEqual(parse_param_json(json.dumps({"localizedParameters": {
            "defaultLanguage": "en-US", "en-US": {"titleName": "X"}}}).encode()), "X")
        # SFO minimale con chiave TITLE
        key = b"TITLE\x00"
        val = "Gioco PS4".encode() + b"\x00"
        hdr_size = 20 + 16
        key_off = hdr_size
        data_off = key_off + len(key) + 2
        sfo = b"\x00PSF" + (0x101).to_bytes(4, "little") + key_off.to_bytes(4, "little") + \
            data_off.to_bytes(4, "little") + (1).to_bytes(4, "little")
        sfo += (0).to_bytes(2, "little") + (0x0204).to_bytes(2, "little") + len(val).to_bytes(4, "little") + \
            len(val).to_bytes(4, "little") + (0).to_bytes(4, "little")
        sfo += key + b"\x00\x00" + val
        self.assertEqual(parse_param_sfo(sfo), "Gioco PS4")
        self.assertIsNone(parse_param_sfo(b"garbage"))

    def test_config_survives_bad_file(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "config.json")
        with open(p, "w") as f:
            f.write("{ non è json")
        c = Config(p)
        self.assertEqual(c["default_port"], 1337)


class FakeServerCase(unittest.TestCase):
    variant = "ftpsrv"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="fakeps5_")
        build_sample_ps5(self.root)
        self.srv = FakeFtpServer(self.root, variant=self.variant, denied=("/user/home",),
                                 bg_delay=0.5).start()
        self.cfg = Config(os.path.join(tempfile.mkdtemp(), "config.json"))

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def local(self, p: str) -> str:
        return os.path.join(self.root, p.lstrip("/"))

    def scan(self) -> Tree:
        sc = Scanner("127.0.0.1", self.srv.port, self.cfg.data)
        sc.start()
        sc.join(60)
        self.assertEqual(sc.state, "done", sc.status())
        return sc.tree

    def session(self) -> Session:
        prof = self.cfg.upsert_profile("test", "127.0.0.1", self.srv.port)
        s = Session(self.cfg, prof, auto_scan=True)
        s.scanner.join(60)
        self.assertEqual(s.scanner.state, "done", s.scanner.status())
        return s

    def run_job(self, s: Session, plan: dict, typed: str = "", wait: float = 20):
        job = s.ops.execute(plan["id"], typed)
        t0 = time.time()
        while job.state == "running" and time.time() - t0 < wait:
            time.sleep(0.05)
        return job


class ScanTests(FakeServerCase):
    def test_sizes_aliases_exclusions_errors(self):
        t = self.scan()
        self.assertAlmostEqual(t.get("/user/app").size / GB, 141.0, delta=0.01)
        self.assertEqual(t.get("/data").alias_of, "/user/data")
        self.assertEqual(t.get("/original_user").alias_of, "/user")   # non contato due volte
        self.assertTrue(t.get("/mnt/sandbox").excluded)
        self.assertTrue(t.get("/mnt/shadowmnt").excluded)
        self.assertEqual(t.get("/system_ex/app/PPSA04264").alias_of, "(mount)")
        self.assertLess(t.get("/system_ex").size, 1 * GB)      # il mirror da 30 GB non conta
        if self.variant != "agent":   # (l'agente di test gira come root: legge tutto)
            self.assertIn("Permission denied", t.get("/user/home").err)
        self.assertEqual(t.root.size, sum(c.size for c in t.root.children.values() if not c.alias_of))
        self.assertIsNotNone(t.get("/user/data/Musica con spazi/brano à è.mp3"))

    def test_cache_roundtrip(self):
        t = self.scan()
        p = os.path.join(_HOME, "c.json")
        t.save(p)
        t2 = Tree.load(p)
        self.assertEqual(t2.root.size, t.root.size)
        self.assertEqual(t2.root.nfiles, t.root.nfiles)
        self.assertEqual(t2.get("/data").alias_of, "/user/data")

    def test_games_shadowmount_and_residues(self):
        s = self.session()
        names = s.game_names()
        self.assertEqual(names.get("PPSA38500"), "Grand Theft Auto VI")
        self.assertEqual(names.get("PPSA01325"), "Gioco Esempio (IT)")
        self.assertEqual(names.get("PPSA05555"), "Gioco da USB")     # da app.db
        self.assertEqual(names.get("CUSA00001"), "Gioco PS4")        # PS4 su memoria estesa
        src = s.mount_sources()
        self.assertEqual(src.get("/user/data/homebrew/PPSA04264-app"), "PPSA04264")
        self.assertEqual(src.get("/mnt/usb0/homebrew/PPSA05555.ffpkg"), "PPSA05555")
        res = {r["path"]: r for r in s.residues}
        r = res["/user/data/homebrew/PPSA04264-app"]
        self.assertEqual((r["kind"], r["certain"], r["reclaimable"]), ("mounted", True, False))
        r = res["/mnt/usb0/homebrew/PPSA05555.ffpkg"]
        self.assertEqual((r["kind"], r["reclaimable"]), ("mounted", False))   # immagine in uso!
        self.assertEqual(res["/user/data/homebrew/GTA6_PPSA38500_v1.00.ava-part"]["kind"], "installer")
        self.assertEqual(res["/user/data/homebrew/PPSA01325"]["kind"], "duplicate")
        self.assertEqual(res["/mnt/usb0/homebrew/CUSA00001_backup.pkg"]["kind"], "installer")
        self.assertNotIn("/user/data/homebrew/PPSA09999", res)
        games = {g["title_id"]: g for g in s.games()}
        self.assertEqual(games["PPSA04264"]["mode"], "ShadowMount")
        self.assertAlmostEqual(games["PPSA04264"]["total"] / GB, 30.06, delta=0.1)
        l = s.listing("/data/homebrew")
        self.assertEqual(l["path"], "/user/data/homebrew")
        kid = {k["name"]: k for k in l["children"]}
        self.assertEqual(kid["PPSA04264-app"]["mount_of"], "PPSA04264")
        self.assertEqual(kid["PPSA04264-app"]["protection"], "warn")
        self.assertEqual(kid["GTA6_PPSA38500_v1.00.ava-part"]["game"], "Grand Theft Auto VI")

    def test_live_refresh_keeps_aliases(self):
        s = self.session()
        before = s.tree.root.size
        self.assertTrue(s.refresh_path("/")["ok"])
        self.assertEqual(s.tree.get("/data").alias_of, "/user/data")
        self.assertEqual(s.tree.get("/original_user").alias_of, "/user")
        self.assertEqual(s.tree.root.size, before)     # niente doppio conteggio

    def test_partial_scan_is_kept_but_marked(self):
        """Connessione persa a metà della PRIMA scansione: i dati letti restano
        visibili (incompleti) e nessun residuo viene proposto come eliminabile."""
        self.cfg.data["scan_workers"] = 1
        orig_scan, orig_rec = Scanner._scan_dir, Scanner._reconnect

        def boom(sc, conn, node, path, depth):
            if path == "/user/data/homebrew/PPSA01325":
                raise ConnectionLost("simulata")
            return orig_scan(sc, conn, node, path, depth)
        Scanner._scan_dir, Scanner._reconnect = boom, (lambda sc, conn: False)
        try:
            prof = self.cfg.upsert_profile("test", "127.0.0.1", self.srv.port)
            s = Session(self.cfg, prof, auto_scan=True)
            s.scanner.join(60)
        finally:
            Scanner._scan_dir, Scanner._reconnect = orig_scan, orig_rec
        self.assertEqual(s.scanner.state, "failed")
        self.assertIsNotNone(s.tree)
        self.assertTrue(s.tree.meta.get("partial"))
        self.assertIn("connessione", s.tree.get("/user/data/homebrew/PPSA01325").err)
        self.assertGreater(s.tree.root.size, 0)
        self.assertTrue(s.status()["meta"]["partial"])
        self.assertFalse(any(r["reclaimable"] for r in s.residues))

    def test_client_basics(self):
        c = PS5FTP("127.0.0.1", self.srv.port).connect()
        names = {e.name for e in c.list_dir("/user/app")}
        self.assertEqual(names, {"PPSA38500", "PPSA01325", "PPSA04264", "PPSA05555"})
        self.assertIn("CWD /user/app", self.srv.commands)
        c.delete_file("/user/data/etaHEN/games/dummy.txt")   # 226 (ftpsrv) o 250 (onion)
        self.assertFalse(os.path.exists(self.local("/user/data/etaHEN/games/dummy.txt")))
        self.assertIsNone(c.stat("/non/esiste/proprio"))
        with self.assertRaises(FTPError):
            c.stat("/user/home/10000000")     # padre non leggibile: NON "non esiste"
        self.assertEqual(c.read_small("/user/app/PPSA04264/mount.lnk").strip(),
                         b"/data/homebrew/PPSA04264-app")
        c.close()


class OpsTests(FakeServerCase):
    def test_delete_dir_recursive_with_live_verification(self):
        s = self.session()
        target = "/user/data/homebrew/PPSA01325"
        plan = s.ops.prepare("delete", [target])
        self.assertFalse(plan["blocked"], plan)
        self.assertFalse(plan["changed"])
        self.assertEqual(plan["items"][0]["files"], 1)
        job = self.run_job(s, plan)
        self.assertEqual(job.state, "done", job.to_dict())
        self.assertTrue(job.results[0]["ok"], job.results)
        self.assertFalse(os.path.exists(self.local(target)))
        self.assertIsNone(s.tree.get(target))

    def test_changed_outside_app_is_detected(self):
        s = self.session()
        target = "/mnt/usb0/film"
        with open(self.local("/mnt/usb0/film/nuovo.mkv"), "wb") as f:
            f.truncate(1 * GB)
        plan = s.ops.prepare("delete", [target])
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["items"][0]["files"], 2)
        self.assertEqual(s.tree.get(target).nfiles, 2)

    def test_vanished_item_not_acted_upon(self):
        s = self.session()
        target = "/mnt/usb0/film/film.mkv"
        plan = s.ops.prepare("delete", [target])
        os.remove(self.local(target))
        with open(self.local(target), "wb") as f:
            f.truncate(123)
        job = self.run_job(s, plan)
        self.assertFalse(job.results[0]["ok"])
        self.assertIn("cambiato", job.results[0]["error"])
        self.assertTrue(os.path.exists(self.local(target)))

    def test_protections(self):
        s = self.session()
        plan = s.ops.prepare("delete", ["/system/common/lib/libkernel.sprx"])
        self.assertTrue(plan["blocked"])
        with self.assertRaises(ValueError):
            s.ops.execute(plan["id"])
        plan = s.ops.prepare("delete", ["/user/app/PPSA38500"])
        self.assertTrue(plan["needs_typed_confirm"])
        with self.assertRaises(ValueError):
            s.ops.execute(plan["id"], "si")
        self.assertTrue(os.path.exists(self.local("/user/app/PPSA38500")))
        # sorgente ShadowMount: serve la conferma scritta
        plan = s.ops.prepare("delete", ["/data/homebrew/PPSA04264-app"])
        self.assertTrue(plan["needs_typed_confirm"])
        self.assertIn("ShadowMount", plan["items"][0]["protection"]["reason"])

    def test_rename_and_move_same_disk(self):
        s = self.session()
        src = "/user/data/homebrew/GTA6_PPSA38500_v1.00.ava-part"
        plan = s.ops.prepare("rename", [src], new_name="GTA6_PPSA38500_v1.00_OLD.ava-part")
        job = self.run_job(s, plan)
        self.assertTrue(job.results[0]["ok"], job.results)
        new = "/user/data/homebrew/GTA6_PPSA38500_v1.00_OLD.ava-part"
        self.assertIsNotNone(s.tree.get(new))
        self.assertIsNone(s.tree.get(src))
        plan = s.ops.prepare("move", [new], dest="/user/data/etaHEN/games")
        self.assertFalse(plan["blocked"], plan["problems"])
        job = self.run_job(s, plan)
        self.assertTrue(job.results[0]["ok"], job.results)
        self.assertTrue(os.path.exists(self.local(
            "/user/data/etaHEN/games/GTA6_PPSA38500_v1.00_OLD.ava-part")))
        plan = s.ops.prepare("move", ["/mnt/usb0/film"], dest="/mnt/usb0/non_esiste")
        self.assertTrue(plan["blocked"])
        with self.assertRaises(ValueError):
            s.ops.prepare("rename", ["/mnt/usb0/film"], new_name="a/b")

    def test_shadowmount_protection_is_verified_live(self):
        s = self.session()
        target = "/user/data/homebrew/PPSA09999"
        self.assertEqual(s.ops.prepare("delete", [target])["needs_typed_confirm"], False)
        # ShadowMount monta PPSA09999 DOPO la scansione: la cache non lo sa
        os.makedirs(self.local("/user/app/PPSA09999"))
        with open(self.local("/user/app/PPSA09999/mount.lnk"), "w") as f:
            f.write("/data/homebrew/PPSA09999\n")
        plan = s.ops.prepare("delete", [target])
        self.assertTrue(plan["needs_typed_confirm"])
        self.assertEqual(plan["items"][0]["protection"]["level"], "warn")
        self.assertIn("ShadowMount", plan["items"][0]["protection"]["reason"])

    def test_move_other_disk(self):
        s = self.session()
        plan = s.ops.prepare("move", ["/mnt/usb0/film"], dest="/user/data/homebrew")
        self.assertFalse(plan["blocked"], plan["problems"])
        self.assertTrue(any("ALTRO disco" in w for w in plan["warnings"]))
        job = self.run_job(s, plan, wait=30)
        if self.variant in ("onion", "agent"):
            # onion: copia in background; agente: copia, verifica ed elimina
            self.assertTrue(job.results[0]["ok"], job.to_dict())
            self.assertTrue(os.path.exists(self.local("/user/data/homebrew/film/film.mkv")))
            self.assertIsNotNone(s.tree.get("/user/data/homebrew/film"))
        else:
            self.assertFalse(job.results[0]["ok"])
            self.assertIn("dischi diversi", job.results[0]["error"])
            self.assertTrue(os.path.exists(self.local("/mnt/usb0/film/film.mkv")))


class OnionScanTests(ScanTests):
    variant = "onion"

    def test_disk_space(self):
        s = self.session()
        st = {d["path"]: d for d in s.summary()["storages"]}
        self.assertEqual(st["/user"]["free"], 123456789012)
        self.assertEqual(st["/user"]["total"], 825000000000)
        self.assertTrue(s.tree.get("/data").is_link)
        self.assertTrue(s.tree.get("/proc").excluded)


class OnionOpsTests(OpsTests):
    variant = "onion"


class NoMlsdScanTests(ScanTests):
    variant = "nomlsd"


# ---------------------------------------------------------------- agente
_AGENT_BIN = None


def _build_agent() -> str | None:
    global _AGENT_BIN
    if _AGENT_BIN is None:
        out = os.path.join(tempfile.mkdtemp(prefix="agent_"), "agent-host")
        import subprocess
        try:
            subprocess.run(["cc", "-O1", "-pthread", "-o", out,
                            os.path.join(ROOT, "payload", "agent.c")],
                           check=True, capture_output=True, timeout=120)
            _AGENT_BIN = out
        except (OSError, subprocess.SubprocessError):
            _AGENT_BIN = ""
    return _AGENT_BIN or None


class _AgentProc:
    def __init__(self, root: str):
        import socket
        import subprocess
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.p = subprocess.Popen([_build_agent(), "--root", root, "--port", str(self.port),
                                   "--fake-devices"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        self.p.stdout.readline()        # "listening PORT"

    def stop(self):
        self.p.kill()
        self.p.wait()
        self.p.stdout.close()


class AgentMixin:
    variant = "agent"

    def setUp(self):
        if not _build_agent():
            self.skipTest("compilatore C non disponibile")
        import ps5space.agent as agentmod
        self.root = tempfile.mkdtemp(prefix="fakeps5_")
        build_sample_ps5(self.root)
        self.srv = _AgentProc(self.root)
        self._old_port = agentmod.AGENT_PORT
        agentmod.AGENT_PORT = self.srv.port
        self.cfg = Config(os.path.join(tempfile.mkdtemp(), "config.json"))

    def tearDown(self):
        import ps5space.agent as agentmod
        agentmod.AGENT_PORT = self._old_port
        self.srv.stop()
        shutil.rmtree(self.root, ignore_errors=True)


class AgentScanTests(AgentMixin, ScanTests):
    def test_client_basics(self):
        from ps5space.agent import AgentClient
        c = AgentClient("127.0.0.1", self.srv.port).connect()
        self.assertEqual({e.name for e in c.list_dir("/user/app")},
                         {"PPSA38500", "PPSA01325", "PPSA04264", "PPSA05555"})
        self.assertIsNone(c.stat("/non/esiste/proprio"))
        self.assertEqual(c.read_small("/user/app/PPSA04264/mount.lnk").strip(),
                         b"/data/homebrew/PPSA04264-app")
        with self.assertRaises(FTPError):
            c.rename("/user/app", "/user/x")             # protetto anche dall'agente
        d = c.disk_info("/user/data/homebrew")
        self.assertGreater(d["total"], 0)
        self.assertIn("free", d)
        c.close()

    def test_partial_scan_is_kept_but_marked(self):
        self.skipTest("non applicabile: l'agente scansiona in un'unica richiesta")

    def test_disk_space_and_speed(self):
        s = self.session()
        self.assertEqual(s.tree.meta["listing_mode"], "agente")
        st = {d["path"]: d for d in s.summary()["storages"]}
        self.assertGreater(st["/user"]["total"], 0)       # spazio libero ora disponibile
        self.assertIsNotNone(st["/user"]["free"])
        self.assertTrue(s.tree.get("/mnt/shadowmnt").excluded)


class AgentOpsTests(AgentMixin, OpsTests):
    pass


class AgentLoaderTests(unittest.TestCase):
    """Finto caricatore ELF (porta 9021 della PS5): riceve l'agente e lo avvia."""

    def setUp(self):
        import socket
        import ps5space.agent as agentmod
        if not _build_agent():
            self.skipTest("compilatore C non disponibile")
        self.agentmod = agentmod
        self.root = tempfile.mkdtemp()
        build_sample_ps5(self.root)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.agent_port = s.getsockname()[1]
        s.close()
        self.loader = socket.socket()
        self.loader.bind(("127.0.0.1", 0))
        self.loader.listen(4)
        self.received: list[int] = []
        self.procs: list = []
        self._old = (agentmod.AGENT_PORT, agentmod.ELFLDR_PORT, agentmod.AUTO_SEND)
        agentmod.AGENT_PORT = self.agent_port
        agentmod.ELFLDR_PORT = self.loader.getsockname()[1]
        agentmod.AUTO_SEND = True
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import subprocess
        while True:
            try:
                c, _ = self.loader.accept()
            except OSError:
                return
            data = b""
            while True:
                b = c.recv(65536)
                if not b:
                    break
                data += b
            c.close()
            self.received.append(len(data))
            if data[:4] == b"\x7fELF":
                self.procs.append(subprocess.Popen(
                    [_build_agent(), "--root", self.root, "--port", str(self.agent_port)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    def tearDown(self):
        a = self.agentmod
        a.AGENT_PORT, a.ELFLDR_PORT, a.AUTO_SEND = self._old
        self.loader.close()
        for p in self.procs:
            p.kill()
            p.wait()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_ensure_agent_sends_payload(self):
        res = self.agentmod.ensure_agent("127.0.0.1", wait=10)
        self.assertTrue(res["sent"], res)
        self.assertEqual(res["version"], self.agentmod.AGENT_VERSION)
        self.assertEqual(len(self.received), 1)       # nessuna connessione vuota di prova
        self.assertGreater(self.received[0], 1000)
        again = self.agentmod.ensure_agent("127.0.0.1", wait=10)
        self.assertFalse(again["sent"])                # già attivo: non lo reinvia

    def test_client_resends_after_reboot(self):
        # PS5 riavviata: l'agente non c'è più, il client lo reinvia da solo
        c = self.agentmod.AgentClient("127.0.0.1").connect()
        self.assertTrue(c.df())
        c.close()
        self.assertEqual(len(self.received), 1)

    def test_no_resend_when_disabled(self):
        self.agentmod.AUTO_SEND = False
        with self.assertRaises(FTPError):
            self.agentmod.AgentClient("127.0.0.1").connect()
        self.assertEqual(self.received, [])


class PortAndServerTests(FakeServerCase):
    variant = "onion"

    def test_probe_and_find_port(self):
        self.assertTrue(probe("127.0.0.1", self.srv.port).startswith("220"))
        self.assertIsNone(probe("127.0.0.1", 1, 0.5))
        self.assertEqual(find_port("127.0.0.1", self.srv.port, 1.0), self.srv.port)

    def test_http_api_end_to_end(self):
        from ps5space.server import App, serve
        import ps5space.agent as agentmod
        # nessun agente/caricatore reale sul PC dei test: porte chiuse
        old = (agentmod.AGENT_PORT, agentmod.ELFLDR_PORT)
        agentmod.AGENT_PORT, agentmod.ELFLDR_PORT = 1, 1
        self.addCleanup(lambda: setattr(agentmod, "AGENT_PORT", old[0]))
        self.addCleanup(lambda: setattr(agentmod, "ELFLDR_PORT", old[1]))
        app = App(self.cfg, auto_scan=True)
        httpd = serve(app, port=18765)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def call(method, path, body=None, token=app.token):
            req = urllib.request.Request(base + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"X-Token": token, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            html = urllib.request.urlopen(base + "/", timeout=5).read().decode()
            self.assertIn(app.token, html)
            self.assertEqual(call("GET", "/api/state", token="sbagliato")[0], 403)
            # porta sbagliata: deve trovare da solo quella giusta
            import ps5space.ftpclient as fc
            fc.COMMON_PORTS = [1337, 2121, self.srv.port]
            code, st = call("POST", "/api/connect", {"host": "127.0.0.1", "port": 1, "name": "PS5"})
            self.assertEqual(code, 200, st)
            self.assertEqual(st["connect"]["port"], self.srv.port)
            app.session.scanner.join(60)
            code, l = call("GET", "/api/list?path=/data")
            self.assertEqual(l["path"], "/user/data")
            code, g = call("GET", "/api/games")
            self.assertTrue(any(x["name"] == "Grand Theft Auto VI" for x in g["games"]))
            code, r = call("GET", "/api/residues")
            self.assertTrue(r["residues"])
            code, plan = call("POST", "/api/prepare", {"action": "delete",
                                                      "paths": ["/user/data/homebrew/PPSA01325"]})
            self.assertEqual(code, 200, plan)
            code, job = call("POST", "/api/execute", {"plan_id": plan["id"]})
            self.assertEqual(code, 200, job)
            for _ in range(100):
                code, j = call("GET", "/api/job?id=" + job["id"])
                if j["state"] != "running":
                    break
                time.sleep(0.1)
            self.assertEqual(j["state"], "done", j)
            code, t = call("POST", "/api/test", {"host": "127.0.0.1", "port": self.srv.port})
            self.assertTrue(t["ok"], t)
            self.assertIn("report", t)
            # IP che non risponde e nessuna cache: errore chiaro, nessun crash
            code, e = call("POST", "/api/connect", {"host": "127.0.0.2", "port": 1})
            self.assertEqual(code, 400)
            self.assertIn("non risponde", e["error"])
        finally:
            httpd.shutdown()
            if app.session:
                app.session.close()


if __name__ == "__main__":
    unittest.main()
