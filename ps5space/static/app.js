"use strict";
/* PS5 Space Explorer — interfaccia (vanilla JS, nessuna dipendenza) */

const TOKEN = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
const AGENT_PORT = 9314;
// Versione payload: pagina servita dall'agente sulla PS5, logica in local.js
const PAYLOAD = !!window.PS5LOCAL;
// Browser della PS5 (icona in Contenuti multimediali): si guarda dalla TV, tutto più grande.
if (/PlayStation/i.test(navigator.userAgent)) document.documentElement.classList.add("tv");

const st = {
  path: "/",
  hist: [],              // cartelle visitate, per il tasto Indietro
  listing: null,
  sortKey: "size",
  sortAsc: false,
  selected: new Set(),
  lastClicked: null,
  view: "list",
  tab: "overview",
  state: null,
  seq: -1,
  pollTimer: null,
  highlight: null,
  rowsData: [],
  games: null,
  residues: null,
  forceWelcome: false,
};

// ------------------------------------------------------------------ icone
const ICONS = {
  folder: '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"/>',
  file: '<path d="M6.5 3h7.5l4.5 4.5V21h-12z"/><path d="M14 3v4.5h4.5"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  disc: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.5"/>',
  package: '<path d="M3.5 7.5 12 3.5l8.5 4v9L12 20.5l-8.5-4z"/><path d="M3.5 7.5 12 11.5l8.5-4M12 11.5v9"/>',
  back: '<path d="M14.5 5.5 8 12l6.5 6.5"/>',
  up: '<path d="M12 19V5.5M6 11.5l6-6 6 6"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.5H15"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="m19.5 19.5-4.2-4.2"/>',
  settings: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  help: '<circle cx="12" cy="12" r="8.5"/><path d="M9.7 9.6a2.4 2.4 0 0 1 4.7.6c0 1.6-2.4 2-2.4 3.6"/><path d="M12 16.8v.01"/>',
  lock: '<rect x="5.5" y="10.5" width="13" height="9.5" rx="1.5"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
  overview: '<rect x="4" y="4" width="7" height="7" rx="1.2"/><rect x="13" y="4" width="7" height="7" rx="1.2"/><rect x="4" y="13" width="7" height="7" rx="1.2"/><rect x="13" y="13" width="7" height="7" rx="1.2"/>',
  games: '<path d="M7.5 7.5h9a4.5 4.5 0 0 1 4.5 4.5v1.3a3.2 3.2 0 0 1-5.8 1.9L14.5 14h-5l-.7 1.2A3.2 3.2 0 0 1 3 13.3V12a4.5 4.5 0 0 1 4.5-4.5z"/><path d="M8.5 10.5v3M7 12h3M15.5 11.5h.01M17.5 13h.01"/>',
  copies: '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="1.5"/><path d="M15.5 8.5V5.5A1.5 1.5 0 0 0 14 4H5.5A1.5 1.5 0 0 0 4 5.5V14a1.5 1.5 0 0 0 1.5 1.5h3"/>',
};
const icon = (n) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n] || ""}</svg>`;
function setIcon(id, name, label) { $(id).innerHTML = icon(name) + (label ? `<span>${label}</span>` : ""); }

// ------------------------------------------------------------------ utilità
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtSize(b) {
  if (b === null || b === undefined) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v : v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)).toString().replace(".", ",") + " " + u[i];
}
function fmtNum(n) { return (n == null ? 0 : n).toLocaleString("it-IT"); }
function fmtDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString("it-IT", { day: "2-digit", month: "2-digit", year: "numeric" }) + " " +
    d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
}
function fmtTime(ts) {
  const d = new Date(ts * 1000);
  const today = new Date().toDateString() === d.toDateString();
  return (today ? "oggi" : d.toLocaleDateString("it-IT")) + " alle " + d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
}
const EXT_NAMES = { pkg: "Pacchetto PKG", ffpkg: "Immagine gioco", exfat: "Immagine gioco", ffpfs: "Immagine gioco",
  ffpfsc: "Immagine gioco", "ava-part": "Download parziale", part: "Download parziale", elf: "Payload ELF",
  bin: "File BIN", json: "JSON", ini: "Configurazione", lnk: "Collegamento", mp4: "Video", mkv: "Video",
  png: "Immagine", jpg: "Immagine", zip: "Archivio", rar: "Archivio", "7z": "Archivio" };
function typeOf(c) {
  if (c.is_link) return "Collegamento";
  if (c.is_dir) return "Cartella";
  const m = /\.([A-Za-z0-9-]{1,10})$/.exec(c.name);
  if (!m) return "File";
  return EXT_NAMES[m[1].toLowerCase()] || "File " + m[1].toUpperCase();
}
function iconOf(c) {
  if (c.is_link) return "link";
  if (c.is_dir) return "folder";
  if (/\.(ffpkg|exfat|ffpfs|ffpfsc)$/i.test(c.name)) return "disc";
  if (/\.(pkg|zip|rar|7z)$/i.test(c.name)) return "package";
  return "file";
}
function parentOf(p) { if (p === "/") return "/"; const i = p.lastIndexOf("/"); return i <= 0 ? "/" : p.slice(0, i); }
function baseName(p) { return p === "/" ? "/" : p.slice(p.lastIndexOf("/") + 1); }
function isRealAlias(a) { return a && a.startsWith("/"); }
function plural(n, one, many) { return `${fmtNum(n)} ${n === 1 ? one : many}`; }

async function api(method, url, body) {
  if (PAYLOAD) return window.PS5LOCAL.api(method, url, body);
  const opt = { method, headers: { "X-Token": TOKEN } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(url, opt); } catch (e) {
    throw new Error("L'app sul PC non risponde. Controlla che la finestra della console sia ancora aperta, poi ricarica la pagina.");
  }
  let data;
  try { data = await r.json(); } catch { data = { error: "Risposta non valida dal server locale" }; }
  if (r.status === 403 && /Token/.test(data.error || "")) {
    toast("L'app è stata riavviata: ricarico la pagina…", true);
    setTimeout(() => location.reload(), 1200);
  }
  if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
  return data;
}
const GET = (u) => api("GET", u);
const POST = (u, b) => api("POST", u, b || {});

let toastT;
function toast(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toastT);
  toastT = setTimeout(() => t.classList.add("hidden"), isErr ? 8000 : 3200);
}

// ------------------------------------------------------------------ finestre
function modal(title, bodyHtml, actions) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = bodyHtml;
  const box = $("modalActions");
  box.innerHTML = "";
  (actions === undefined ? [{ label: "Chiudi", cls: "primary" }] : actions).forEach((a) => {
    const b = document.createElement("button");
    b.className = "btn " + (a.cls || "");
    b.textContent = a.label;
    b.onclick = async () => {
      if (a.onClick) {
        b.disabled = true;
        let keep;
        try { keep = await a.onClick(b); } finally { b.disabled = false; }
        if (keep === true) return;
      }
      closeModal();
    };
    box.appendChild(b);
  });
  $("modal").classList.remove("hidden");
  const first = box.querySelector(".primary");
  if (first && !$("modalBody").querySelector("input")) first.focus();
}
function closeModal() { $("modal").classList.add("hidden"); $("modalBody").innerHTML = ""; delete $("modal").dataset.locked; }
$("modal").addEventListener("mousedown", (e) => { if (e.target === $("modal") && !$("modal").dataset.locked) closeModal(); });
const WAIT = `<div class="progress indet"><div></div></div>`;

// ------------------------------------------------------------------ stato generale
async function refreshState() {
  try {
    const s = await GET("/api/state");
    st.state = s;
    renderState();
    const sess = s.session;
    if (sess && sess.seq !== st.seq) {
      st.seq = sess.seq;
      st.games = null; st.residues = null;
      await refreshTab(true);
    }
  } catch (e) {
    $("dataStatus").innerHTML = `<span class="warn">${esc(e.message)}</span>`;
  } finally {
    clearTimeout(st.pollTimer);
    const scanning = !!(st.state && st.state.session && st.state.session.scan && st.state.session.scan.state === "running");
    st.pollTimer = setTimeout(refreshState, scanning ? 1000 : 4000);
  }
}

function isAgent(prof) { return prof && +prof.port === AGENT_PORT; }

function renderState() {
  const s = st.state;
  const sess = s.session;
  const showWelcome = !sess || st.forceWelcome;
  $("welcome").classList.toggle("hidden", !showWelcome);
  $("appMain").classList.toggle("hidden", showWelcome);
  $("side").classList.toggle("hidden", showWelcome);
  renderProfiles();
  if (!sess) return;

  const sc = sess.scan;
  const running = sc && sc.state === "running";
  const failed = sc && sc.state === "failed";
  const prof = sess.profile;
  $("connName").textContent = prof.name;
  $("connAddr").textContent = prof.host + (PAYLOAD ? " · da questa PS5" : isAgent(prof) ? " · agente" : ` · FTP ${prof.port}`);
  $("connDot").className = "dot " + (running ? "busy" : failed ? "off" : sc && sc.state === "done" ? "on" : "");
  $("connDot").title = running ? "Lettura in corso" : failed ? "PS5 non raggiungibile" : "Collegata";

  // stato dei dati (in basso nella barra laterale)
  let html = "";
  if (sess.scanned_at) {
    html += `Dati di ${fmtTime(sess.scanned_at)}`;
    if (sess.meta && sess.meta.partial) html += ` · <span class="warn">incompleti</span>`;
    else if (sess.from_cache && !running) html += ` · <span class="warn">salvati</span>`;
  } else if (!running) {
    html += `<span class="warn">Nessun dato</span>`;
  }
  if (sc && sc.state === "done" && sc.errors) html += `<br><button class="linkbtn" id="scanErrLink">${plural(sc.errors, "cartella non leggibile", "cartelle non leggibili")}</button>`;
  $("dataStatus").innerHTML = html;
  const el = $("scanErrLink");
  if (el) el.onclick = showScanErrors;

  $("scanBox").classList.toggle("hidden", !running);
  $("rescanBtn").disabled = running;
  if (running) {
    const phase = sc.phase && sc.phase !== "scansione" ? ` (${sc.phase})` : "";
    $("scanText").textContent = `Lettura${phase}: ${fmtNum(sc.files)} file · ${fmtSize(sc.bytes)}`;
    $("scanText").title = sc.current || "";
  }

  const banner = $("banner");
  if (failed) {
    const where = sess.meta && sess.meta.partial ? "Vedi i dati letti fino all'interruzione."
      : sess.scanned_at ? "Vedi i dati dell'ultima lettura riuscita." : "";
    const fix = PAYLOAD
      ? "Controlla che la PS5 sia accesa e che l'agente sia ancora in esecuzione: se hai riavviato la console, reinvia ps5space-agent.elf e ricarica la pagina."
      : isAgent(prof)
      ? "Controlla che la PS5 sia accesa e con il jailbreak attivo: l'agente viene reinviato da solo."
      : "Controlla che la PS5 sia accesa e che il server FTP sia avviato.";
    banner.className = "banner";
    banner.innerHTML = `<div class="b-txt"><b>La PS5 non risponde.</b> ${esc(where)}
      <span class="muted">${esc(fix)} Dettaglio: ${esc(sc.fatal || "")}</span></div>
      <div class="b-act"><button class="btn" id="bTest">Test compatibilità</button><button class="btn primary" id="bRetry">Riprova</button></div>`;
    $("bRetry").onclick = startScan;
    $("bTest").onclick = () => runTest(prof.host, prof.port);
  } else if (sc && sc.state === "cancelled") {
    banner.className = "banner warn";
    banner.innerHTML = `<div class="b-txt">Lettura annullata: stai vedendo i dati precedenti.</div>
      <div class="b-act"><button class="btn" id="bRetry">Riscansiona</button></div>`;
    $("bRetry").onclick = startScan;
  } else {
    banner.className = "banner hidden";
  }

  const n = sess.residues || 0;
  $("resCount").textContent = n || "";
  $("resCount").className = "count" + (n ? " alert" : "");
  $("gamesCount").textContent = sess.games_count || "";
  renderSideDisks(sess);
  if (st.tab === "overview" && !running) renderOverview();
}

function diskMeter(d, cls) {
  if (!d.total) return "";
  const used = d.total - (d.free == null ? 0 : d.free);
  const filesPct = Math.min(100, (d.size / d.total) * 100);
  const otherPct = Math.max(0, Math.min(100 - filesPct, ((used - d.size) / d.total) * 100));
  return `<div class="meter ${cls || ""}"><div class="m-files" style="width:${filesPct}%"></div><div class="m-other" style="width:${otherPct}%"></div></div>`;
}
function renderSideDisks(sess) {
  const list = (sess.summary && sess.summary.storages) || [];
  const box = $("sideDisks");
  if (!list.length) { box.innerHTML = `<div class="side-empty">${sess.has_data ? "Nessun disco" : "In attesa della prima lettura"}</div>`; return; }
  box.innerHTML = list.map((d, i) => `<button data-disk="${i}" title="${esc(d.path)}">
      <div class="sd-top"><span class="sd-name">${esc(d.label)}</span>
      <span class="sd-free">${d.total ? fmtSize(d.free) + " liberi" : fmtSize(d.size)}</span></div>
      ${d.total ? diskMeter(d) : ""}</button>`).join("");
  box.querySelectorAll("[data-disk]").forEach((b) => (b.onclick = () => { setTab("explore"); navigate(list[+b.dataset.disk].path); }));
}

function renderProfiles() {
  const profs = (st.state && st.state.profiles) || [];
  const sess = st.state && st.state.session;
  $("savedProfiles").innerHTML = profs.length ? `<p class="saved-label">Console salvate</p><div class="profiles">` +
    profs.map((p, i) => `<button data-prof="${i}"><span class="f-main">${esc(p.name)}
      <span class="sub">${esc(p.host)} · ${isAgent(p) ? "agente" : "FTP " + p.port}</span></span></button>`).join("") + `</div>` : "";
  $("backBox").innerHTML = st.forceWelcome && sess ? `<button class="btn" id="backToSess">${icon("back")}Torna a ${esc(sess.profile.name)}</button>` : "";
  if ($("backToSess")) $("backToSess").onclick = () => { st.forceWelcome = false; renderState(); refreshTab(false); };
  $("savedProfiles").querySelectorAll("[data-prof]").forEach((b) => (b.onclick = () => {
    const p = profs[+b.dataset.prof];
    doConnect(p.host, isAgent(p) ? 0 : p.port, p.name);
  }));
  if (!$("host").value && profs[0] && document.activeElement !== $("host")) {
    $("host").value = profs[0].host;
    $("port").value = isAgent(profs[0]) ? "" : profs[0].port;
    $("pname").value = profs[0].name;
  }
}

// ------------------------------------------------------------------ collegamento
async function doConnect(host, port, name) {
  modal("Collegamento", `<p>Contatto la PS5 all'indirizzo <b>${esc(host)}</b> e, se serve, le invio l'agente.</p>${WAIT}`, []);
  $("modal").dataset.locked = "1";
  try {
    const s = await POST("/api/connect", { host, port: +port, name });
    closeModal();
    st.state = s; st.seq = -1; st.path = "/"; st.hist = []; st.forceWelcome = false; st.games = null; st.residues = null;
    toast((s.connect && s.connect.note) || "Collegata. Lettura della PS5 in corso.");
    setTab("overview");
    refreshState();
  } catch (e) {
    closeModal();
    modal("Collegamento non riuscito", `<div class="msg danger">${esc(e.message)}</div>`, [
      { label: "Test compatibilità", onClick: () => { runTest(host, port); return true; } },
      { label: "Chiudi", cls: "primary" },
    ]);
  }
}
$("connForm").addEventListener("submit", (e) => {
  e.preventDefault();
  doConnect($("host").value.trim(), $("port").value || 0, $("pname").value.trim());
});
$("changeConnBtn").onclick = () => { st.forceWelcome = true; renderState(); };
$("discoverBtn").onclick = async () => {
  const box = $("discoverResult");
  $("discoverBtn").disabled = true;
  box.innerHTML = `<p class="hint">Cerco nella rete locale…</p>`;
  try {
    const r = await POST("/api/discover");
    if (!r.found.length) {
      box.innerHTML = `<div class="msg warn">Nessuna PS5 trovata. Controlla che il jailbreak sia attivo e che PC e PS5 siano sulla stessa rete, oppure scrivi l'indirizzo.</div>`;
    } else {
      box.innerHTML = `<div class="found">` + r.found.map((f, i) =>
        `<button type="button" data-f="${i}"><span class="f-main">${esc(f.host)}<span class="sub">${esc(f.banner)}</span></span>
         <span class="muted">Collega</span></button>`).join("") + `</div>`;
      box.querySelectorAll("[data-f]").forEach((b) => (b.onclick = () => {
        const f = r.found[+b.dataset.f];
        $("host").value = f.host; $("port").value = f.kind === "ftp" ? f.port : "";
        doConnect(f.host, f.kind === "ftp" ? f.port : 0, $("pname").value.trim());
      }));
    }
  } catch (e) { box.innerHTML = `<div class="msg danger">${esc(e.message)}</div>`; }
  $("discoverBtn").disabled = false;
};
$("testBtn").onclick = () => {
  const host = $("host").value.trim();
  if (!host) return toast("Scrivi prima l'indirizzo della PS5", true);
  runTest(host, +$("port").value || 0);
};
async function runTest(host, port) {
  modal("Test compatibilità", `<p>Provo a collegarmi a <b>${esc(host)}</b> e a leggere le cartelle principali.</p>${WAIT}`, []);
  try {
    const r = await POST("/api/test", { host, port });
    const rows = (r.checks || []).map((c) => `<tr><td class="st ${c.ok ? "ok" : "ko"}">${c.ok ? "OK" : "No"}</td><td><b>${esc(c.name)}</b><br><span class="mono muted">${esc(c.detail)}</span></td></tr>`).join("");
    const head = r.ok ? `<div class="msg ok">La PS5 risponde ed è compatibile.</div>` : `<div class="msg danger">${esc(r.error || "Test non riuscito")}</div>`;
    modal(r.ok ? "Test riuscito" : "Test non riuscito", `${head}<table class="checks">${rows}</table>
      <label class="fld">Rapporto da copiare se chiedi aiuto</label><pre class="report">${esc(r.report || "")}</pre>`, [
      { label: "Copia rapporto", onClick: async () => { try { await navigator.clipboard.writeText(r.report || ""); toast("Rapporto copiato"); } catch { toast("Seleziona il testo e copialo a mano", true); } return true; } },
      ...(r.suggested_port ? [{ label: `Usa la porta ${r.suggested_port}`, cls: "primary", onClick: () => { $("port").value = r.suggested_port; doConnect(host, r.suggested_port, $("pname").value.trim()); return true; } }] : []),
      { label: "Chiudi", cls: r.suggested_port ? "" : "primary" },
    ]);
  } catch (e) { modal("Errore", `<div class="msg danger">${esc(e.message)}</div>`); }
}

