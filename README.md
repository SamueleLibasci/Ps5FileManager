# PS5 Space Explorer

*Un "TreeSize" per la PS5 via FTP.* File manager per PS5 con jailbreak:
navigazione stile Esplora File con la **dimensione di ogni cartella sempre visibile**,
elenco dei giochi con il loro peso, gestione dei file (elimina, sposta, rinomina) e
**rilevamento dei residui e doppioni** tramite title ID. Riconosce i giochi montati da **ShadowMount**.

App per PC (Python, nessuna dipendenza esterna) con interfaccia web locale.

## Avvio rapido (Relapse + onionHEN)

1. Sulla PS5 avvia il jailbreak (**Relapse**) e **onionHEN**.
2. Attiva il server FTP: **onionHEN → Toolbox → Plugins → FTP Server**. Usa la porta **1337**.
   - Se usi un altro server FTP: **ftpsrv** (ps5-payload-dev) usa la porta 2121, **etaHEN** la 1337.
3. Sul PC installa [Python](https://www.python.org/downloads/) (3.9 o più recente).
   Su Windows, durante l'installazione spunta **"Add python.exe to PATH"**.
4. Fai doppio clic su **`avvia.bat`** (Windows) o lancia `./avvia.sh` (Linux/macOS), oppure:
   ```bash
   python -m ps5space
   ```
5. Si apre il browser. Premi **🔍 Cerca la PS5 in rete**, oppure scrivi l'IP della PS5
   (lo trovi in *Impostazioni → Rete → Stato della connessione*) e premi **Collega**.

Se la porta indicata è sbagliata, l'app prova da sola le porte più comuni
(1337, 2121, 21, 2122, 1338). Se qualcosa non va, premi **Test compatibilità**:
controlla ogni passaggio e produce un rapporto da copiare.

Il test si può fare anche da terminale:
```bash
python -m ps5space --test 192.168.1.50
```

## Compatibilità

Su firmware 13.60 (e in generale con Relapse, 7.00–13.60) la PS5 non ha un FTP proprio.
Il server lo fornisce un payload. Il client è stato scritto leggendo il sorgente dei due
server più usati e ne gestisce le particolarità.

| Server | Particolarità | Come la gestiamo |
|---|---|---|
| **plugin FTP di onionHEN** (ftpsrv 1.16-ng, porta 1337) | `RNTO` tra dischi diversi avvia uno **spostamento in background** ("250 Move started in background"); nel frattempo gli altri comandi rispondono `450` | lo spostamento viene seguito fino alla fine, con l'avanzamento in byte |
| | link simbolici `OS.unix=slink:` nel MLSD, `/proc` virtuale (dove `DELE` uccide i processi!) | link non seguiti e non contati due volte; `/proc` escluso e bloccato |
| | spazio libero con `AVBL`/`XQUOTA` | mostrato nella Panoramica |
| **ftpsrv** (ps5-payload-dev, porta 2121) | `MLSD` ignora il percorso | sempre `CWD <percorso>` e poi `MLSD` |
| | `DELE`/`RMD` rispondono `226` | accettata qualsiasi risposta 2xx |
| | `RMD` non ricorsivo, `RNTO` tra dischi diversi → errore | eliminazione ricorsiva lato client; messaggio chiaro per lo spostamento tra dischi |
| | solo `PASV`, `USER` → `230` senza `PASS` | supportato |
| tutti | server senza `MLSD` | passaggio automatico a `LIST` (formati Unix e DOS) |

Inoltre:
- **Connessione instabile**: ogni connessione persa viene ripristinata e la cartella riletta.
  Prima di ripetere un comando distruttivo l'app verifica se era già stato eseguito.
- **Scansione interrotta**: se la connessione cade durante la prima scansione,
  i dati letti fino a quel momento vengono mostrati comunque, segnalati come *incompleti*.
- Le cartelle non leggibili vengono segnalate senza bloccare la scansione.

### ShadowMount, kstuff, etaHEN, ps5upload

- **ShadowMount(Plus)**: l'app legge `/user/app/<ID>/mount.lnk` e `mount_img.lnk`. Così
  la cartella o l'immagine (`.ffpkg`, `.exfat`, `.ffpfs`) da cui gira un gioco non viene mai
  proposta come "residuo"; è segnata **🎮 in uso (ShadowMount)** e per modificarla
  bisogna scrivere una parola di conferma. Prima di ogni azione questi collegamenti vengono
  **riletti dal vivo** sulla PS5. I mount (`/mnt/shadowmnt`, `/system_ex/app/<ID>`) non vengono
  contati due volte.
- Configurazioni di etaHEN, onionHEN, ShadowMount e kstuff: modificabili solo con conferma scritta.
- **ps5upload** non interferisce: usa porte proprie. Le sue cartelle di destinazione
  (homebrew, `ps5upload` su USB) sono incluse nella ricerca dei residui.

> ⚠️ I test sono stati fatti con un server FTP finto che riproduce fedelmente ftpsrv e il
> plugin di onionHEN (`tests/fake_ps5_ftp.py`), non su una console vera. Alla prima
> connessione usa **Test compatibilità** e, in caso di problemi, copia il rapporto.

## Interfaccia

- **Panoramica**: un riquadro per ogni disco (SSD interno, memorie estese, USB) con lo spazio
  occupato, lo spazio libero se il server lo fornisce, quanto puoi liberare e i giochi più pesanti.
- **Esplora file**: Nome | Dimensione | Peso nella cartella | Tipo | Modificato, ordinabile per colonna
  (di default per dimensione decrescente). Ci sono anche il breadcrumb, un filtro e la vista **Mappa** (treemap).
  Entri in una cartella con doppio clic o clic sul nome; il **tasto destro** apre il menu delle azioni.
  Accanto alle cartelle dei giochi compare il loro nome (letto da `param.json`).
- **Giochi**: tutti i giochi installati con nome, posizione e peso, incluse patch e DLC.
  Per ognuno vedi dove sono i suoi file.
- **Residui**: segnalazioni per title ID (`PPSA`, `CUSA`, `PCSA`…) tra `/user/app` e
  `/data/homebrew`, `/data/etaHEN/games`, `/mnt/usbN/homebrew`, `/mnt/extN/...`:
  - *residuo di installazione* (`.ava-part`, `.pkg`, `.part`, archivi…)
  - *possibile doppione* di un gioco già installato
  - *gioco montato*: **non** è un residuo, è mostrato a parte
  
  L'app non cancella mai nulla da sola. Per ogni residuo propone il test sicuro
  **"Rinomina in _OLD"**: rinomini, riavvii la PS5 e avvii il gioco; se funziona, elimini.
- Scorciatoie: F5 per riscansionare, Backspace per salire, Canc per eliminare, F2 per rinominare, Invio per aprire.
- All'apertura vedi subito i dati salvati (*"Dati del …"*) mentre l'app li aggiorna in background.

## Sicurezza (regola d'oro)

- La cache serve **solo per la visualizzazione**.
- Prima di ogni azione l'app **verifica dal vivo** sulla PS5 gli elementi scelti
  (dimensione e numero di file reali) e i collegamenti di ShadowMount.
  Se qualcosa è cambiato, lo segnala e aggiorna la vista.
- La conferma mostra nome, dimensione e numero di file, e avvisa che l'operazione è irreversibile.
- **Cartelle di sistema bloccate**: `/system*`, `/preinst*`, `/update`, `/dev`, `/proc`,
  `/user/home`, `/user/system`, `/user/license`, `/user/settings`, `/mnt/sandbox`,
  `/mnt/shadowmnt`, i punti di mount e le cartelle di primo livello.
- Per le cartelle delicate devi scrivere `ELIMINA` o `CONFERMO`. Sono i giochi in `/user/app`,
  patch, DLC, salvataggi, le configurazioni dei payload e le sorgenti di ShadowMount.
- Una sola operazione distruttiva alla volta. Le azioni sono registrate in `actions.log`.
- L'interfaccia ascolta solo su `127.0.0.1` ed è protetta da un token: un sito web
  aperto nel browser non può impartire comandi alla PS5.

Dati locali (configurazione, profili, cache, log):
`%APPDATA%\PS5SpaceExplorer` su Windows, `~/.ps5space` altrove.

## Sviluppo

```bash
python -m unittest discover -s tests -v                    # test (finta PS5: ftpsrv, onionHEN, solo-LIST)
python tests/fake_ps5_ftp.py /tmp/fakeps5 1337 onion       # finta PS5 per provare la UI senza console
```

Struttura:

```
ps5space/
  ftpclient.py   client FTP robusto (MLSD/LIST, particolarità dei server, riconnessione, test, ricerca in rete)
  listing.py     parser MLSD / LIST (Unix e DOS, link simbolici)
  scanner.py     scansione ricorsiva parallela, alias, mount, esclusioni
  tree.py        albero + dimensioni bottom-up + cache JSON
  ps5info.py     nomi dei giochi, collegamenti ShadowMount, spazio dei dischi
  residues.py    rilevamento residui per title ID
  ops.py         elimina/sposta/rinomina con verifica dal vivo e protezioni
  session.py     stato della console collegata
  server.py      server HTTP locale + API JSON
  static/        interfaccia (HTML/CSS/JS senza dipendenze)
```
