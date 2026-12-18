# PS5 Space Explorer

*Un "TreeSize" per la PS5.* File manager per PS5 con jailbreak:
navigazione stile Esplora File con la **dimensione di ogni cartella sempre visibile**,
**spazio libero dei dischi**, elenco dei giochi con il loro peso, gestione dei file
(elimina, sposta, rinomina) e **rilevamento dei residui e doppioni** tramite title ID.
Riconosce i giochi montati da **ShadowMount**.

App per PC (Python, nessuna dipendenza esterna) con interfaccia web locale.
Sulla PS5 gira un piccolo **agente** (`ps5space-agent.elf`) che l'app invia da sola:
non serve nessun server FTP.

## Avvio rapido

1. Sulla PS5 avvia il jailbreak (**Relapse**) e **onionHEN** (o un altro HEN con il
   caricatore di payload sulla porta **9021**, quello che usa anche ps5upload).
2. Sul PC installa [Python](https://www.python.org/downloads/) (3.9 o più recente).
   Su Windows, durante l'installazione spunta **"Add python.exe to PATH"**.
3. Fai doppio clic su **`avvia.bat`** (Windows) o lancia `./avvia.sh` (Linux/macOS), oppure:
   ```bash
   python -m ps5space
   ```
4. Si apre il browser. Scrivi l'IP della PS5 (lo trovi in
   *Impostazioni → Rete → Stato della connessione*), **lascia vuota la porta** e premi **Collega**.
5. L'app invia l'agente alla PS5 tramite la porta 9021. Sulla console compare la notifica
   **"PS5 Space Explorer: agente attivo su IP:9314"** e parte la scansione.

L'agente resta attivo finché non spegni o riavvii la PS5; le connessioni successive lo
trovano già pronto. Se l'app viene aggiornata, la nuova versione dell'agente sostituisce
da sola quella vecchia.

### Invio manuale dell'agente

Se l'invio automatico non funziona (caricatore su un'altra porta, HEN diverso) puoi
mandare tu il file `ps5space/payload/ps5space-agent.elf` con **ps5upload → Invia payload**,
con il *Payload manager* o con qualsiasi altro strumento. Poi in app premi Collega con
l'IP. L'invio automatico si disattiva in **Impostazioni**.

### Senza agente (FTP)

L'app funziona ancora con un server FTP (plugin FTP di onionHEN sulla porta 1337,
ftpsrv sulla 2121, etaHEN sulla 1337): scrivi la porta nel campo **Porta FTP**.
Con ftpsrv lo **spazio libero non è disponibile**; con l'agente sì.

Se qualcosa non va, premi **Test compatibilità**: controlla ogni passaggio
(agente, caricatore 9021, FTP) e produce un rapporto da copiare.
Il test si può fare anche da terminale:
```bash
python -m ps5space --test 192.168.1.50
```

## L'agente PS5

`payload/agent.c` è un payload per PS5 (SDK [ps5-payload-dev](https://github.com/ps5-payload-dev/sdk))
che ascolta sulla porta **9314** con un protocollo testuale semplice. Rispetto all'FTP:

- **spazio libero e totale di ogni disco** (interno, USB, M.2), letto come fanno
  ShadowMountPlus e PS5-Upload-Suite (`getfsstat` + `statfs`); il totale esclude la
  riserva del filesystem, come nelle Impostazioni della PS5;
- **scansione completa in un'unica richiesta**: la PS5 percorre l'albero da sola e invia
  solo nomi, dimensioni e date, molto più veloce di migliaia di `MLSD`;
- eliminazione ricorsiva e **spostamento tra dischi** (copia, verifica, elimina) eseguiti
  sulla console, con l'avanzamento mostrato in app;
- non attraversa mai un altro disco montato dentro la cartella che elimina o sposta
  (es. i mount di ShadowMount): quel contenuto resta intatto;
- compilato con le stesse opzioni e librerie di `ftpsrv-ps5.elf`, e usa solo funzioni
  di sistema già usate dai payload inclusi in Relapse;
- rete di sicurezza propria: l'agente rifiuta di eliminare o spostare le cartelle di
  primo e secondo livello (`/user/app`, `/mnt/usb0`, …) e le aree di sistema
  (`/system*`, `/preinst*`, `/update`, `/dev`, `/proc`), anche se glielo chiedesse l'app.
- **uscita sicura** (dalla versione 1.0.2): appena avviato, l'agente usa il kernel una sola
  volta (per i permessi di lettura) e poi rilascia la pipe kernel dell'SDK, come fa
  [BFpilot](https://github.com/ItsBlurf/BFpilot). L'SDK la lascerebbe puntata su memoria
  del kernel, e chiudere il payload in quello stato può bloccare la console. Il
  **Test compatibilità** mostra la voce "Uscita sicura dell'agente".

> ⚠️ Come i server FTP dei payload, l'agente **non ha password**: chiunque sia sulla
> stessa rete locale può collegarsi alla porta 9314 finché la PS5 è accesa.
> Usalo sulla rete di casa.

Per ricompilarlo:
```bash
export PS5_PAYLOAD_SDK=/percorso/ps5-payload-sdk
make -C payload install     # crea l'ELF e lo copia in ps5space/payload/
make -C payload host        # versione Linux usata dai test (--root DIR, --port N)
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

(Con l'agente queste particolarità non servono: la tabella riguarda solo la modalità FTP.)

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

> ⚠️ La modalità FTP è stata provata su una PS5 vera (FW 13.60, ftpsrv). L'agente è stato
> provato con la sua versione Linux (`make host`) e un finto filesystem PS5, non ancora
> sulla console. Alla prima connessione usa **Test compatibilità** e, in caso di problemi,
> copia il rapporto.

## Interfaccia

La barra laterale mostra sempre la console collegata, le sezioni e lo spazio libero di ogni disco.
Il tema (chiaro o scuro) segue quello di Windows.

- **Panoramica**: tabella dei dischi (SSD interno, memorie estese, USB) con spazio libero, totale e
  spazio occupato dai file letti dall'app, più i giochi più grandi e lo spazio recuperabile.
- **File**: Nome | Dimensione | Quota | Tipo | Modificato, ordinabile per colonna
  (di default per dimensione decrescente). Ci sono anche Indietro (Alt+←), il percorso cliccabile,
  un filtro (tasto `/`) e la vista **Mappa** (treemap).
  Entri in una cartella con doppio clic o clic sul nome; selezionando elementi compare la barra con
  Rinomina / Sposta / Elimina, e il **tasto destro** apre il menu delle azioni.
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
python -m unittest discover -s tests -v                    # test (finta PS5: agente, ftpsrv, onionHEN, solo-LIST)
python tests/fake_ps5_ftp.py /tmp/fakeps5 1337 onion       # finta PS5 per provare la UI senza console
```

Struttura:

```
payload/
  agent.c        agente per PS5 (porta 9314), compilabile anche per Linux
ps5space/
  agent.py       client dell'agente, invio del payload alla porta 9021, test
  payload/       ps5space-agent.elf già compilato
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