async function startScan() { try { await POST("/api/scan", { action: "start" }); refreshState(); } catch (e) { toast(e.message, true); } }
$("rescanBtn").onclick = startScan;
$("cancelScanBtn").onclick = async () => { await POST("/api/scan", { action: "cancel" }); refreshState(); };

// ------------------------------------------------------------------ sezioni
const NAV_ICONS = { overview: "overview", explore: "folder", games: "games", residues: "copies" };
document.querySelectorAll(".nav button").forEach((b) => {
  b.insertAdjacentHTML("afterbegin", icon(NAV_ICONS[b.dataset.tab]));
  b.onclick = () => setTab(b.dataset.tab);
});
function setTab(t) {
  st.tab = t;
  document.querySelectorAll(".nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
  document.querySelectorAll(".tab").forEach((d) => d.classList.toggle("hidden", d.id !== "tab-" + t));
  refreshTab(false);
}
async function refreshTab(dataChanged) {
  if (!st.state || !st.state.session) return;
  if (st.tab === "explore") return loadListing(st.path, true);
  if (st.tab === "overview") { await ensureGames(dataChanged); await ensureResidues(dataChanged); return renderOverview(); }
  if (st.tab === "games") { await ensureGames(dataChanged); return renderGames(); }
  if (st.tab === "residues") { await ensureResidues(dataChanged); return renderResidues(); }
}
async function ensureGames(force) {
  if (st.games && !force) return;
  try { st.games = (await GET("/api/games")).games; } catch { st.games = []; }
}
async function ensureResidues(force) {
  if (st.residues && !force) return;
  try { st.residues = (await GET("/api/residues")).residues; } catch { st.residues = []; }
}
function goToPath(p) { setTab("explore"); st.highlight = p; navigate(parentOf(p), p); }

// ------------------------------------------------------------------ panoramica
function renderOverview() {
  const sess = st.state && st.state.session;
  const box = $("overview");
  if (!sess) return;
  if (!sess.has_data) {
    box.innerHTML = `<p class="note">Prima lettura della PS5 in corso. Serve qualche minuto la prima volta;
      dalle volte successive vedrai subito i dati salvati mentre l'app li aggiorna.</p>`;
    return;
  }
  const disks = (sess.summary && sess.summary.storages) || [];
  const anyFree = disks.some((d) => d.total);
  let html = `<div class="section"><h2>Dischi</h2><div class="card"><table class="tbl">
    <tr><th>Disco</th><th>Occupazione</th><th class="r">Libero</th><th class="r">Totale</th><th class="r">Letti dall'app</th></tr>` +
    disks.map((d, i) => `<tr class="click disk-row" data-go="${i}">
      <td><b>${esc(d.label)}</b><span class="sub mono">${esc(d.path)}</span></td>
      <td>${d.total ? diskMeter(d, "lg") : `<span class="muted">Spazio libero visibile solo con l'agente</span>`}</td>
      <td class="r"><b>${d.total ? fmtSize(d.free) : "—"}</b></td>
      <td class="r">${d.total ? fmtSize(d.total) : "—"}</td>
      <td class="r">${fmtSize(d.size)}<span class="sub">${fmtNum(d.files)} file</span></td></tr>`).join("") +
    `</table></div>` +
    (anyFree ? `<div class="legend"><span><i style="background:var(--bar)"></i>File letti dall'app</span><span><i style="background:var(--bar-other)"></i>Sistema e altro</span><span><i style="background:var(--track)"></i>Libero</span></div>` : "") +
    `</div>`;

  const games = (st.games || []).slice(0, 6);
  const res = (st.residues || []).filter((r) => r.reclaimable);
  const resSize = res.reduce((a, r) => a + r.size, 0);
  html += `<div class="grid2"><div class="section"><h2>Giochi più grandi ${st.games && st.games.length ? `<button class="linkbtn" id="goGames">Tutti (${st.games.length})</button>` : ""}</h2>`;
  html += games.length ? `<div class="card"><table class="tbl compact">${games.map((g, i) => `<tr class="click" data-g="${i}">
      <td>${esc(g.name || g.title_id)}<span class="sub">${esc(g.title_id)} · ${esc(storageName(g))}</span></td>
      <td class="r"><b>${fmtSize(g.total)}</b></td></tr>`).join("")}</table></div>` : `<p class="muted">Nessun gioco trovato.</p>`;
  html += `</div><div class="section"><h2>Spazio recuperabile ${res.length ? `<button class="linkbtn" id="goRes">Vedi tutti</button>` : ""}</h2>`;
  html += res.length ? `<div class="card"><table class="tbl compact">
      <tr><td colspan="2"><b>${fmtSize(resSize)}</b> <span class="muted">in ${plural(res.length, "possibile residuo", "possibili residui")} di giochi già installati</span></td></tr>
      ${res.slice(0, 5).map((r) => `<tr class="click" data-res="${esc(r.path)}"><td>${esc(r.game || r.title_ids.join(", "))}<span class="sub mono">${esc(r.path)}</span></td><td class="r">${fmtSize(r.size)}</td></tr>`).join("")}
    </table></div>` : `<p class="muted">Nessun residuo: non ci sono copie di giochi già installati nelle cartelle di installazione.</p>`;
  html += `</div></div>`;
  box.innerHTML = html;
  box.querySelectorAll("[data-go]").forEach((tr) => (tr.onclick = () => { setTab("explore"); navigate(disks[+tr.dataset.go].path); }));
  box.querySelectorAll("[data-g]").forEach((tr) => (tr.onclick = () => showGame(games[+tr.dataset.g])));
  box.querySelectorAll("[data-res]").forEach((tr) => (tr.onclick = () => goToPath(tr.dataset.res)));
  if ($("goRes")) $("goRes").onclick = () => setTab("residues");
  if ($("goGames")) $("goGames").onclick = () => setTab("games");
}
function storageName(g) { return String(g.storage || "").replace(/ \(ShadowMount\)$/, ""); }

// ------------------------------------------------------------------ giochi
function renderGames() {
  const games = st.games || [];
  const box = $("games");
  const tot = games.reduce((a, g) => a + g.total, 0);
  $("gamesSum").textContent = games.length ? `${plural(games.length, "titolo", "titoli")} · ${fmtSize(tot)}` : "";
  if (!games.length) { box.innerHTML = `<p class="muted">Nessun gioco trovato in /user/app, oppure la prima lettura non è ancora finita.</p>`; return; }
  box.innerHTML = `<div class="section" style="max-width:none"><div class="card"><table class="tbl">
    <tr><th>Gioco</th><th>Disco</th><th class="r">Gioco</th><th class="r">Patch e DLC</th><th class="r">Totale</th></tr>` +
    games.map((g, i) => `<tr class="click" data-g="${i}">
      <td><b>${esc(g.name || g.title_id)}</b>${g.residues ? `<span class="tag warn">${plural(g.residues, "residuo", "residui")}</span>` : ""}<span class="sub">${esc(g.title_id)}</span></td>
      <td>${esc(storageName(g))}${g.mode === "ShadowMount" ? `<span class="tag sm">ShadowMount</span>` : ""}</td>
      <td class="r">${fmtSize(g.app_size + (g.data_size || 0))}</td>
      <td class="r">${(g.patch_size || 0) + (g.addcont_size || 0) ? fmtSize((g.patch_size || 0) + (g.addcont_size || 0)) : `<span class="muted">—</span>`}</td>
      <td class="r"><b>${fmtSize(g.total)}</b></td></tr>`).join("") + `</table></div></div>`;
  box.querySelectorAll("[data-g]").forEach((tr) => (tr.onclick = () => showGame(games[+tr.dataset.g])));
}
function showGame(g) {
  const rows = [[g.app_path, "Cartella del gioco", g.app_size]];
  if (g.data_path) rows.push([g.data_path, "Dati del gioco (sorgente ShadowMount)", g.data_size]);
  (g.mount_images || []).forEach((p) => { if (p !== g.data_path) rows.push([p, "Immagine montata", null]); });
  if (g.patch_size) rows.push([g.app_path.replace("/app/", "/patch/"), "Patch", g.patch_size]);
  if (g.addcont_size) rows.push([g.app_path.replace("/app/", "/addcont/"), "DLC", g.addcont_size]);
  modal(g.name || g.title_id, `<p class="muted" style="margin-top:-6px">${esc(g.title_id)} · ${esc(storageName(g))} · ${fmtSize(g.total)}</p>
    ${g.mode === "ShadowMount" ? `<div class="msg info">Montato da ShadowMount: i dati veri sono nella cartella o immagine sorgente. Non eliminarla se vuoi continuare a giocare.</div>` : ""}
    <table class="tbl compact">${rows.map((r, i) => `<tr><td>${esc(r[1])}<span class="sub mono">${esc(r[0])}</span></td>
      <td class="r">${r[2] != null ? fmtSize(r[2]) : ""}</td><td class="r"><button class="btn sm" data-open="${i}">Mostra</button></td></tr>`).join("")}</table>`);
  $("modalBody").querySelectorAll("[data-open]").forEach((b) => (b.onclick = () => { closeModal(); goToPath(rows[+b.dataset.open][0]); }));
}

// ------------------------------------------------------------------ residui
const RES_KIND = { duplicate: "Doppione", installer: "File di installazione", mounted: "Gioco montato" };
function renderResidues() {
  const list = st.residues || [];
  const box = $("residues");
  const rec = list.filter((f) => f.reclaimable);
  const mounted = list.filter((f) => f.kind === "mounted");
  const check = list.filter((f) => !f.reclaimable && f.kind !== "mounted");
  $("resSum").textContent = rec.length ? `${plural(rec.length, "elemento", "elementi")} · ${fmtSize(rec.reduce((a, f) => a + f.size, 0))}` : "";
  let html = `<p class="note">Copie di giochi già installati trovate nelle cartelle di installazione (homebrew, etaHEN, USB).
    L'app non elimina nulla da sola. Per andare sul sicuro, rinomina prima la copia in <span class="mono">_OLD</span>,
    riavvia la PS5 e prova il gioco: se parte, puoi eliminarla.</p>`;
  const item = (f) => {
    const i = list.indexOf(f);
    return `<div class="res">
      <div class="res-title">${esc(f.game || f.title_ids.join(", "))}<span class="muted">${esc(f.title_ids.join(", "))} · ${esc(RES_KIND[f.kind] || f.title)}</span></div>
      <div class="res-size">${fmtSize(f.size)}</div>
      <div class="res-path mono">${esc(f.path)}</div>
      <div class="res-meta">${esc(f.detail)}${f.installed.length ? ` Installato in ${f.installed.map((x) => `<span class="mono">${esc(x.path)}</span> (${fmtSize(x.size)})`).join(", ")}.` : ""}</div>
      <div class="res-act"><button class="btn sm" data-go="${i}">Mostra nei file</button>
        ${f.reclaimable ? `<button class="btn sm" data-ren="${i}">Rinomina in _OLD</button><button class="btn sm danger" data-del="${i}">Elimina…</button>` : ""}</div>
    </div>`;
  };
  html += rec.length ? `<div class="section"><div class="card">${rec.map(item).join("")}</div></div>`
    : `<div class="section"><p class="muted">Nessun residuo da eliminare.</p></div>`;
  if (check.length) html += `<div class="section"><h2>Da verificare (lettura incompleta)</h2><div class="card">${check.map(item).join("")}</div></div>`;
  if (mounted.length) html += `<div class="section"><h2>Giochi montati da ShadowMount: non sono residui</h2><div class="card">${mounted.map(item).join("")}</div></div>`;
  box.innerHTML = html;
  box.querySelectorAll("[data-go]").forEach((b) => (b.onclick = () => goToPath(list[+b.dataset.go].path)));
  box.querySelectorAll("[data-ren]").forEach((b) => (b.onclick = () => {
    const f = list[+b.dataset.ren];
    startAction("rename", [f.path], oldName(f.name, f.is_dir));
  }));
  box.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => startAction("delete", [list[+b.dataset.del].path])));
}
function oldName(n, isDir) {
  const dot = !isDir ? n.indexOf(".") : -1;
  return dot > 0 ? n.slice(0, dot) + "_OLD" + n.slice(dot) : n + "_OLD";
}

