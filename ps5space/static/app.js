"use strict";
/* PS5 Space Explorer — UI (vanilla JS, nessuna dipendenza) */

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
  state: null,
  seq: -1,
  pollTimer: null,
  highlight: null,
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
function typeOf(c) {
  if (c.is_dir) return "Cartella";
  const m = /\.([A-Za-z0-9-]{1,10})$/.exec(c.name);
  return m ? "File " + m[1].toUpperCase() : "File";
}
function parentOf(p) { if (p === "/") return "/"; const i = p.lastIndexOf("/"); return i <= 0 ? "/" : p.slice(0, i); }
function baseName(p) { return p === "/" ? "/" : p.slice(p.lastIndexOf("/") + 1); }

async function api(method, url, body) {
  const opt = { method, headers: { "X-Token": TOKEN } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  let data;
  try { data = await r.json(); } catch { data = { error: "Risposta non valida dal server locale" }; }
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
  toastT = setTimeout(() => t.classList.add("hidden"), isErr ? 7000 : 3500);
}

// ------------------------------------------------------------------ modale
function modal(title, bodyHtml, actions) {
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = bodyHtml;
  const box = $("modalActions");
  box.innerHTML = "";
  (actions || [{ label: "Chiudi" }]).forEach((a) => {
    const b = document.createElement("button");
    b.className = "btn " + (a.cls || "ghost");
    b.textContent = a.label;
    if (a.id) b.id = a.id;
    b.onclick = async () => { if (a.onClick) { const keep = await a.onClick(b); if (keep === true) return; } closeModal(); };
    box.appendChild(b);
  });
  $("modal").classList.remove("hidden");
}
function closeModal() { $("modal").classList.add("hidden"); $("modalBody").innerHTML = ""; }
$("modal").addEventListener("mousedown", (e) => { if (e.target === $("modal") && !$("modal").dataset.locked) closeModal(); });

// ------------------------------------------------------------------ stato
async function refreshState() {
  try {
    const s = await GET("/api/state");
    st.state = s;
    renderState();
    const sess = s.session;
    if (sess && sess.seq !== st.seq) {
      st.seq = sess.seq;
      await loadListing(st.path, true);
    }
  } catch (e) {
    $("dataStatus").innerHTML = `<span class="stale">Server locale non raggiungibile: ${esc(e.message)}</span>`;
  } finally {
    clearTimeout(st.pollTimer);
    const scanning = st.state?.session?.scan?.state === "running";
    st.pollTimer = setTimeout(refreshState, scanning ? 1000 : 4000);
  }
}

function renderState() {
  const s = st.state;
  // profili
  const sel = $("profileSel");
  const cur = s.active?.name || "";
  sel.innerHTML = `<option value="">— Console salvate —</option>` +
    s.profiles.map((p) => `<option value="${esc(p.name)}"${p.name === cur ? " selected" : ""}>${esc(p.name)} (${esc(p.host)}:${p.port})</option>`).join("");
  if (s.active && document.activeElement !== $("host") && !$("host").value) {
    $("host").value = s.active.host; $("port").value = s.active.port; $("pname").value = s.active.name;
  }
  const sess = s.session;
  $("rescanBtn").disabled = !sess;
  if (!sess) {
    $("dataStatus").textContent = "Nessuna PS5 collegata — inserisci IP e porta del server FTP.";
    $("scanBar").classList.add("hidden");
    $("cancelScanBtn").classList.add("hidden");
    $("summary").innerHTML = "";
    return;
  }
  const sc = sess.scan;
  const running = sc && sc.state === "running";
  let html = "";
  if (sess.scanned_at) {
    html += `Dati del: <b>${fmtDate(sess.scanned_at)}</b> <span class="muted">(${fmtAgo(sess.scanned_at)})</span>`;
    if (sess.from_cache) html += ` <span class="stale">· da cache</span>`;
  } else {
    html += `<span class="stale">Nessun dato: prima scansione…</span>`;
  }
  if (sc && sc.state === "failed") html += `<br><span class="stale">Scansione fallita: ${esc(sc.fatal || "")}</span>`;
  else if (sc && sc.state === "cancelled") html += `<br><span class="muted">Scansione annullata</span>`;
  else if (sc && sc.state === "done" && sc.errors) html += `<br><a href="#" id="scanErrLink" class="muted">${fmtNum(sc.errors)} cartelle non leggibili</a>`;
  if (sess.meta?.listing_mode && !running) html += ` <span class="muted">· ${esc(sess.meta.listing_mode)}, ${esc(sess.meta.duration)} s</span>`;
  $("dataStatus").innerHTML = html;
  const el = $("scanErrLink");
  if (el) el.onclick = (e) => { e.preventDefault(); showScanErrors(); };

  $("scanBar").classList.toggle("hidden", !running);
  $("cancelScanBtn").classList.toggle("hidden", !running);
  $("rescanBtn").textContent = running ? "Scansione…" : "⟳ Riscansiona";
  $("rescanBtn").disabled = running;
  if (running) {
    $("scanText").textContent = `Scansione in corso… ${fmtNum(sc.files)} file · ${fmtNum(sc.dirs)} cartelle · ${fmtSize(sc.bytes)} · ${sc.workers} connessioni · ${sc.current}`;
  }
  // riepilogo
  const sm = sess.summary || {};
  let sh = "";
  if (sm.total !== undefined) {
    sh += `<div class="chip static"><span class="k">Totale scansionato</span><span class="v">${fmtSize(sm.total)}</span> <span class="muted">· ${fmtNum(sm.files)} file</span></div>`;
    (sm.storages || []).forEach((d) => {
      sh += `<div class="chip" data-go="${esc(d.path)}"><span class="k">${esc(d.label)}</span><span class="v">${fmtSize(d.size)}</span></div>`;
    });
    sh += `<div class="chip static" title="Il server FTP della PS5 non comunica lo spazio libero"><span class="k">Spazio libero</span><span class="v muted">n/d via FTP</span></div>`;
    if (st.listing && st.listing.exists) {
      sh += `<div class="chip static"><span class="k">Cartella corrente</span><span class="v">${fmtSize(st.listing.size)}</span> <span class="muted">· ${fmtNum(st.listing.files)} file</span></div>`;
    }
  }
  $("summary").innerHTML = sh;
  $("summary").querySelectorAll("[data-go]").forEach((c) => (c.onclick = () => navigate(c.dataset.go)));
  const n = sess.residues || 0;
  $("resCount").textContent = n;
  $("resCount").className = "pill" + (n ? "" : " zero");
}

// ------------------------------------------------------------------ listing
async function loadListing(path, keepSel) {
  if (!st.state?.session) { renderRows(); return; }
  try {
    const l = await GET("/api/list?path=" + encodeURIComponent(path));
    st.listing = l;
    if (l.exists) st.path = l.path;
    else if (!l.no_data && path !== "/") {
      // la cartella non esiste più: risali al primo antenato esistente
      return loadListing(parentOf(path), false);
    }
    if (!keepSel) st.selected.clear();
    else {
      const names = new Set((l.children || []).map((c) => c.path));
      [...st.selected].forEach((p) => { if (!names.has(p)) st.selected.delete(p); });
    }
    renderCrumbs();
    renderRows();
    if (st.view === "map") renderTreemap();
    if (st.state) renderState();
  } catch (e) { toast(e.message, true); }
}

function navigate(path) {
  st.highlight = null;
  loadListing(path, false);
}

function renderCrumbs() {
  const p = st.path;
  const parts = p === "/" ? [] : p.slice(1).split("/");
  let html = `<a data-p="/">PS5:/</a>`;
  let acc = "";
  parts.forEach((x) => { acc += "/" + x; html += `<span class="sep">›</span><a data-p="${esc(acc)}">${esc(x)}</a>`; });
  $("crumbs").innerHTML = html;
  $("crumbs").querySelectorAll("a").forEach((a) => (a.onclick = () => navigate(a.dataset.p)));
  $("upBtn").disabled = p === "/";
}

function sortedChildren() {
  const kids = [...(st.listing?.children || [])];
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

function renderRows() {
  const tbody = $("rows");
  const l = st.listing;
  const empty = $("emptyMsg");
  document.querySelectorAll(".files th").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === st.sortKey && !th.classList.contains("c-bar"));
    th.classList.toggle("asc", st.sortAsc);
  });
  if (!st.state?.session) {
    tbody.innerHTML = "";
    empty.classList.remove("hidden");
    empty.innerHTML = "Collega la PS5: avvia sulla console il payload FTP (ftpsrv → porta 2121, etaHEN → 1337), poi inserisci qui IP e porta.";
    return;
  }
  if (!l || l.no_data) {
    tbody.innerHTML = "";
    empty.classList.remove("hidden");
    empty.textContent = "Prima scansione in corso: la vista comparirà al termine.";
    return;
  }
  const kids = sortedChildren();
  empty.classList.toggle("hidden", kids.length > 0);
  if (!kids.length) empty.textContent = l.err ? "Cartella non leggibile: " + l.err : "Cartella vuota.";
  const max = Math.max(1, ...kids.filter((c) => !c.alias_of).map((c) => c.size));
  const total = Math.max(1, l.size || 0);
  const html = kids.map((c, i) => {
    const pct = c.alias_of ? 0 : (c.size / max) * 100;
    const pctTot = c.alias_of ? 0 : (c.size / total) * 100;
    let badges = "";
    if (c.residue) badges += c.residue.kind === "mounted"
      ? `<span class="badge b-mount" title="${esc(c.residue.title)}">gioco montato</span>`
      : `<span class="badge b-res" title="${esc(c.residue.title)}">⚠ residuo?</span>`;
    if (c.contains_residues) badges += `<span class="badge b-cont">contiene ${c.contains_residues} residui</span>`;
    if (c.err) badges += `<span class="badge b-err" title="${esc(c.err)}">non leggibile</span>`;
    if (c.excluded) badges += `<span class="badge b-exc" title="Escluso dalla scansione (vedi Impostazioni)">escluso</span>`;
    if (c.alias_of) badges += `<span class="badge b-alias" title="Stesso contenuto di ${esc(c.alias_of)}: non conteggiato due volte">→ ${esc(c.alias_of)}</span>`;
    if (c.is_link) badges += `<span class="badge b-alias">link</span>`;
    if (c.protection === "blocked") badges += `<span class="badge b-lock" title="Percorso di sistema protetto">🔒</span>`;
    const sizeCell = c.alias_of ? "—" : (c.excluded ? "—" : fmtSize(c.size)) +
      (c.is_dir && c.files !== null && !c.excluded && !c.alias_of ? `<small>${fmtNum(c.files)} file</small>` : "");
    const cls = [c.is_dir ? "dir" : "file", st.selected.has(c.path) ? "sel" : "", st.highlight === c.path ? "flash" : ""].join(" ");
    return `<tr class="${cls}" data-i="${i}">
      <td><input type="checkbox" class="rchk"${st.selected.has(c.path) ? " checked" : ""}></td>
      <td class="name" title="${esc(c.path)}"><span class="ico">${c.is_dir ? "📁" : "📄"}</span><span class="nm">${esc(c.name)}</span>${badges}</td>
      <td class="size">${sizeCell}</td>
      <td><div class="bar ${c.is_dir ? "" : "file"}"><div style="width:${pct.toFixed(2)}%"></div></div><span class="pct">${pctTot >= 0.1 ? pctTot.toFixed(1) + "%" : ""}</span></td>
      <td>${esc(typeOf(c))}</td>
      <td>${fmtDate(c.mtime)}</td></tr>`;
  }).join("");
  tbody.innerHTML = html;
  st.rowsData = kids;
  updateSelectionUi();
  if (st.highlight) {
    const tr = tbody.querySelector("tr.flash");
    if (tr) tr.scrollIntoView({ block: "center" });
  }
  $("curInfo").textContent = `${kids.length} elementi · ${fmtSize(l.size)} · ${fmtNum(l.files)} file`;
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
  } else {
    st.selected.clear(); st.selected.add(c.path);
  }
  st.lastClicked = i;
  document.querySelectorAll("#rows tr").forEach((r) => {
    const p = st.rowsData[+r.dataset.i].path;
    r.classList.toggle("sel", st.selected.has(p));
    r.querySelector(".rchk").checked = st.selected.has(p);
  });
  updateSelectionUi();
});
$("rows").addEventListener("dblclick", (e) => {
  const tr = e.target.closest("tr");
  if (!tr || e.target.classList.contains("rchk")) return;
  const c = st.rowsData[+tr.dataset.i];
  if (c.is_dir) {
    if (c.excluded) { toast("Cartella esclusa dalla scansione: puoi usare “Aggiorna cartella” dopo esserci entrato."); }
    navigate(c.alias_of || c.path);
  }
});
$("chkAll").addEventListener("change", (e) => {
  st.selected.clear();
  if (e.target.checked) (st.rowsData || []).forEach((c) => st.selected.add(c.path));
  renderRows();
});
document.querySelectorAll(".files th[data-sort]").forEach((th) => (th.onclick = () => {
  const k = th.dataset.sort;
  if (st.sortKey === k) st.sortAsc = !st.sortAsc;
  else { st.sortKey = k; st.sortAsc = k === "name" || k === "type"; }
  renderRows();
}));

