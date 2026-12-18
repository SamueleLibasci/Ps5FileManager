"""Versione payload: interfaccia servita dall'agente (porta HTTP) e logica in
local.js. Il test di browser parte solo se ci sono Node.js e Playwright."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAYLOAD = os.path.join(ROOT, "payload")


def _build() -> str | None:
    out = os.path.join(tempfile.mkdtemp(prefix="agentweb_"), "agent-host")
    try:
        subprocess.run(["cc", "-O1", "-pthread", "-o", out, os.path.join(PAYLOAD, "agent.c")],
                       check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return out


def _free_pair() -> int:
    for _ in range(50):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
        if p > 60000:
            continue
        try:
            with socket.socket() as s2:
                s2.bind(("127.0.0.1", p + 1))
            return p
        except OSError:
            continue
    raise RuntimeError("nessuna coppia di porte libera")


def _write(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


def make_fixture(root: str) -> None:
    w = lambda p, d: _write(os.path.join(root, p), d)  # noqa: E731
    w("user/app/PPSA00001/eboot.bin", b"x" * 1000)
    w("user/appmeta/PPSA00001/param.json", json.dumps(
        {"localizedParameters": {"defaultLanguage": "en-US", "en-US": {"titleName": "Gioco Uno"}}}))
    w("user/app/PPSA00002/mount.lnk", "/data/homebrew/PPSA00002-app\n")
    w("user/data/homebrew/PPSA00001_old/eboot.bin", b"y" * 1000)
    w("user/data/homebrew/PPSA00002-app/eboot.bin", b"z" * 5000)
    w("user/data/stuff/a.txt", "a")
    w("user/data/stuff/b.txt", "bb")
    w("user/data/stuff/grows.bin", "123")
    w("user/data/stuff/dir/c.txt", "c")
    w("user/data/stuff/dir/sub/d.txt", "d")
    w("system/x", "sistema")
    os.makedirs(os.path.join(root, "mnt/usb0/homebrew"), exist_ok=True)
    os.symlink("user/data", os.path.join(root, "data"))
    db = os.path.join(root, "system_data/priv/mms/app.db")
    os.makedirs(os.path.dirname(db), exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tbl_appbrowse(titleId TEXT, titleName TEXT)")
    con.execute("INSERT INTO tbl_appbrowse VALUES ('PPSA00002', 'Gioco Due DB')")
    con.commit()
    con.close()


class WebUiAssetsTest(unittest.TestCase):
    def test_webui_h_is_up_to_date(self):
        r = subprocess.run(["python3", os.path.join(PAYLOAD, "gen_webui.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class PayloadServerTest(unittest.TestCase):
    """Server HTTP dell'agente: file dell'interfaccia e controlli di sicurezza."""

    @classmethod
    def setUpClass(cls):
        cls.exe = _build()
        if not cls.exe:
            raise unittest.SkipTest("compilatore C non disponibile")
        cls.root = tempfile.mkdtemp(prefix="ps5web_")
        make_fixture(cls.root)
        cls.port = _free_pair()
        cls.proc = subprocess.Popen([cls.exe, "--root", cls.root, "--port", str(cls.port), "--fake-devices"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.web = cls.port + 1
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.web), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait()
        shutil.rmtree(cls.root, ignore_errors=True)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.web, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_index_served_gzip_with_local_js(self):
        import gzip
        r, data = self.req("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        html = gzip.decompress(data).decode()
        self.assertIn('<script src="/local.js"></script>', html)
        self.assertIn('content="payload"', html)
        self.assertNotIn("__VERSION__", html)

    def test_command_needs_custom_header(self):
        r, _ = self.req("POST", "/cmd", b"HELLO\n")
        self.assertEqual(r.status, 403)

    def test_command_ok(self):
        r, data = self.req("POST", "/cmd", b"HELLO\n", {"X-PS5Space": "1"})
        self.assertEqual(r.status, 200)
        self.assertTrue(data.startswith(b"OK\n"))
        self.assertIn(b"KP\tok", data)

    def test_dns_rebinding_and_origin_refused(self):
        r, _ = self.req("POST", "/cmd", b"HELLO\n", {"X-PS5Space": "1", "Host": "evil.example"})
        self.assertEqual(r.status, 403)
        r, _ = self.req("POST", "/cmd", b"HELLO\n", {"X-PS5Space": "1", "Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)

    def test_bye_refused_over_web(self):
        r, _ = self.req("POST", "/cmd", b"BYE\n", {"X-PS5Space": "1"})
        self.assertEqual(r.status, 403)
        r, data = self.req("POST", "/cmd", b"HELLO\n", {"X-PS5Space": "1"})
        self.assertEqual(r.status, 200)       # l'agente è ancora vivo

    def test_unknown_file_404(self):
        r, _ = self.req("GET", "/../../etc/passwd")
        self.assertEqual(r.status, 404)


class TileTest(unittest.TestCase):
    """Icona in Contenuti multimediali: nei test si controllano solo i file
    (sulla PS5 poi li registra sceAppInstUtilAppInstallTitleDir)."""

    @classmethod
    def setUpClass(cls):
        cls.exe = _build()
        if not cls.exe:
            raise unittest.SkipTest("compilatore C non disponibile")

    def run_agent(self, root, *extra):
        port = _free_pair()
        proc = subprocess.Popen([self.exe, "--root", root, "--port", str(port), *extra],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertIn("listening", proc.stdout.readline())
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()
        return port

    def test_tile_files(self):
        root = tempfile.mkdtemp(prefix="ps5tile_")
        os.makedirs(os.path.join(root, "user/app"))     # come sulla PS5
        try:
            port = self.run_agent(root, "--tile")
            sce = os.path.join(root, "user/app/SPEX00001/sce_sys")
            with open(os.path.join(sce, "param.json"), encoding="utf-8") as f:
                param = json.load(f)
            self.assertEqual(param["applicationCategoryType"], 65536)
            self.assertEqual(param["titleId"], "SPEX00001")
            self.assertEqual(param["deeplinkUri"], f"http://127.0.0.1:{port + 1}/")
            with open(os.path.join(sce, "icon0.png"), "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
            with open(os.path.join(ROOT, "payload", "icon0.png"), "rb") as f, \
                    open(os.path.join(sce, "icon0.png"), "rb") as g:
                self.assertEqual(f.read(), g.read())
            mark = os.path.join(root, "user/app/SPEX00001/.ps5space-registered")
            self.assertTrue(os.path.isfile(mark))
            self.assertFalse([n for n in os.listdir(sce) if n.endswith(".tmp")])
            # avvio successivo con la stessa porta: nessuna riscrittura
            before = {n: os.stat(os.path.join(sce, n)).st_mtime_ns for n in os.listdir(sce)}
            mark_before = os.stat(mark).st_mtime_ns
            time.sleep(0.05)
            proc = subprocess.Popen([self.exe, "--root", root, "--port", str(port), "--tile"],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                self.assertIn("listening", proc.stdout.readline())
            finally:
                proc.kill()
                proc.wait()
                proc.stdout.close()
            after = {n: os.stat(os.path.join(sce, n)).st_mtime_ns for n in os.listdir(sce)}
            self.assertEqual(before, after)
            self.assertEqual(mark_before, os.stat(mark).st_mtime_ns)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_no_tile_by_default_in_tests(self):
        root = tempfile.mkdtemp(prefix="ps5tile_")
        try:
            self.run_agent(root)
            self.assertFalse(os.path.exists(os.path.join(root, "user/app/SPEX00001")))
        finally:
            shutil.rmtree(root, ignore_errors=True)


def _has_playwright() -> bool:
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(_has_playwright(), "Node.js + Playwright non disponibili")
class PayloadBrowserTest(unittest.TestCase):
    def test_full_flow_in_browser(self):
        exe = _build()
        if not exe:
            self.skipTest("compilatore C non disponibile")
        root = tempfile.mkdtemp(prefix="ps5web_")
        make_fixture(root)
        port = _free_pair()
        proc = subprocess.Popen([exe, "--root", root, "--port", str(port), "--fake-devices"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.5)
            r = subprocess.run(["node", os.path.join(ROOT, "tests", "payload_ui_test.js"), str(port + 1), root],
                               capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            proc.kill()
            proc.wait()
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