// ------------------------------------------------------------------ file: elenco
async function loadListing(path, keepSel, selectPath) {
  if (!st.state || !st.state.session) return;
  try {
    const l = await GET("/api/list?path=" + encodeURIComponent(path));
    if (!l.exists && !l.no_data && path !== "/") return loadListing(parentOf(path), false, selectPath);
    st.listing = l;
    if (l.exists) {
      if (st.path !== l.path) $("filter").value = "";
      st.path = l.path;
    }
    if (!keepSel) st.selected.clear();
    else {
      const names = new Set((l.children || []).map((c) => c.path));
      [...st.selected].forEach((p) => { if (!names.has(p)) st.selected.delete(p); });
    }
    if (selectPath) { st.selected.clear(); st.selected.add(selectPath); }
    renderCrumbs();
    renderRows();
    if (st.view === "map") renderTreemap();
  } catch (e) { toast(e.message, true); }
}
function navigate(path, selectPath, fromHistory) {
  if (!fromHistory && path !== st.path) { st.hist.push(st.path); if (st.hist.length > 100) st.hist.shift(); }
  if (!selectPath) st.highlight = null;
  loadListing(path, false, selectPath);
}
function goBack() { if (st.hist.length) navigate(st.hist.pop(), null, true); }

function renderCrumbs() {
  const p = st.path;
  const parts = p === "/" ? [] : p.slice(1).split("/");
  let html = `<a data-p="/">PS5</a>`;
  let acc = "";
  parts.forEach((x) => { acc += "/" + x; html += `<span class="sep">/</span><a data-p="${esc(acc)}">${esc(x)}</a>`; });
  $("crumbs").innerHTML = html;
  $("crumbs").querySelectorAll("a").forEach((a) => (a.onclick = () => navigate(a.dataset.p)));
  $("upBtn").disabled = p === "/";
  $("backBtn").disabled = !st.hist.length;
}