function updateSelectionUi() {
  const sel = [...st.selected];
  const items = (st.rowsData || []).filter((c) => st.selected.has(c.path));
  const size = items.reduce((a, c) => a + (c.alias_of ? 0 : c.size), 0);
  $("selInfo").textContent = sel.length ? `${sel.length} selezionati · ${fmtSize(size)} (dato in cache)` : "Nessuna selezione";
  $("deleteBtn").disabled = !sel.length;
  $("moveBtn").disabled = !sel.length;
  $("renameBtn").disabled = sel.length !== 1;
  $("chkAll").checked = sel.length > 0 && sel.length === (st.rowsData || []).length;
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
    const hue = c.residue && c.residue.kind !== "mounted" ? 38 : (c.is_dir ? 215 + (i * 23) % 60 : 150);
    const light = c.is_dir ? 38 : 30;
    const label = r.w > 50 && r.h > 28 ? `<div class="t">${esc(c.name)}</div><div class="s">${fmtSize(c.size)} · ${(c.size / total * 100).toFixed(1)}%</div>` : "";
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
window.addEventListener("resize", () => { if (st.view === "map") renderTreemap(); });

// ------------------------------------------------------------------ connessione
$("connForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const s = await POST("/api/connect", { host: $("host").value, port: +$("port").value, name: $("pname").value });
    st.state = s; st.seq = -1; st.path = "/";
    toast("Collegato: scansione avviata in background");
    refreshState();
  } catch (err) { toast(err.message, true); }
});
$("profileSel").addEventListener("change", async () => {
  const p = (st.state?.profiles || []).find((x) => x.name === $("profileSel").value);
  if (!p) return;
  $("host").value = p.host; $("port").value = p.port; $("pname").value = p.name;
  $("connForm").requestSubmit();
});
$("testBtn").onclick = async () => {
  const host = $("host").value.trim(); const port = +$("port").value;
  if (!host) return toast("Inserisci l'IP della PS5", true);
  modal("Test connessione", `<p>Connessione a <b>${esc(host)}:${port}</b>…</p>`, []);
  try {
    const r = await POST("/api/test", { host, port });
    if (r.ok) {
      modal("Test connessione riuscito", `
        <div class="alert ok">Server FTP raggiungibile (${r.elapsed_ms} ms).</div>
        <table class="items">
          <tr><th>Saluto server</th><td class="mono">${esc(r.welcome)}</td></tr>
          <tr><th>FEAT</th><td>${esc(r.features.join(", ") || "(nessuna)")}</td></tr>
          <tr><th>Metodo listing</th><td>${esc(r.listing_mode)} ${r.listing_mode === "MLSD" ? "(ottimale)" : "(fallback LIST: ok)"}</td></tr>
          <tr><th>Contenuto di /</th><td class="mono">${esc(r.root_entries.join("  "))}</td></tr>
        </table>`);
    } else {
      modal("Test connessione fallito", `<div class="alert danger">${esc(r.error)}</div>
        <p class="muted">Verifica che il payload FTP sia attivo sulla PS5 (ftpsrv: porta 2121; etaHEN: 1337),
        che PC e PS5 siano sulla stessa rete e che il firewall del PC non blocchi le connessioni passive.</p>`);
    }
  } catch (e) { modal("Errore", `<div class="alert danger">${esc(e.message)}</div>`); }
};
$("rescanBtn").onclick = async () => { try { await POST("/api/scan", { action: "start" }); refreshState(); } catch (e) { toast(e.message, true); } };
$("cancelScanBtn").onclick = async () => { await POST("/api/scan", { action: "cancel" }); refreshState(); };
$("upBtn").onclick = () => navigate(parentOf(st.path));
$("refreshDirBtn").onclick = async () => {
  if (!st.state?.session) return;
  $("refreshDirBtn").disabled = true;
  try {
    const r = await POST("/api/refresh", { path: st.path });
    if (!r.ok) toast(r.error, true); else toast("Cartella riletta dal vivo");
    await refreshState();
  } catch (e) { toast(e.message, true); }
  $("refreshDirBtn").disabled = false;
};
document.addEventListener("keydown", (e) => {
  if (!$("modal").classList.contains("hidden")) { if (e.key === "Escape" && !$("modal").dataset.locked) closeModal(); return; }
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key === "Backspace") { e.preventDefault(); navigate(parentOf(st.path)); }
  if (e.key === "Delete" && st.selected.size) startAction("delete");
  if (e.key === "F2" && st.selected.size === 1) startAction("rename");
  if (e.key === "F5") { e.preventDefault(); $("rescanBtn").click(); }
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
      { label: "Continua", cls: "primary", onClick: async () => { const n = $("newName").value; await prepareAndConfirm(action, paths, { new_name: n }); return true; } },
    ]);
    setTimeout(() => { const i = $("newName"); if (i) { i.focus(); i.select(); } }, 30);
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
    const dirs = (l.children || []).filter((c) => c.is_dir && !c.alias_of).sort((a, b) => a.name.localeCompare(b.name));
    $("modalBody").innerHTML = `<p class="muted">Scegli la cartella di destinazione (lo spostamento funziona solo sullo stesso disco).</p>
      <label class="fld">Destinazione</label><input id="destPath" style="width:100%" value="${esc(cur)}">
      <div class="folderpick">${cur !== "/" ? `<div data-p="${esc(parentOf(cur))}">⬆ ..</div>` : ""}${dirs.map((d) => `<div data-p="${esc(d.path)}">📁 ${esc(d.name)}</div>`).join("")}</div>`;
    $("modalBody").querySelectorAll(".folderpick div").forEach((d) => (d.onclick = () => { cur = d.dataset.p; draw(); }));
  }
  modal("Sposta in…", "", [
    { label: "Annulla" },
    { label: "Continua", cls: "primary", onClick: async () => { await done($("destPath").value.trim()); return true; } },
  ]);
  await draw();
}

