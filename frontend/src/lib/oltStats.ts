/** Hitungan & format ringkasan OLT (dipakai kartu OLT, header Konfigurasi, papan PON). */

export interface OnuCounts { total: number; online: number; los: number; dyinggasp: number; offline: number }
export type OnuSegKey = 'online' | 'los' | 'dyinggasp' | 'offline' | 'other';
export interface OnuSeg { key: OnuSegKey; value: number; pct: number }

const n = (v: unknown) => { const x = Number(v); return Number.isFinite(x) && x > 0 ? x : 0; };

/** Pecah total ONU menjadi segmen berurutan: online, LOS, dying gasp, offline, lainnya. Total 0 → kosong. */
export function onuSegments(c: Partial<Record<keyof OnuCounts, unknown>>): OnuSeg[] {
  const total = n(c.total);
  if (total <= 0) return [];
  const online = n(c.online), los = n(c.los), dg = n(c.dyinggasp), off = n(c.offline);
  const other = Math.max(0, total - online - los - dg - off);
  const raw: [OnuSegKey, number][] = [['online', online], ['los', los], ['dyinggasp', dg], ['offline', off], ['other', other]];
  return raw.filter(([, v]) => v > 0).map(([key, value]) => ({ key, value, pct: Math.round((value / total) * 1000) / 10 }));
}

export type Level = 'ok' | 'warn' | 'crit' | 'none';

/** Tingkat per nilai: di atas/sama dengan crit → crit, warn → warn. Nilai kosong → none. */
export function levelOf(value: number | null | undefined, warn: number, crit: number): Level {
  if (value == null || !Number.isFinite(value) || value <= 0) return 'none';
  return value >= crit ? 'crit' : value >= warn ? 'warn' : 'ok';
}

export function formatUptime(sec: unknown): string {
  const s = n(sec);
  if (s <= 0) return 'N/A';
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d > 0 ? `${d}d ${h}h ${m}m` : h > 0 ? `${h}h ${m}m` : `${m}m`;
}

export interface Hardware { cpu: number; mem: number; memMb: number; temp: number | null }

/** CPU/memori diambil nilai tertinggi dari semua kartu (kartu kontrol SMXA/HUVQ). */
export function hardwareOf(olt: { temperature?: number | null; cards?: Array<Record<string, unknown>> }): Hardware {
  const cards = olt.cards ?? [];
  const max = (k: string) => Math.max(0, ...cards.map(c => n(c[k])));
  return { cpu: max('cpu_usage'), mem: max('memory_usage'), memMb: max('memory_total'), temp: olt.temperature ?? null };
}

export type PonKind = 'online' | 'partial' | 'down' | 'idle' | 'disabled';

/** Slot dari nama port seperti gpon-olt_1/2/3 atau epon-olt_1/4/1; tanpa pola → null. */
export function slotOfPort(portName: unknown): number | null {
  const m = String(portName ?? '').match(/(\d+)\/(\d+)\/(\d+)/);
  return m ? Number(m[2]) : null;
}