function sortedChildren() {
  const f = $("filter").value.trim().toLowerCase();
  let kids = [...((st.listing && st.listing.children) || [])];
  if (f) kids = kids.filter((c) => c.name.toLowerCase().includes(f) || (c.game || "").toLowerCase().includes(f));
  const k = st.sortKey, dir = st.sortAsc ? 1 : -1;
  kids.sort((a, b) => {
    let r = 0;
    if (k === "name") r = a.name.localeCompare(b.name, "it", { numeric: true, sensitivity: "base" });
    else if (k === "size") r = (a.size - b.size) || (a.is_dir - b.is_dir);
    else if (k === "type") r = typeOf(a).localeCompare(typeOf(b)) || a.name.localeCompare(b.name);
    else if (k === "mtime") r = (a.mtime || 0) - (b.mtime || 0);
    return r * dir;
  });
  return kids;
}

function tagsFor(c) {
  let b = "";
  if (c.mount_of) b += `<span class="tag sm" title="Questo gioco gira da qui grazie a ShadowMount: non eliminarlo">in uso · ShadowMount</span>`;
  else if (c.residue) b += c.residue.kind === "mounted"
    ? `<span class="tag sm" title="${esc(c.residue.title)}">gioco montato</span>`
    : `<span class="tag warn" title="${esc(c.residue.title)}">possibile residuo</span>`;
  if (c.contains_residues) b += `<span class="tag warn">${plural(c.contains_residues, "residuo", "residui")} dentro</span>`;
  if (c.err) b += `<span class="tag danger" title="${esc(c.err)}">non leggibile</span>`;
  if (c.excluded) b += `<span class="tag" title="Mount o cartella di sistema virtuale: non viene letta">non letta</span>`;
  if (c.alias_of === "(mount)") b += `<span class="tag" title="Mount dei dati di un gioco: già contato altrove">mount</span>`;
  else if (isRealAlias(c.alias_of)) b += `<span class="tag" title="Stessa cartella di ${esc(c.alias_of)}: contata lì">= ${esc(c.alias_of)}</span>`;
  if (c.protection === "blocked") b += `<span class="tag lock" title="Cartella di sistema: protetta">${icon("lock")}</span>`;
  return b;
}