const ACTION_LABEL = { delete: "Eliminazione", move: "Spostamento", rename: "Rinomina" };

async function prepareAndConfirm(action, paths, extra) {
  $("modal").dataset.locked = "1";
  modal(ACTION_LABEL[action] + " — verifica dal vivo", `<p>Verifico sulla PS5 lo stato reale degli elementi (non uso la cache)…</p><div class="progress"><div style="width:100%;opacity:.4"></div></div>`, []);
  let plan;
  try {
    plan = await POST("/api/prepare", { action, paths, ...extra });
  } catch (e) {
    delete $("modal").dataset.locked;
    modal("Impossibile procedere", `<div class="alert danger">${esc(e.message)}</div>`);
    return;
  }
  delete $("modal").dataset.locked;
  refreshState();
  const rows = plan.items.map((it) => {
    let note = "";
    if (!it.exists) note = `<span class="badge b-err">non esiste più</span>`;
    else if (it.changed) note = `<span class="badge b-res">cambiato</span>`;
    if (it.protection.level === "blocked") note += `<span class="badge b-err" title="${esc(it.protection.reason)}">🔒 bloccato</span>`;
    else if (it.protection.level === "warn") note += `<span class="badge b-res" title="${esc(it.protection.reason)}">delicato</span>`;
    const cached = it.cached ? fmtSize(it.cached.size) : "—";
    return `<tr><td class="mono">${esc(it.path)} ${note}</td><td class="r">${it.exists ? fmtSize(it.size) : "—"}</td>
      <td class="r">${it.exists && it.files != null ? fmtNum(it.files) : "—"}</td><td class="r muted">${cached}</td></tr>`;
  }).join("");
  let html = "";
  if (plan.changed) html += `<div class="alert warn"><b>Attenzione:</b> lo stato reale sulla PS5 è diverso dalla cache. La vista è stata aggiornata: controlla i valori qui sotto (letti dal vivo) prima di confermare.</div>`;
  plan.items.filter((i) => i.protection.level !== "ok").forEach((i) => {
    html += `<div class="alert ${i.protection.level === "blocked" ? "danger" : "warn"}"><span class="mono">${esc(i.path)}</span>: ${esc(i.protection.reason)}</div>`;
  });
  plan.problems.forEach((p) => (html += `<div class="alert danger">${esc(p)}</div>`));
  html += `<table class="items"><tr><th>Elemento</th><th class="r">Dimensione (dal vivo)</th><th class="r">File</th><th class="r">In cache</th></tr>${rows}</table>`;
  if (action === "delete" && !plan.blocked) {
    html += `<p><b>Totale: ${fmtSize(plan.total_size)} · ${fmtNum(plan.total_files)} file.</b></p>
      <div class="alert danger"><b>Operazione irreversibile.</b> I file verranno cancellati definitivamente dalla PS5: non esiste un cestino.</div>`;
  } else if (action === "move") {
    html += `<p>Destinazione: <span class="mono">${esc(plan.dest)}</span></p>`;
  } else if (action === "rename") {
    html += `<p>Nuovo nome: <span class="mono">${esc(plan.new_name)}</span></p>`;
  }
  if (plan.needs_typed_confirm && !plan.blocked) {
    html += `<label class="fld">Per confermare digita <b>${plan.confirm_word}</b></label><input id="typedConfirm" autocomplete="off" style="width:100%">`;
  }
  const actions = [{ label: "Annulla" }];
  if (!plan.blocked) {
    actions.push({
      label: action === "delete" ? `Elimina definitivamente (${fmtSize(plan.total_size)})` : "Conferma",
      cls: action === "delete" ? "danger solid" : "primary",
      onClick: async () => {
        const typed = $("typedConfirm") ? $("typedConfirm").value : "";
        try {
          const job = await POST("/api/execute", { plan_id: plan.id, typed });
          runJob(job);
          return true;
        } catch (e) { toast(e.message, true); return true; }
      },
    });
  }
  modal((plan.blocked ? "Operazione non consentita — " : "Conferma ") + ACTION_LABEL[action].toLowerCase(), html, actions);
}

