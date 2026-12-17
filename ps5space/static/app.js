"use strict";
/* PS5 Space Explorer — interfaccia (vanilla JS, nessuna dipendenza) */

const TOKEN = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);

const st = {
  path: "/",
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

// ------------------------------------------------------------------ utilità
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtSize(b) {
  if (b === null || b === undefined) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v : v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)) + " " + u[i];
}
function fmtNum(n) { return (n ?? 0).toLocaleString("it-IT"); }
function fmtDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString("it-IT") + " " + d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
}
function fmtAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "pochi secondi fa";
  if (s < 3600) return Math.round(s / 60) + " min fa";
  if (s < 86400) return Math.round(s / 3600) + " ore fa";
  return Math.round(s / 86400) + " giorni fa";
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
function parentOf(p) { if (p === "/") return "/"; const i = p.lastIndexOf("/"); return i <= 0 ? "/" : p.slice(0, i); }
function baseName(p) { return p === "/" ? "/" : p.slice(p.lastIndexOf("/") + 1); }
function isRealAlias(a) { return a && a.startsWith("/"); }

async function api(method, url, body) {
  const opt = { method, headers: { "X-Token": TOKEN } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(url, opt); } catch (e) {
    throw new Error("L'app sul PC non risponde: è ancora aperta la finestra nera (console)? Riavviala e ricarica la pagina.");
  }
  let data;
  try { data = await r.json(); } catch { data = { error: "Risposta non valida dal server locale" }; }
  if (r.status === 403 && /Token/.test(data.error || "")) {
    toast("La pagina è scaduta (l'app è stata riavviata): ricarico…", true);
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
  toastT = setTimeout(() => t.classList.add("hidden"), isErr ? 8000 : 3500);
}

// ------------------------------------------------------------------ modale
function modal(title, bodyHtml, actions) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = bodyHtml;
  const box = $("modalActions");
  box.innerHTML = "";
  (actions === undefined ? [{ label: "Chiudi", cls: "primary" }] : actions).forEach((a) => {
    const b = document.createElement("button");
    b.className = "btn " + (a.cls || "ghost");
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
    $("dataStatus").innerHTML = `<span class="stale">${esc(e.message)}</span>`;
  } finally {
    clearTimeout(st.pollTimer);
    const scanning = st.state?.session?.scan?.state === "running";
    st.pollTimer = setTimeout(refreshState, scanning ? 1000 : 4000);
  }
}

function renderState() {
  const s = st.state;
  const sess = s.session;
  const showWelcome = !sess || st.forceWelcome;
  $("welcome").classList.toggle("hidden", !showWelcome);
  $("appMain").classList.toggle("hidden", showWelcome);
  $("rescanBtn").classList.toggle("hidden", !sess);
  $("connChip").classList.toggle("hidden", !sess);
  renderProfiles();
  if (!sess) {
    $("dataStatus").textContent = "";
    $("scanBar").classList.add("hidden");
    $("cancelScanBtn").classList.add("hidden");
    $("banner").classList.add("hidden");
    return;
  }
  const sc = sess.scan;
  const running = sc && sc.state === "running";
  const failed = sc && sc.state === "failed";
  $("connName").textContent = `${sess.profile.name} · ${sess.profile.host}` +
    (sess.profile.port === 9314 ? " · agente" : `:${sess.profile.port} (FTP)`);
  $("connDot").className = "dot " + (running ? "busy" : failed ? "off" : sc && sc.state === "done" ? "on" : "");
  $("connDot").title = running ? "Scansione in corso" : failed ? "PS5 non raggiungibile" : "Collegata";

  let html = "";
  if (sess.scanned_at) {
    html += `Dati del <b>${fmtDate(sess.scanned_at)}</b> <span class="muted">(${fmtAgo(sess.scanned_at)})</span>`;
    if (sess.from_cache && !running) html += ` <span class="stale">· salvati</span>`;
    if (sess.meta && sess.meta.partial) html += ` <span class="stale">· incompleti</span>`;
  } else if (!running) {
    html += `<span class="stale">Nessun dato</span>`;
  }
  if (sc && sc.state === "done" && sc.errors) html += `<br><a href="#" id="scanErrLink" class="muted">${fmtNum(sc.errors)} cartelle non leggibili (normale)</a>`;
  $("dataStatus").innerHTML = html;
  const el = $("scanErrLink");
  if (el) el.onclick = (e) => { e.preventDefault(); showScanErrors(); };

  const banner = $("banner");
  if (failed) {
    banner.className = "banner";
    banner.innerHTML = `<b>Non riesco a leggere la PS5:</b> ${esc(sc.fatal || "")}
      ${sess.meta && sess.meta.partial ? "<br>Vedi i dati letti fino all'interruzione (le cartelle non lette sono segnate)." : sess.scanned_at ? "<br>Vedi i dati dell'ultima scansione riuscita." : ""}
      <br><span class="muted">${sess.profile.port === 9314
        ? "Controlla che la PS5 sia accesa e con il jailbreak attivo (Relapse + onionHEN): l'app reinvia da sola l'agente tramite la porta 9021. In alternativa invialo tu con ps5upload (ps5space/payload/ps5space-agent.elf)."
        : "Controlla che la PS5 sia accesa, con il jailbreak attivo e il server FTP avviato (onionHEN → Toolbox → Plugins → FTP Server)."}</span>
      <button class="btn primary" id="bRetry">Riprova</button><button class="btn ghost" id="bTest">Test compatibilità</button>`;
    $("bRetry").onclick = () => $("rescanBtn").click();
    $("bTest").onclick = () => runTest(sess.profile.host, sess.profile.port);
  } else if (sc && sc.state === "cancelled") {
    banner.className = "banner warn";
    banner.innerHTML = `Scansione annullata: vedi i dati precedenti. <button class="btn ghost" id="bRetry">Riscansiona</button>`;
    $("bRetry").onclick = () => $("rescanBtn").click();
  } else {
    banner.className = "banner hidden";
  }

  $("scanBar").classList.toggle("hidden", !running);
  $("cancelScanBtn").classList.toggle("hidden", !running);
  $("rescanBtn").textContent = running ? "Scansione…" : "⟳ Riscansiona";
  $("rescanBtn").disabled = running;
  if (running) {
    const phase = sc.phase && sc.phase !== "scansione" ? ` [${sc.phase}]` : "";
    $("scanText").textContent = `Scansione in corso${phase}… ${fmtNum(sc.files)} file · ${fmtNum(sc.dirs)} cartelle · ${fmtSize(sc.bytes)} · ${sc.workers} connessioni · ${sc.current}`;
  }
  const n = sess.residues || 0;
  $("resCount").textContent = n;
  $("resCount").className = "pill" + (n ? "" : " zero");
  $("gamesCount").textContent = sess.games_count || 0;
  if (st.tab === "overview" && !running) renderOverview();
}

function renderProfiles() {
  const profs = st.state?.profiles || [];
  $("savedProfiles").innerHTML = profs.length ? `<p class="muted small">Console salvate:</p><div class="profiles">` +
    profs.map((p, i) => `<button class="btn ghost" data-prof="${i}">🎮 ${esc(p.name)} <span class="muted">(${esc(p.host)}:${p.port})</span></button>`).join("") + `</div>` : "";
  if (st.forceWelcome && st.state?.session) {
    $("savedProfiles").insertAdjacentHTML("afterbegin", `<p><button class="btn primary" id="backBtn">← Torna a ${esc(st.state.session.profile.name)}</button></p>`);
    $("backBtn").onclick = () => { st.forceWelcome = false; renderState(); refreshTab(false); };
  }
  $("savedProfiles").querySelectorAll("[data-prof]").forEach((b) => (b.onclick = () => {
    const p = profs[+b.dataset.prof];
    doConnect(p.host, p.port, p.name);
  }));
  if (!$("host").value && profs[0] && document.activeElement !== $("host")) {
    $("host").value = profs[0].host; $("port").value = profs[0].port; $("pname").value = profs[0].name;
  }
}

// ------------------------------------------------------------------ collegamento
async function doConnect(host, port, name) {
  modal("Collegamento…", `<p>Contatto la PS5 (<b>${esc(host)}</b>): cerco l'agente e, se serve, lo invio alla console…</p><div class="progress"><div style="width:100%;opacity:.4"></div></div>`, []);
  $("modal").dataset.locked = "1";
  try {
    const s = await POST("/api/connect", { host, port: +port, name });
    closeModal();
    st.state = s; st.seq = -1; st.path = "/"; st.forceWelcome = false; st.games = null; st.residues = null;
    if (s.connect?.note) toast(s.connect.note);
    else toast("Collegata! Lettura della PS5 in corso…");
    setTab("overview");
    refreshState();
  } catch (e) {
    closeModal();
    modal("Collegamento non riuscito", `<div class="alert danger">${esc(e.message)}</div>`, [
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
  box.innerHTML = `<p class="muted">Cerco la PS5 nella tua rete (agente, caricatore payload o server FTP): qualche secondo…</p>`;
  try {
    const r = await POST("/api/discover");
    if (!r.found.length) {
      box.innerHTML = `<div class="alert warn">Nessuna PS5 trovata. Controlla che il jailbreak sia attivo
        (Relapse + onionHEN) e che PC e PS5 siano sulla stessa rete, poi riprova o scrivi l'IP.</div>`;
    } else {
      box.innerHTML = `<p>Trovati (clicca per collegarti):</p><div class="found">` + r.found.map((f, i) =>
        `<button class="btn ${f.likely_ps5 ? "primary" : "ghost"}" data-f="${i}">🎮 ${esc(f.host)}:${f.port}<span class="sub">${esc(f.banner)}</span></button>`).join("") + `</div>`;
      box.querySelectorAll("[data-f]").forEach((b) => (b.onclick = () => {
        const f = r.found[+b.dataset.f];
        $("host").value = f.host; $("port").value = f.kind === "ftp" ? f.port : "";
        doConnect(f.host, f.kind === "ftp" ? f.port : 0, $("pname").value.trim());
      }));
    }
  } catch (e) { box.innerHTML = `<div class="alert danger">${esc(e.message)}</div>`; }
  $("discoverBtn").disabled = false;
};
$("testBtn").onclick = () => {
  const host = $("host").value.trim();
  if (!host) return toast("Scrivi prima l'IP della PS5", true);
  runTest(host, +$("port").value || 0);
};
async function runTest(host, port) {
  modal("Test compatibilità", `<p>Provo a collegarmi a <b>${esc(host)}:${esc(port)}</b> e a leggere le cartelle principali…</p><div class="progress"><div style="width:100%;opacity:.4"></div></div>`, []);
  try {
    const r = await POST("/api/test", { host, port });
    const rows = (r.checks || []).map((c) => `<tr><td>${c.ok ? "✅" : "⚠️"}</td><td><b>${esc(c.name)}</b></td><td class="mono">${esc(c.detail)}</td></tr>`).join("");
    const head = r.ok ? `<div class="alert ok">La PS5 risponde ed è compatibile.</div>`
      : `<div class="alert danger">${esc(r.error || "Test non riuscito")}</div>`;
    modal(r.ok ? "Test riuscito" : "Test non riuscito", `${head}<table class="checks">${rows}</table>
      <p class="muted small">Se qualcosa non va, copia questo rapporto e invialo a chi ti aiuta:</p><pre class="report" id="reportTxt">${esc(r.report || "")}</pre>`, [
      { label: "Copia rapporto", onClick: async () => { try { await navigator.clipboard.writeText(r.report || ""); toast("Rapporto copiato"); } catch { toast("Seleziona il testo e copia a mano", true); } return true; } },
      ...(r.suggested_port ? [{ label: `Usa la porta ${r.suggested_port}`, cls: "primary", onClick: () => { $("port").value = r.suggested_port; doConnect(host, r.suggested_port, $("pname").value.trim()); return true; } }] : []),
      { label: "Chiudi", cls: r.suggested_port ? "ghost" : "primary" },
    ]);
  } catch (e) { modal("Errore", `<div class="alert danger">${esc(e.message)}</div>`); }
}

$("rescanBtn").onclick = async () => { try { await POST("/api/scan", { action: "start" }); refreshState(); } catch (e) { toast(e.message, true); } };
$("cancelScanBtn").onclick = async () => { await POST("/api/scan", { action: "cancel" }); refreshState(); };

// ------------------------------------------------------------------ schede
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
function setTab(t) {
  st.tab = t;
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
  document.querySelectorAll(".tab").forEach((d) => d.classList.toggle("hidden", d.id !== "tab-" + t));
  refreshTab(false);
}
async function refreshTab(dataChanged) {
  if (!st.state?.session) return;
  if (st.tab === "explore") return loadListing(st.path, true);
  if (st.tab === "overview") { await ensureGames(); await ensureResidues(); return renderOverview(); }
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

// ------------------------------------------------------------------ panoramica
function renderOverview() {
  const sess = st.state?.session;
  const box = $("overview");
  if (!sess) return;
  if (!sess.has_data) {
    box.innerHTML = `<div class="card"><h3>Prima lettura della PS5 in corso…</h3>
      <p class="muted">Sto elencando tutte le cartelle per calcolarne le dimensioni. La prima volta può richiedere qualche minuto;
      le volte successive vedrai subito i dati salvati mentre l'app li aggiorna in background.</p></div>`;
    return;
  }
  const sm = sess.summary || {};
  let html = `<div class="disks">`;
  (sm.storages || []).forEach((d) => {
    const total = d.total || 0, free = d.free;
    let bar = "", line = "";
    if (total) {
      const used = total - (free ?? 0);
      const scanPct = Math.min(100, (d.size / total) * 100);
      const otherPct = Math.max(0, Math.min(100 - scanPct, ((used - d.size) / total) * 100));
      bar = `<div class="usage" title="Blu: file trovati nella scansione · Grigio: sistema/altro"><div class="u-scan" style="width:${scanPct}%"></div><div class="u-other" style="width:${otherPct}%"></div></div>`;
      line = `<b>${fmtSize(free)}</b> liberi su ${fmtSize(total)}`;
    } else {
      line = `<span class="muted">Spazio libero non disponibile via FTP: collegati con l'agente per vederlo</span>`;
    }
    html += `<div class="card disk"><h3>💽 ${esc(d.label)}</h3><div class="big">${fmtSize(d.size)}</div>
      <span class="muted">occupati dai file · ${fmtNum(d.files)} file</span>${bar}<div>${line}</div>
      <p><button class="btn ghost" data-go="${esc(d.path)}">Esplora</button></p></div>`;
  });
  html += `</div>`;
  const res = (st.residues || []).filter((r) => r.reclaimable);
  const resSize = res.reduce((a, r) => a + r.size, 0);
  if (res.length) {
    html += `<div class="callout"><div><div class="big">Puoi liberare fino a ${fmtSize(resSize)}</div>
      <span>${res.length} possibili residui o doppioni di giochi già installati. Controllali prima di cancellare.</span></div>
      <div class="spacer"></div><button class="btn primary" id="goRes">Vedi i residui</button></div>`;
  } else {
    html += `<div class="callout ok"><div><b>Nessun residuo trovato.</b> <span class="muted">Nessun doppione di giochi installati nelle cartelle homebrew.</span></div></div>`;
  }
  const games = (st.games || []).slice(0, 8);
  html += `<div class="grid2"><div class="card"><h3>🎮 Giochi più pesanti</h3>`;
  html += games.length ? `<table class="mini">${games.map((g, i) => `<tr class="click" data-g="${i}"><td><span class="gname">${esc(g.name || g.title_id)}</span><span class="sub">${esc(g.title_id)} · ${esc(g.storage)}</span></td><td style="text-align:right"><b>${fmtSize(g.total)}</b></td></tr>`).join("")}</table>
    <p><button class="btn ghost" id="goGames">Tutti i giochi</button></p>` : `<p class="muted">Nessun gioco trovato in /user/app.</p>`;
  html += `</div><div class="card"><h3>ℹ️ Come leggere i numeri</h3><ul class="muted small">
    <li>Le dimensioni delle cartelle sono calcolate sommando tutti i file al loro interno.</li>
    <li>Mount e collegamenti (es. <span class="mono">/data</span> → <span class="mono">/user/data</span>, i mount di ShadowMount) non sono contati due volte.</li>
    <li>I dati vengono salvati: alla prossima apertura li vedi subito mentre l'app li aggiorna da sola.</li>
    <li>Prima di ogni eliminazione l'app ricontrolla la PS5 dal vivo: non agisce mai su dati vecchi.</li></ul></div></div>`;
  box.innerHTML = html;
  box.querySelectorAll("[data-go]").forEach((b) => (b.onclick = () => { setTab("explore"); navigate(b.dataset.go); }));
  box.querySelectorAll("[data-g]").forEach((tr) => (tr.onclick = () => showGame(games[+tr.dataset.g])));
  const gr = $("goRes"); if (gr) gr.onclick = () => setTab("residues");
  const gg = $("goGames"); if (gg) gg.onclick = () => setTab("games");
}

// ------------------------------------------------------------------ giochi
function renderGames() {
  const games = st.games || [];
  const box = $("games");
  if (!games.length) { box.innerHTML = `<div class="card"><p class="muted">Nessun gioco trovato in /user/app (o scansione non ancora terminata).</p></div>`; return; }
  const tot = games.reduce((a, g) => a + g.total, 0);
  box.innerHTML = `<p class="muted">${games.length} giochi/app · ${fmtSize(tot)} in totale. Clicca un gioco per vedere dove sono i suoi file.</p>
    <table class="files"><thead><tr><th>Gioco</th><th>Dove</th><th class="c-size">Gioco</th><th class="c-size">Patch/DLC</th><th class="c-size">Totale</th></tr></thead><tbody>` +
    games.map((g, i) => `<tr class="dir" data-g="${i}" style="cursor:pointer"><td class="name"><span class="nm">${esc(g.name || g.title_id)}</span>
      <span class="sub">${esc(g.title_id)}${g.residues ? ` · <span class="badge b-res">${g.residues} residui</span>` : ""}</span></td>
      <td>${esc(g.storage)}${g.mode === "ShadowMount" ? ` <span class="badge b-sm">ShadowMount</span>` : ""}</td>
      <td class="size">${fmtSize(g.app_size + (g.data_size || 0))}</td><td class="size">${fmtSize((g.patch_size || 0) + (g.addcont_size || 0))}</td>
      <td class="size"><b>${fmtSize(g.total)}</b></td></tr>`).join("") + `</tbody></table>`;
  box.querySelectorAll("[data-g]").forEach((tr) => (tr.onclick = () => showGame(games[+tr.dataset.g])));
}
function showGame(g) {
  const rows = [[g.app_path, "Cartella in /user/app", g.app_size]];
  if (g.data_path) rows.push([g.data_path, "Dati del gioco (sorgente ShadowMount)", g.data_size]);
  (g.mount_images || []).forEach((p) => { if (p !== g.data_path) rows.push([p, "Immagine montata", null]); });
  if (g.patch_size) rows.push([g.app_path.replace("/app/", "/patch/"), "Patch", g.patch_size]);
  if (g.addcont_size) rows.push([g.app_path.replace("/app/", "/addcont/"), "DLC", g.addcont_size]);
  modal(g.name || g.title_id, `<p class="muted">${esc(g.title_id)} · ${esc(g.storage)} · modalità: ${esc(g.mode)}</p>
    ${g.mode === "ShadowMount" ? `<div class="alert info">Questo gioco è montato da ShadowMount: i dati veri sono nella cartella/immagine sorgente. Non cancellarla se vuoi continuare a giocare.</div>` : ""}
    <table class="items">${rows.map((r, i) => `<tr><td>${esc(r[1])}<span class="sub mono">${esc(r[0])}</span></td><td class="r">${r[2] != null ? fmtSize(r[2]) : ""}</td>
    <td><button class="btn ghost" data-open="${i}">Apri</button></td></tr>`).join("")}</table>`);
  $("modalBody").querySelectorAll("[data-open]").forEach((b) => (b.onclick = () => {
    const p = rows[+b.dataset.open][0];
    closeModal(); setTab("explore"); st.highlight = p; navigate(parentOf(p), p);
  }));
}

// ------------------------------------------------------------------ residui
function renderResidues() {
  const list = st.residues || [];
  const box = $("residues");
  const rec = list.filter((f) => f.reclaimable);
  const mounted = list.filter((f) => f.kind === "mounted");
  const check = list.filter((f) => !f.reclaimable && f.kind !== "mounted");
  let html = `<p class="muted">Confronto i title ID (PPSA/CUSA/…) dei giochi installati in <span class="mono">/user/app</span> con il contenuto di
    <span class="mono">/data/homebrew</span>, <span class="mono">/data/etaHEN/games</span>, <span class="mono">/mnt/usbX/homebrew</span>, ecc.
    <b>L'app non cancella mai nulla da sola</b>: qui trovi solo segnalazioni.</p>`;
  if (!rec.length) html += `<div class="callout ok"><b>Nessun residuo da eliminare.</b></div>`;
  else html += `<div class="callout"><div><div class="big">${rec.length} possibili residui · ${fmtSize(rec.reduce((a, f) => a + f.size, 0))}</div>
    <span>Consiglio: prima rinominali in _OLD, riavvia la PS5 e prova il gioco. Se funziona, eliminali.</span></div></div>`;
  const card = (f, i) => `<div class="res-card k-${f.kind}">
      <h3>${f.reclaimable ? "⚠️" : "✅"} ${esc(f.title)}</h3>
      <div><b>${esc(f.game || f.title_ids.join(", "))}</b> <span class="muted">${esc(f.title_ids.join(", "))}</span></div>
      <div class="mono">${esc(f.path)} — <b>${fmtSize(f.size)}</b></div>
      <div class="muted small">Installato in: ${f.installed.map((x) => `<span class="mono">${esc(x.path)}</span> (${fmtSize(x.size)})`).join(", ") || "—"}</div>
      <p>${esc(f.detail)}</p>
      ${f.hint ? `<p class="muted small">💡 ${esc(f.hint)}</p>` : ""}
      <div class="row">
        <button class="btn ghost" data-go="${i}">Mostra nella lista</button>
        ${f.reclaimable ? `<button class="btn ghost" data-ren="${i}">✏️ Rinomina in _OLD (test sicuro)</button>
        <button class="btn danger" data-del="${i}">🗑 Elimina…</button>` : ""}
      </div></div>`;
  html += rec.map((f) => card(f, list.indexOf(f))).join("");
  if (check.length) html += `<h3>Da verificare (scansione incompleta)</h3>` + check.map((f) => card(f, list.indexOf(f))).join("");
  if (mounted.length) html += `<h3>Giochi montati (non sono residui, non toccarli)</h3>` + mounted.map((f) => card(f, list.indexOf(f))).join("");
  box.innerHTML = html;
  box.querySelectorAll("[data-go]").forEach((b) => (b.onclick = () => {
    const f = list[+b.dataset.go];
    setTab("explore"); st.highlight = f.path; navigate(parentOf(f.path), f.path);
  }));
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

// ------------------------------------------------------------------ esplora: listing
async function loadListing(path, keepSel, selectPath) {
  if (!st.state?.session) return;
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
function navigate(path, selectPath) { if (!selectPath) st.highlight = null; loadListing(path, false, selectPath); }

function renderCrumbs() {
  const p = st.path;
  const parts = p === "/" ? [] : p.slice(1).split("/");
  let html = `<a data-p="/">PS5</a>`;
  let acc = "";
  parts.forEach((x) => { acc += "/" + x; html += `<span class="sep">›</span><a data-p="${esc(acc)}">${esc(x)}</a>`; });
  $("crumbs").innerHTML = html;
  $("crumbs").querySelectorAll("a").forEach((a) => (a.onclick = () => navigate(a.dataset.p)));
  $("upBtn").disabled = p === "/";
}

function sortedChildren() {
  const f = $("filter").value.trim().toLowerCase();
  let kids = [...(st.listing?.children || [])];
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

function badgesFor(c) {
  let b = "";
  if (c.mount_of) b += `<span class="badge b-sm" title="Questo gioco gira da qui grazie a ShadowMount: non cancellarlo">🎮 in uso (ShadowMount)</span>`;
  else if (c.residue) b += c.residue.kind === "mounted"
    ? `<span class="badge b-mount" title="${esc(c.residue.title)}">gioco montato</span>`
    : `<span class="badge b-res" title="${esc(c.residue.title)}">⚠ possibile residuo</span>`;
  if (c.contains_residues) b += `<span class="badge b-cont">contiene ${c.contains_residues} residui</span>`;
  if (c.err) b += `<span class="badge b-err" title="${esc(c.err)}">non leggibile</span>`;
  if (c.excluded) b += `<span class="badge b-exc" title="Non scansionata: è un mount o una cartella di sistema virtuale">non scansionata</span>`;
  if (c.alias_of === "(mount)") b += `<span class="badge b-mirror" title="Mount dei dati di un gioco: già contato altrove">mount (già contato)</span>`;
  else if (isRealAlias(c.alias_of)) b += `<span class="badge b-alias" title="Porta a ${esc(c.alias_of)}: già contato lì">→ ${esc(c.alias_of)}</span>`;
  if (c.protection === "blocked") b += `<span class="badge b-lock" title="Cartella di sistema protetta">🔒</span>`;
  return b;
}

function renderRows() {
  const tbody = $("rows");
  const l = st.listing;
  const empty = $("emptyMsg");
  document.querySelectorAll(".files th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === st.sortKey && !th.classList.contains("c-bar"));
    th.classList.toggle("asc", st.sortAsc);
  });
  if (!l || l.no_data) {
    tbody.innerHTML = "";
    st.rowsData = [];
    empty.classList.remove("hidden");
    empty.textContent = "Prima lettura della PS5 in corso: la lista comparirà al termine.";
    updateSelectionUi();
    return;
  }
  const kids = sortedChildren();
  empty.classList.toggle("hidden", kids.length > 0);
  if (!kids.length) empty.textContent = l.err ? "Cartella non leggibile: " + l.err : l.excluded ? "Cartella non scansionata (mount o sistema). Usa “Aggiorna cartella” per leggerla." : $("filter").value ? "Nessun elemento corrisponde al filtro." : "Cartella vuota.";
  const counted = kids.filter((c) => !c.alias_of);
  const total = Math.max(1, l.size || 0);
  const max = Math.max(1, ...counted.map((c) => c.size));
  tbody.innerHTML = kids.map((c, i) => {
    const pct = c.alias_of ? 0 : (c.size / max) * 100;
    const pctTot = c.alias_of ? 0 : (c.size / total) * 100;
    const sizeCell = c.alias_of || c.excluded ? "—" : fmtSize(c.size) +
      (c.is_dir && c.files !== null ? `<small>${fmtNum(c.files)} file</small>` : "");
    const cls = [c.is_dir || isRealAlias(c.alias_of) ? "dir" : "file", st.selected.has(c.path) ? "sel" : "", st.highlight === c.path ? "flash" : ""].join(" ");
    const ico = c.is_link ? "🔗" : c.is_dir ? "📁" : /\.(ffpkg|exfat|ffpfs|ffpfsc)$/i.test(c.name) ? "💿" : /\.pkg$/i.test(c.name) ? "📦" : "📄";
    return `<tr class="${cls}" data-i="${i}">
      <td><input type="checkbox" class="rchk"${st.selected.has(c.path) ? " checked" : ""}></td>
      <td class="name" title="${esc(c.path)}"><span class="ico">${ico}</span><span class="nm">${esc(c.name)}</span>${badgesFor(c)}${c.game ? `<span class="sub">🎮 ${esc(c.game)}</span>` : ""}</td>
      <td class="size">${sizeCell}</td>
      <td><div class="bar ${c.is_dir ? "" : "file"}"><div style="width:${pct.toFixed(2)}%"></div></div><span class="pct">${pctTot >= 0.1 ? pctTot.toFixed(1) + "% della cartella" : ""}</span></td>
      <td>${esc(typeOf(c))}</td>
      <td>${fmtDate(c.mtime)}</td></tr>`;
  }).join("");
  st.rowsData = kids;
  updateSelectionUi();
  if (st.highlight) {
    const tr = tbody.querySelector("tr.flash");
    if (tr) tr.scrollIntoView({ block: "center" });
  }
  $("curInfo").textContent = `${kids.length} elementi · ${fmtSize(l.size)} · ${fmtNum(l.files)} file`;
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
    return openItem(c);   // clic sul nome di una cartella = apri (come un link)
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
  if (n === 1 && (c.is_dir || isRealAlias(c.alias_of))) items.push(["📂 Apri", () => openItem(c)]);
  items.push(["✏️ Rinomina", () => startAction("rename"), n !== 1]);
  if (n === 1 && c.residue && c.residue.kind !== "mounted") items.push(["🧪 Rinomina in _OLD (test sicuro)", () => startAction("rename", [c.path], oldName(c.name, c.is_dir))]);
  items.push(["📦 Sposta…", () => startAction("move")]);
  items.push(["↻ Rileggi dal vivo", () => refreshPath(c.path)]);
  items.push(["📋 Copia percorso", () => navigator.clipboard?.writeText(c.path).then(() => toast("Percorso copiato"))]);
  items.push(null);
  items.push([`🗑 Elimina${n > 1 ? ` (${n})` : ""}…`, () => startAction("delete")]);
  const m = $("ctxMenu");
  m.innerHTML = "";
  items.forEach((it) => {
    if (!it) { m.appendChild(document.createElement("hr")); return; }
    const b = document.createElement("button");
    b.textContent = it[0]; b.disabled = !!it[2];
    b.onclick = () => { hideCtx(); it[1](); };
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

function updateSelectionUi() {
  const items = (st.rowsData || []).filter((c) => st.selected.has(c.path));
  const n = st.selected.size;
  const size = items.reduce((a, c) => a + (c.alias_of ? 0 : c.size), 0);
  $("selInfo").textContent = n ? `${n} selezionati · ${fmtSize(size)}` : "Seleziona uno o più elementi (clic, Ctrl+clic, Maiusc+clic) oppure tasto destro";
  $("deleteBtn").disabled = !n;
  $("moveBtn").disabled = !n;
  $("renameBtn").disabled = n !== 1;
  $("chkAll").checked = n > 0 && n === (st.rowsData || []).length;
}

// ------------------------------------------------------------------ treemap (squarified)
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
function renderTreemap() {
  const box = $("treemap");
  const kids = sortedChildren().filter((c) => !c.alias_of && c.size > 0).sort((a, b) => b.size - a.size);
  const W = box.clientWidth, H = box.clientHeight;
  const rects = [];
  squarify(kids.map((c) => ({ c, v: c.size })), 0, 0, W, H, rects);
  const total = kids.reduce((a, c) => a + c.size, 0) || 1;
  box.innerHTML = rects.map((r, i) => {
    const c = r.c;
    const hue = c.mount_of ? 265 : c.residue && c.residue.kind !== "mounted" ? 38 : (c.is_dir ? 215 + (i * 23) % 60 : 150);
    const light = c.is_dir ? 38 : 30;
    const label = r.w > 50 && r.h > 28 ? `<div class="t">${esc(c.name)}</div><div class="s">${c.game ? esc(c.game) + " · " : ""}${fmtSize(c.size)} · ${(c.size / total * 100).toFixed(1)}%</div>` : "";
    return `<div class="tm" data-i="${i}" style="left:${r.x}px;top:${r.y}px;width:${r.w}px;height:${r.h}px;background:hsl(${hue} 60% ${light}%)" title="${esc(c.name)} — ${fmtSize(c.size)}">${label}</div>`;
  }).join("") || `<div class="empty">Nessun contenuto da mostrare.</div>`;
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
async function refreshPath(path) {
  try {
    const r = await POST("/api/refresh", { path });
    if (!r.ok) toast(r.error, true); else toast("Riletto dalla PS5");
    await refreshState();
  } catch (e) { toast(e.message, true); }
}
$("refreshDirBtn").onclick = async () => {
  if (st.path === "/") return $("rescanBtn").click();   // tutta la PS5: scansione completa (più veloce, in parallelo)
  $("refreshDirBtn").disabled = true;
  await refreshPath(st.path);
  $("refreshDirBtn").disabled = false;
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideCtx();
  if (!$("modal").classList.contains("hidden")) { if (e.key === "Escape" && !$("modal").dataset.locked) closeModal(); return; }
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "F5") { e.preventDefault(); if (st.state?.session) $("rescanBtn").click(); return; }
  if (st.tab !== "explore") return;
  if (e.key === "Backspace") { e.preventDefault(); navigate(parentOf(st.path)); }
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
      i.focus(); i.select();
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
    $("modalBody").innerHTML = `<p class="muted">Scegli la cartella di destinazione. Sullo stesso disco lo spostamento è istantaneo;
      verso un altro disco (es. SSD → USB) la PS5 deve copiare tutti i dati.</p>
      <label class="fld">Destinazione</label><input id="destPath" style="width:100%" value="${esc(cur)}">
      <div class="folderpick">${cur !== "/" ? `<div data-p="${esc(parentOf(cur))}">⬆ .. (cartella superiore)</div>` : ""}${dirs.map((d) => `<div data-p="${esc(d.alias_of && isRealAlias(d.alias_of) ? d.alias_of : d.path)}">📁 ${esc(d.name)}</div>`).join("") || `<div class="muted">(nessuna sottocartella)</div>`}</div>`;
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
  modal(ACTION_LABEL[action] + ": controllo sulla PS5…", `<p>Verifico sulla PS5 lo stato reale degli elementi (non uso i dati salvati)…</p><div class="progress"><div style="width:100%;opacity:.4"></div></div>`, []);
  $("modal").dataset.locked = "1";
  let plan;
  try {
    plan = await POST("/api/prepare", { action, paths, ...extra });
  } catch (e) {
    closeModal();
    modal("Impossibile procedere", `<div class="alert danger">${esc(e.message)}</div>`);
    return;
  }
  delete $("modal").dataset.locked;
  refreshState();
  const rows = plan.items.map((it) => {
    let note = "";
    if (!it.exists) note = `<span class="badge b-err">non esiste più</span>`;
    else if (it.changed) note = `<span class="badge b-res">cambiato</span>`;
    if (it.protection.level === "blocked") note += `<span class="badge b-err">🔒 protetto</span>`;
    else if (it.protection.level === "warn") note += `<span class="badge b-res">delicato</span>`;
    return `<tr><td class="mono">${esc(it.path)} ${note}</td><td class="r">${it.exists ? fmtSize(it.size) : "—"}</td>
      <td class="r">${it.exists && it.files != null ? fmtNum(it.files) : "—"}</td></tr>`;
  }).join("");
  let html = "";
  if (plan.changed) html += `<div class="alert warn"><b>Attenzione:</b> sulla PS5 la situazione è diversa dai dati salvati. Ho aggiornato la vista: i valori qui sotto sono quelli reali, letti adesso.</div>`;
  plan.items.filter((i) => i.protection.level !== "ok").forEach((i) => {
    html += `<div class="alert ${i.protection.level === "blocked" ? "danger" : "warn"}"><span class="mono">${esc(i.path)}</span>: ${esc(i.protection.reason)}</div>`;
  });
  plan.problems.forEach((p) => (html += `<div class="alert danger">${esc(p)}</div>`));
  (plan.warnings || []).forEach((p) => (html += `<div class="alert warn">${esc(p)}</div>`));
  html += `<table class="items"><tr><th>Elemento</th><th class="r">Dimensione (reale)</th><th class="r">File</th></tr>${rows}</table>`;
  if (action === "delete" && !plan.blocked) {
    html += `<p><b>Totale: ${fmtSize(plan.total_size)} · ${fmtNum(plan.total_files)} file.</b></p>
      <div class="alert danger"><b>Operazione definitiva.</b> I file verranno cancellati dalla PS5: non c'è un cestino.</div>`;
  } else if (action === "move") {
    html += `<p>Destinazione: <span class="mono">${esc(plan.dest)}</span></p>`;
  } else if (action === "rename") {
    html += `<p>Nuovo nome: <span class="mono">${esc(plan.new_name)}</span></p>`;
  }
  if (plan.needs_typed_confirm && !plan.blocked) {
    html += `<label class="fld">Operazione delicata: per confermare scrivi <b>${plan.confirm_word}</b></label><input id="typedConfirm" autocomplete="off" style="width:100%">`;
  }
  const actions = [{ label: plan.blocked ? "Chiudi" : "Annulla", cls: plan.blocked ? "primary" : "ghost" }];
  if (!plan.blocked) {
    actions.push({
      label: action === "delete" ? `Elimina definitivamente (${fmtSize(plan.total_size)})` : "Conferma",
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
  modal((plan.blocked ? "Operazione non consentita: " : "Conferma: ") + ACTION_LABEL[action].toLowerCase(), html, actions);
  const tc = $("typedConfirm"); if (tc) tc.focus();
}

function runJob(job) {
  modal(ACTION_LABEL[job.kind] + " in corso…", `<div class="progress"><div id="jobBar" style="width:0%"></div></div><p id="jobText" class="mono"></p><p id="jobNote" class="muted"></p>`, [
    { label: "Interrompi", cls: "danger", onClick: async () => { await POST("/api/job/cancel", { id: job.id }); return true; } },
  ]);
  $("modal").dataset.locked = "1";
  const tick = async () => {
    let j;
    try { j = await GET("/api/job?id=" + job.id); } catch (e) { setTimeout(tick, 1000); return; }
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
    if ($("jobBar")) $("jobBar").style.width = pct.toFixed(1) + "%";
    if ($("jobText")) $("jobText").textContent = j.unit === "byte" ? (j.current || "") : `${fmtNum(j.done)} / ${fmtNum(j.total)} — ${j.current || ""}`;
    if ($("jobNote")) $("jobNote").textContent = j.note || "";
    if (j.state === "running") { setTimeout(tick, 600); return; }
    delete $("modal").dataset.locked;
    const okN = j.results.filter((r) => r.ok).length;
    let html = j.error ? `<div class="alert danger">${esc(j.error)}</div>` : "";
    if (j.state === "cancelled") html += `<div class="alert warn">Operazione interrotta.</div>`;
    html += `<div class="alert ${okN === j.results.length && !j.error ? "ok" : "warn"}">${okN} di ${j.results.length} completati in ${j.elapsed} s.</div>`;
    j.results.filter((r) => !r.ok).forEach((r) => {
      html += `<div class="alert danger"><span class="mono">${esc(r.path)}</span>: ${esc(r.error || "non completato")}
        ${(r.details || []).length ? `<details><summary>Dettagli</summary><div class="mono">${r.details.map(esc).join("<br>")}</div></details>` : ""}</div>`;
    });
    modal("Operazione terminata", html);
    st.selected.clear();
    refreshState();
  };
  tick();
}

// ------------------------------------------------------------------ impostazioni / guida / errori
$("settingsBtn").onclick = () => {
  const s = st.state.settings;
  const prof = st.state.active;
  modal("Impostazioni", `
    <label class="fld"><input type="checkbox" id="setAgent" ${s.auto_agent ? "checked" : ""}>
      Invia automaticamente l'agente alla PS5 (porta 9021) quando mi collego</label>
    <label class="fld">Connessioni FTP in parallelo per la scansione (1–16; se la PS5 dà errori prova 2)</label><input id="setWorkers" type="number" min="1" max="16" value="${s.scan_workers}">
    <label class="fld">Tempo massimo di attesa della PS5 (secondi)</label><input id="setTimeout" type="number" min="3" max="60" value="${s.timeout}">
    <label class="fld">Cartelle da NON scansionare, una per riga (oltre a /dev, /proc, /mnt/sandbox, /mnt/shadowmnt)</label><textarea id="setExclude">${esc((s.exclude || []).join("\n"))}</textarea>
    <label class="fld">Cartelle extra dove cercare residui (una per riga, * = qualsiasi nome)</label><textarea id="setRoots">${esc((s.residue_roots || []).join("\n"))}</textarea>
    <p class="muted small">Le cartelle di sistema (/system, /system_ex, /preinst, /user/home…) sono sempre protette.</p>
    ${prof ? `<p><button class="btn ghost" id="delProfile">Dimentica la console “${esc(prof.name)}”</button></p>` : ""}`, [
    { label: "Annulla" },
    { label: "Salva", cls: "primary", onClick: async () => {
      try {
        st.state = await POST("/api/settings", {
          scan_workers: +$("setWorkers").value, timeout: +$("setTimeout").value,
          auto_agent: $("setAgent").checked,
          exclude: $("setExclude").value.split("\n"), residue_roots: $("setRoots").value.split("\n"),
        });
        toast("Salvato: vale dalla prossima scansione");
        refreshState();
      } catch (e) { toast(e.message, true); return true; }
    } },
  ]);
  const dp = $("delProfile");
  if (dp) dp.onclick = async () => { await POST("/api/profile/delete", { name: prof.name }); closeModal(); toast("Console dimenticata"); refreshState(); };
};

$("helpBtn").onclick = () => modal("Guida rapida", `
  <ol class="steps">
    <li><b>Panoramica</b>: quanto spazio occupano i dischi e quanto puoi liberare.</li>
    <li><b>Esplora file</b>: come Esplora risorse, ma ogni cartella mostra subito quanto pesa. Doppio clic (o clic sul nome) per entrare,
      <b>tasto destro</b> per le azioni, Backspace per tornare su, <b>Canc</b> per eliminare, <b>F2</b> per rinominare.</li>
    <li><b>Giochi</b>: tutti i giochi con nome, dove sono e quanto pesano (incluse patch e DLC).</li>
    <li><b>Residui</b>: copie di giochi già installati rimaste in <span class="mono">/data/homebrew</span> o su USB.
      I giochi montati da ShadowMount vengono riconosciuti e <b>non</b> sono indicati come residui.</li>
    <li><b>Riscansiona</b> (F5) rilegge tutta la PS5. <b>Aggiorna cartella</b> rilegge solo quella che stai guardando.</li>
  </ol>
  <p class="muted">Sicurezza: prima di ogni modifica l'app ricontrolla la PS5 dal vivo; le cartelle di sistema sono bloccate;
  per le cartelle dei giochi serve scrivere una parola di conferma. Le azioni vengono registrate nel file actions.log.</p>`);

async function showScanErrors() {
  const r = await GET("/api/scan_errors");
  modal("Cartelle non leggibili", `<p class="muted">Cartelle che il server FTP non permette di leggere (di solito cartelle di sistema protette). È normale: la scansione prosegue senza.</p>
    <table class="items">${r.errors.map((e) => `<tr><td class="mono">${esc(e.path)}</td><td>${esc(e.error)}</td></tr>`).join("")}</table>`);
}

// ------------------------------------------------------------------ avvio
refreshState();
