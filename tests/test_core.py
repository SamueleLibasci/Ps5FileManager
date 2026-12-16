"""Test (stdlib unittest): python -m unittest discover -s tests -v"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

_HOME = tempfile.mkdtemp(prefix="ps5space_home_")
os.environ["PS5SPACE_HOME"] = _HOME

from fake_ps5_ftp import FakeFtpServer, build_sample_ps5  # noqa: E402
from ps5space.config import DEFAULTS, Config  # noqa: E402
from ps5space.ftpclient import PS5FTP  # noqa: E402
from ps5space.listing import parse_list_line, parse_mlsd_line  # noqa: E402
from ps5space.ops import protection  # noqa: E402
from ps5space.residues import find_residues, title_ids  # noqa: E402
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

    def test_list_ftpsrv_format(self):
        e = parse_list_line("-rw-rw-rw- 1 0 0 103079215104 Dec 01 10:30 app.pkg")
        self.assertEqual((e.name, e.size, e.is_dir), ("app.pkg", 103079215104, False))
        d = parse_list_line("drwxrwxrwx 3 0 0 4096 Jan 05 08:00 PPSA38500")
        self.assertTrue(d.is_dir)
        self.assertIsNone(parse_list_line("drwxr-xr-x 2 0 0 4096 Jan 05 08:00 ."))

    def test_list_classic_and_links(self):
        e = parse_list_line("-rw-r--r--   1 root  wheel   7340032 Mar 14  2024 brano à è.mp3")
        self.assertEqual(e.name, "brano à è.mp3")
        self.assertEqual(e.size, 7340032)
        l = parse_list_line("lrwxr-xr-x 1 root wheel 11 Jan 01 00:00 data -> /user/data")
        self.assertTrue(l.is_link)
        self.assertEqual(l.name, "data")
        self.assertFalse(l.is_dir)
        n = parse_list_line("-rw-r--r-- 1 user 512 Jan 01 2020 senza_gruppo")
        self.assertEqual((n.name, n.size), ("senza_gruppo", 512))
        dos = parse_list_line("12-01-25  10:30AM       <DIR>          homebrew")
        self.assertTrue(dos.is_dir)
        self.assertIsNone(parse_list_line("total 12"))


class ProtectionTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(protection("/")["level"], "blocked")
        self.assertEqual(protection("/user")["level"], "blocked")
        self.assertEqual(protection("/user/app")["level"], "blocked")
        self.assertEqual(protection("/system/common/lib/x.sprx")["level"], "blocked")
        self.assertEqual(protection("/system_ex/app")["level"], "blocked")
        self.assertEqual(protection("/user/home/1000/savedata")["level"], "blocked")
        self.assertEqual(protection("/mnt/usb0")["level"], "blocked")
        self.assertEqual(protection("/user/app/PPSA38500")["level"], "warn")
        self.assertEqual(protection("/mnt/ext1/user/app/CUSA00001")["level"], "warn")
        self.assertEqual(protection("/data/homebrew/x.ava-part")["level"], "ok")
        self.assertEqual(protection("/mnt/usb0/film/film.mkv")["level"], "ok")
        self.assertEqual(protection("/systemfoo/x")["level"], "ok")
        self.assertEqual(protection("/data/etaHEN/config.ini")["level"], "warn")
        self.assertEqual(protection("/data/etaHEN/games/x")["level"], "ok")

    def test_title_ids(self):
        self.assertEqual(title_ids("GTA6_PPSA38500_v1.00.ava-part"), {"PPSA38500"})
        self.assertEqual(title_ids("cusa-00001 backup"), {"CUSA00001"})


class FakeServerCase(unittest.TestCase):
    variant = "ftpsrv"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="fakeps5_")
        build_sample_ps5(self.root)
        self.srv = FakeFtpServer(self.root, variant=self.variant, denied=("/user/home",)).start()
        self.cfg = Config(os.path.join(tempfile.mkdtemp(), "config.json"))

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def scan(self) -> Tree:
        sc = Scanner("127.0.0.1", self.srv.port, self.cfg.data)
        sc.start()
        sc.join(30)
        self.assertEqual(sc.state, "done", sc.status())
        return sc.tree

    def session(self) -> Session:
        prof = self.cfg.upsert_profile("test", "127.0.0.1", self.srv.port)
        s = Session(self.cfg, prof, auto_scan=True)
        s.scanner.join(30)
        self.assertEqual(s.scanner.state, "done")
        return s

    def run_job(self, s: Session, plan: dict, typed: str = ""):
        job = s.ops.execute(plan["id"], typed)
        for _ in range(200):
            if job.state != "running":
                break
            time.sleep(0.05)
        return job


class ScanTests(FakeServerCase):
    def test_sizes_aliases_exclusions_errors(self):
        t = self.scan()
        self.assertAlmostEqual(t.get("/user/app").size / GB, 141.195, places=2)
        self.assertEqual(t.get("/data").alias_of, "/user/data")
        self.assertTrue(t.get("/mnt/sandbox").excluded)
        self.assertEqual(t.get("/mnt/sandbox").size, 0)
        self.assertIn("Permission denied", t.get("/user/home").err)
        # totale = somma dei figli (alias ed esclusi non contano)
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

    def test_residues(self):
        t = self.scan()
        res = {r["path"]: r for r in find_residues(t, DEFAULTS["residue_roots"])}
        self.assertEqual(res["/user/data/homebrew/GTA6_PPSA38500_v1.00.ava-part"]["kind"], "installer")
        self.assertEqual(res["/user/data/homebrew/PPSA04264-app"]["kind"], "mounted")
        self.assertEqual(res["/user/data/homebrew/PPSA01325"]["kind"], "duplicate")
        self.assertEqual(res["/mnt/usb0/homebrew/CUSA00001_backup.pkg"]["kind"], "installer")
        self.assertNotIn("/user/data/homebrew/PPSA09999", res)   # non installato

    def test_client_uses_cwd_and_accepts_226(self):
        c = PS5FTP("127.0.0.1", self.srv.port).connect()
        names = {e.name for e in c.list_dir("/user/app")}
        self.assertEqual(names, {"PPSA38500", "PPSA01325", "PPSA04264"})
        self.assertIn("CWD /user/app", self.srv.commands)
        c.delete_file("/user/data/etaHEN/games/dummy.txt")   # ftpsrv risponde 226
        self.assertFalse(os.path.exists(os.path.join(self.root, "user/data/etaHEN/games/dummy.txt")))
        c.close()


class OpsTests(FakeServerCase):
    def test_delete_dir_recursive_with_live_verification(self):
        s = self.session()
        target = "/user/data/homebrew/PPSA01325"
        plan = s.ops.prepare("delete", [target])
        self.assertFalse(plan["blocked"])
        self.assertFalse(plan["changed"])
        self.assertEqual(plan["items"][0]["files"], 1)
        job = self.run_job(s, plan)
        self.assertEqual(job.state, "done", job.to_dict())
        self.assertTrue(job.results[0]["ok"], job.results)
        self.assertFalse(os.path.exists(os.path.join(self.root, target.lstrip("/"))))
        self.assertIsNone(s.tree.get(target))

    def test_changed_outside_app_is_detected(self):
        s = self.session()
        target = "/mnt/usb0/film"
        # qualcuno aggiunge un file fuori dall'app (es. PS5Upload)
        with open(os.path.join(self.root, "mnt/usb0/film/nuovo.mkv"), "wb") as f:
            f.truncate(1 * GB)
        plan = s.ops.prepare("delete", [target])
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["items"][0]["files"], 2)
        self.assertEqual(s.tree.get(target).nfiles, 2)    # vista aggiornata dal vivo

    def test_vanished_item_not_acted_upon(self):
        s = self.session()
        target = "/mnt/usb0/film/film.mkv"
        plan = s.ops.prepare("delete", [target])
        # sparisce/cambia tra conferma ed esecuzione
        os.remove(os.path.join(self.root, target.lstrip("/")))
        with open(os.path.join(self.root, target.lstrip("/")), "wb") as f:
            f.truncate(123)
        job = self.run_job(s, plan)
        self.assertFalse(job.results[0]["ok"])
        self.assertIn("cambiato", job.results[0]["error"])
        self.assertTrue(os.path.exists(os.path.join(self.root, target.lstrip("/"))))

    def test_system_blocked_and_game_needs_typed_confirm(self):
        s = self.session()
        plan = s.ops.prepare("delete", ["/system/common/lib/libkernel.sprx"])
        self.assertTrue(plan["blocked"])
        with self.assertRaises(ValueError):
            s.ops.execute(plan["id"])
        plan = s.ops.prepare("delete", ["/user/app/PPSA04264"])
        self.assertTrue(plan["needs_typed_confirm"])
        with self.assertRaises(ValueError):
            s.ops.execute(plan["id"], "si")
        self.assertTrue(os.path.exists(os.path.join(self.root, "user/app/PPSA04264")))

    def test_rename_and_move(self):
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
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "user/data/etaHEN/games/GTA6_PPSA38500_v1.00_OLD.ava-part")))
        # destinazione inesistente => bloccato
        plan = s.ops.prepare("move", ["/mnt/usb0/film"], dest="/mnt/usb0/non_esiste")
        self.assertTrue(plan["blocked"])

    def test_listing_follows_alias(self):
        s = self.session()
        l = s.listing("/data/homebrew")
        self.assertEqual(l["path"], "/user/data/homebrew")
        self.assertTrue(l["exists"])


class NoMlsdScanTests(ScanTests):
    """Stessi test con un server senza MLSD (fallback a LIST)."""
    variant = "nomlsd"


if __name__ == "__main__":
    unittest.main()