function runJob(job) {
  $("modal").dataset.locked = "1";
  modal(ACTION_LABEL[job.kind] + " in corso…", `<div class="progress"><div id="jobBar" style="width:0%"></div></div><p id="jobText" class="mono"></p>`, [
    { label: "Interrompi", cls: "danger", onClick: async () => { await POST("/api/job/cancel", { id: job.id }); return true; } },
  ]);
  const tick = async () => {
    let j;
    try { j = await GET("/api/job?id=" + job.id); } catch (e) { setTimeout(tick, 1000); return; }
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
    if ($("jobBar")) $("jobBar").style.width = pct.toFixed(1) + "%";
    if ($("jobText")) $("jobText").textContent = `${fmtNum(j.done)} / ${fmtNum(j.total)} — ${j.current || ""}`;
    if (j.state === "running") { setTimeout(tick, 500); return; }
    delete $("modal").dataset.locked;
    const okN = j.results.filter((r) => r.ok).length;
    let html = j.error ? `<div class="alert danger">${esc(j.error)}</div>` : "";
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

// ------------------------------------------------------------------ residui
$("residuesBtn").onclick = async () => {
  if (!st.state?.session) return;
  const r = await GET("/api/residues");
  const list = r.residues;
  let html = `<p class="muted">Confronto dei title ID (PPSA/CUSA/…) dei giochi installati in <span class="mono">/user/app</span> con il contenuto di
    <span class="mono">/data/homebrew</span>, <span class="mono">/data/etaHEN/games</span>, <span class="mono">/mnt/usbX/homebrew</span>, ecc.
    <b>Nessuna cancellazione automatica</b>: è solo una segnalazione.</p>`;
  if (!list.length) html += `<div class="alert ok">Nessun residuo trovato.</div>`;
  list.forEach((f, i) => {
    html += `<div class="res-card k-${f.kind}">
      <h3>${f.kind === "mounted" ? "ℹ️" : "⚠️"} ${esc(f.title)}</h3>
      <div class="mono">${esc(f.path)} — <b>${fmtSize(f.size)}</b></div>
      <div class="muted">Title ID: ${esc(f.title_ids.join(", "))} · installato in: ${f.installed.map((x) => `<span class="mono">${esc(x.path)}</span> (${fmtSize(x.size)})`).join(", ")}</div>
      <p>${esc(f.detail)}</p>
      ${f.kind !== "mounted" ? `<p class="muted">💡 ${esc(f.hint)}</p>` : ""}
      <div class="row">
        <button class="btn ghost" data-go="${i}">Mostra nella lista</button>
        ${f.kind !== "mounted" ? `<button class="btn ghost" data-ren="${i}">Rinomina in _OLD (test sicuro)</button>` : ""}
      </div></div>`;
  });
  modal(`Residui e doppioni (${list.filter((f) => f.kind !== "mounted").length})`, html);
  $("modalBody").querySelectorAll("[data-go]").forEach((b) => (b.onclick = () => {
    const f = list[+b.dataset.go];
    closeModal();
    st.highlight = f.path;
    loadListing(parentOf(f.path), false).then(() => { st.selected.clear(); st.selected.add(f.path); renderRows(); });
  }));
  $("modalBody").querySelectorAll("[data-ren]").forEach((b) => (b.onclick = () => {
    const f = list[+b.dataset.ren];
    const n = f.name;
    const dot = !f.is_dir ? n.indexOf(".") : -1;
    const newName = dot > 0 ? n.slice(0, dot) + "_OLD" + n.slice(dot) : n + "_OLD";
    startAction("rename", [f.path], newName);
  }));
};

// ------------------------------------------------------------------ impostazioni / errori
$("settingsBtn").onclick = () => {
  const s = st.state.settings;
  const prof = st.state.active;
  modal("Impostazioni", `
    <label class="fld">Connessioni FTP parallele per la scansione (1–16)</label><input id="setWorkers" type="number" min="1" max="16" value="${s.scan_workers}">
    <label class="fld">Timeout FTP (secondi)</label><input id="setTimeout" type="number" min="3" max="60" value="${s.timeout}">
    <label class="fld">Percorsi esclusi dalla scansione (uno per riga)</label><textarea id="setExclude">${esc(s.exclude.join("\n"))}</textarea>
    <label class="fld">Cartelle in cui cercare residui (una per riga, * = qualsiasi nome)</label><textarea id="setRoots">${esc(s.residue_roots.join("\n"))}</textarea>
    <p class="muted">Le cartelle di sistema (/system, /system_ex, /preinst, /user/home…) sono protette e non modificabili dall'interfaccia.</p>
    ${prof ? `<p><button class="btn ghost" id="delProfile">Dimentica la console “${esc(prof.name)}”</button></p>` : ""}`, [
    { label: "Annulla" },
    { label: "Salva", cls: "primary", onClick: async () => {
      try {
        st.state = await POST("/api/settings", {
          scan_workers: +$("setWorkers").value, timeout: +$("setTimeout").value,
          exclude: $("setExclude").value.split("\n"), residue_roots: $("setRoots").value.split("\n"),
        });
        toast("Impostazioni salvate (valgono dalla prossima scansione)");
        refreshState();
      } catch (e) { toast(e.message, true); }
    } },
  ]);
  const dp = $("delProfile");
  if (dp) dp.onclick = async () => { await POST("/api/profile/delete", { name: prof.name }); closeModal(); toast("Profilo rimosso"); refreshState(); };
};

async function showScanErrors() {
  const r = await GET("/api/scan_errors");
  modal("Cartelle non leggibili", `<p class="muted">Cartelle che il server FTP non ha permesso di leggere (tipicamente permessi di sistema). La scansione è proseguita senza bloccarsi.</p>
    <table class="items">${r.errors.map((e) => `<tr><td class="mono">${esc(e.path)}</td><td>${esc(e.error)}</td></tr>`).join("")}</table>`);
}

// ------------------------------------------------------------------ avvio
refreshState().then(() => loadListing("/", false));
