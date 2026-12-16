"""Server FTP finto che riproduce fedelmente il comportamento di ``ftpsrv``
(ps5-payload-dev), il server FTP usato sulle PS5 con firmware 13.xx
(porta 2121), mappando "/" su una cartella locale.

Riproduce le stranezze rilevanti lette dal sorgente C:
* saluto multilinea 220-;
* USER -> 230 subito, PASS non esiste (502);
* MLSD ignora l'argomento ed elenca la cwd, includendo "." e "..";
* LIST usa l'argomento come path se non inizia con '-', uid/gid numerici,
  data "%b %d %H:%M" senza anno;
* DELE -> "226 File deleted", RMD -> "226 Directory deleted" (non 250!);
* RMD non ricorsivo; RNFR -> 350, RNTO -> 226;
* solo PASV (EPSV -> 502), errori "550 <strerror>".

Modalità ``variant="nomlsd"`` simula un server senza MLSD (es. etaHEN/altri)
con formato LIST "classico" (owner/group testuali, anno per i file vecchi).

Uso da riga di comando (per provare la UI senza PS5):
    python tests/fake_ps5_ftp.py /percorso/finto_root 2121
"""

from __future__ import annotations

import errno
import os
import socket
import stat
import sys
import threading
import time


class FakeFtpServer:
    def __init__(self, root: str, port: int = 0, variant: str = "ftpsrv",
                 denied: tuple[str, ...] = (), host: str = "127.0.0.1"):
        self.root = os.path.abspath(root)
        self.variant = variant
        self.denied = set(denied)      # path PS5 per cui opendir fallisce (EACCES)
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

    def _client(self, conn: socket.socket) -> None:
        env = {"cwd": "/", "pasv": None, "rename": None}
        f = conn.makefile("rb")

        def send(s: str):
            conn.sendall(s.encode("utf-8", "surrogateescape"))

        def perror(e: OSError):
            send(f"550 {os.strerror(e.errno or errno.EIO)}\r\n")

        def abspath(arg: str) -> str:
            if arg.startswith("/"):
                return arg
            return env["cwd"].rstrip("/") + "/" + arg if env["cwd"] != "/" else "/" + arg

        def data_open():
            ps = env["pasv"]
            if ps is None:
                raise OSError(errno.EINVAL, "no pasv")
            ps.settimeout(10)
            d, _ = ps.accept()
            return d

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
                elif cmd == "SYST":
                    send("215 UNIX Type: L8\r\n")
                elif cmd == "FEAT":
                    if self.variant == "nomlsd":
                        send("502 Command not recognized\r\n")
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
                    p = os.path.normpath(abspath(arg)) if arg else ""
                    if not arg:
                        send("501 Usage: CWD <PATH>\r\n")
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
                    if env["pasv"]:
                        env["pasv"].close()
                    ps = socket.socket()
                    ps.bind(("127.0.0.1", 0))
                    ps.listen(1)
                    env["pasv"] = ps
                    port = ps.getsockname()[1]
                    # come ftpsrv: annuncia l'indirizzo locale della connessione di controllo
                    a = conn.getsockname()[0].split(".")
                    send(f"227 Entering Passive Mode ({a[0]},{a[1]},{a[2]},{a[3]},"
                         f"{port >> 8},{port & 0xFF}).\r\n")
                elif cmd in ("MLSD", "LIST"):
                    if cmd == "MLSD" and self.variant == "nomlsd":
                        send("502 Command not recognized\r\n")
                        continue
                    if cmd == "MLSD" or not arg or arg.startswith("-"):
                        p = env["cwd"]   # MLSD ignora l'argomento (come ftpsrv)
                    else:
                        p = abspath(arg)
                    if p in self.denied:
                        send("550 Permission denied\r\n")
                        continue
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
                    for n in names:
                        lp = os.path.join(self._local(p), n)
                        try:
                            st = os.stat(lp)
                        except OSError:
                            continue
                        isdir = stat.S_ISDIR(st.st_mode)
                        size = 4096 if isdir else st.st_size
                        if cmd == "MLSD":
                            ts = time.strftime("%Y%m%d%H%M%S", time.gmtime(st.st_ctime))
                            out.append(f"type={'dir' if isdir else 'file'};size={size};modify={ts}; {n}\r\n")
                        elif self.variant == "nomlsd":
                            if n in (".", ".."):
                                continue
                            mode = stat.filemode(st.st_mode)
                            ts = time.strftime("%b %d  %Y", time.gmtime(st.st_mtime))
                            out.append(f"{mode}   1 root  wheel  {size:>10} {ts} {n}\r\n")
                        else:
                            mode = stat.filemode(st.st_mode)
                            ts = time.strftime("%b %d %H:%M", time.gmtime(st.st_ctime))
                            out.append(f"{mode} {st.st_nlink} 0 0 {size} {ts} {n}\r\n")
                    d.sendall("".join(out).encode("utf-8", "surrogateescape"))
                    d.close()
                    env["pasv"].close()
                    env["pasv"] = None
                    send("226 Transfer complete\r\n")
                elif cmd == "DELE":
                    try:
                        lp = self._local(abspath(arg))
                        if os.path.isdir(lp):
                            raise OSError(errno.EPERM, "")
                        os.remove(lp)
                        send("226 File deleted\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd in ("RMD", "XRMD"):
                    try:
                        os.rmdir(self._local(abspath(arg)))
                        send("226 Directory deleted\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd in ("MKD", "XMKD"):
                    try:
                        os.mkdir(self._local(abspath(arg)))
                        send("226 Directory created\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd == "RNFR":
                    p = abspath(arg)
                    if os.path.exists(self._local(p)):
                        env["rename"] = p
                        send("350 Awaiting new name\r\n")
                    else:
                        send("550 No such file or directory\r\n")
                elif cmd == "RNTO":
                    try:
                        if not env["rename"]:
                            raise OSError(errno.ENOENT, "")
                        src = self._local(env["rename"])
                        dst = self._local(abspath(arg))
                        if "xdev" in dst:
                            raise OSError(errno.EXDEV, "")
                        os.rename(src, dst)
                        send("226 Path renamed\r\n")
                    except OSError as e:
                        perror(e)
                elif cmd == "SIZE":
                    try:
                        send(f"213 {os.stat(self._local(abspath(arg))).st_size}\r\n")
                    except OSError:
                        send("550 No such file or directory\r\n")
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
    """Crea un filesystem PS5 di esempio (piccoli file "sparse" grandi in apparenza)."""
    def mk(path, size=0):
        full = os.path.join(root, path.lstrip("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            if size:
                f.truncate(size)

    def mkd(path):
        os.makedirs(os.path.join(root, path.lstrip("/")), exist_ok=True)

    GB = 1024 ** 3
    MB = 1024 ** 2
    mk("/system/common/lib/libkernel.sprx", 3 * MB)
    mk("/system/vsh/app/NPXS40000/eboot.bin", 40 * MB)
    mk("/system_ex/app/NPXS40028/eboot.bin", 120 * MB)
    mkd("/dev")
    mk("/user/app/PPSA38500/app.pkg", 96 * GB)
    mk("/user/app/PPSA38500/sce_sys/param.json", 4096)
    mk("/user/app/PPSA01325/app.pkg", 45 * GB)
    mk("/user/app/PPSA04264/app.pkg", 200 * MB)      # piccolo: gioco montato
    mk("/user/patch/PPSA01325/patch.pkg", 2 * GB)
    mk("/user/home/10000000/savedata/save.bin", 5 * MB)
    mk("/user/data/homebrew/GTA6_PPSA38500_v1.00.ava-part", 38 * GB)
    mk("/user/data/homebrew/PPSA04264-app/eboot.bin", 60 * MB)
    mk("/user/data/homebrew/PPSA04264-app/data/big.dat", 30 * GB)
    mk("/user/data/homebrew/PPSA01325/eboot.bin", 44 * GB)
    mk("/user/data/homebrew/PPSA09999/eboot.bin", 10 * GB)   # non installato
    mk("/user/data/etaHEN/config.ini", 1024)
    mk("/user/data/etaHEN/games/dummy.txt", 10)
    mk("/user/data/Musica con spazi/brano à è.mp3", 7 * MB)
    mk("/mnt/usb0/homebrew/CUSA00001_backup.pkg", 12 * GB)
    mk("/mnt/usb0/film/film.mkv", 4 * GB)
    mk("/mnt/sandbox/PPSA38500_000/app0/eboot.bin", 96 * GB)   # mount temporaneo: escluso
    mkd("/mnt/ext1")
    mk("/mnt/ext1/user/app/CUSA00001/app.pkg", 15 * GB)
    # /data come "link" a /user/data: stesso contenuto (copia superficiale)
    for name in os.listdir(os.path.join(root, "user/data")):
        src = os.path.join(root, "user/data", name)
        dst = os.path.join(root, "data", name)
        os.makedirs(os.path.join(root, "data"), exist_ok=True)
        if os.path.isdir(src):
            os.makedirs(dst, exist_ok=True)
        else:
            mk("/data/" + name, os.path.getsize(src))


if __name__ == "__main__":
    import tempfile
    root = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="fakeps5_")
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 2121
    variant = sys.argv[3] if len(sys.argv) > 3 else "ftpsrv"
    if not os.listdir(root):
        build_sample_ps5(root)
    srv = FakeFtpServer(root, port, variant=variant).start()
    print(f"Fake PS5 FTP ({variant}) su 127.0.0.1:{srv.port}, root={root}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()
