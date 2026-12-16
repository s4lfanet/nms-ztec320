#!/usr/bin/env node
// Simulator CPE TR-069 (Phase 5a). HANYA untuk pengembangan/uji — jangan arahkan ke ACS produksi
// dan jangan tautkan perangkat simulasi ke inventaris ONU pelanggan.
//
//   node simulate-cpe.js --acs http://127.0.0.1:7547/ --count 16 --interval 300 --seed 1
//   node simulate-cpe.js --acs ... --count 1000 --once --concurrency 100     # uji beban: 1 Inform/CPE
//
// Opsi: --user/--pass (Basic auth ke ACS), --cr-host/--crport/--cr-user/--cr-pass (Connection
// Request; --cr-digest untuk Digest seperti modem nyata), --state <dir> (state persisten per CPE), --timeout <ms>, --jitter <0..1>.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import {
  parser, txt, makeCpe, buildInform, buildTransferComplete, handleRpc, applyAfter, snapshot, restore, digestOk,
} from './lib.js';

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith('--')) {
      const k = argv[i].slice(2);
      out[k] = argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : 'true';
    }
  }
  return out;
}

const a = parseArgs(process.argv.slice(2));
const ACS = a.acs || 'http://127.0.0.1:7547/';
const COUNT = Number(a.count || 16);
const SEED = Number(a.seed || 1);
const INTERVAL = Number(a.interval || 300);
const TIMEOUT = Number(a.timeout || 30000);
const JITTER = Math.min(1, Math.max(0, Number(a.jitter ?? 0.2)));
const ONCE = a.once === 'true';
const CONC = Number(a.concurrency || 50);
const STATE_DIR = a.state || '';
const CR_HOST = a['cr-host'] || '127.0.0.1';
const CR_PORT = Number(a.crport || 7548);
const AUTH = a.user ? 'Basic ' + Buffer.from(`${a.user}:${a.pass || ''}`).toString('base64') : null;
const CR_DIGEST = a['cr-digest'] === 'true';
const CR_NONCE = Math.random().toString(16).slice(2) + Date.now().toString(16);
const CR_AUTH = a['cr-user'] ? 'Basic ' + Buffer.from(`${a['cr-user']}:${a['cr-pass'] || ''}`).toString('base64') : null;

const stats = { informs: 0, sessions: 0, rpcs: 0, errors: 0, latencies: [] };
const opts = { interval: INTERVAL, crHost: CR_HOST, crPort: CR_PORT, extraParams: Number(a['extra-params'] || 0) };
const cpes = [];
for (let i = 0; i < COUNT; i++) {
  const c = makeCpe(i, SEED, opts);
  if (STATE_DIR) {
    try { restore(c, JSON.parse(fs.readFileSync(path.join(STATE_DIR, `${c.serial}.json`), 'utf8'))); } catch { /* baru */ }
  }
  cpes.push(c);
}
const bySerial = new Map(cpes.map((c) => [c.serial, c]));

function save(c) {
  if (!STATE_DIR) return;
  fs.mkdirSync(STATE_DIR, { recursive: true });
  fs.writeFileSync(path.join(STATE_DIR, `${c.serial}.json`), JSON.stringify(snapshot(c)));
}

async function post(body, cookie) {
  const headers = {};
  if (body) headers['Content-Type'] = 'text/xml; charset="utf-8"';
  if (cookie) headers.Cookie = cookie;
  if (AUTH) headers.Authorization = AUTH;
  const res = await fetch(ACS, { method: 'POST', headers, body, signal: AbortSignal.timeout(TIMEOUT) });
  const sc = res.headers.get('set-cookie');
  return { status: res.status, text: await res.text(), cookie: sc ? sc.split(';')[0] : cookie };
}

