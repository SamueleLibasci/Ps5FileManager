"use strict";
/*
 * PS5 Space Explorer — versione payload (solo PS5 + browser).
 *
 * Questa pagina è servita dall'agente sulla PS5 (porta 9315). Qui gira nel
 * browser la stessa logica che nella versione per PC fa Python (session.py,
 * scanner.py, residues.py, ps5info.py, ops.py) e risponde alle stesse
 * chiamate /api/* usate da app.js. I comandi arrivano all'agente con
 * POST /cmd (stesso protocollo testuale della porta 9314).
 *
 * REGOLA D'ORO (come sul PC): i dati salvati servono solo a visualizzare.
 * Prima di ogni azione l'app rilegge dal vivo la PS5 (prepare) e ricontrolla
 * ogni elemento appena prima di agire (execute).
 *
 * Caricato solo dalla pagina servita dalla PS5 (vedi payload/gen_webui.py).
 */
(function () {
  const AGENT_PORT = 9314;
  const HOST = location.hostname;
  const CACHE_VERSION = 2;
  const PLAN_TTL = 900;

  // ================================================================ percorsi
  function normpath(path) {
    if (!path) return "/";
    const parts = [];
    for (const p of String(path).replace(/\\/g, "/").split("/")) {
      if (!p || p === ".") continue;
      if (p === "..") { parts.pop(); continue; }
      parts.push(p);
    }
    return "/" + parts.join("/");
  }
  const join = (parent, name) => (parent === "/" ? "/" + name : parent + "/" + name);
  const dirname = (p) => { const i = p.lastIndexOf("/"); return i <= 0 ? "/" : p.slice(0, i); };
  const basename = (p) => (p === "/" ? "/" : p.slice(p.lastIndexOf("/") + 1));
  const now = () => Date.now() / 1000;

  // glob come fnmatch.fnmatchcase di Python (* e ? valgono anche per "/")
  function globRe(pat) {
    let re = "";
    for (let i = 0; i < pat.length; i++) {
      const ch = pat[i];
      if (ch === "*") re += ".*";
      else if (ch === "?") re += ".";
      else if (ch === "[") {
        const j = pat.indexOf("]", i + 2);
        if (j < 0) { re += "\\["; continue; }
        let body = pat.slice(i + 1, j).replace(/\\/g, "\\\\");
        if (body[0] === "!") body = "^" + body.slice(1);
        re += "[" + body + "]";
        i = j;
      } else re += ch.replace(/[.+^${}()|\\\]]/g, "\\$&");
    }
    return new RegExp("^" + re + "$", "s");
  }
  const isGlob = (p) => /[*?[]/.test(p);

  // ================================================================ trasporto
  const ERR_TEXT = {
    1: "operazione non permessa", 2: "non esiste", 13: "accesso negato", 16: "risorsa occupata",
    17: "esiste già", 18: "dischi diversi", 20: "non è una cartella", 21: "è una cartella",
    27: "file troppo grande", 28: "spazio esaurito sul disco", 30: "disco in sola lettura",
    39: "cartella non vuota", 66: "cartella non vuota", 63: "nome troppo lungo",
  };
  class AgentError extends Error {
    constructor(errno, message) {
      const human = ERR_TEXT[errno];
      super(human && !message.includes(human) ? `${message} (${human})` : message);
      this.errno = errno;
    }
  }
  class ConnLost extends Error {}
  class Cancelled extends Error {}

  const escField = (s) => String(s).replace(/\\/g, "\\\\").replace(/\t/g, "\\t").replace(/\n/g, "\\n").replace(/\r/g, "\\r");
  function unesc(s) {
    if (!s.includes("\\")) return s;
    let out = "";
    for (let i = 0; i < s.length; i++) {
      if (s[i] === "\\" && i + 1 < s.length) {
        const nx = s[++i];
        out += nx === "t" ? "\t" : nx === "n" ? "\n" : nx === "r" ? "\r" : nx;
      } else out += s[i];
    }
    return out;
  }

  async function post(fields, signal) {
    const body = fields.map(escField).join("\t") + "\n";
    let r;
    try {
      r = await fetch("/cmd", { method: "POST", headers: { "X-PS5Space": "1", "Content-Type": "text/plain" }, body, signal });
    } catch (e) {
      if (signal && signal.aborted) throw new Cancelled("Interrotto");
      throw new ConnLost("L'agente sulla PS5 non risponde. Controlla che la console sia accesa e che l'agente sia in esecuzione.");
    }
    if (!r.ok) throw new ConnLost(`L'agente ha rifiutato la richiesta (HTTP ${r.status}): ${(await r.text()).slice(0, 120)}`);
    return r;
  }

  // Esegue un comando e chiama onRecord(campi) per ogni riga di dati.
  function textReader(r) {
    let done = false;
    return {
      read: async () => {
        if (done) return { done: true };
        done = true;
        return { done: false, value: new TextEncoder().encode(await r.text()) };
      },
      cancel: () => {},
    };
  }
  // AbortController manca nei browser molto vecchi: senza, l'annullamento non interrompe la richiesta.
  function newCtrl() {
    return typeof AbortController !== "undefined" ? new AbortController() : { signal: undefined, abort() {} };
  }

  async function stream(fields, onRecord, signal) {
    const r = await post(fields, signal);
    // Browser senza lettura a pezzi della risposta: si legge tutta alla fine.
    const reader = r.body && r.body.getReader ? r.body.getReader() : textReader(r);
    const dec = new TextDecoder("utf-8");
    let buf = "", status = null, ended = false;
    const handleLine = (ln) => {
      if (status === null) {
        if (ln.startsWith("ERR")) {
          const p = ln.split("\t");
          const err = +p[1] || 0;
          throw new AgentError(err, p.length > 2 ? unesc(p.slice(2).join("\t")) : "errore");
        }
        if (!ln.startsWith("OK")) throw new ConnLost("Risposta inattesa dall'agente: " + ln.slice(0, 80));
        status = ln;
        return;
      }
      if (ln === ".") { ended = true; return; }
      onRecord(ln.split("\t").map(unesc));
    };
    try {
      for (;;) {
        let chunk;
        try { chunk = await reader.read(); } catch (e) {
          if (signal && signal.aborted) throw new Cancelled("Interrotto");
          throw new ConnLost("Connessione con l'agente persa");
        }
        if (chunk.done) break;
        buf += dec.decode(chunk.value, { stream: true });
        let i;
        while (!ended && (i = buf.indexOf("\n")) >= 0) {
          const ln = buf.slice(0, i);
          buf = buf.slice(i + 1);
          handleLine(ln);
        }
        if (ended) break;
      }
    } finally {
      try { reader.cancel(); } catch { /* già chiuso */ }
    }
    if (!ended) {
      if (signal && signal.aborted) throw new Cancelled("Interrotto");
      throw new ConnLost("L'agente ha chiuso la connessione");
    }
    return status;
  }

  async function request(fields) {
    const out = [];
    await stream(fields, (r) => out.push(r));
    return out;
  }

  const entryOf = (r) => ({ name: r[4], isDir: r[1] === "d", size: +r[2] || 0,
    mtime: r[3] ? +r[3] : null, isLink: r[1] === "l", linkTarget: r[1] === "l" ? r[5] || null : null });

  const agent = {
    async hello() {
      const info = {};
      for (const r of await request(["HELLO"])) if (r.length > 1) info[r[0]] = r[1];
      return info;
    },
    async listDir(path) {
      return (await request(["LIST", normpath(path)])).filter((r) => r[0] === "E").map(entryOf);
    },
    // null = non esiste; AgentError se non verificabile
    async stat(path) {
      const p = normpath(path);
      if (p === "/") return { name: "/", isDir: true, size: 0 };
      try {
        const recs = await request(["STAT", p]);
        const e = recs.find((r) => r[0] === "E");
        return e ? entryOf(e) : null;
      } catch (e) {
        if (e instanceof AgentError && (e.errno === 2 || e.errno === 20)) return null;
        if (e instanceof AgentError) throw new AgentError(e.errno, `Impossibile verificare ${p}: ${e.message}`);
        throw e;
      }
    },
    async readSmall(path, limit = 256 * 1024) {
      let r;
      try { r = await post(["READ", normpath(path), String(limit)]); } catch { return null; }
      const buf = new Uint8Array(await r.arrayBuffer());
      const nl = buf.indexOf(10);
      if (nl < 0) return null;
      const head = new TextDecoder().decode(buf.subarray(0, nl));
      if (!head.startsWith("OK")) return null;
      const n = +head.split("\t")[1];
      if (!(n >= 0) || buf.length < nl + 1 + n) return null;
      return buf.slice(nl + 1, nl + 1 + n);
    },
    async df() {
      return (await request(["DF"])).filter((r) => r[0] === "M" && r.length >= 5).map((r) =>
        ({ mount: r[1], fstype: r[2], total: +r[3], free: +r[4], from: r[5] || "" }));
    },
  };

  // esegue fn su ogni elemento con al massimo n richieste contemporanee
  async function pool(items, n, fn) {
    let i = 0;
    const workers = Array.from({ length: Math.min(n, items.length) }, async () => {
      while (i < items.length) { const k = i++; await fn(items[k], k); }
    });
    await Promise.all(workers);
  }

  // ================================================================ albero
  function mkNode(name, isDir, size = 0, mtime = null) {
    return { name, isDir, size, mtime, children: isDir ? new Map() : null,
      nfiles: isDir ? 0 : 1, ndirs: 0, err: null, excluded: false, aliasOf: null, isLink: false };
  }
  function toObj(n) {
    const flags = {};
    if (n.err) flags.e = n.err;
    if (n.excluded) flags.x = 1;
    if (n.aliasOf) flags.a = n.aliasOf;
    if (n.isLink) flags.l = 1;
    const has = Object.keys(flags).length > 0;
    if (n.isDir) {
      const kids = [];
      for (const c of n.children.values()) kids.push(toObj(c));
      return has ? [n.name, 1, n.mtime, kids, flags] : [n.name, 1, n.mtime, kids];
    }
    return has ? [n.name, 0, n.mtime, n.size, flags] : [n.name, 0, n.mtime, n.size];
  }
  function fromObj(o) {
    const make = (x) => {
      const n = mkNode(x[0], !!x[1], x[1] ? 0 : +x[3], x[2]);
      const f = x[4];
      if (f) { n.err = f.e || null; n.excluded = !!f.x; n.aliasOf = f.a || null; n.isLink = !!f.l; }
      return n;
    };
    const root = make(o);
    const stack = [[root, o]];
    while (stack.length) {
      const [node, x] = stack.pop();
      if (!node.isDir) continue;
      for (const co of x[3]) {
        const c = make(co);
        node.children.set(c.name, c);
        if (c.isDir) stack.push([c, co]);
      }
    }
    return root;
  }
  function sumChildren(n) {
    let size = 0, nfiles = 0, ndirs = 0;
    for (const c of n.children.values()) {
      if (c.aliasOf) continue;          // i duplicati (link/mount) non contano nei totali
      size += c.size;
      if (c.isDir) { nfiles += c.nfiles; ndirs += c.ndirs + 1; } else nfiles += 1;
    }
    n.size = size; n.nfiles = nfiles; n.ndirs = ndirs;
  }
  function recompute(node) {
    const order = [];
    const stack = [node];
    while (stack.length) {
      const n = stack.pop();
      if (!n.isDir) continue;
      order.push(n);
      for (const c of n.children.values()) if (c.isDir) stack.push(c);
    }
    for (let i = order.length - 1; i >= 0; i--) sumChildren(order[i]);
  }
  function cloneNode(n) {
    if (n.isDir) { const c = fromObj(toObj(n)); recompute(c); return c; }
    const c = mkNode(n.name, false, n.size, n.mtime);
    c.isLink = n.isLink; c.aliasOf = n.aliasOf;
    return c;
  }

  class Tree {
    constructor(root, scannedAt = null, meta = {}) { this.root = root || mkNode("/", true); this.scannedAt = scannedAt; this.meta = meta; }
    get(path) {
      path = normpath(path);
      let node = this.root;
      if (path === "/") return node;
      for (const part of path.slice(1).split("/")) {
        if (!node.isDir || !node.children.has(part)) return null;
        node = node.children.get(part);
      }
      return node;
    }
    chain(path) {
      path = normpath(path);
      const out = [this.root];
      if (path === "/") return out;
      let node = this.root;
      for (const part of path.slice(1).split("/")) {
        if (!node.isDir || !node.children.has(part)) return [];
        node = node.children.get(part);
        out.push(node);
      }
      return out;
    }
    refreshAncestors(path) {
      const nodes = this.chain(path);
      for (let i = nodes.length - 1; i >= 0; i--) if (nodes[i].isDir) sumChildren(nodes[i]);
    }
    remove(path) {
      path = normpath(path);
      if (path === "/") return false;
      const pp = dirname(path), name = basename(path);
      const parent = this.get(pp);
      if (!parent || !parent.isDir || !parent.children.has(name)) return false;
      parent.children.delete(name);
      this.refreshAncestors(pp);
      return true;
    }
    put(path, node) {
      path = normpath(path);
      if (path === "/") { recompute(node); node.name = "/"; this.root = node; return true; }
      const pp = dirname(path);
      const parent = this.get(pp);
      if (!parent || !parent.isDir) return false;
      node.name = basename(path);
      if (node.isDir) recompute(node);
      parent.children.set(node.name, node);
      this.refreshAncestors(pp);
      return true;
    }
    move(src, dst) {
      const node = this.get(src);
      if (!node || !this.remove(src)) return false;
      return this.put(dst, node);
    }
  }

  // ================================================================ impostazioni
  const BUILTIN_EXCLUDE = ["/dev", "/proc", "/mnt/sandbox", "/mnt/proc", "/mnt/shadowmnt"];
  const DEFAULT_SETTINGS = {
    exclude: [],
    aliases: { "/data": "/user/data" },
    residue_roots: [
      "/data/homebrew", "/data/etaHEN/games", "/data/pkg", "/data/ps5upload",
      "/user/data/homebrew", "/user/data/etaHEN/games", "/user/data/pkg", "/user/data/ps5upload",
      "/mnt/usb*/homebrew", "/mnt/usb*/etaHEN/games", "/mnt/ext*/homebrew", "/mnt/ext*/etaHEN/games",
    ],
  };
  const LS_SETTINGS = "ps5space.settings";
  const LS_ACTIONS = "ps5space.actions";
  function loadSettings() {
    const s = JSON.parse(JSON.stringify(DEFAULT_SETTINGS));
    try {
      const saved = JSON.parse(localStorage.getItem(LS_SETTINGS) || "{}");
      if (Array.isArray(saved.exclude)) s.exclude = saved.exclude;
      if (Array.isArray(saved.residue_roots)) s.residue_roots = saved.residue_roots;
    } catch { /* impostazioni predefinite */ }
    return s;
  }
  const settings = loadSettings();
  function logAction(entry) {
    try {
      const list = JSON.parse(localStorage.getItem(LS_ACTIONS) || "[]");
      list.push({ ...entry, ts: new Date().toISOString() });
      localStorage.setItem(LS_ACTIONS, JSON.stringify(list.slice(-300)));
    } catch { /* registro facoltativo */ }
  }

  function makeExcluder(patterns) {
    const plain = [], globs = [];
    for (let p of patterns || []) {
      p = String(p).trim();
      if (!p) continue;
      if (isGlob(p)) globs.push(globRe(normpath(p)));
      else plain.push(normpath(p));
    }
    const fn = (path) => plain.some((p) => path === p || path.startsWith(p.replace(/\/+$/, "") + "/"))
      || globs.some((g) => g.test(path));
    fn.plain = plain;
    return fn;
  }

  // ================================================================ PS5: giochi
  const GAME_ID_RE = /^(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS|LAPY|FAKE)\d{5}/i;
  const TITLE_ID_RE = /(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS)[_-]?(\d{5})/ig;
  const MIRROR_RE = /^\/system_ex\/app\/(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS|LAPY|FAKE)\d{5}/i;
  const APP_DB = "/system_data/priv/mms/app.db";
  const BUILTIN_ALIASES = { "/data": "/user/data", "/original_user": "/user", "/original_system_data": "/system_data" };

  function parseParamJson(bytes) {
    let obj;
    try { obj = JSON.parse(new TextDecoder().decode(bytes)); } catch { return null; }
    if (!obj || typeof obj !== "object") return null;
    const loc = obj.localizedParameters;
    if (loc && typeof loc === "object") {
      for (const lang of ["it-IT", loc.defaultLanguage, "en-US", "en-GB"]) {
        if (lang && loc[lang] && loc[lang].titleName) return String(loc[lang].titleName).trim();
      }
      for (const v of Object.values(loc)) if (v && typeof v === "object" && v.titleName) return String(v.titleName).trim();
    }
    return obj.titleName ? String(obj.titleName).trim() : null;
  }
  function parseParamSfo(bytes) {
    try {
      if (bytes.length < 20 || bytes[0] !== 0 || bytes[1] !== 0x50 || bytes[2] !== 0x53 || bytes[3] !== 0x46) return null;
      const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      const keyOff = dv.getUint32(8, true), dataOff = dv.getUint32(12, true), count = dv.getUint32(16, true);
      for (let i = 0; i < count; i++) {
        const b = 20 + i * 16;
        const kOff = dv.getUint16(b, true), len = dv.getUint32(b + 4, true), dOff = dv.getUint32(b + 12, true);
        const ks = keyOff + kOff;
        const ke = bytes.indexOf(0, ks);
        const key = new TextDecoder().decode(bytes.subarray(ks, ke));
        if (key === "TITLE") {
          const raw = bytes.subarray(dataOff + dOff, dataOff + dOff + len);
          const z = raw.indexOf(0);
          const t = new TextDecoder().decode(z >= 0 ? raw.subarray(0, z) : raw).trim();
          return t || null;
        }
      }
    } catch { return null; }
    return null;
  }
  // ---------------------------------------------------------------- app.db (SQLite, sola lettura)
  // Lettore minimo del formato SQLite 3 per ricavare titleId → titleName dal
  // database delle app della console (come ps5info.parse_app_db sul PC).
  function sqliteTitles(bytes) {
    const out = {};
    if (bytes.length < 100 || new TextDecoder().decode(bytes.subarray(0, 15)) !== "SQLite format 3") return out;
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let pageSize = dv.getUint16(16);
    if (pageSize === 1) pageSize = 65536;
    const usable = pageSize - bytes[20];
    const td = new TextDecoder("utf-8");
    const varint = (off) => {
      let v = 0;
      for (let i = 0; i < 9; i++) {
        const b = bytes[off + i];
        if (i === 8) return [v * 256 + b, off + 9];
        v = v * 128 + (b & 0x7f);
        if (!(b & 0x80)) return [v, off + i + 1];
      }
      return [v, off + 9];
    };
    const pageOff = (n) => (n - 1) * pageSize;
    // payload completo di una cella (con eventuali pagine di overflow)
    const payload = (start, size) => {
      const maxLocal = usable - 35;
      if (size <= maxLocal) return bytes.subarray(start, start + size);
      const minLocal = Math.floor(((usable - 12) * 32) / 255) - 23;
      let local = minLocal + ((size - minLocal) % (usable - 4));
      if (local > maxLocal) local = minLocal;
      const parts = [bytes.subarray(start, start + local)];
      let got = local;
      let ov = dv.getUint32(start + local);
      for (let guard = 0; ov && got < size && guard < 100000; guard++) {
        const o = pageOff(ov);
        const take = Math.min(usable - 4, size - got);
        parts.push(bytes.subarray(o + 4, o + 4 + take));
        got += take;
        ov = dv.getUint32(o);
      }
      const all = new Uint8Array(got);
      let k = 0;
      for (const part of parts) { all.set(part, k); k += part.length; }
      return all;
    };
    const record = (rec) => {
      const rdv = new DataView(rec.buffer, rec.byteOffset, rec.byteLength);
      const vi = (off) => {
        let v = 0;
        for (let i = 0; i < 9; i++) {
          const b = rec[off + i];
          if (i === 8) return [v * 256 + b, off + 9];
          v = v * 128 + (b & 0x7f);
          if (!(b & 0x80)) return [v, off + i + 1];
        }
        return [v, off + 9];
      };
      let [hlen, off] = vi(0);
      const types = [];
      while (off < hlen) { const [t, o] = vi(off); types.push(t); off = o; }
      let d = hlen;
      return types.map((t) => {
        if (t === 0) return null;
        if (t >= 1 && t <= 6) {
          const n = [0, 1, 2, 3, 4, 6, 8][t];
          let v = 0;
          for (let i = 0; i < n; i++) v = v * 256 + rec[d + i];
          d += n;
          return v;
        }
        if (t === 7) { const v = rdv.getFloat64(d); d += 8; return v; }
        if (t === 8) return 0;
        if (t === 9) return 1;
        const n = t >= 12 ? Math.floor((t - (t % 2 ? 13 : 12)) / 2) : 0;
        const raw = rec.subarray(d, d + n);
        d += n;
        return t % 2 ? td.decode(raw) : raw;
      });
    };
    // tutte le righe di una tabella (b-tree a partire da root)
    const rows = (root, cb) => {
      const stack = [root];
      for (let guard = 0; stack.length && guard < 200000; guard++) {
        const pg = stack.pop();
        const base = pageOff(pg);
        const hdr = base + (pg === 1 ? 100 : 0);
        const type = bytes[hdr];
        const n = dv.getUint16(hdr + 3);
        if (type === 0x05) {
          stack.push(dv.getUint32(hdr + 8));
          for (let i = 0; i < n; i++) stack.push(dv.getUint32(base + dv.getUint16(hdr + 12 + i * 2)));
        } else if (type === 0x0d) {
          for (let i = 0; i < n; i++) {
            let off = base + dv.getUint16(hdr + 8 + i * 2);
            let size;
            [size, off] = varint(off);
            [, off] = varint(off);            // rowid
            cb(record(payload(off, size)));
          }
        }
      }
    };
    const columns = (sql) => {
      const a = sql.indexOf("("), b = sql.lastIndexOf(")");
      if (a < 0 || b < a) return [];
      const cols = [];
      let depth = 0, cur = "";
      for (const ch of sql.slice(a + 1, b)) {
        if (ch === "(") depth++;
        if (ch === ")") depth--;
        if (ch === "," && depth === 0) { cols.push(cur); cur = ""; } else cur += ch;
      }
      cols.push(cur);
      return cols.map((c) => c.trim().split(/\s+/)[0].replace(/^["'`[]|["'`\]]$/g, "").toLowerCase());
    };
    const tables = [];
    rows(1, (r) => { if (r[0] === "table" && typeof r[3] === "number" && typeof r[4] === "string") tables.push([r[3], columns(r[4])]); });
    for (const [root, cols] of tables) {
      const idc = cols.findIndex((c) => c === "titleid" || c === "title_id");
      const nmc = cols.findIndex((c) => c === "titlename" || c === "title_name");
      if (idc < 0 || nmc < 0 || /constraint|primary|unique|foreign|check/.test(cols[0])) continue;
      rows(root, (r) => {
        const tid = r[idc], name = r[nmc];
        if (typeof tid === "string" && typeof name === "string" && name.trim() && GAME_ID_RE.test(tid)) {
          const k = tid.toUpperCase().slice(0, 9);
          if (!(k in out)) out[k] = name.trim();
        }
      });
    }
    return out;
  }

  function linkPaths(bytes) {
    if (!bytes) return [];
    return new TextDecoder().decode(bytes).split(/\r?\n/).map((l) => l.trim()).filter((l) => l.startsWith("/")).map(normpath);
  }
  function storageRoots(tree) {
    const out = [];
    if (tree.get("/user")) out.push("/user");
    const mnt = tree.get("/mnt");
    if (mnt && mnt.isDir) {
      for (const name of [...mnt.children.keys()].sort()) {
        const n = mnt.children.get(name);
        if (n.isDir && !n.excluded && !n.aliasOf && /^(ext|usb)\d+$/.test(name)) out.push("/mnt/" + name);
      }
    }
    return out;
  }
  function mountSourcesOf(meta) {
    const out = {};
    for (const [tid, m] of Object.entries(meta.mounts || {})) {
      if (m.source && !m.source.startsWith("/mnt/shadowmnt")) out[m.source] = tid;
      for (const img of m.images || []) out[img] = tid;
    }
    return out;
  }
  function diskInfo(path, mounts) {
    const p = normpath(path);
    let best = null;
    for (const m of mounts) {
      const mp = m.mount.replace(/\/+$/, "") || "/";
      if ((p === mp || p.startsWith(mp + "/") || mp === "/") && m.total > 0) {
        if (!best || mp.length > (best.mount.replace(/\/+$/, "") || "/").length) best = m;
      }
    }
    if (!best) return null;
    return { total: best.total, free: best.free, used: Math.max(0, best.total - best.free), mount: best.mount, fstype: best.fstype };
  }

  // nomi dei giochi, collegamenti ShadowMount e spazio dei dischi
  async function collect(tree) {
    const meta = { games: {}, mounts: {}, disks: {} };
    const app = tree.get("/user/app");
    const ids = app && app.isDir ? [...app.children.keys()].filter((n) => GAME_ID_RE.test(n)) : [];
    const appmeta = tree.get("/user/appmeta");
    const metaIds = appmeta && appmeta.isDir ? [...appmeta.children.keys()] : [];
    const all = [...new Set([...ids, ...metaIds.filter((m) => GAME_ID_RE.test(m))])].sort().slice(0, 400);
    await pool(all, 6, async (tid) => {
      let name = null;
      const node = tree.get(`/user/appmeta/${tid}`);
      const files = node && node.isDir ? node.children : new Map();
      if (files.has("param.json")) name = parseParamJson(await agent.readSmall(`/user/appmeta/${tid}/param.json`) || new Uint8Array());
      if (!name && files.has("param.sfo")) name = parseParamSfo(await agent.readSmall(`/user/appmeta/${tid}/param.sfo`) || new Uint8Array());
      if (!name) {
        const sce = tree.get(`/user/app/${tid}/sce_sys`);
        if (sce && sce.isDir && sce.children.has("param.json")) {
          name = parseParamJson(await agent.readSmall(`/user/app/${tid}/sce_sys/param.json`) || new Uint8Array());
        }
      }
      if (name) meta.games[tid.toUpperCase()] = name;
    });
    // nomi mancanti (giochi PS4, memorie estese, USB): database delle app
    const extIds = [];
    const mnt = tree.get("/mnt");
    if (mnt && mnt.isDir) {
      for (const disk of mnt.children.keys()) {
        const n = tree.get(`/mnt/${disk}/user/app`);
        if (n && n.isDir) extIds.push(...[...n.children.keys()].filter((x) => GAME_ID_RE.test(x)));
      }
    }
    const missing = [...new Set([...ids, ...extIds, ...metaIds].filter((t) => GAME_ID_RE.test(t)).map((t) => t.toUpperCase()))]
      .filter((t) => !meta.games[t]);
    if (missing.length) {
      const db = tree.get(APP_DB);
      if (db && !db.isDir && db.size && db.size <= 64 * 1024 * 1024) {
        try {
          const data = await agent.readSmall(APP_DB, db.size + 1);
          if (data && data.length <= db.size) {
            const names = sqliteTitles(data);
            for (const t of missing) if (names[t]) meta.games[t] = names[t];
          }
        } catch (e) { console.warn("app.db non leggibile", e); }
      }
    }
    await pool(ids, 6, async (tid) => {
      const node = tree.get(`/user/app/${tid}`);
      if (!node || !node.isDir) return;
      const entry = {};
      if (node.children.has("mount.lnk")) {
        const src = linkPaths(await agent.readSmall(`/user/app/${tid}/mount.lnk`, 8192));
        if (src.length) entry.source = src[0];
      }
      if (node.children.has("mount_img.lnk")) {
        const imgs = linkPaths(await agent.readSmall(`/user/app/${tid}/mount_img.lnk`, 8192));
        if (imgs.length) entry.images = imgs;
      }
      if (Object.keys(entry).length) meta.mounts[tid.toUpperCase()] = entry;
    });
    try {
      const mounts = await agent.df();
      for (const p of storageRoots(tree)) {
        const di = diskInfo(p, mounts);
        if (di) meta.disks[p] = di;
      }
    } catch { /* spazio libero facoltativo */ }
    return meta;
  }

  // collegamenti ShadowMount letti dal vivo (prima di ogni azione)
  async function liveMounts() {
    const mounts = {};
    const games = (await agent.listDir("/user/app")).filter((e) => e.isDir && GAME_ID_RE.test(e.name)).slice(0, 400);
    await pool(games, 6, async (e) => {
      let names;
      try { names = new Set((await agent.listDir(`/user/app/${e.name}`)).map((x) => x.name)); } catch (err) {
        if (err instanceof ConnLost) throw err;
        return;
      }
      const entry = {};
      if (names.has("mount.lnk")) {
        const src = linkPaths(await agent.readSmall(`/user/app/${e.name}/mount.lnk`, 8192));
        if (src.length) entry.source = src[0];
      }
      if (names.has("mount_img.lnk")) {
        const imgs = linkPaths(await agent.readSmall(`/user/app/${e.name}/mount_img.lnk`, 8192));
        if (imgs.length) entry.images = imgs;
      }
      if (Object.keys(entry).length) mounts[e.name.toUpperCase()] = entry;
    });
    return mounts;
  }

  // ================================================================ scansione
  const resolveLink = (parent, target) => (!target ? null : target.startsWith("/") ? normpath(target) : normpath(join(parent, target)));

  // Costruisce l'albero dalle righe di SCAN (scanner.py, _agent_scan).
  async function scanTree(rootPath, opts) {
    const { excluded, aliases, signal, onProgress, onError } = opts;
    const root = mkNode(rootPath === "/" ? "/" : basename(rootPath), true);
    const dirs = new Map([[rootPath, root]]);
    let n = 0;
    await stream(["SCAN", rootPath, ...excluded.plain], (r) => {
      const kind = r[0];
      if (kind === "n") return;
      const path = "dlsax".includes(kind) ? r[2] : r[3];
      if (kind === "x") {
        const node = dirs.get(path);
        if (node) { node.err = `non leggibile (errore ${r[1]})`; onError && onError(path, node.err); }
        return;
      }
      if (path === rootPath) return;
      const pp = dirname(path), nm = basename(path);
      const parent = dirs.get(pp);
      if (!parent) return;          // dentro una cartella saltata (mount, esclusa…)
      n++;
      let node;
      if (kind === "f") {
        node = mkNode(nm, false, +r[1], +r[2] || null);
        onProgress && onProgress("f", node.size, path, n);
      } else {
        node = mkNode(nm, "dsa".includes(kind), 0, +r[1] || null);
        if (kind === "l") { node.isLink = true; node.isDir = false; node.children = null; node.nfiles = 1;
          node.aliasOf = resolveLink(pp, r[3] || "") || "?"; }
        else if (kind === "s") node.excluded = true;
        else if (kind === "a") node.aliasOf = r[3];
        else if (aliases[path] && path !== rootPath) node.aliasOf = aliases[path];
        else if (MIRROR_RE.test(path)) node.aliasOf = "(mount)";
        else if (excluded(path)) node.excluded = true;
        else { dirs.set(path, node); onProgress && onProgress("d", 0, path, n); }
      }
      parent.children.set(nm, node);
    }, signal);
    return root;
  }

  const nodeSig = (node) => JSON.stringify([...(node.children || new Map()).entries()]
    .map(([k, c]) => [k, c.isDir, c.isDir ? 0 : c.size]).sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0)));

  // cartelle viste due volte (link/mount): scanner.py, _detect_aliases_tree
  function detectAliases(root, candidates, found) {
    const get = (path) => {
      let node = root;
      for (const part of path.split("/").filter(Boolean)) {
        if (!node.children || !node.children.has(part)) return null;
        node = node.children.get(part);
      }
      return node;
    };
    const mark = (path, target) => {
      const node = get(path);
      if (node && !node.aliasOf) { node.aliasOf = target; node.children = new Map(); found[path] = target; }
    };
    for (const [alias, target] of Object.entries({ ...BUILTIN_ALIASES, ...candidates })) {
      const a = get(alias), b = get(target);
      if (!a || !b || a.aliasOf || !a.isDir || !b.isDir) continue;
      if (a.children.size && nodeSig(a) === nodeSig(b)) mark(alias, target);
    }
    const groups = new Map();
    for (const [nm, c] of root.children) {
      if (c.isDir && !c.aliasOf && !c.excluded && c.children.size >= 2) {
        const sig = nodeSig(c);
        if (!groups.has(sig)) groups.set(sig, []);
        groups.get(sig).push("/" + nm);
      }
    }
    for (const paths of groups.values()) {
      if (paths.length < 2) continue;
      const first = get(paths[0]);
      const subs = [...first.children.entries()].filter(([, c]) => c.isDir).map(([k]) => k).slice(0, 8);
      const deep = (p) => { const nd = get(p); return JSON.stringify(subs.map((k) => (nd && nd.children.has(k) ? nodeSig(nd.children.get(k)) : null))); };
      const ref = deep(paths[0]);
      const same = paths.filter((p) => deep(p) === ref);
      if (same.length < 2) continue;
      same.sort((x, y) => {
        const kx = [/^\/(original|orig|old|backup)_/.test(x) ? 1 : 0, x.length, x];
        const ky = [/^\/(original|orig|old|backup)_/.test(y) ? 1 : 0, y.length, y];
        for (let i = 0; i < 3; i++) if (kx[i] !== ky[i]) return kx[i] < ky[i] ? -1 : 1;
        return 0;
      });
      for (const other of same.slice(1)) mark(other, same[0]);
    }
  }

  function countErrors(node) {
    let n = 0;
    const stack = [node];
    while (stack.length) {
      const x = stack.pop();
      if (x.err) n++;
      if (x.isDir) for (const c of x.children.values()) if (c.isDir) stack.push(c);
    }
    return n;
  }

  // ================================================================ residui
  function titleIds(name) {
    const out = new Set();
    for (const m of name.matchAll(TITLE_ID_RE)) out.add((m[1] + m[2]).toUpperCase());
    return out;
  }
  function expand(tree, pattern) {
    const parts = normpath(pattern).split("/").filter(Boolean);
    let current = [["/", tree.root]];
    for (const part of parts) {
      const nxt = [];
      for (const [p, node] of current) {
        if (!node.isDir) continue;
        if (isGlob(part)) {
          const re = globRe(part);
          for (const [name, child] of node.children) if (child.isDir && re.test(name)) nxt.push([join(p, name), child]);
        } else {
          const child = node.children.get(part);
          if (child && child.isDir) nxt.push([join(p, part), child]);
        }
      }
      current = nxt;
    }
    return current.filter(([, n]) => !n.aliasOf).map(([p]) => p);
  }
  function installedGames(tree) {
    const out = {};
    for (const appDir of ["/user/app", ...expand(tree, "/mnt/ext*/user/app")]) {
      const node = tree.get(appDir);
      if (!node || !node.isDir) continue;
      for (const [name, child] of node.children) {
        for (const tid of titleIds(name)) (out[tid] = out[tid] || []).push({ path: join(appDir, name), size: child.size, is_dir: child.isDir });
      }
    }
    return out;
  }
  const INSTALLER_EXT = [".ava-part", ".part", ".tmp", ".pkg", ".zip", ".rar", ".7z", ".download", ".crdownload", ".partial"];
  const IMAGE_EXT = [".ffpkg", ".exfat", ".ffpfs", ".ffpfsc", ".img", ".iso", ".ufs"];
  const SAFE_TEST_HINT = "Test sicuro prima di cancellare: rinomina l'elemento (es. aggiungi _OLD), " +
    "riavvia la PS5 e avvia il gioco. Se parte normalmente, la copia non serve e puoi eliminarla.";
  const RES_TEXT = {
    mounted_sure: ["Gioco montato da ShadowMount: è in uso, NON è un residuo",
      "ShadowMount esegue il gioco da qui (lo indica /user/app/{tid}/mount.lnk). Se lo cancelli il gioco smette di funzionare."],
    mounted: ["Probabile gioco montato da qui: NON è un residuo",
      "La copia in /user/app è molto più piccola di questa: probabilmente il gioco viene eseguito da qui (ShadowMount/etaHEN). Non cancellare."],
    installer: ["Possibile residuo di installazione: il gioco è già installato",
      "File di installazione/download con lo stesso title ID di un gioco già installato in /user/app."],
    image: ["Immagine del gioco non montata: possibile doppione",
      "Il gioco risulta installato normalmente in /user/app, quindi questa immagine potrebbe non servire più. Se usi ShadowMount, controlla prima che il gioco non giri da qui."],
    duplicate: ["Possibile doppione: il gioco è già installato",
      "Lo stesso title ID è installato in /user/app con dimensione paragonabile: questa copia potrebbe non servire più."],
  };
  function finding(path, node, tids, installed, names, kind) {
    const inst = tids.flatMap((t) => installed[t] || []);
    const [title, detail] = RES_TEXT[kind];
    const safe = kind !== "mounted" && kind !== "mounted_sure";
    return {
      path, name: node.name, is_dir: node.isDir, size: node.size, title_ids: tids,
      game: tids.map((t) => names[t]).find(Boolean) || null, installed: inst,
      kind: kind === "mounted_sure" ? "mounted" : kind, certain: kind === "mounted_sure", reclaimable: safe,
      title, detail: detail.replace("{tid}", tids[0] || "?"), hint: safe ? SAFE_TEST_HINT : "",
    };
  }
  function classify(path, node, tids, installed, names) {
    const inst = tids.flatMap((t) => installed[t] || []);
    const instSize = inst.reduce((a, i) => Math.max(a, i.size), 0);
    const lname = node.name.toLowerCase();
    let kind;
    if (!node.isDir && INSTALLER_EXT.some((e) => lname.endsWith(e))) kind = "installer";
    else if (node.size > 0 && instSize < node.size * 0.25) kind = "mounted";
    else if (!node.isDir && IMAGE_EXT.some((e) => lname.endsWith(e))) kind = "image";
    else kind = "duplicate";
    return finding(path, node, tids, installed, names, kind);
  }
  function sourceMatch(path, sources) {
    for (const [src, tid] of Object.entries(sources)) {
      if (path === src || src.startsWith(path + "/") || path.startsWith(src + "/")) return tid;
    }
    return null;
  }
  function findResidues(tree, roots, sources, names) {
    if (!tree) return [];
    const installed = installedGames(tree);
    if (!Object.keys(installed).length && !Object.keys(sources).length) return [];
    const findings = [], seen = new Set(), rootPaths = [];
    for (const pat of roots) {
      for (const p of expand(tree, pat)) {
        if (!rootPaths.includes(p) && !rootPaths.some((r) => p.startsWith(r + "/"))) rootPaths.push(p);
      }
    }
    const srcKeys = Object.keys(sources);
    for (const rp of rootPaths) {
      const rnode = tree.get(rp);
      if (!rnode || !rnode.isDir) continue;
      const stack = [[rp, rnode]];
      while (stack.length) {
        const [p, node] = stack.pop();
        for (const [name, child] of node.children) {
          const cp = join(p, name);
          if (seen.has(cp) || child.aliasOf) continue;
          const srcTid = sourceMatch(cp, sources);
          const tids = [...titleIds(name)].filter((t) => installed[t]).sort();
          if (srcTid && (cp in sources || srcKeys.some((s) => cp.startsWith(s + "/")))) {
            seen.add(cp);
            findings.push(finding(cp, child, [srcTid], installed, names, "mounted_sure"));
          } else if (tids.length && !(child.isDir && srcTid)) {
            seen.add(cp);
            findings.push(classify(cp, child, tids, installed, names));
          } else if (child.isDir) stack.push([cp, child]);
        }
      }
    }
    findings.sort((a, b) => ((a.kind === "mounted") - (b.kind === "mounted")) || (b.size - a.size));
    return findings;
  }

  // ================================================================ protezioni (ops.py)
  const BLOCKED_TREES = [
    "/system", "/system_ex", "/system_data", "/system_tmp", "/dev", "/proc",
    "/preinst", "/preinst2", "/update", "/usr", "/eap_vsh", "/eap_user",
    "/adm", "/host", "/hostapp", "/mnt/sandbox", "/mnt/proc", "/mnt/shadowmnt",
    "/user/system", "/user/home", "/user/license", "/user/settings",
    "/original_system_data", "/system_data_ro",
  ];
  const WARN_RULES = [
    [/^(?:\/mnt\/ext\d+)?\/user\/app\/[^/]+/,
      "Cartella di un gioco/app installato. Cancellarla a mano non lo disinstalla dal sistema: " +
      "l'icona resterà e il gioco risulterà danneggiato. Se possibile disinstalla dalla console (o da ShadowMount)."],
    [/^(?:\/mnt\/ext\d+)?\/user\/(patch|addcont|appmeta|av_contents)(\/|$)/, "Dati di sistema dei giochi installati (patch, DLC, metadati)."],
    [/^\/(?:user\/)?data\/(etaHEN|OnionHEN|onionHEN|shadowmount|kstuff)(?:$|\/(?!games(?:\/|$)))/, "Configurazione di un payload (etaHEN / onionHEN / ShadowMount / kstuff)."],
    [/^\/user\/(savedata|savedata_prospero)(\/|$)/, "Salvataggi di gioco."],
  ];
  function protection(path, sources) {
    path = normpath(path);
    const m = path.match(/^\/(?:original|orig)_user(\/.*)?$/);
    if (m) path = "/user" + (m[1] || "");
    if (path === "/") return { level: "blocked", reason: "La radice del filesystem non può essere modificata." };
    if ((path.match(/\//g) || []).length === 1) return { level: "blocked", reason: "Le cartelle principali del sistema non possono essere modificate." };
    if (/^\/mnt\/[^/]+$/.test(path) || /^\/user\/[^/]+$/.test(path) || /^\/mnt\/ext\d+\/user(\/[^/]+)?$/.test(path)) {
      return { level: "blocked", reason: "Disco o cartella principale di sistema: non modificabile." };
    }
    for (const b of BLOCKED_TREES) {
      if (path === b || path.startsWith(b + "/")) {
        return { level: "blocked", reason: `Percorso di sistema protetto (${b}). Modificarlo può rendere la console inutilizzabile.` };
      }
    }
    for (const [src, tid] of Object.entries(sources || {})) {
      if (path === src || path.startsWith(src + "/")) {
        return { level: "warn", reason: `È il gioco ${tid} montato da ShadowMount ed è IN USO: modificarlo o cancellarlo rompe il gioco.` };
      }
      if (src.startsWith(path + "/")) {
        return { level: "warn", reason: `Contiene giochi montati da ShadowMount (es. ${tid}): cancellarla li rende inutilizzabili.` };
      }
    }
    for (const [rx, reason] of WARN_RULES) if (rx.test(path)) return { level: "warn", reason };
    return { level: "ok", reason: "" };
  }
  function validName(name) {
    if (!name || !name.trim() || name === "." || name === "..") return "Nome vuoto o non valido.";
    if (/[/\x00\r\n]/.test(name)) return "Il nome non può contenere '/' o caratteri di controllo.";
    if (name !== name.trim()) return "Il nome non può iniziare o finire con uno spazio.";
    if (new TextEncoder().encode(name).length > 255) return "Nome troppo lungo (max 255 byte).";
    return null;
  }
  const diskOf = (p) => { const m = p.match(/^\/mnt\/(ext\d+|usb\d+)/); return m ? m[1] : "internal"; };
  function hsize(n) {
    let v = n;
    for (const u of ["B", "KB", "MB", "GB", "TB"]) {
      if (v < 1024 || u === "TB") return u === "B" ? `${Math.trunc(v)} B` : `${v.toFixed(1)} ${u}`;
      v /= 1024;
    }
    return String(n);
  }
  const storageLabel = (p) => {
    const m = p.match(/^\/mnt\/(ext|usb)(\d+)/);
    return m ? (m[1] === "ext" ? "Memoria estesa " : "USB ") + m[1] + m[2] : "SSD interno";
  };
  const uid = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

  // ================================================================ sessione
  const profile = { name: "La tua PS5", host: HOST, port: AGENT_PORT };
  const S = {
    tree: null, fromCache: false, seq: 0, residues: [], journal: [],
    scan: null, scanAbort: null, plans: new Map(), jobs: new Map(), busy: false, saveTimer: null,
  };
  const meta = () => (S.tree ? S.tree.meta : {});

  function resolve(path) {
    path = normpath(path);
    if (!S.tree) return path;
    for (let k = 0; k < 8; k++) {
      let node = S.tree.root, cur = "/", redirected = false;
      for (const part of path.split("/").filter(Boolean)) {
        if (!node.isDir || !node.children.has(part)) return path;
        node = node.children.get(part);
        cur = join(cur, part);
        if (node.aliasOf && node.aliasOf.startsWith("/") && node.aliasOf !== cur) {
          path = normpath(node.aliasOf + path.slice(cur.length));
          redirected = true;
          break;
        }
      }
      if (!redirected) return path;
    }
    return path;
  }
  function mountSources() {
    const out = {};
    for (const [k, v] of Object.entries(mountSourcesOf(meta()))) out[resolve(k)] = v;
    return out;
  }
  const gameNames = () => ({ ...(meta().games || {}) });
  function residueRoots() {
    const roots = [...DEFAULT_SETTINGS.residue_roots];
    for (const r of settings.residue_roots || []) if (!roots.includes(r)) roots.push(r);
    return roots;
  }
  function computeResidues() {
    if (!S.tree) { S.residues = []; return; }
    try {
      S.residues = findResidues(S.tree, residueRoots(), mountSources(), gameNames());
      if (S.tree.meta.partial) {
        for (const r of S.residues) {
          if (r.reclaimable) {
            r.reclaimable = false;
            r.detail += " (Scansione incompleta: verifica con una nuova scansione prima di intervenire.)";
          }
        }
      }
    } catch (e) { console.error(e); S.residues = []; }
  }

  function journal(kind, ...args) { if (S.scan && S.scan.state === "running") S.journal.push([now(), kind, args]); }
  function applyRemove(path) { if (S.tree) S.tree.remove(path); journal("remove", path); S.seq++; }
  function applyMove(src, dst) { if (S.tree) S.tree.move(src, dst); journal("move", src, dst); S.seq++; }
  function applyLiveSubtree(path, node) { if (S.tree) S.tree.put(path, cloneNode(node)); journal("put", path, cloneNode(node)); S.seq++; }
  function afterMutation() { computeResidues(); S.seq++; scheduleSave(); }

  // ---------------------------------------------------------------- cache (IndexedDB)
  function idb() {
    return new Promise((ok, ko) => {
      // Alcuni browser non rispondono mai se l'archivio non è disponibile.
      setTimeout(() => ko(new Error("IndexedDB non risponde")), 4000);
      const rq = indexedDB.open("ps5space", 1);
      rq.onupgradeneeded = () => rq.result.createObjectStore("trees");
      rq.onsuccess = () => ok(rq.result);
      rq.onerror = () => ko(rq.error);
    });
  }
  async function cacheLoad() {
    try {
      const db = await idb();
      const obj = await new Promise((ok, ko) => {
        const rq = db.transaction("trees").objectStore("trees").get(HOST);
        rq.onsuccess = () => ok(rq.result);
        rq.onerror = () => ko(rq.error);
      });
      db.close();
      if (!obj || obj.version !== CACHE_VERSION) return null;
      const root = fromObj(obj.root);
      recompute(root);
      return new Tree(root, obj.scanned_at, obj.meta || {});
    } catch { return null; }
  }
  async function saveNow() {
    const t = S.tree;
    if (!t) return;
    try {
      const db = await idb();
      await new Promise((ok, ko) => {
        const tx = db.transaction("trees", "readwrite");
        tx.objectStore("trees").put({ version: CACHE_VERSION, scanned_at: t.scannedAt, meta: t.meta, root: toObj(t.root) }, HOST);
        tx.oncomplete = ok;
        tx.onerror = () => ko(tx.error);
      });
      db.close();
    } catch { /* cache facoltativa */ }
  }
  function scheduleSave() { clearTimeout(S.saveTimer); S.saveTimer = setTimeout(saveNow, 1500); }

  // ---------------------------------------------------------------- scansione completa
  function newScanState() {
    return { state: "running", phase: "scansione (agente sulla PS5)", files: 0, dirs: 0, bytes: 0, errors: 0,
      recent_errors: [], current: "", started_at: now(), finished_at: null, fatal: null, workers: 1, listing_mode: "agente" };
  }
  function startScan() {
    if (S.scan && S.scan.state === "running") return false;
    S.journal = [];
    const sc = newScanState();
    const ctrl = newCtrl();
    S.scan = sc; S.scanAbort = ctrl;
    (async () => {
      const found = {};
      try {
        const excluded = makeExcluder([...BUILTIN_EXCLUDE, ...(settings.exclude || [])]);
        const root = await scanTree("/", {
          excluded, aliases: {}, signal: ctrl.signal,
          onProgress: (k, size, path, n) => {
            if (k === "f") { sc.files++; sc.bytes += size; } else { sc.dirs++; if (n % 200 === 0) sc.current = path; }
          },
          onError: (path, msg) => { sc.errors++; if (sc.recent_errors.length < 500) sc.recent_errors.push({ path, error: msg }); },
        });
        if (ctrl.signal.aborted) { sc.state = "cancelled"; return; }
        detectAliases(root, settings.aliases || {}, found);
        recompute(root);
        const tree = new Tree(root);
        sc.phase = "giochi e dischi";
        let extra = {};
        try { extra = await collect(tree); } catch (e) { console.warn(e); extra = {}; }
        sc.finished_at = now();
        tree.scannedAt = sc.finished_at;
        tree.meta = { host: HOST, port: AGENT_PORT, listing_mode: "agente", workers: 1, features: ["AGENT"],
          duration: Math.round((sc.finished_at - sc.started_at) * 10) / 10, errors: sc.errors,
          aliases: found, partial: false, ...extra };
        // modifiche fatte mentre la scansione era in corso
        for (const [ts, kind, args] of S.journal) {
          if (ts < sc.started_at) continue;
          if (kind === "remove") tree.remove(args[0]);
          else if (kind === "move") { if (tree.get(args[0]) && !tree.get(args[1])) tree.move(args[0], args[1]); }
          else if (kind === "put") tree.put(args[0], cloneNode(args[1]));
        }
        S.journal = [];
        S.tree = tree;
        S.fromCache = false;
        sc.state = "done";
        S.seq++;
        computeResidues();
        saveNow();
      } catch (e) {
        if (e instanceof Cancelled || ctrl.signal.aborted) { sc.state = "cancelled"; return; }
        sc.fatal = e instanceof AgentError ? `Scansione tramite agente non riuscita: ${e.message}` : e.message;
        sc.state = "failed";
      } finally {
        if (!sc.finished_at) sc.finished_at = now();
        sc.current = "";
      }
    })();
    return true;
  }
  function cancelScan() { if (S.scanAbort) S.scanAbort.abort(); }

  // sottoalbero letto dal vivo (verifica prima delle azioni, "Aggiorna cartella")
  async function liveSubtree(path) {
    const excluded = makeExcluder([...BUILTIN_EXCLUDE, ...(settings.exclude || [])]);
    const root = await scanTree(normpath(path), { excluded, aliases: meta().aliases || {} });
    recompute(root);
    return root;
  }

  async function refreshPath(path) {
    path = normpath(path);
    try {
      let target = path, live = null;
      for (;;) {
        live = await agent.stat(target);
        if (live || target === "/") break;
        applyRemove(target);
        target = dirname(target);
      }
      if (live && !live.isDir) {
        const n = mkNode(live.name, false, live.size, live.mtime);
        n.isLink = live.isLink;
        applyLiveSubtree(target, n);
      } else {
        const sub = await liveSubtree(target);
        if (!S.tree) { if (target === "/") S.tree = new Tree(sub, now()); }
        else applyLiveSubtree(target, sub);
      }
      afterMutation();
      return { ok: true, path: target };
    } catch (e) {
      return { ok: false, error: e.message };
    }
  }
  const requestRefresh = (path) => { refreshPath(path); };

  // ---------------------------------------------------------------- viste
  function summary() {
    const t = S.tree;
    if (!t) return {};
    const disks = t.meta.disks || {};
    const out = [];
    for (const p of storageRoots(t)) {
      const n = t.get(p);
      if (!n || (n.size === 0 && p !== "/user")) continue;
      const d = disks[p] || {};
      out.push({ path: p, label: storageLabel(p), size: n.size, files: n.nfiles, free: d.free == null ? null : d.free, total: d.total == null ? null : d.total, used: d.used == null ? null : d.used });
    }
    return { total: t.root.size, files: t.root.nfiles, dirs: t.root.ndirs, storages: out };
  }
  function status() {
    const t = S.tree;
    const m = t ? { ...t.meta } : {};
    delete m.games; delete m.mounts; delete m.disks;
    const sc = S.scan ? { ...S.scan, recent_errors: S.scan.recent_errors.slice(-200) } : null;
    return {
      profile, seq: S.seq, scan: sc, has_data: !!t, scanned_at: t ? t.scannedAt : null, from_cache: S.fromCache,
      meta: m, residues: S.residues.filter((r) => r.reclaimable).length,
      reclaimable: S.residues.filter((r) => r.reclaimable).reduce((a, r) => a + r.size, 0),
      games_count: t ? Object.keys(installedGames(t)).length : 0, summary: summary(),
    };
  }
  function listing(reqPath) {
    const req = normpath(reqPath);
    const path = resolve(req);
    const t = S.tree;
    if (!t) return { path, exists: false, children: [], no_data: true };
    const node = t.get(path);
    if (!node || !node.isDir) return { path, exists: false, children: [] };
    const resPaths = new Map(S.residues.map((r) => [r.path, r]));
    const resPrefixes = S.residues.filter((r) => r.reclaimable).map((r) => r.path);
    const sources = mountSources(), names = gameNames();
    const kids = [];
    for (const [name, c] of node.children) {
      const cp = join(path, name);
      const r = resPaths.get(cp);
      const contains = r ? 0 : resPrefixes.filter((rp) => rp.startsWith(cp + "/")).length;
      TITLE_ID_RE.lastIndex = 0;
      const m = name.match(/(PPSA|CUSA|PCSA|PCJS|PLJS|PCAS|PCKS|PLAS|ECAS|ELAS)[_-]?(\d{5})/i) || name.match(GAME_ID_RE);
      const game = m ? names[m[0].replace(/[_-]/g, "").toUpperCase().slice(0, 9)] || null : null;
      kids.push({
        name, path: cp, is_dir: c.isDir, size: c.size, files: c.isDir ? c.nfiles : null, mtime: c.mtime,
        err: c.err, excluded: c.excluded, alias_of: c.aliasOf, is_link: c.isLink, game,
        mount_of: sources[cp] || null, residue: r ? { kind: r.kind, title: r.title } : null,
        contains_residues: contains, protection: protection(cp, sources).level,
      });
    }
    return { path, requested: req, exists: true, size: node.size, files: node.nfiles, dirs: node.ndirs,
      err: node.err, excluded: node.excluded, children: kids, scanned_at: t.scannedAt, seq: S.seq };
  }
  function games() {
    const t = S.tree;
    if (!t) return [];
    const names = gameNames(), mounts = meta().mounts || {};
    const out = [];
    for (const appDir of ["/user/app", ...expand(t, "/mnt/ext*/user/app")]) {
      const node = t.get(appDir);
      if (!node || !node.isDir) continue;
      for (const [name, child] of node.children) {
        if (!GAME_ID_RE.test(name)) continue;
        const tid = name.slice(0, 9).toUpperCase();
        const g = { title_id: tid, name: names[tid] || null, app_path: join(appDir, name), app_size: child.size, storage: storageLabel(appDir) };
        const mt = mounts[tid];
        let dataSize = 0;
        if (mt) {
          g.mount_source = mt.source || null;
          g.mount_images = mt.images || [];
          const srcs = [mt.source, ...(mt.images || [])].filter((s) => s && !s.startsWith("/mnt/shadowmnt"));
          for (const s of srcs.map(resolve)) {
            const sn = t.get(s);
            if (sn) { dataSize = Math.max(dataSize, sn.size); g.data_path = s; g.storage = storageLabel(s) + " (ShadowMount)"; }
          }
          g.mode = "ShadowMount";
        } else g.mode = "installato";
        let extra = 0;
        for (const sub of ["patch", "addcont"]) {
          const base = appDir === "/user/app" ? "/user" : appDir.slice(0, -4);
          const pn = t.get(`${base}/${sub}/${name}`);
          if (pn) { g[`${sub}_size`] = pn.size; extra += pn.size; }
        }
        g.data_size = dataSize;
        g.total = child.size + dataSize + extra;
        g.residues = S.residues.filter((r) => r.title_ids.includes(tid) && r.kind !== "mounted").length;
        out.push(g);
      }
    }
    out.sort((a, b) => b.total - a.total);
    return out;
  }

  // ---------------------------------------------------------------- operazioni (ops.py)
  async function liveSources() {
    const sources = mountSources();
    try {
      const live = await liveMounts();
      for (const [k, v] of Object.entries(mountSourcesOf({ mounts: live }))) sources[resolve(k)] = v;
    } catch (e) {
      if (e instanceof ConnLost) throw e;
    }
    return sources;
  }

  async function prepare(action, paths, dest = "", newName = "") {
    if (!["delete", "move", "rename"].includes(action)) throw new Error("Azione sconosciuta");
    paths = [...new Set(paths.filter(Boolean).map((p) => resolve(normpath(p))))].sort();
    paths = paths.filter((p) => !paths.some((q) => q !== p && p.startsWith(q.replace(/\/+$/, "") + "/")));
    if (!paths.length) throw new Error("Nessun elemento selezionato");
    if (action === "rename") {
      if (paths.length !== 1) throw new Error("Si può rinominare un elemento alla volta");
      newName = (newName || "").replace(/^[\r\n]+|[\r\n]+$/g, "");
      const err = validName(newName);
      if (err) throw new Error(err);
      if (newName === basename(paths[0])) throw new Error("Il nome è uguale a quello attuale.");
    }
    const items = [], problems = [], warnings = [];
    let anyChanged = false, blocked = false, needsTyped = false, destNames = new Set();
    if (action === "move") {
      if (!dest) throw new Error("Scegli la cartella di destinazione");
      dest = resolve(normpath(dest));
      const pr = protection(join(dest, "x"), mountSources());
      if (pr.level === "blocked") { problems.push(`Destinazione non consentita: ${pr.reason}`); blocked = true; }
      else if (pr.level === "warn") { needsTyped = true; warnings.push(`Destinazione delicata: ${pr.reason}`); }
    }
    const sources = await liveSources();
    if (action === "move" && !blocked) {
      const d = await agent.stat(dest);
      if (!d || !(d.isDir || d.isLink)) { problems.push(`La cartella di destinazione ${dest} non esiste (verificato dal vivo).`); blocked = true; }
      else destNames = new Set((await agent.listDir(dest)).map((e) => e.name));
    }
    for (const p of paths) {
      const item = { path: p, name: basename(p) };
      const pr = protection(p, sources);
      item.protection = pr;
      if (pr.level === "blocked") blocked = true;
      else if (pr.level === "warn") needsTyped = true;
      const cached = S.tree ? S.tree.get(p) : null;
      item.cached = cached ? { is_dir: cached.isDir, size: cached.size, files: cached.nfiles } : null;
      const live = await agent.stat(p);
      if (!live) {
        item.exists = false; item.changed = true; anyChanged = true;
        applyRemove(p);
        items.push(item);
        continue;
      }
      item.exists = true; item.is_dir = live.isDir; item.is_link = live.isLink;
      let changed;
      if (pr.level === "blocked") {
        item.size = cached ? cached.size : (live.isDir ? 0 : live.size);
        item.files = cached ? cached.nfiles : null;
        changed = false;
      } else if (live.isDir && action === "delete") {
        const sub = await liveSubtree(p);
        item.size = sub.size; item.files = sub.nfiles; item.dirs = sub.ndirs;
        item.unreadable = countErrors(sub);
        if (item.unreadable) warnings.push(`${p}: ${item.unreadable} sottocartelle non leggibili: l'eliminazione potrebbe essere incompleta.`);
        changed = !cached || !cached.isDir || cached.size !== sub.size || cached.nfiles !== sub.nfiles;
        if (changed) applyLiveSubtree(p, sub);
      } else if (live.isDir) {
        item.size = cached ? cached.size : null;
        item.files = cached ? cached.nfiles : null;
        changed = !cached || !cached.isDir;
      } else {
        item.size = live.size; item.files = 1;
        changed = !cached || cached.isDir || cached.size !== live.size;
        if (changed) { const n = mkNode(live.name, false, live.size, live.mtime); n.isLink = live.isLink; applyLiveSubtree(p, n); }
      }
      item.live_sig = [live.isDir, live.isDir ? 0 : live.size];
      item.changed = changed;
      anyChanged = anyChanged || changed;
      if (action === "move" && !blocked) {
        if (dest === dirname(p)) { problems.push(`${item.name} è già in ${dest}.`); blocked = true; }
        else if (dest === p || dest.startsWith(p + "/")) { problems.push(`Impossibile spostare ${p} dentro se stesso.`); blocked = true; }
        else if (destNames.has(item.name)) { problems.push(`In ${dest} esiste già un elemento chiamato ${item.name}.`); blocked = true; }
      }
      items.push(item);
    }
    if (action === "rename" && items.length && items[0].exists) {
      const names = new Set((await agent.listDir(dirname(paths[0]))).map((e) => e.name));
      if (names.has(newName)) { problems.push(`Esiste già un elemento chiamato ${newName}.`); blocked = true; }
    }
    if (action === "move" && !blocked && diskOf(dest) !== diskOf(paths[0])) {
      warnings.push("Sposti su un ALTRO disco: la PS5 deve copiare tutti i dati e poi cancellare l'originale. Può richiedere molto tempo.");
    }
    if (anyChanged) afterMutation();
    const existing = items.filter((i) => i.exists);
    if (!existing.length) { blocked = true; problems.push("Nessuno degli elementi esiste più sulla PS5: vista aggiornata."); }
    const plan = {
      id: uid(), action, items, dest, new_name: newName, changed: anyChanged, blocked, problems, warnings,
      needs_typed_confirm: needsTyped, confirm_word: action === "delete" ? "ELIMINA" : "CONFERMO",
      total_size: existing.reduce((a, i) => a + (i.size || 0), 0),
      total_files: existing.reduce((a, i) => a + (i.files || 0), 0), created: now(),
    };
    for (const [k, v] of S.plans) if (now() - v.created >= PLAN_TTL) S.plans.delete(k);
    S.plans.set(plan.id, plan);
    return plan;
  }

  function newJob(kind) {
    return { id: uid(), kind, state: "running", total: 0, done: 0, unit: "elementi", current: "", note: "",
      results: [], started: now(), finished: null, error: null, cancelled: false, abort: null };
  }
  const jobDict = (j) => ({ id: j.id, kind: j.kind, state: j.state, total: j.total, done: j.done, unit: j.unit,
    current: j.current, note: j.note, results: j.results, error: j.error,
    elapsed: Math.round(((j.finished || now()) - j.started) * 10) / 10 });

  function execute(planId, typed) {
    const plan = S.plans.get(planId);
    if (!plan) throw new Error("Conferma scaduta o già usata: ripeti l'operazione.");
    if (now() - plan.created > PLAN_TTL) throw new Error("Conferma scaduta: ripeti l'operazione.");
    if (plan.blocked) throw new Error("Operazione bloccata: " + plan.problems.join("; "));
    if (plan.needs_typed_confirm && String(typed || "").trim().toUpperCase() !== plan.confirm_word) {
      throw new Error(`Per confermare devi digitare ${plan.confirm_word}.`);
    }
    if (S.busy) throw new Error("C'è già un'operazione in corso: attendi che finisca.");
    S.busy = true;
    S.plans.delete(planId);
    const job = newJob(plan.action);
    S.jobs.set(job.id, job);
    runJob(job, plan);
    return jobDict(job);
  }

  async function runJob(job, plan) {
    try {
      const items = plan.items.filter((i) => i.exists);
      job.total = plan.action === "delete"
        ? items.reduce((a, i) => a + (i.files || 1) + (i.dirs || 0) + (i.is_dir ? 1 : 0), 0)
        : items.length;
      for (const item of items) {
        if (job.cancelled) break;
        const res = await doItem(job, plan, item);
        job.results.push(res);
        const { details, ...rest } = res;
        logAction({ action: plan.action, host: HOST, ...rest });
      }
      job.state = job.cancelled ? "cancelled" : "done";
    } catch (e) {
      job.error = e.message;
      job.state = "failed";
    } finally {
      job.finished = now();
      job.current = "";
      S.busy = false;
      afterMutation();
    }
  }

  async function verifyAgain(item) {
    let live;
    try { live = await agent.stat(item.path); } catch (e) { return `non verificabile (${e.message})`; }
    if (!live) return "non esiste più";
    const sig = [live.isDir, live.isDir ? 0 : live.size];
    if (sig[0] !== item.live_sig[0] || sig[1] !== item.live_sig[1]) return "è cambiato dopo la conferma";
    return null;
  }

  async function doItem(job, plan, item) {
    const path = item.path;
    job.current = path;
    const res = { path, ok: false };
    const why = await verifyAgain(item);
    if (why) { res.error = `Non eseguito: l'elemento ${why}. Vista aggiornata.`; requestRefresh(path); return res; }
    try {
      if (plan.action === "delete") { await deleteItem(job, path, res); return res; }
      const dst = plan.action === "rename" ? join(dirname(path), plan.new_name) : join(plan.dest, item.name);
      try {
        await renameSafe(path, dst);
      } catch (e) {
        if (plan.action === "move" && e instanceof AgentError && e.errno === 18) {
          await moveItem(job, path, dst, item, res);   // dischi diversi: la PS5 copia, verifica, elimina
          job.done = job.total;
          return res;
        }
        throw e;
      }
      applyMove(path, dst);
      res.ok = true; res.dest = dst;
      job.done++;
    } catch (e) {
      res.error = e.message;
      requestRefresh(path);
      if (e instanceof ConnLost) throw e;
    }
    return res;
  }

  // Rinomina; se la connessione cade, controlla dal vivo prima di ripetere.
  async function renameSafe(src, dst) {
    try {
      await request(["RENAME", src, dst]);
    } catch (e) {
      if (!(e instanceof ConnLost)) throw e;
      if (!(await agent.stat(src)) && (await agent.stat(dst))) return;
      await request(["RENAME", src, dst]);
    }
  }

  async function deleteItem(job, path, res) {
    const base = job.done;
    const ctrl = newCtrl();
    job.abort = ctrl;
    const r = { files: 0, dirs: 0, errors: 0, bytes: 0, details: [] };
    try {
      await stream(["DELETE", path], (x) => {
        if (x[0] === "p") job.done = base + +x[1];
        else if (x[0] === "e") r.details.push(`${x[2]}: ${new AgentError(+x[1], "errore").message}`);
        else if (x[0] === "r") { r.files = +x[1]; r.dirs = +x[2]; r.errors = +x[3]; r.bytes = +x[4]; }
      }, ctrl.signal);
    } catch (e) {
      if (e instanceof Cancelled) { res.error = "Interrotto: eliminazione parziale."; requestRefresh(path); return; }
      if (e instanceof ConnLost) {
        // non sappiamo fin dove è arrivata: si ricontrolla dal vivo
        if (!(await agent.stat(path))) { res.ok = true; applyRemove(path); return; }
      }
      throw e;
    } finally { job.abort = null; }
    job.done = base + r.files + r.dirs;
    if (r.errors) { res.error = `${r.errors} elementi non eliminati`; res.details = r.details.slice(0, 50); requestRefresh(path); }
    else { res.ok = true; applyRemove(path); }
  }

  async function moveItem(job, src, dst, item, res) {
    const total = item.size || 0;
    job.note = "La PS5 copia i dati sull'altro disco, controlla la copia e solo dopo elimina l'originale. Se interrompi, la copia parziale viene rimossa.";
    job.unit = "byte";
    job.total = Math.max(total, 1); job.done = 0;
    const r = { status: "?", bytes: 0, error: "" };
    const ctrl = newCtrl();
    job.abort = ctrl;
    try {
      await stream(["MOVE", src, dst], (x) => {
        if (x[0] === "p") {
          if (+x[2]) job.total = +x[2];
          job.done = Math.min(+x[1], job.total);
          job.current = `${dst} (${hsize(+x[1])} di ${hsize(job.total)})`;
        } else if (x[0] === "e") r.error = `${x[2]}: ${new AgentError(+x[1], "errore").message}`;
        else if (x[0] === "r") { r.status = x[1]; r.bytes = +(x[2] || 0); }
      }, ctrl.signal);
    } catch (e) {
      if (e instanceof Cancelled) {
        res.error = "Interrotto: l'originale non è stato toccato (copia parziale rimossa).";
        requestRefresh(dirname(dst));
        return;
      }
      throw e;
    } finally { job.abort = null; }
    if (r.status === "ok") {
      job.done = job.total;
      applyMove(src, dst); requestRefresh(dst);
      Object.assign(res, { ok: true, dest: dst, note: "spostato tra dischi dalla PS5" });
    } else if (r.status === "deletefail") {
      res.error = "Copiato, ma l'originale non è stato eliminato del tutto: controlla e cancellalo a mano.";
      requestRefresh(src); requestRefresh(dst);
    } else {
      res.error = `Copia non riuscita, originale intatto. ${r.error}`.trim();
      requestRefresh(dirname(dst));
    }
  }

  // ---------------------------------------------------------------- test di compatibilità
  async function testAgent() {
    const res = { ok: false, checks: [], report: "", error: null };
    const report = [`PS5 Space Explorer — test agente (interfaccia sulla PS5) ${HOST}`];
    const check = (name, ok, detail = "") => { res.checks.push({ name, ok, detail }); report.push(`[${ok ? "OK" : "!!"}] ${name}: ${detail}`); };
    try {
      const info = await agent.hello();
      check("Agente", true, `versione ${info.V || "?"}, firmware ${info.FW || "?"}`);
      if (info.KP) check("Uscita sicura dell'agente", info.KP === "ok", info.KP === "ok" ? "pipe kernel rilasciata"
        : "pipe kernel NON rilasciata: riavvia la PS5 prima di inviare di nuovo l'agente");
      if (info.PN) check("Nome del processo", info.PN !== "?", `${info.PN} (così lo vedi in PS5Upload e nei gestori di payload)`);
      for (const p of ["/", "/user/app", "/user/data", "/data", "/mnt"]) {
        try { check(`Lettura ${p}`, true, `${(await agent.listDir(p)).length} voci`); } catch (e) { check(`Lettura ${p}`, false, e.message); }
      }
      const mounts = await agent.df();
      const di = diskInfo("/user", mounts);
      check("Spazio libero", !!di, di ? `SSD interno: ${hsize(di.free)} liberi su ${hsize(di.total)}` : "non disponibile");
      res.ok = true;
    } catch (e) {
      res.error = e.message;
      check("Agente", false, e.message);
    }
    report.push(`Browser: ${navigator.userAgent}`);
    res.report = report.join("\n");
    return res;
  }

  // ================================================================ API (come server.py)
  function state() {
    return {
      app: "PS5 Space Explorer", payload: true, profiles: [], active: profile, session: status(),
      settings: { scan_workers: 1, timeout: 20, exclude: settings.exclude, residue_roots: settings.residue_roots,
        aliases: settings.aliases, default_port: AGENT_PORT, auto_agent: false },
    };
  }

  let ready = null;
  async function init() {
    const t = await cacheLoad();
    if (t) { S.tree = t; S.fromCache = true; computeResidues(); }
    startScan();
  }

  async function api(method, url, body) {
    if (!ready) ready = init();
    await ready;
    const u = new URL(url, location.href);
    const q = Object.fromEntries(u.searchParams.entries());
    const b = body || {};
    const p = u.pathname;
    if (method === "GET") {
      if (p === "/api/state") return state();
      if (p === "/api/list") return listing(q.path || "/");
      if (p === "/api/residues") return { residues: S.residues };
      if (p === "/api/games") return { games: games() };
      if (p === "/api/job") {
        const j = S.jobs.get(q.id || "");
        if (!j) throw new Error("Job sconosciuto");
        return jobDict(j);
      }
      if (p === "/api/scan_errors") return { errors: S.scan ? S.scan.recent_errors.slice(-200) : [] };
      throw new Error("Not found");
    }
    if (p === "/api/scan") { if (b.action === "cancel") cancelScan(); else startScan(); return state(); }
    if (p === "/api/refresh") return refreshPath(String(b.path || "/"));
    if (p === "/api/prepare") return prepare(String(b.action), b.paths || [], String(b.dest || ""), String(b.new_name || ""));
    if (p === "/api/execute") return execute(String(b.plan_id), String(b.typed || ""));
    if (p === "/api/job/cancel") {
      const j = S.jobs.get(String(b.id));
      if (j) { j.cancelled = true; if (j.abort) j.abort.abort(); }
      return { ok: true };
    }
    if (p === "/api/settings") {
      for (const k of ["exclude", "residue_roots"]) {
        if (Array.isArray(b[k])) settings[k] = b[k].map((x) => String(x).trim()).filter(Boolean);
      }
      try { localStorage.setItem(LS_SETTINGS, JSON.stringify({ exclude: settings.exclude, residue_roots: settings.residue_roots })); } catch { /* */ }
      computeResidues();
      S.seq++;
      return state();
    }
    if (p === "/api/test") return testAgent();
    if (p === "/api/profile/delete" || p === "/api/quit") return state();
    if (p === "/api/connect" || p === "/api/discover") throw new Error("Nella versione sulla PS5 la console è già collegata.");
    throw new Error("Not found");
  }

  window.PS5LOCAL = {
    api,
    // esposti per i test
    _internals: { sqliteTitles, normpath, globRe, protection, findResidues, Tree, mkNode, recompute, fromObj, toObj, parseParamSfo, parseParamJson, S },
  };
})();