function renderRows() {
  const tbody = $("rows");
  const l = st.listing;
  const empty = $("emptyMsg");
  document.querySelectorAll(".files th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === st.sortKey && th.textContent !== "Quota");
    th.classList.toggle("asc", st.sortAsc);
  });
  if (!l || l.no_data) {
    tbody.innerHTML = "";
    st.rowsData = [];
    empty.classList.remove("hidden");
    empty.textContent = "Prima lettura della PS5 in corso: l'elenco comparirà al termine.";
    updateSelectionUi();
    return;
  }
  const kids = sortedChildren();
  empty.classList.toggle("hidden", kids.length > 0);
  if (!kids.length) empty.textContent = l.err ? "Cartella non leggibile: " + l.err
    : l.excluded ? "Questa cartella non viene letta durante la scansione (mount o sistema). Usa il pulsante Rileggi per vederla."
    : $("filter").value ? "Nessun elemento corrisponde al filtro." : "Cartella vuota.";
  const total = Math.max(1, l.size || 0);
  tbody.innerHTML = kids.map((c, i) => {
    const pct = c.alias_of ? 0 : (c.size / total) * 100;
    const sizeCell = c.alias_of || c.excluded ? `<span class="muted">—</span>` : fmtSize(c.size) +
      (c.is_dir && c.files !== null ? `<small>${fmtNum(c.files)} file</small>` : "");
    const cls = [c.is_dir || isRealAlias(c.alias_of) ? "dir" : "file", st.selected.has(c.path) ? "sel" : "", st.highlight === c.path ? "flash" : ""].join(" ");
    return `<tr class="${cls}" data-i="${i}">
      <td><input type="checkbox" class="rchk" aria-label="Seleziona"${st.selected.has(c.path) ? " checked" : ""}></td>
      <td title="${esc(c.path)}"><div class="nmcell">${icon(iconOf(c))}<div class="nmtext"><span class="nm">${esc(c.name)}</span>${tagsFor(c)}${c.game ? `<span class="game">${esc(c.game)}</span>` : ""}</div></div></td>
      <td class="size">${sizeCell}</td>
      <td>${c.alias_of || c.excluded ? "" : `<div class="share"><div class="meter ${c.is_dir ? "" : "file"}"><div style="width:${pct.toFixed(2)}%"></div></div><span class="pct">${pct >= 0.5 ? Math.round(pct) + "%" : pct > 0 ? "<1%" : ""}</span></div>`}</td>
      <td class="dim">${esc(typeOf(c))}</td>
      <td class="dim">${fmtDate(c.mtime)}</td></tr>`;
  }).join("");
  st.rowsData = kids;
  updateSelectionUi();
  if (st.highlight) {
    const tr = tbody.querySelector("tr.flash");
    if (tr) tr.scrollIntoView({ block: "center" });
  }
}

