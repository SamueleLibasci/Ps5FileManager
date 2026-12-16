"""Parser per i listing FTP (MLSD e LIST).

I server FTP homebrew per PS5 non sono uniformi:

* ``ftpsrv`` (ps5-payload-dev, porta 2121, il più usato su firmware 13.xx)
  implementa MLSD ma *ignora l'argomento* (elenca sempre la cartella corrente),
  include le voci ``.`` e ``..`` come ``type=dir`` e non espone i link
  simbolici (usa ``stat`` e non ``lstat``).
  Il suo LIST usa uid/gid numerici e la data ``Mon DD HH:MM`` senza anno.
* altri server (etaHEN, server integrati nei loader) possono non avere MLSD
  e rispondere solo a LIST, a volte in formato con owner/group testuali
  o con anno al posto dell'ora.

Questo modulo è puro (nessun I/O) e quindi facilmente testabile.
"""

from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass
from typing import Optional

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int = 0
    mtime: Optional[int] = None      # epoch UTC (secondi)
    is_link: bool = False
    link_target: Optional[str] = None

    def to_dict(self) -> dict:
        return {"name": self.name, "is_dir": self.is_dir, "size": self.size,
                "mtime": self.mtime, "is_link": self.is_link,
                "link_target": self.link_target}


def _skip_name(name: str) -> bool:
    return name in ("", ".", "..")


# ---------------------------------------------------------------- MLSD

def parse_mlsd_time(value: str) -> Optional[int]:
    value = value.strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", value)
    if not m:
        return None
    try:
        parts = [int(x) for x in m.groups()]
        return calendar.timegm((parts[0], parts[1], parts[2],
                                parts[3], parts[4], parts[5], 0, 0, 0))
    except (ValueError, OverflowError):
        return None


def parse_mlsd_line(line: str) -> Optional[Entry]:
    """Interpreta una riga MLSD. Restituisce None per righe da ignorare.

    Formato RFC 3659: ``fact1=v1;fact2=v2; nome``. I fact non contengono
    spazi, quindi il nome è tutto ciò che segue il primo spazio (il nome
    stesso può contenere spazi e ``;``).
    """
    line = line.rstrip("\r\n")
    if not line:
        return None
    if " " not in line:
        return None
    facts_part, name = line.split(" ", 1)
    if _skip_name(name):
        return None
    facts = {}
    for fact in facts_part.split(";"):
        if "=" in fact:
            k, v = fact.split("=", 1)
            facts[k.strip().lower()] = v.strip()
    if not facts:
        return None
    ftype_raw = facts.get("type", "")
    ftype = ftype_raw.lower()
    if ftype in ("cdir", "pdir"):
        return None
    is_link = ftype.startswith("os.unix=slink") or ftype.startswith("os.unix=symlink")
    target = None
    if is_link and ":" in ftype_raw:
        # onionHEN/drakmor ftpsrv: type=OS.unix=slink:<destinazione %-escaped>
        target = _unescape_pct(ftype_raw.split(":", 1)[1]) or None
    is_dir = ftype == "dir" or ftype.startswith("os.unix=dir")
    try:
        size = int(facts.get("size", facts.get("sizd", "0")) or 0)
    except ValueError:
        size = 0
    mtime = parse_mlsd_time(facts.get("modify", "")) if "modify" in facts else None
    return Entry(name=name, is_dir=is_dir and not is_link,
                 size=0 if (is_dir or is_link) else size, mtime=mtime,
                 is_link=is_link, link_target=target)


def _unescape_pct(s: str) -> str:
    out = bytearray()
    i = 0
    raw = s.encode("utf-8", "surrogateescape")
    while i < len(raw):
        c = raw[i]
        if c == 0x25 and i + 2 < len(raw):
            try:
                out.append(int(raw[i + 1:i + 3].decode("ascii"), 16))
                i += 3
                continue
            except ValueError:
                pass
        out.append(c)
        i += 1
    return out.decode("utf-8", "surrogateescape")


def looks_like_mlsd(line: str) -> bool:
    head = line.split(" ", 1)[0]
    return "=" in head and ";" in head


# ---------------------------------------------------------------- LIST

