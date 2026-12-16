# PS5 Space Explorer

*Un "TreeSize" per la PS5 via FTP.* File manager per PS5 jailbroken:
navigazione stile Esplora File, **dimensione di ogni cartella sempre visibile**,
gestione file (elimina / sposta / rinomina) e **rilevamento automatico di
residui/doppioni** tramite title ID.

Fase 1: app su PC (Python, nessuna dipendenza esterna) con interfaccia web locale.

## Avvio rapido

1. Sulla PS5 avvia il jailbreak e il payload FTP:
   - **ftpsrv** (ps5-payload-dev, è quello usato sui firmware 10.xx–13.60): porta **2121**
   - **etaHEN** con FTP attivo: porta **1337**
2. Sul PC (Python 3.10 o superiore):
   ```bash
   python -m ps5space
   ```
   oppure doppio clic su `avvia.bat` (Windows) / `./avvia.sh` (Linux/macOS).
3. Si apre il browser su `http://127.0.0.1:8765`. Inserisci l'IP della PS5 e la porta, poi premi **Collega**.

Test di compatibilità da terminale (non serve aprire l'interfaccia):
```bash
python -m ps5space --test 192.168.1.50:2121
```

## Compatibilità firmware 13.60

Su 13.60 la PS5 non ha un FTP proprio: il server lo fornisce il payload caricato
dopo il jailbreak, quasi sempre **ftpsrv** (porta 2121; dalla versione 1.16-ng supporta anche 13.60).
Il client è stato scritto leggendo il sorgente di ftpsrv e gestisce le sue particolarità:

| Particolarità di ftpsrv | Come la gestiamo |
|---|---|
| `MLSD` ignora il percorso ed elenca la cartella corrente | sempre `CWD <percorso>` e poi `MLSD` senza argomenti |
| `DELE` risponde `226` (non `250`): `ftplib.delete()` darebbe errore | accettiamo qualsiasi risposta 2xx |
| `RMD` non è ricorsivo | eliminazione ricorsiva lato client: file, poi cartelle dal basso |
| solo modalità passiva `PASV`, niente `EPSV` | PASV IPv4, IP preso dalla connessione di controllo |
| `USER` → `230` subito, `PASS` non esiste | login anonimo compatibile |
| voci `.` e `..` nel listing, link simbolici non distinguibili | filtrate; `/data` riconosciuto come alias di `/user/data` (non contato due volte) |
| un thread per client | scansione con più connessioni in parallelo (default 4) |

Se il server non supporta `MLSD` (alcune versioni di etaHEN e altri server), si passa
automaticamente a `LIST` (formati Unix e DOS). Le cartelle non leggibili vengono
segnalate senza bloccare la scansione.

> ⚠️ Finora i test sono stati fatti con un server FTP finto che riproduce ftpsrv
> (`tests/fake_ps5_ftp.py`), non su una console vera. Alla prima connessione
> con la PS5 usa il pulsante **Test** per controllare la compatibilità.

## Funzioni

- **Lista stile Esplora**: Nome | Dimensione | barra % | Tipo | Data, tutte le colonne ordinabili
  (di default per dimensione decrescente). Breadcrumb, doppio clic per entrare, pulsante **Su**/Backspace.
- **Cache + scansione automatica**: all'apertura mostra subito l'ultima cache (*"Dati del: …"*)
  e avvia una nuova scansione in background, poi aggiorna la vista da sola.
  Il pulsante **Riscansiona** (F5) rifà la scansione completa;
  **Aggiorna cartella** rilegge dal vivo solo la cartella corrente.
- **Treemap**: vista alternativa a rettangoli proporzionali.
- **Riepilogo**: totale, SSD interno, memorie estese (`/mnt/extN`), USB (`/mnt/usbN`).
  Lo spazio libero non viene mostrato perché il server FTP non lo comunica.
- **Gestione file**: selezione multipla (checkbox, Ctrl/Shift+clic), Elimina (Canc), Sposta, Rinomina (F2).
- **Residui/doppioni**: confronta i title ID (`PPSA`, `CUSA`, `PCSA`, …) dei giochi in
  `/user/app` (e `/mnt/extN/user/app`) con `/data/homebrew`, `/data/etaHEN/games`,
  `/mnt/usbN/homebrew`, ecc. Ogni corrispondenza viene classificata così:
  - *residuo installer* (`.ava-part`, `.pkg`, `.part`, archivi…)
  - *possibile doppione* (copia completa già installata)
  - *gioco montato da qui*, **non** un residuo: la copia in `/user/app` è minuscola,
    quindi il gioco gira dal dump (ShadowMount/etaHEN)

  L'app segnala soltanto e non cancella mai nulla da sola. Propone il test sicuro
  "rinomina in _OLD → riavvia → avvia il gioco".

## Sicurezza (regola d'oro)

- La cache serve **solo per la visualizzazione**.
- Prima di ogni azione l'app **verifica dal vivo** sulla PS5 gli elementi scelti
  (dimensione e numero di file reali). Se qualcosa è cambiato rispetto alla cache,
  te lo dice e aggiorna la vista.
- Subito prima di eseguire ricontrolla ogni elemento. Se è sparito o cambiato,
  **non agisce** su quell'elemento.
- La conferma esplicita mostra nome, dimensione, numero di file e avvisa che l'operazione è irreversibile.
- **Cartelle di sistema bloccate**: `/system*`, `/preinst*`, `/update`, `/dev`, `/user/home`,
  `/user/system`, `/mnt/sandbox`, i punti di mount e le cartelle di primo livello.
  Per le cartelle delicate (giochi in `/user/app`, patch, DLC, configurazione di etaHEN)
  devi digitare `ELIMINA` / `CONFERMO`.
- Le azioni eseguite vengono registrate in `actions.log`.
- L'interfaccia ascolta solo su `127.0.0.1` ed è protetta da un token: un sito web
  aperto nel browser non può impartire comandi alla PS5.

Dati locali (configurazione, profili, cache, log):
`%APPDATA%\PS5SpaceExplorer` su Windows, `~/.ps5space` altrove.

## Sviluppo

```bash
python -m unittest discover -s tests -v                 # test (server finto ftpsrv + variante solo-LIST)
python tests/fake_ps5_ftp.py /tmp/fakeps5 2121          # finta PS5 per provare la UI senza console
```

Struttura:

```
ps5space/
  ftpclient.py   client FTP robusto (MLSD/LIST, quirk ftpsrv, riconnessione)
  listing.py     parser MLSD / LIST (Unix e DOS)
  scanner.py     scansione ricorsiva parallela, alias, esclusioni
  tree.py        albero + dimensioni bottom-up + cache JSON
  residues.py    rilevamento residui per title ID
  ops.py         elimina/sposta/rinomina con verifica dal vivo e protezioni
  session.py     stato della console collegata
  server.py      server HTTP locale + API JSON
  static/        interfaccia (HTML/CSS/JS senza dipendenze)
```

## Roadmap

1. ✅ MVP visualizzazione
2. ✅ Cache e aggiornamento
3. ✅ Gestione file con protezioni
4. ✅ Rilevamento residui
5. 🟡 Rifinitura: treemap ✅, selezione multipla ✅, riepilogo ✅. Da fare:
   spostamento tra dischi diversi (copia + elimina) e nomi dei giochi letti da `param.json`
6. ⏳ Eseguibile `.exe` (PyInstaller) e payload da eseguire sulla console