function rowSync() {
  document.querySelectorAll("#rows tr").forEach((r) => {
    const p = st.rowsData[+r.dataset.i].path;
    r.classList.toggle("sel", st.selected.has(p));
    r.querySelector(".rchk").checked = st.selected.has(p);
  });
  updateSelectionUi();
}
$("rows").addEventListener("click", (e) => {
  const tr = e.target.closest("tr");
  if (!tr) return;
  const i = +tr.dataset.i;
  const c = st.rowsData[i];
  if (e.target.classList.contains("rchk")) {
    if (e.target.checked) st.selected.add(c.path); else st.selected.delete(c.path);
  } else if (e.shiftKey && st.lastClicked !== null) {
    const [a, b] = [Math.min(st.lastClicked, i), Math.max(st.lastClicked, i)];
    for (let k = a; k <= b; k++) st.selected.add(st.rowsData[k].path);
  } else if (e.ctrlKey || e.metaKey) {
    if (st.selected.has(c.path)) st.selected.delete(c.path); else st.selected.add(c.path);
  } else if (e.target.classList.contains("nm") && (c.is_dir || isRealAlias(c.alias_of))) {
    return openItem(c);   // clic sul nome di una cartella = apri
  } else {
    st.selected.clear(); st.selected.add(c.path);
  }
  st.lastClicked = i;
  rowSync();
});
$("rows").addEventListener("dblclick", (e) => {
  const tr = e.target.closest("tr");
  if (!tr || e.target.classList.contains("rchk")) return;
  openItem(st.rowsData[+tr.dataset.i]);
});
function openItem(c) {
  if (isRealAlias(c.alias_of)) return navigate(c.alias_of);
  if (c.is_dir) navigate(c.path);
}
$("rows").addEventListener("contextmenu", (e) => {
  const tr = e.target.closest("tr");
  if (!tr) return;
  e.preventDefault();
  const c = st.rowsData[+tr.dataset.i];
  if (!st.selected.has(c.path)) { st.selected.clear(); st.selected.add(c.path); rowSync(); }
  const n = st.selected.size;
  const items = [];
  if (n === 1 && (c.is_dir || isRealAlias(c.alias_of))) items.push({ t: "Apri", k: "Invio", f: () => openItem(c) });
  items.push({ t: "Rinomina…", k: "F2", f: () => startAction("rename"), off: n !== 1 });
  if (n === 1 && c.residue && c.residue.kind !== "mounted") items.push({ t: "Rinomina in _OLD", f: () => startAction("rename", [c.path], oldName(c.name, c.is_dir)) });
  items.push({ t: "Sposta…", f: () => startAction("move") });
  items.push({ t: "Rileggi dalla PS5", f: () => refreshPath(c.path) });
  items.push({ t: "Copia percorso", f: () => { if (navigator.clipboard) navigator.clipboard.writeText(c.path).then(() => toast("Percorso copiato")); } });
  items.push(null);
  items.push({ t: n > 1 ? `Elimina ${n} elementi…` : "Elimina…", k: "Canc", f: () => startAction("delete"), cls: "danger" });
  const m = $("ctxMenu");
  m.innerHTML = "";
  items.forEach((it) => {
    if (!it) { m.appendChild(document.createElement("hr")); return; }
    const b = document.createElement("button");
    b.innerHTML = `<span>${esc(it.t)}</span>${it.k ? `<span class="k">${it.k}</span>` : ""}`;
    b.disabled = !!it.off;
    if (it.cls) b.className = it.cls;
    b.onclick = () => { hideCtx(); it.f(); };
    m.appendChild(b);
  });
  m.classList.remove("hidden");
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.min(e.clientX, innerWidth - w - 8) + "px";
  m.style.top = Math.min(e.clientY, innerHeight - h - 8) + "px";
});
function hideCtx() { $("ctxMenu").classList.add("hidden"); }
document.addEventListener("click", (e) => { if (!e.target.closest("#ctxMenu")) hideCtx(); });
window.addEventListener("blur", hideCtx);

$("chkAll").addEventListener("change", (e) => {
  st.selected.clear();
  if (e.target.checked) (st.rowsData || []).forEach((c) => st.selected.add(c.path));
  rowSync();
});
document.querySelectorAll(".files th[data-sort]").forEach((th) => (th.onclick = () => {
  const k = th.dataset.sort;
  if (st.sortKey === k) st.sortAsc = !st.sortAsc;
  else { st.sortKey = k; st.sortAsc = k === "name" || k === "type"; }
  renderRows();
}));
$("filter").addEventListener("input", () => { renderRows(); if (st.view === "map") renderTreemap(); });
$("clearSelBtn").onclick = () => { st.selected.clear(); rowSync(); };

function updateSelectionUi() {
  const items = (st.rowsData || []).filter((c) => st.selected.has(c.path));
  const n = st.selected.size;
  const l = st.listing;
  if (n) {
    const size = items.reduce((a, c) => a + (c.alias_of ? 0 : c.size), 0);
    $("selInfo").innerHTML = `<b>${n === 1 ? "1 selezionato" : n + " selezionati"}</b> · ${fmtSize(size)}`;
  } else if (l && !l.no_data) {
    $("selInfo").innerHTML = `${plural((st.rowsData || []).length, "elemento", "elementi")} · <b>${fmtSize(l.size)}</b>` +
      (l.files != null ? ` · ${fmtNum(l.files)} file` : "") + ` <span class="muted">· clic destro per le azioni</span>`;
  } else {
    $("selInfo").textContent = "";
  }
  $("selActions").classList.toggle("hidden", !n);
  $("renameBtn").disabled = n !== 1;
  $("chkAll").checked = n > 0 && n === (st.rowsData || []).length;
}

// ------------------------------------------------------------------ mappa (treemap squarified)
function squarify(items, x, y, w, h, out) {
  items = items.filter((i) => i.v > 0);
  if (!items.length) return;
  const total = items.reduce((a, i) => a + i.v, 0);
  const scale = (w * h) / total;
  let rest = items.map((i) => ({ ...i, a: i.v * scale }));
  while (rest.length) {
    const short = Math.min(w, h);
    let row = [rest[0]], best = worst(row, short), k = 1;
    while (k < rest.length) {
      const cand = row.concat(rest[k]);
      const wv = worst(cand, short);
      if (wv > best) break;
      row = cand; best = wv; k++;
    }
    const sum = row.reduce((a, r) => a + r.a, 0);
    if (w >= h) {
      const cw = sum / h; let cy = y;
      row.forEach((r) => { const rh = r.a / cw; out.push({ ...r, x, y: cy, w: cw, h: rh }); cy += rh; });
      x += cw; w -= cw;
    } else {
      const ch = sum / w; let cx = x;
      row.forEach((r) => { const rw = r.a / ch; out.push({ ...r, x: cx, y, w: rw, h: ch }); cx += rw; });
      y += ch; h -= ch;
    }
    rest = rest.slice(k);
  }
  function worst(row, s) {
    const sum = row.reduce((a, r) => a + r.a, 0);
    let mx = 0, mn = Infinity;
    row.forEach((r) => { mx = Math.max(mx, r.a); mn = Math.min(mn, r.a); });
    return Math.max((s * s * mx) / (sum * sum), (sum * sum) / (s * s * mn));
  }
}
function tileColor(c, i) {
  if (c.mount_of) return "hsl(258 32% 46%)";                                   // ShadowMount
  if (c.residue && c.residue.kind !== "mounted") return "hsl(34 62% 40%)";     // residuo
  if (!c.is_dir) return "hsl(40 4% 40%)";                                       // file
  return `hsl(214 42% ${44 - (i % 4) * 4}%)`;                                    // cartelle
}
function renderTreemap() {
  const box = $("treemap");
  const kids = sortedChildren().filter((c) => !c.alias_of && c.size > 0).sort((a, b) => b.size - a.size);
  const W = box.clientWidth, H = box.clientHeight;
  const rects = [];
  squarify(kids.map((c) => ({ c, v: c.size })), 0, 0, W, H, rects);
  const total = kids.reduce((a, c) => a + c.size, 0) || 1;
  box.innerHTML = rects.map((r, i) => {
    const c = r.c;
    const label = r.w > 56 && r.h > 30 ? `<div class="t">${esc(c.name)}</div><div class="s">${fmtSize(c.size)} · ${Math.round(c.size / total * 100)}%${c.game ? " · " + esc(c.game) : ""}</div>` : "";
    return `<div class="tm" data-i="${i}" style="left:${r.x}px;top:${r.y}px;width:${r.w}px;height:${r.h}px;background:${tileColor(c, i)}" title="${esc(c.name)} · ${fmtSize(c.size)}">${label}</div>`;
  }).join("") || `<div class="empty">Niente da mostrare.</div>`;
  box.querySelectorAll(".tm").forEach((d) => (d.onclick = () => {
    const c = rects[+d.dataset.i].c;
    if (c.is_dir) navigate(c.path);
    else { st.selected.clear(); st.selected.add(c.path); setView("list"); }
  }));
}
function setView(v) {
  st.view = v;
  $("viewList").classList.toggle("active", v === "list");
  $("viewMap").classList.toggle("active", v === "map");
  $("listView").classList.toggle("hidden", v !== "list");
  $("mapView").classList.toggle("hidden", v !== "map");
  if (v === "map") renderTreemap(); else renderRows();
}
$("viewList").onclick = () => setView("list");
$("viewMap").onclick = () => setView("map");
window.addEventListener("resize", () => { if (st.view === "map" && st.tab === "explore") renderTreemap(); });