_UNIX_RE = re.compile(
    r"^(?P<type>[\-dlbcpsD])(?P<perm>[rwxsStTl\-]{9})[.+@]?\s+"
    r"(?P<links>\d+)\s+"
    r"(?P<owner>\S+)\s+"
    r"(?:(?P<group>\S+)\s+)?"
    r"(?P<size>\d+)\s+"
    r"(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2})\s+"
    r"(?P<timeyear>\d{1,2}:\d{2}(?::\d{2})?|\d{4})\s"
    r"(?P<name>.*)$"
)

# Variante "ls -l" senza numero di link (alcuni server minimali).
_UNIX_NOLINK_RE = re.compile(
    r"^(?P<type>[\-dlbcpsD])(?P<perm>[rwxsStTl\-]{9})\s+"
    r"(?P<size>\d+)\s+"
    r"(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2})\s+"
    r"(?P<timeyear>\d{1,2}:\d{2}|\d{4})\s"
    r"(?P<name>.*)$"
)

_DOS_RE = re.compile(
    r"^(?P<m>\d{2})-(?P<d>\d{2})-(?P<y>\d{2,4})\s+"
    r"(?P<H>\d{1,2}):(?P<M>\d{2})(?P<ampm>[AaPp][Mm])?\s+"
    r"(?:(?P<dir><DIR>)|(?P<size>\d+))\s+(?P<name>.+)$"
)


def _unix_time(month: str, day: str, timeyear: str, now: Optional[float] = None) -> Optional[int]:
    mon = _MONTHS.get(month.lower())
    if not mon:
        return None
    try:
        d = int(day)
        if ":" in timeyear:
            hm = timeyear.split(":")
            hh, mm = int(hm[0]), int(hm[1])
            now_t = time.gmtime(now if now is not None else time.time())
            year = now_t.tm_year
            ts = calendar.timegm((year, mon, d, hh, mm, 0, 0, 0, 0))
            # Senza anno: se la data cade nel futuro (> 1 giorno), è dell'anno scorso.
            if ts > calendar.timegm(now_t) + 86400:
                ts = calendar.timegm((year - 1, mon, d, hh, mm, 0, 0, 0, 0))
            return ts
        return calendar.timegm((int(timeyear), mon, d, 0, 0, 0, 0, 0, 0))
    except (ValueError, OverflowError):
        return None


def parse_list_line(line: str, now: Optional[float] = None) -> Optional[Entry]:
    line = line.rstrip("\r\n")
    if not line.strip():
        return None
    if line.lower().startswith("total "):
        return None
    m = _UNIX_RE.match(line) or _UNIX_NOLINK_RE.match(line)
    if m:
        t = m.group("type")
        name = m.group("name")
        is_link = t == "l"
        target = None
        if is_link and " -> " in name:
            name, target = name.split(" -> ", 1)
        if _skip_name(name):
            return None
        is_dir = t in ("d", "D")
        size = int(m.group("size"))
        return Entry(name=name, is_dir=is_dir, size=0 if (is_dir or is_link) else size,
                     mtime=_unix_time(m.group("month"), m.group("day"),
                                      m.group("timeyear"), now),
                     is_link=is_link, link_target=target)
    m = _DOS_RE.match(line)
    if m:
        name = m.group("name")
        if _skip_name(name):
            return None
        y = int(m.group("y"))
        if y < 100:
            y += 2000 if y < 70 else 1900
        hh = int(m.group("H"))
        ampm = (m.group("ampm") or "").lower()
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        try:
            ts = calendar.timegm((y, int(m.group("m")), int(m.group("d")),
                                  hh, int(m.group("M")), 0, 0, 0, 0))
        except (ValueError, OverflowError):
            ts = None
        is_dir = bool(m.group("dir"))
        return Entry(name=name, is_dir=is_dir,
                     size=0 if is_dir else int(m.group("size") or 0), mtime=ts)
    return None


def parse_listing(lines, mode: str, now: Optional[float] = None) -> list[Entry]:
    out: list[Entry] = []
    seen = set()
    for line in lines:
        e = parse_mlsd_line(line) if mode == "mlsd" else parse_list_line(line, now)
        if e is None or e.name in seen:
            continue
        seen.add(e.name)
        out.append(e)
    return out
