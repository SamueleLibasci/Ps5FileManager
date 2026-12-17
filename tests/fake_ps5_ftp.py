"""Server FTP finto che riproduce i server FTP delle PS5 jailbroken, mappando
"/" su una cartella locale. Varianti (comportamento copiato dai sorgenti C):

* ``ftpsrv``  – ps5-payload-dev/ftpsrv originale (porta 2121):
  USER→230 (PASS assente), MLSD ignora l'argomento e include "."/".." come
  type=dir, LIST con uid/gid numerici e "%b %d %H:%M", DELE→226, RMD→226,
  RNTO→226, solo PASV, stat() che segue i link, nessun AVBL.
* ``onion``   – drakmor/ftpsrv 1.16-ng usato dal plugin FTP di onionHEN
  (porta 1337): risposte 250, MLSD con type=cdir/pdir, unique, unix.*,
  link visibili (OS.unix=slink:<dest>), AVBL/XQUOTA/DSIZ, EPSV, /proc
  virtuale, RNTO tra dischi diversi → "250 Move started in background"
  con copia in background (nel frattempo 450 per altre operazioni).
* ``nomlsd``  – server senza MLSD/FEAT (LIST "classico" con owner/group testuali).

Uso da riga di comando (per provare la UI senza PS5):
    python tests/fake_ps5_ftp.py CARTELLA [PORTA] [ftpsrv|onion|nomlsd]
"""

from __future__ import annotations

import errno
import os
import shutil
import socket
import stat
import sys
import threading
import time


def _disk(ps5path: str) -> str:
    parts = ps5path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "mnt":
        return parts[1]
    return "internal"