$("upBtn").onclick = () => navigate(parentOf(st.path));
$("backBtn").onclick = goBack;
async function refreshPath(path) {
  try {
    const r = await POST("/api/refresh", { path });
    if (!r.ok) toast(r.error, true); else toast("Riletta dalla PS5");
    await refreshState();
  } catch (e) { toast(e.message, true); }
}
$("refreshDirBtn").onclick = async () => {
  if (st.path === "/") return startScan();   // tutta la PS5: lettura completa
  $("refreshDirBtn").disabled = true;
  await refreshPath(st.path);
  $("refreshDirBtn").disabled = false;
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideCtx();
  if (!$("modal").classList.contains("hidden")) { if (e.key === "Escape" && !$("modal").dataset.locked) closeModal(); return; }
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") {
    if (e.key === "Escape" && e.target.id === "filter") { e.target.value = ""; renderRows(); e.target.blur(); }
    return;
  }
  if (e.key === "F5") { e.preventDefault(); if (st.state && st.state.session) startScan(); return; }
  if (st.tab !== "explore") return;
  if (e.key === "Backspace") { e.preventDefault(); navigate(parentOf(st.path)); }
  if (e.key === "ArrowLeft" && e.altKey) { e.preventDefault(); goBack(); }
  if (e.key === "/") { e.preventDefault(); $("filter").focus(); }
  if (e.key === "Delete" && st.selected.size) startAction("delete");
  if (e.key === "F2" && st.selected.size === 1) startAction("rename");
  if (e.key === "Enter" && st.selected.size === 1) { const c = st.rowsData.find((x) => st.selected.has(x.path)); if (c) openItem(c); }
});

// ------------------------------------------------------------------ azioni
$("deleteBtn").onclick = () => startAction("delete");
$("renameBtn").onclick = () => startAction("rename");
$("moveBtn").onclick = () => startAction("move");

async function startAction(action, presetPaths, presetName) {
  const paths = presetPaths || [...st.selected];
  if (!paths.length) return;
  if (action === "rename") {
    const cur = baseName(paths[0]);
    modal("Rinomina", `<label class="fld">Nuovo nome per <span class="mono">${esc(paths[0])}</span></label>
      <input id="newName" style="width:100%" value="${esc(presetName || cur)}">`, [
      { label: "Annulla" },
      { label: "Continua", cls: "primary", onClick: async () => { await prepareAndConfirm(action, paths, { new_name: $("newName").value }); return true; } },
    ]);
    setTimeout(() => {
      const i = $("newName"); if (!i) return;
      i.focus();
      const dot = i.value.lastIndexOf(".");
      i.setSelectionRange(0, dot > 0 && !presetName ? dot : i.value.length);
      i.onkeydown = (e) => { if (e.key === "Enter") $("modalActions").querySelector(".primary").click(); };
    }, 30);
    return;
  }
  if (action === "move") {
    pickFolder(parentOf(paths[0]), async (dest) => prepareAndConfirm(action, paths, { dest }));
    return;
  }
  return prepareAndConfirm(action, paths, {});
}

async function pickFolder(start, done) {
  let cur = start;
  async function draw() {
    let l;
    try { l = await GET("/api/list?path=" + encodeURIComponent(cur)); } catch (e) { l = { children: [] }; }
    cur = l.path || cur;
    const dirs = (l.children || []).filter((c) => c.is_dir && !c.alias_of && c.protection !== "blocked" || isRealAlias(c.alias_of)).sort((a, b) => a.name.localeCompare(b.name));
    $("modalBody").innerHTML = `<p class="muted" style="margin-top:-4px">Sullo stesso disco lo spostamento è immediato; verso un altro disco la PS5 copia i dati e poi elimina l'originale.</p>
      <label class="fld">Destinazione</label><input id="destPath" class="mono" style="width:100%" value="${esc(cur)}">
      <div class="folderpick">${cur !== "/" ? `<div data-p="${esc(parentOf(cur))}">${icon("up")}<span>Cartella superiore</span></div>` : ""}${dirs.map((d) => `<div data-p="${esc(d.alias_of && isRealAlias(d.alias_of) ? d.alias_of : d.path)}">${icon("folder")}<span>${esc(d.name)}</span></div>`).join("") || `<div class="muted">Nessuna sottocartella</div>`}</div>`;
    $("modalBody").querySelectorAll(".folderpick div[data-p]").forEach((d) => (d.onclick = () => { cur = d.dataset.p; draw(); }));
  }
  modal("Sposta in…", "", [
    { label: "Annulla" },
    { label: "Sposta qui", cls: "primary", onClick: async () => { await done($("destPath").value.trim()); return true; } },
  ]);
  await draw();
}

const ACTION_LABEL = { delete: "Eliminazione", move: "Spostamento", rename: "Rinomina" };

async function prepareAndConfirm(action, paths, extra) {
  modal("Controllo sulla PS5", `<p>Verifico lo stato reale degli elementi direttamente sulla console.</p>${WAIT}`, []);
  $("modal").dataset.locked = "1";
  let plan;
  try {
    plan = await POST("/api/prepare", { action, paths, ...extra });
  } catch (e) {
    closeModal();
    modal("Impossibile procedere", `<div class="msg danger">${esc(e.message)}</div>`);
    return;
  }
  delete $("modal").dataset.locked;
  refreshState();
  const rows = plan.items.map((it) => {
    let note = "";
    if (!it.exists) note = `<span class="tag danger">non esiste più</span>`;
    else if (it.changed) note = `<span class="tag warn">cambiato</span>`;
    if (it.protection.level === "blocked") note += `<span class="tag danger">protetto</span>`;
    else if (it.protection.level === "warn") note += `<span class="tag warn">delicato</span>`;
    return `<tr><td><span class="mono">${esc(it.path)}</span>${note}</td><td class="r">${it.exists ? fmtSize(it.size) : "—"}</td>
      <td class="r">${it.exists && it.files != null ? fmtNum(it.files) : "—"}</td></tr>`;
  }).join("");
  let html = "";
  if (plan.changed) html += `<div class="msg warn">Sulla PS5 la situazione è diversa dai dati salvati: i valori qui sotto sono quelli letti adesso.</div>`;
  plan.items.filter((i) => i.protection.level !== "ok").forEach((i) => {
    html += `<div class="msg ${i.protection.level === "blocked" ? "danger" : "warn"}">${esc(i.protection.reason)}</div>`;
  });
  plan.problems.forEach((p) => (html += `<div class="msg danger">${esc(p)}</div>`));
  (plan.warnings || []).forEach((p) => (html += `<div class="msg warn">${esc(p)}</div>`));
  html += `<table class="tbl compact"><tr><th>Elemento</th><th class="r">Dimensione</th><th class="r">File</th></tr>${rows}</table>`;
  if (action === "delete" && !plan.blocked) {
    html += `<p class="total">Totale ${fmtSize(plan.total_size)} · ${fmtNum(plan.total_files)} file. Non c'è un cestino: l'eliminazione è definitiva.</p>`;
  } else if (action === "move") {
    html += `<p>Destinazione: <span class="mono">${esc(plan.dest)}</span></p>`;
  } else if (action === "rename") {
    html += `<p>Nuovo nome: <span class="mono">${esc(plan.new_name)}</span></p>`;
  }
  if (plan.needs_typed_confirm && !plan.blocked) {
    html += `<label class="fld">Operazione delicata: per confermare scrivi <b>${esc(plan.confirm_word)}</b></label><input id="typedConfirm" autocomplete="off" spellcheck="false" style="width:100%">`;
  }
  const actions = [{ label: plan.blocked ? "Chiudi" : "Annulla", cls: plan.blocked ? "primary" : "" }];
  if (!plan.blocked) {
    actions.push({
      label: action === "delete" ? `Elimina ${fmtSize(plan.total_size)}` : action === "move" ? "Sposta" : "Rinomina",
      cls: action === "delete" ? "danger solid" : "primary",
      onClick: async () => {
        const typed = $("typedConfirm") ? $("typedConfirm").value : "";
        try {
          const job = await POST("/api/execute", { plan_id: plan.id, typed });
          runJob(job);
        } catch (e) { toast(e.message, true); }
        return true;
      },
    });
  }
  const n = plan.items.length;
  const what = n === 1 ? "1 elemento" : `${n} elementi`;
  const title = plan.blocked ? "Operazione non consentita"
    : action === "delete" ? `Eliminare ${what}?` : action === "move" ? `Spostare ${what}?` : "Rinominare?";
  modal(title, html, actions);
  const tc = $("typedConfirm"); if (tc) tc.focus();
}

