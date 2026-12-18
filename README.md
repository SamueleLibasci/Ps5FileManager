# PS5 Space Explorer

*Un "TreeSize" per la PS5.* File manager per PS5 con jailbreak:
navigazione stile Esplora File con la **dimensione di ogni cartella sempre visibile**,
**spazio libero dei dischi**, elenco dei giochi con il loro peso, gestione dei file
(elimina, sposta, rinomina) e **rilevamento dei residui e doppioni** tramite title ID.
Riconosce i giochi montati da **ShadowMount**.

Ci sono **due versioni**, con la stessa interfaccia:

| | Versione PC | Versione payload |
|---|---|---|
| Cosa serve | PS5 + PC con Python | solo la PS5 |
| Come si avvia | `avvia.bat` sul PC, poi Collega | invii `ps5space-agent.elf` alla PS5 e apri l'icona in **Contenuti multimediali** (la crea l'agente al primo avvio), oppure `http://IP_PS5:9315` da telefono o PC |
| Dove restano cache e impostazioni | sul PC | nel browser che usi (quello della PS5 o un altro) |
| Senza agente (solo FTP) | sì | no |

In entrambe sulla PS5 gira lo stesso piccolo **agente** (`ps5space-agent.elf`):
non serve nessun server FTP.

## Versione payload (senza PC)

1. Sulla PS5 avvia il jailbreak (**Relapse** + **onionHEN**).
2. Invia `ps5space/payload/ps5space-agent.elf` alla console con il **Payload manager**,
   con **ps5upload → Invia payload** o con qualsiasi strumento che usa la porta 9021.
3. Appena parte, l'agente mostra **"PS5 Space Explorer: avvio agente …"**, poi la notifica **"PS5 Space Explorer attivo: apri http://IP:9315 nel
   browser"** (se l'icona c'è già: "aprilo da Contenuti multimediali o da …").
   Se resta fermo dopo la prima notifica, ogni passaggio dell'avvio è scritto in
   `/user/data/ps5space-agent.log` (leggibile dal file browser di ps5upload o via FTP).
4. **Al primo avvio** l'agente aggiunge da solo l'icona **PS5 Space Explorer** in
   **Contenuti multimediali** (notifica "icona aggiunta in Contenuti multimediali").
   Se non ci riesce lo dice con una notifica: in quel caso puoi provare
   `ps5space/payload/ps5space-icona.elf`, che fa la stessa cosa da solo.
5. Apri l'icona: la gestione si apre nel browser della console, già collegata, e la
   scansione parte da sola. In alternativa apri `http://IP:9315` dal browser del
   telefono o del PC (stessa rete).

L'icona è un collegamento alla pagina dell'agente (`http://127.0.0.1:9315/`), creato
come fanno BFpilot e il Payload manager: `/user/app/SPEX00001/sce_sys` con `param.json`
e `icon0.png`, registrato con `sceAppInstUtilAppInstallTitleDir`. Non contiene
programmi: se l'agente non è attivo, la pagina non si apre.
È un payload separato apposta: le librerie di installazione di Sony le carica solo lui.
Nelle versioni 1.0.4 e 1.0.5 le caricava l'agente, e sul firmware 13.60 l'agente non
partiva più.

Note:
- **cache, impostazioni e registro delle azioni restano nel browser.** Da un altro
  dispositivo la prima scansione si rifà da capo.
- **dopo un riavvio della PS5** l'agente va reinviato (come ogni payload). Poi riapri
  l'icona o ricarica la pagina. Se il tuo caricatore ha l'avvio automatico dei payload,
  aggiungi lì `ps5space-agent.elf`.