class FakeFtpServer:
    def __init__(self, root: str, port: int = 0, variant: str = "ftpsrv",
                 denied: tuple[str, ...] = (), host: str = "127.0.0.1",
                 bg_delay: float = 1.0):
        self.root = os.path.abspath(root)
        self.variant = variant
        self.denied = set(denied)      # path PS5 per cui opendir fallisce (EACCES)
        self.bg_delay = bg_delay
        self.bg_busy = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.commands: list[str] = []
        self._stop = False
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "FakeFtpServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    # ------------------------------------------------------------------
    def _local(self, ps5path: str) -> str:
        p = os.path.normpath("/" + ps5path.lstrip("/"))
        return os.path.join(self.root, p.lstrip("/"))

    def _ps5(self, local: str) -> str:
        local = os.path.abspath(local)
        if local.startswith(self.root):
            return "/" + os.path.relpath(local, self.root).replace(os.sep, "/").lstrip("./")
        return local

    def _stat(self, lp: str):
        return os.lstat(lp) if self.variant == "onion" else os.stat(lp)

    def _client(self, conn: socket.socket) -> None:
        env = {"cwd": "/", "pasv": None, "rename": None}
        f = conn.makefile("rb")
        onion = self.variant == "onion"
        ok = "250" if onion else "226"

        def send(s: str):
            conn.sendall(s.encode("utf-8", "surrogateescape"))

        def perror(e: OSError):
            send(f"550 {os.strerror(e.errno or errno.EIO)}\r\n")

        def abspath(arg: str) -> str:
            if arg.startswith("/"):
                return os.path.normpath(arg)
            base = env["cwd"].rstrip("/")
            return os.path.normpath(base + "/" + arg) if base else "/" + arg

        def data_open():
            ps = env["pasv"]
            if ps is None:
                raise OSError(errno.EINVAL, "no pasv")
            ps.settimeout(10)
            d, _ = ps.accept()
            return d

        def new_pasv():
            if env["pasv"]:
                env["pasv"].close()
            ps = socket.socket()
            ps.bind(("127.0.0.1", 0))
            ps.listen(1)
            env["pasv"] = ps
            return ps.getsockname()[1]

        if onion:
            send("220 ftpsrv 1.16-ng (onionHEN plugin) ready\r\n")
        else:
            send("220-Welcome to ftpsrv.elf running on pid 42\r\n"
                 "220-Version: 0.21 (fake)\r\n220 Service is ready\r\n")
        try:
            while True:
                raw = f.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "surrogateescape").rstrip("\r\n")
                cmd, _, arg = line.partition(" ")
                cmd = cmd.upper()
                self.commands.append(line)
                if cmd == "USER":
                    send("230 User logged in\r\n")
                elif cmd == "PASS" and onion:
                    send("230 User logged in\r\n")
                elif cmd == "SYST":
                    send("215 UNIX Type: L8\r\n")
                elif cmd == "FEAT":
                    if self.variant == "nomlsd":
                        send("502 Command not recognized\r\n")
                    elif onion:
                        send("211-Features:\r\n MLST type*;unique*;size*;modify*;\r\n AVBL\r\n"
                             " XQUOTA\r\n MLSD\r\n MDTM\r\n SIZE\r\n DSIZ\r\n RMDA\r\n EPSV\r\n"
                             " SITE MOVE\r\n UTF8\r\n211 End\r\n")
                    else:
                        send("211-Features:\r\n MLSD\r\n KILL\r\n MTRW\r\n SELF\r\n211 End\r\n")
                elif cmd == "TYPE":
                    send(f"200 Type set to {arg[:1]}\r\n")
                elif cmd == "NOOP":
                    send("200 NOOP OK\r\n")
                elif cmd == "PWD":
                    send(f'257 "{env["cwd"]}"\r\n')
                elif cmd == "QUIT":
                    send("221 Goodbye\r\n")
                    break
                elif cmd == "CWD":
                    if not arg:
                        send("501 Usage: CWD <PATH>\r\n")
                        continue
                    p = abspath(arg)
                    if onion and p == "/proc":
                        env["cwd"] = p
                        send("250 OK\r\n")
                        continue
                    lp = self._local(p)
                    if not os.path.exists(lp):
                        send("550 No such file or directory\r\n")
                    elif not os.path.isdir(lp):
                        send("550 No such directory\r\n")
                    else:
                        env["cwd"] = p
                        send("250 OK\r\n")
                elif cmd == "CDUP":
                    env["cwd"] = os.path.dirname(env["cwd"]) or "/"
                    send("250 OK\r\n")
                elif cmd == "PASV":
                    port = new_pasv()
                    a = conn.getsockname()[0].split(".")
                    send(f"227 Entering Passive Mode ({a[0]},{a[1]},{a[2]},{a[3]},"
                         f"{port >> 8},{port & 0xFF}).\r\n")
                elif cmd == "EPSV" and onion:
                    port = new_pasv()
                    send(f"229 Entering Extended Passive Mode (|||{port}|)\r\n")
                elif cmd in ("MLSD", "LIST"):
                    if cmd == "MLSD" and self.variant == "nomlsd":
                        send("502 Command not recognized\r\n")
                        continue
                    if (cmd == "MLSD" and not onion) or not arg or arg.startswith("-"):
                        p = env["cwd"]   # ftpsrv originale: MLSD ignora l'argomento
                    else:
                        p = abspath(arg)
                    if p in self.denied:
                        send("550 Permission denied\r\n")
                        continue
                    if onion and p == "/proc":
                        names = [".", ".."]
                    else:
                        try:
                            names = [".", ".."] + sorted(os.listdir(self._local(p)))
                        except OSError as e:
                            perror(e)
                            continue
                    try:
                        d = data_open()
                    except OSError as e:
                        perror(e)
                        continue
                    send("150 Opening data transfer\r\n")
                    out = []
                    if onion and p == "/":
                        names.append("proc")
                    for n in names:
                        lp = os.path.join(self._local(p), n)
                        if onion and p == "/" and n == "proc":
                            st = os.stat(self.root)
                        else:
                            try:
                                st = self._stat(lp)
                            except OSError:
                                continue
                        isdir = stat.S_ISDIR(st.st_mode)
                        islnk = stat.S_ISLNK(st.st_mode)
                        size = 4096 if isdir else st.st_size
                        if cmd == "MLSD":
                            ts = time.strftime("%Y%m%d%H%M%S", time.gmtime(st.st_mtime))
                            if onion:
                                if n == ".":
                                    t = "type=cdir;"
                                elif n == "..":
                                    t = "type=pdir;"
                                elif islnk:
                                    tgt = self._ps5(os.path.realpath(lp))
                                    t = "type=OS.unix=slink:" + tgt.replace("%", "%25").replace(";", "%3B") + ";"
                                else:
                                    t = "type=dir;" if isdir else "type=file;"
                                out.append(f"{t}unique={st.st_dev:x}.{st.st_ino:x};size={size};"
                                           f"modify={ts};unix.mode=0777;unix.uid=0;unix.gid=0; {n}\r\n")
                            else:
                                out.append(f"type={'dir' if isdir else 'file'};size={size};modify={ts}; {n}\r\n")
                        elif self.variant == "nomlsd":
                            if n in (".", ".."):
                                continue
                            mode = stat.filemode(st.st_mode)
                            ts = time.strftime("%b %d  %Y", time.gmtime(st.st_mtime))
                            out.append(f"{mode}   1 root  wheel  {size:>10} {ts} {n}\r\n")
                        else:
                            mode = stat.filemode(st.st_mode)
                            if onion:
                                ts = time.strftime("%b %e %H:%M", time.localtime(st.st_mtime))
                                name = n + (" -> " + self._ps5(os.path.realpath(lp)) if islnk else "")
                            else:
                                ts = time.strftime("%b %d %H:%M", time.gmtime(st.st_ctime))
                                name = n
                            out.append(f"{mode} {st.st_nlink} 0 0 {size} {ts} {name}\r\n")
                    d.sendall("".join(out).encode("utf-8", "surrogateescape"))
                    d.close()
                    env["pasv"].close()
                    env["pasv"] = None
                    send("226 Transfer complete\r\n")
                elif cmd == "RETR":
                    try:
                        lp = self._local(abspath(arg))
                        with open(lp, "rb") as fh:
                            data = fh.read()
                        d = data_open()
                    except OSError as e:
                        perror(e)
                        continue
                    send("150 Opening data transfer\r\n")
                    try:
                        d.sendall(data)
                    except OSError:
                        pass
                    d.close()
                    env["pasv"].close()
                    env["pasv"] = None
                    send("226 Transfer complete\r\n")
                elif cmd == "DELE":
                    try:
                        lp = self._local(abspath(arg))
                        if os.path.isdir(lp) and not os.path.islink(lp):
                            raise OSError(errno.EPERM, "")
                        os.remove(lp)
                        send(f"{ok} File deleted\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd in ("RMD", "XRMD"):
                    try:
                        os.rmdir(self._local(abspath(arg)))
                        send(f"{ok} Directory deleted\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd in ("MKD", "XMKD"):
                    try:
                        os.mkdir(self._local(abspath(arg)))
                        send(f"{ok if onion else '226'} Directory created\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd == "RNFR":
                    p = abspath(arg)
                    if os.path.lexists(self._local(p)):
                        env["rename"] = p
                        send("350 Awaiting new name\r\n")
                    else:
                        send("550 No such file or directory\r\n")
                elif cmd == "RNTO":
                    if onion and self.bg_busy.is_set():
                        send("450 Background file operation in progress\r\n")
                        continue
                    try:
                        if not env["rename"]:
                            raise OSError(errno.ENOENT, "")
                        src_p, dst_p = env["rename"], abspath(arg)
                        src, dst = self._local(src_p), self._local(dst_p)
                        if os.path.lexists(dst) and onion:
                            send("550 Target already exists\r\n")
                            continue
                        if _disk(src_p) != _disk(dst_p):
                            if not onion:
                                raise OSError(errno.EXDEV, "")
                            self.bg_busy.set()

                            def bg(src=src, dst=dst):
                                time.sleep(self.bg_delay)
                                shutil.move(src, dst)
                                self.bg_busy.clear()
                            threading.Thread(target=bg, daemon=True).start()
                            send("250 Move started in background\r\n")
                            continue
                        os.rename(src, dst)
                        send(f"{ok} Path renamed\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd == "SIZE":
                    try:
                        send(f"213 {os.stat(self._local(abspath(arg))).st_size}\r\n")
                    except OSError:
                        send("550 No such file or directory\r\n")
                elif cmd == "AVBL" and onion:
                    send("213 123456789012\r\n")
                elif cmd == "XQUOTA" and onion:
                    total = 1_000_000_000_000 if _disk(abspath(arg or "/")) != "internal" else 825_000_000_000
                    send("213-File and disk usage\r\n File count: 1\r\n File limit: 2\r\n"
                         f" Disk usage: {total - 123456789012}\r\n Disk limit: {total}\r\n"
                         "213 File and disk usage end\r\n")
                elif cmd == "DSIZ" and onion:
                    tot = 0
                    for dp, _dn, fns in os.walk(self._local(abspath(arg))):
                        for fn in fns:
                            try:
                                tot += os.lstat(os.path.join(dp, fn)).st_size
                            except OSError:
                                pass
                    send(f"213 {tot}\r\n")
                else:
                    send("502 Command not recognized\r\n")
        except (OSError, ConnectionError):
            pass
        finally:
            if env["pasv"]:
                env["pasv"].close()
            try:
                f.close()
                conn.close()
            except OSError:
                pass


def build_sample_ps5(root: str) -> None:
    """Crea un filesystem PS5 di esempio (file "sparse": grandi solo in apparenza)
    simile a una console con onionHEN + ShadowMount + PS5Upload."""
    def mk(path, size=0, content: bytes = b""):
        full = os.path.join(root, path.lstrip("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            if content:
                fh.write(content)
            elif size:
                fh.truncate(size)

    def mkd(path):
        os.makedirs(os.path.join(root, path.lstrip("/")), exist_ok=True)

    import json as _json
    GB = 1024 ** 3
    MB = 1024 ** 2
    mk("/system/common/lib/libkernel.sprx", 3 * MB)
    mk("/system/vsh/app/NPXS40000/eboot.bin", 40 * MB)
    mk("/system_ex/app/NPXS40028/eboot.bin", 120 * MB)
    mkd("/dev")
    # Giochi installati normalmente
    mk("/user/app/PPSA38500/app.pkg", 96 * GB)
    mk("/user/app/PPSA01325/app.pkg", 45 * GB)
    mk("/user/patch/PPSA01325/patch.pkg", 2 * GB)
    mk("/user/appmeta/PPSA38500/param.json", content=_json.dumps({
        "titleId": "PPSA38500", "localizedParameters": {
            "defaultLanguage": "en-US", "en-US": {"titleName": "Grand Theft Auto VI"}}}).encode())
    mk("/user/appmeta/PPSA01325/param.json", content=_json.dumps({
        "localizedParameters": {"defaultLanguage": "en-US",
                                "en-US": {"titleName": "Gioco Esempio"},
                                "it-IT": {"titleName": "Gioco Esempio (IT)"}}}).encode())
    # Gioco montato da ShadowMount da una cartella
    mk("/user/app/PPSA04264/mount.lnk", content=b"/data/homebrew/PPSA04264-app\n")
    mk("/user/app/PPSA04264/sce_sys/param.json", content=b'{"titleName":"Gioco Montato"}')
    mk("/user/data/homebrew/PPSA04264-app/eboot.bin", 60 * MB)
    mk("/user/data/homebrew/PPSA04264-app/data/big.dat", 30 * GB)
    mk("/system_ex/app/PPSA04264/data/big.dat", 30 * GB)     # mirror nullfs (non contare)
    # Gioco montato da ShadowMount da un'immagine su USB
    mk("/user/app/PPSA05555/mount.lnk", content=b"/mnt/shadowmnt/PPSA05555_img\n")
    mk("/user/app/PPSA05555/mount_img.lnk", content=b"/mnt/usb0/homebrew/PPSA05555.ffpkg\n")
    mk("/mnt/usb0/homebrew/PPSA05555.ffpkg", 20 * GB)
    mk("/mnt/shadowmnt/PPSA05555_img/eboot.bin", 20 * GB)  # mount dell'immagine (non contare)
    # Residui / doppioni
    mk("/user/data/homebrew/GTA6_PPSA38500_v1.00.ava-part", 38 * GB)
    mk("/user/data/homebrew/PPSA01325/eboot.bin", 44 * GB)
    mk("/user/data/homebrew/PPSA09999/eboot.bin", 10 * GB)   # non installato: ignorare
    mk("/user/data/etaHEN/config.ini", 1024)
    mk("/user/data/etaHEN/games/dummy.txt", 10)
    mk("/user/data/OnionHEN/plugins/FTPS00001.ini", 50)
    mk("/user/data/shadowmount/config.ini", 200)
    mk("/user/data/Musica con spazi/brano à è.mp3", 7 * MB)
    mk("/user/home/10000000/savedata/save.bin", 5 * MB)
    mk("/mnt/usb0/homebrew/CUSA00001_backup.pkg", 12 * GB)
    mk("/mnt/usb0/film/film.mkv", 40 * 1024 * 1024)
    mk("/mnt/sandbox/PPSA38500_000/app0/eboot.bin", 96 * GB)  # mount temporaneo: escluso
    mk("/mnt/ext1/user/app/CUSA00001/app.pkg", 15 * GB)
    # /data è un link a /user/data (come su PS5)
    os.symlink(os.path.join(root, "user", "data"), os.path.join(root, "data"))
    # database delle app (nomi dei giochi senza param.json, es. PS4)
    import sqlite3
    os.makedirs(os.path.join(root, "system_data", "priv", "mms"), exist_ok=True)
    con = sqlite3.connect(os.path.join(root, "system_data", "priv", "mms", "app.db"))
    con.execute("CREATE TABLE tbl_appbrowse_0507646227 (titleId TEXT, titleName TEXT, size INT)")
    con.executemany("INSERT INTO tbl_appbrowse_0507646227 VALUES (?,?,?)",
                    [("PPSA05555", "Gioco da USB", 1), ("CUSA00001", "Gioco PS4", 2)])
    con.commit()
    con.close()
    # su firmware recenti la radice vista dal payload mostra /user due volte
    os.symlink(os.path.join(root, "user"), os.path.join(root, "original_user"))


if __name__ == "__main__":
    import tempfile
    root = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="fakeps5_")
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 2121
    variant = sys.argv[3] if len(sys.argv) > 3 else "ftpsrv"
    os.makedirs(root, exist_ok=True)
    if not os.listdir(root):
        build_sample_ps5(root)
    srv = FakeFtpServer(root, port, variant=variant).start()
    print(f"PS5 finta ({variant}) su 127.0.0.1:{srv.port}, root={root}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()