function runJob(job) {
  modal(ACTION_LABEL[job.kind] + " in corso", `<div class="progress"><div id="jobBar" style="width:0%"></div></div><p id="jobText" class="mono"></p><p id="jobNote" class="muted"></p>`, [
    { label: "Interrompi", cls: "danger", onClick: async () => { await POST("/api/job/cancel", { id: job.id }); return true; } },
  ]);
  $("modal").dataset.locked = "1";
  const tick = async () => {
    let j;
    try { j = await GET("/api/job?id=" + job.id); } catch (e) { setTimeout(tick, 1000); return; }
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
    if ($("jobBar")) $("jobBar").style.width = pct.toFixed(1) + "%";
    if ($("jobText")) $("jobText").textContent = j.unit === "byte" ? (j.current || "") : `${fmtNum(j.done)} / ${fmtNum(j.total)} · ${j.current || ""}`;
    if ($("jobNote")) $("jobNote").textContent = j.note || "";
    if (j.state === "running") { setTimeout(tick, 600); return; }
    delete $("modal").dataset.locked;
    const okN = j.results.filter((r) => r.ok).length;
    const allOk = okN === j.results.length && !j.error;
    let html = j.error ? `<div class="msg danger">${esc(j.error)}</div>` : "";
    if (j.state === "cancelled") html += `<div class="msg warn">Operazione interrotta.</div>`;
    html += `<div class="msg ${allOk ? "ok" : "warn"}">${okN} di ${j.results.length} completati in ${j.elapsed} s.</div>`;
    j.results.filter((r) => !r.ok).forEach((r) => {
      html += `<div class="msg danger"><span class="mono">${esc(r.path)}</span>: ${esc(r.error || "non completato")}
        ${(r.details || []).length ? `<details><summary>Dettagli</summary><div class="mono">${r.details.map(esc).join("<br>")}</div></details>` : ""}</div>`;
    });
    modal(allOk ? "Fatto" : "Operazione terminata", html);
    st.selected.clear();
    refreshState();
  };
  tick();
}

// ------------------------------------------------------------------ impostazioni / guida / errori
$("settingsBtn").onclick = () => {
  const s = st.state.settings;
  const prof = st.state.active;
  modal("Impostazioni", (PAYLOAD ? "" : `
    <label class="fld check"><input type="checkbox" id="setAgent" ${s.auto_agent ? "checked" : ""}>
      Invia l'agente alla PS5 quando mi collego (porta 9021)</label>
    <label class="fld">Connessioni in parallelo per la lettura via FTP (1–16; con errori prova 2)</label><input id="setWorkers" type="number" min="1" max="16" value="${s.scan_workers}">
    <label class="fld">Attesa massima della PS5, in secondi</label><input id="setTimeout" type="number" min="3" max="60" value="${s.timeout}">`) + `
    <label class="fld">Cartelle da non leggere, una per riga (oltre a /dev, /proc, /mnt/sandbox, /mnt/shadowmnt)</label><textarea id="setExclude">${esc((s.exclude || []).join("\n"))}</textarea>
    <label class="fld">Altre cartelle dove cercare residui, una per riga (* = qualsiasi nome)</label><textarea id="setRoots">${esc((s.residue_roots || []).join("\n"))}</textarea>
    <p class="muted">Le cartelle di sistema (/system, /system_ex, /preinst, /user/home…) restano sempre protette.</p>
    ${prof && !PAYLOAD ? `<p><button class="btn danger" id="delProfile">Dimentica “${esc(prof.name)}”</button></p>` : ""}`, [
    { label: "Annulla" },
    { label: "Salva", cls: "primary", onClick: async () => {
      try {
        st.state = await POST("/api/settings", PAYLOAD ? {
          exclude: $("setExclude").value.split("\n"), residue_roots: $("setRoots").value.split("\n"),
        } : {
          scan_workers: +$("setWorkers").value, timeout: +$("setTimeout").value,
          auto_agent: $("setAgent").checked,
          exclude: $("setExclude").value.split("\n"), residue_roots: $("setRoots").value.split("\n"),
        });
        toast("Salvato: vale dalla prossima lettura");
        refreshState();
      } catch (e) { toast(e.message, true); return true; }
    } },
  ]);
  const dp = $("delProfile");
  if (dp) dp.onclick = async () => { await POST("/api/profile/delete", { name: prof.name }); closeModal(); toast("Console dimenticata"); refreshState(); };
};

$("helpBtn").onclick = () => modal("Guida", `<dl class="help">
  <dt>Panoramica</dt><dd>Spazio libero di ogni disco, giochi più grandi e spazio recuperabile.</dd>
  <dt>File</dt><dd>Come Esplora risorse, ma ogni cartella mostra quanto pesa. Doppio clic o clic sul nome per aprire,
    clic destro per le azioni. <kbd>Backspace</kbd> cartella superiore, <kbd>Alt</kbd>+<kbd>←</kbd> indietro,
    <kbd>/</kbd> filtra, <kbd>F2</kbd> rinomina, <kbd>Canc</kbd> elimina.</dd>
  <dt>Giochi</dt><dd>Nome, disco e peso di ogni gioco, incluse patch e DLC. I giochi di ShadowMount sono riconosciuti.</dd>
  <dt>Residui</dt><dd>Copie di giochi già installati rimaste nelle cartelle di installazione o su USB.</dd>
  <dt>Come si leggono i numeri</dt><dd>La dimensione di una cartella è la somma dei file al suo interno. Mount e collegamenti
    (per esempio <span class="mono">/data</span> e i mount di ShadowMount) non vengono contati due volte.</dd>
  <dt>Sicurezza</dt><dd>Prima di ogni modifica l'app rilegge la PS5 dal vivo. Le cartelle di sistema sono bloccate; per quelle
    dei giochi va scritta una parola di conferma. Le azioni vengono registrate ${PAYLOAD ? "in questo browser" : "in actions.log"}.</dd>
  <dt>Aggiornare i dati</dt><dd><kbd>F5</kbd> o Riscansiona rilegge tutta la PS5; il pulsante accanto al filtro rilegge solo la cartella aperta.</dd>
  </dl>`);

async function showScanErrors() {
  const r = await GET("/api/scan_errors");
  modal("Cartelle non leggibili", `<p class="muted" style="margin-top:-4px">La PS5 non permette di leggere queste cartelle, di solito perché sono di sistema. La lettura prosegue senza.</p>
    <table class="tbl compact">${r.errors.map((e) => `<tr><td class="mono">${esc(e.path)}</td><td class="muted">${esc(e.error)}</td></tr>`).join("")}</table>`);
}

// ------------------------------------------------------------------ avvio
if (PAYLOAD) $("changeConnBtn").classList.add("hidden");
setIcon("backBtn", "back");
setIcon("upBtn", "up");
setIcon("refreshDirBtn", "refresh");
setIcon("settingsBtn", "settings");
setIcon("helpBtn", "help");
setIcon("rescanBtn", "refresh", "Riscansiona");
document.querySelector(".search-ico").innerHTML = icon("search");
refreshState();
