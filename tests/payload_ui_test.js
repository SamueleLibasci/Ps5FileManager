// Test della versione payload (interfaccia servita dall'agente sulla PS5).
// Uso: node tests/payload_ui_test.js <porta_http> <radice_finta>
// Lanciato da tests/test_payload_ui.py contro agent-host su un finto
// filesystem PS5: verifica scansione, giochi, residui, protezioni e le
// operazioni (elimina, rinomina, sposta sullo stesso disco e tra dischi),
// sempre passando dalla stessa API usata da app.js.
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const port = +process.argv[2];
const root = process.argv[3];
const real = (p) => path.join(root, p);
let failures = 0;
function check(cond, msg) {
  if (cond) console.log("ok  " + msg);
  else { failures++; console.log("KO  " + msg); }
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await page.goto(`http://127.0.0.1:${port}/`);
  const api = (method, url, body) => page.evaluate(([m, u, b]) =>
    window.PS5LOCAL.api(m, u, b).then((r) => ({ ok: true, r }), (e) => ({ ok: false, e: e.message })), [method, url, body]);
  const state = async () => (await api("GET", "/api/state")).r;
  async function waitScan() {
    for (let i = 0; i < 100; i++) {
      const s = await state();
      if (s.session.scan && s.session.scan.state !== "running") return s;
      await page.waitForTimeout(100);
    }
    throw new Error("scansione bloccata");
  }
  async function run(action, paths, extra = {}, typed = "") {
    const plan = await api("POST", "/api/prepare", { action, paths, ...extra });
    if (!plan.ok) return { plan };
    const ex = await api("POST", "/api/execute", { plan_id: plan.r.id, typed });
    if (!ex.ok) return { plan, ex };
    for (let i = 0; i < 200; i++) {
      const j = await api("GET", "/api/job?id=" + ex.r.id);
      if (j.r.state !== "running") return { plan, ex, job: j.r };
      await page.waitForTimeout(50);
    }
    throw new Error("operazione bloccata");
  }

  // ------------------------------------------------------------ lettura
  let s = await waitScan();
  check(s.session.scan.state === "done", "scansione completata");
  check(await page.evaluate(() => !!document.querySelector("#side") && !document.querySelector("#side").classList.contains("hidden")), "interfaccia principale visibile (nessuna pagina di collegamento)");
  check(await page.evaluate(() => document.querySelector("#changeConnBtn").classList.contains("hidden")), "pulsante Cambia nascosto");
  const ssd = s.session.summary.storages.find((d) => d.path === "/user");
  check(ssd && ssd.total > 0 && ssd.free > 0, "spazio libero dell'SSD interno");
  const games = (await api("GET", "/api/games")).r.games;
  const g1 = games.find((g) => g.title_id === "PPSA00001");
  check(g1 && g1.name === "Gioco Uno", "nome del gioco da param.json");
  const g2 = games.find((g) => g.title_id === "PPSA00002");
  check(g2 && g2.mode === "ShadowMount" && g2.name === "Gioco Due DB", "gioco ShadowMount con nome da app.db");
  const res = (await api("GET", "/api/residues")).r.residues;
  check(res.some((r) => r.path === "/user/data/homebrew/PPSA00001_old" && r.reclaimable), "residuo (doppione) trovato");
  check(res.some((r) => r.path === "/user/data/homebrew/PPSA00002-app" && r.kind === "mounted" && !r.reclaimable), "sorgente ShadowMount non eliminabile");
  const list = (await api("GET", "/api/list?path=" + encodeURIComponent("/data/stuff"))).r;
  check(list.exists && list.path === "/user/data/stuff", "/data risolto su /user/data");

  // ------------------------------------------------------------ protezioni
  let r = await run("delete", ["/system/x"]);
  check(r.plan.ok && r.plan.r.blocked && r.ex && !r.ex.ok, "cartella di sistema bloccata");
  check(fs.existsSync(real("system/x")), "…e il file di sistema è ancora lì");
  r = await run("delete", ["/user/data/homebrew/PPSA00002-app"]);
  check(r.plan.ok && r.plan.r.needs_typed_confirm && r.ex && !r.ex.ok, "sorgente ShadowMount: serve scrivere ELIMINA");
  check(fs.existsSync(real("user/data/homebrew/PPSA00002-app")), "…e senza conferma non viene toccata");

  // ------------------------------------------------------------ verifica dal vivo
  const plan = await api("POST", "/api/prepare", { action: "delete", paths: ["/user/data/stuff/grows.bin"] });
  fs.appendFileSync(real("user/data/stuff/grows.bin"), "cambiato dopo la conferma");
  const ex = await api("POST", "/api/execute", { plan_id: plan.r.id });
  let job;
  for (let i = 0; i < 100; i++) { job = (await api("GET", "/api/job?id=" + ex.r.id)).r; if (job.state !== "running") break; await page.waitForTimeout(50); }
  check(job.results[0] && !job.results[0].ok && /cambiato/.test(job.results[0].error), "file cambiato dopo la conferma: non eliminato");
  check(fs.existsSync(real("user/data/stuff/grows.bin")), "…ed è ancora sul disco");

  // ------------------------------------------------------------ operazioni
  r = await run("delete", ["/user/data/stuff/dir"]);
  check(r.job && r.job.state === "done" && r.job.results[0].ok && !fs.existsSync(real("user/data/stuff/dir")), "elimina cartella");
  r = await run("rename", ["/user/data/stuff/a.txt"], { new_name: "a_OLD.txt" });
  check(r.job && r.job.results[0].ok && fs.existsSync(real("user/data/stuff/a_OLD.txt")), "rinomina");
  r = await run("move", ["/user/data/stuff/a_OLD.txt"], { dest: "/user/data/homebrew" });
  check(r.job && r.job.results[0].ok && fs.existsSync(real("user/data/homebrew/a_OLD.txt")), "sposta sullo stesso disco");
  r = await run("move", ["/user/data/stuff/b.txt"], { dest: "/mnt/usb0/homebrew" });
  check(r.job && r.job.results[0].ok && fs.existsSync(real("mnt/usb0/homebrew/b.txt")) && !fs.existsSync(real("user/data/stuff/b.txt")),
    "sposta tra dischi (copia, verifica, elimina sulla PS5)");
  const after = (await api("GET", "/api/list?path=" + encodeURIComponent("/user/data/stuff"))).r;
  check(!after.children.some((c) => ["dir", "a.txt", "b.txt"].includes(c.name)), "vista aggiornata dopo le operazioni");

  // ------------------------------------------------------------ dati salvati
  await page.waitForTimeout(1800);
  await page.reload();
  const cached = await page.evaluate(() => window.PS5LOCAL.api("GET", "/api/state"));
  check(cached.session.has_data, "dati salvati nel browser disponibili subito dopo il ricaricamento");

  check(errors.length === 0, "nessun errore JavaScript" + (errors.length ? ": " + errors.join(" | ") : ""));
  await browser.close();
  console.log(failures ? `FALLITI: ${failures}` : "TUTTO OK");
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.log("ERRORE " + e.stack); process.exit(2); });
