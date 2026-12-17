"""Configurazione, profili di connessione e percorsi dei dati locali."""

from __future__ import annotations

import json
import os
import re
import threading
from typing import Any

APP_NAME = "PS5 Space Explorer"

# Esclusioni sempre attive (non rimovibili dalle impostazioni): pseudo
# filesystem e mount che duplicherebbero i dati.
BUILTIN_EXCLUDE = ["/dev", "/proc", "/mnt/sandbox", "/mnt/proc", "/mnt/shadowmnt"]

DEFAULTS: dict[str, Any] = {
    "profiles": [],              # [{"name", "host", "port"}]
    "auto_agent": True,          # invia da solo l'agente alla PS5 (porta 9021)
    "default_port": 1337,        # plugin FTP di onionHEN (ftpsrv standalone: 2121)
    "last_profile": None,        # nome del profilo attivo
    "scan_workers": 4,           # connessioni FTP parallele (ftpsrv: un thread per client)
    "timeout": 20,
    "max_depth": 48,
    # Percorsi esclusi dalla scansione: pseudo-filesystem, mount temporanei
    # dei giochi in esecuzione (duplicherebbero i dati), dispositivi.
    # Esclusioni aggiuntive scelte dall'utente (oltre a BUILTIN_EXCLUDE).
    "exclude": [],
    # Percorsi che su PS5 sono spesso link/mount di altri: se il contenuto
    # coincide, il primo viene marcato "alias" e non conteggiato due volte.
    "aliases": {"/data": "/user/data"},
    # Dove cercare residui di installer (glob semplici: * = un livello).
    "residue_roots": [
        "/data/homebrew", "/data/etaHEN/games", "/data/pkg", "/data/ps5upload",
        "/user/data/homebrew", "/user/data/etaHEN/games", "/user/data/pkg",
        "/user/data/ps5upload",
        "/mnt/usb*/homebrew", "/mnt/usb*/etaHEN/games",
        "/mnt/ext*/homebrew", "/mnt/ext*/etaHEN/games",
    ],
    # Sblocco delle cartelle di sistema: SOLO modificando a mano il file.
    "unlock_system_paths": False,
}


def data_dir() -> str:
    env = os.environ.get("PS5SPACE_HOME")
    if env:
        return env
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PS5SpaceExplorer")
    return os.path.join(os.path.expanduser("~"), ".ps5space")


def cache_path(host: str, port: int) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{host}_{port}")
    return os.path.join(data_dir(), "cache", safe + ".json")


def actions_log_path() -> str:
    return os.path.join(data_dir(), "actions.log")


class Config:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(data_dir(), "config.json")
        self._lock = threading.Lock()
        self.data: dict[str, Any] = json.loads(json.dumps(DEFAULTS))
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                for k, v in stored.items():
                    if k in DEFAULTS:
                        self.data[k] = v
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)

    def __getitem__(self, k: str) -> Any:
        return self.data.get(k, DEFAULTS.get(k))

    def __setitem__(self, k: str, v: Any) -> None:
        self.data[k] = v

    # ----------------------------------------------------------- profili
    def upsert_profile(self, name: str, host: str, port: int) -> dict:
        name = (name or "").strip() or f"PS5 {host}"
        prof = {"name": name, "host": host.strip(), "port": int(port)}
        profiles = [p for p in self.data["profiles"] if p.get("name") != name]
        profiles.insert(0, prof)
        self.data["profiles"] = profiles
        self.data["last_profile"] = name
        self.save()
        return prof

    def delete_profile(self, name: str) -> None:
        self.data["profiles"] = [p for p in self.data["profiles"] if p.get("name") != name]
        if self.data.get("last_profile") == name:
            self.data["last_profile"] = None
        self.save()

    def get_profile(self, name: str | None) -> dict | None:
        for p in self.data["profiles"]:
            if p.get("name") == name:
                return p
        return None