/** Satu sesi CWMP penuh. Mengembalikan event untuk sesi lanjutan (reboot/factory/transfer) atau null. */
async function session(c, events) {
  if (c.busy) return null;
  c.busy = true;
  const t0 = performance.now();
  const after = [];
  try {
    let r = await post(buildInform(c, events));
    if (r.status !== 200 || !/InformResponse/.test(r.text)) throw new Error(`Inform ditolak (HTTP ${r.status})`);
    stats.informs++;
    let cookie = r.cookie;
    // TransferComplete yang tertunda dikirim CPE sebelum empty POST.
    while (c.pending.length) {
      const t = c.pending[0];
      r = await post(buildTransferComplete(t), cookie);
      cookie = r.cookie;
      if (r.status !== 200 || !/TransferCompleteResponse/.test(r.text)) throw new Error(`TransferComplete ditolak (HTTP ${r.status})`);
      c.pending.shift();
    }
    let body = '';
    for (let guard = 0; guard < 500; guard++) {
      r = await post(body, cookie);
      cookie = r.cookie;
      if (r.status === 204 || !r.text.trim()) break;
      if (r.status !== 200) throw new Error(`HTTP ${r.status}`);
      const env = parser.parse(r.text)?.Envelope;
      const id = txt(env?.Header?.ID) || '1';
      const out = handleRpc(c, env?.Body || {}, id);
      stats.rpcs++;
      if (out.after) after.push(out.after);
      body = out.xml;
    }
    stats.sessions++;
    stats.latencies.push(performance.now() - t0);
  } catch (e) {
    stats.errors++;
    if (!ONCE) console.error(`[${c.serial}] ${e.message}`);
  } finally {
    c.busy = false;
  }
  let next = null;
  for (const x of after) {
    if (x.type === 'schedule') setTimeout(() => session(c, [['3 SCHEDULED'], ['M ScheduleInform', x.commandKey]]).then(save.bind(null, c)), x.delay * 1000);
    else next = applyAfter(c, x) || next;
  }
  save(c);
  return next;
}

async function run(c, events) {
  let ev = events;
  for (let i = 0; ev && i < 3; i++) ev = await session(c, ev);
}

function intervalOf(c) {
  const v = Number(c.params[`${c.root}.ManagementServer.PeriodicInformInterval`]?.value);
  return Number.isFinite(v) && v > 0 ? v : INTERVAL;
}

function schedule(c) {
  // Interval mengikuti nilai SPV terbaru; jitter mencegah semua CPE Inform bersamaan.
  const base = intervalOf(c) * 1000;
  const delay = base * (1 - JITTER / 2 + Math.random() * JITTER);
  setTimeout(async () => {
    if (c.params[`${c.root}.ManagementServer.PeriodicInformEnable`]?.value.match(/^(1|true)$/i)) await run(c, [['2 PERIODIC']]);
    schedule(c);
  }, delay);
}

async function pool(items, n, fn) {
  let i = 0;
  await Promise.all(Array.from({ length: Math.min(n, items.length) }, async () => {
    while (i < items.length) await fn(items[i++]);
  }));
}

function report() {
  const l = stats.latencies.slice().sort((x, y) => x - y);
  const q = (p) => (l.length ? l[Math.min(l.length - 1, Math.floor(p * l.length))].toFixed(1) : '-');
  return `informs=${stats.informs} sessions=${stats.sessions} rpcs=${stats.rpcs} errors=${stats.errors} p50=${q(0.5)}ms p95=${q(0.95)}ms p99=${q(0.99)}ms`;
}

async function main() {
  const boot = (c) => (c.pending.length ? [['1 BOOT']] : [['0 BOOTSTRAP'], ['1 BOOT']]);
  if (ONCE) {
    const t0 = performance.now();
    await pool(cpes, CONC, (c) => run(c, boot(c)));
    const secs = (performance.now() - t0) / 1000;
    console.log(`${report()} wall=${secs.toFixed(2)}s rate=${(stats.sessions / secs).toFixed(1)}/s`);
    process.exit(stats.errors ? 1 : 0);
  }
  // Connection Request: GET/POST ke /<serial> → sesi "6 CONNECTION REQUEST".
  http.createServer((req, res) => {
    const serial = decodeURIComponent((req.url || '/').slice(1).split('?')[0]);
    const c = bySerial.get(serial);
    if (CR_DIGEST && a['cr-user']) {
      if (!digestOk(req.headers.authorization, { user: a['cr-user'], pass: a['cr-pass'] || '', realm: 'cpe', nonce: CR_NONCE, method: req.method })) {
        res.writeHead(401, { 'WWW-Authenticate': `Digest realm="cpe", nonce="${CR_NONCE}", qop="auth", algorithm=MD5` }).end();
        return;
      }
    } else if (CR_AUTH && req.headers.authorization !== CR_AUTH) {
      res.writeHead(401, { 'WWW-Authenticate': 'Basic realm="cpe"' }).end();
      return;
    }
    if (!c) { res.writeHead(404).end(); return; }
    if (c.busy) { res.writeHead(503).end(); return; }
    res.writeHead(200).end();
    run(c, [['6 CONNECTION REQUEST']]);
  }).listen(CR_PORT, CR_HOST, () => console.log(`Connection Request: http://${CR_HOST}:${CR_PORT}/<serial>`));
  await pool(cpes, CONC, (c) => run(c, boot(c)));
  console.log(`${COUNT} CPE aktif — ${report()}`);
  cpes.forEach(schedule);
  setInterval(() => console.log(report()), 60000).unref();
}

process.on('SIGINT', () => { console.log(report()); process.exit(0); });
main();