- **l'icona resta nel menu** anche quando l'agente non è attivo; per toglierla elimina
  la cartella `/user/app/SPEX00001` (o l'icona dal menu).
- la pagina parla solo con l'agente della PS5 che l'ha servita. L'agente rifiuta
  richieste da altri siti (controlla l'intestazione `X-PS5Space`, l'origine e il nome
  host), quindi una pagina web qualsiasi non può usarlo di nascosto.
- **le regole di sicurezza sono le stesse della versione PC.** Prima di ogni azione la
  PS5 viene riletta, le cartelle di sistema sono bloccate e le sorgenti ShadowMount
  chiedono di scrivere ELIMINA.

## Versione PC

### Avvio rapido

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
   **"PS5 Space Explorer attivo: apri http://IP:9315 nel browser"** e sul PC parte la
   scansione. Puoi ignorare l'indirizzo della notifica: è quello della versione payload,
   e funziona anche mentre usi l'app sul PC.

L'agente resta attivo finché non spegni o riavvii la PS5; le connessioni successive lo
trovano già pronto. Se l'app viene aggiornata, la nuova versione dell'agente sostituisce
da sola quella vecchia.

#### Invio manuale dell'agente

Se l'invio automatico non funziona (caricatore su un'altra porta, HEN diverso) puoi
mandare tu il file `ps5space/payload/ps5space-agent.elf` con **ps5upload → Invia payload**,
con il *Payload manager* o con qualsiasi altro strumento. Poi in app premi Collega con
l'IP. L'invio automatico si disattiva in **Impostazioni**.

#### Senza agente (FTP)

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
che ascolta sulla porta **9314** con un protocollo testuale semplice (usato dall'app per PC)
e sulla porta **9315** in HTTP: lì serve l'interfaccia della versione payload, inclusa
nell'ELF e compressa, e accetta gli stessi comandi su `POST /cmd`. Rispetto all'FTP:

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
  di sistema già usate dai payload inclusi in Relapse (le librerie per l'icona nel
  menu si caricano solo a runtime, la prima volta, dopo che le porte sono aperte);
- rete di sicurezza propria: l'agente rifiuta di eliminare o spostare le cartelle di
  primo e secondo livello (`/user/app`, `/mnt/usb0`, …) e le aree di sistema
  (`/system*`, `/preinst*`, `/update`, `/dev`, `/proc`), anche se glielo chiedesse l'app.
- **nome riconoscibile**: nell'elenco dei processi (PS5Upload, gestori di payload) compare
  come **ps5space-agent.elf**, il nome del file, anche quando il caricatore lo chiama
  `payload.elf`. Così PS5Upload lo mostra "in esecuzione". Il Test compatibilità mostra
  il nome che vede il sistema;
- **uscita sicura** (dalla versione 1.0.2): appena avviato, l'agente usa il kernel una sola
  volta (per i permessi di lettura) e poi rilascia la pipe kernel dell'SDK, come fa
  [BFpilot](https://github.com/ItsBlurf/BFpilot). L'SDK la lascerebbe puntata su memoria
  del kernel, e chiudere il payload in quello stato può bloccare la console. Il
  **Test compatibilità** mostra la voce "Uscita sicura dell'agente".

> ⚠️ Come i server FTP dei payload, l'agente **non ha password**: chiunque sia sulla
> stessa rete locale può collegarsi alle porte 9314 e 9315 finché la PS5 è accesa.
> Usalo sulla rete di casa.

Per ricompilarlo:
```bash
export PS5_PAYLOAD_SDK=/percorso/ps5-payload-sdk
make -C payload install     # crea i due ELF e li copia in ps5space/payload/
make -C payload host        # versione Linux usata dai test (--root DIR, --port N)
```
L'interfaccia inclusa nell'agente (`payload/webui.h`) viene rigenerata da `make` quando
cambia un file in `ps5space/static/` (oppure: `python3 payload/gen_webui.py`). Nella
versione payload la logica dell'app Python è riscritta in JavaScript
(`ps5space/static/local.js`): gli stessi controlli, gli stessi testi, la cache in IndexedDB.
I test `tests/test_payload_ui.py` la provano in un browser vero (servono Node.js e Playwright).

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
