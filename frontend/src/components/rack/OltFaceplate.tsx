/**
 * OltFaceplate — tampilan panel depan OLT ZTE yang realistis (SVG), meniru foto/render perangkat:
 *   - C320: sasis 2U (kartu GTGH/GTGO, modul daya PRAM, kartu kontrol/uplink SMXA)
 *   - C300: sasis vertikal (slot kartu berdiri, PRWH di kiri, uplink di kanan)
 * Status tiap port diambil dari data nyata (sync/SNMP), bukan hiasan:
 *   online (hijau) · sebagian online (lime) · ada ONU tapi semua offline (kuning) ·
 *   tanpa ONU (LED mati) · dinonaktifkan admin (LED mati + coretan merah).
 */
import { useId } from 'react';

import type { FpState } from './faceplateState';
export type { FpState } from './faceplateState';

export interface FpPort {
  key: string;            // pengenal unik di dalam kartu
  label: string;          // nomor/label yang digambar di atas port
  kind: 'pon' | 'ge' | 'xge';
  state: FpState;
  los?: number;
  dg?: number;
  tip: string;            // teks tooltip (baris dipisah \n)
  ref: unknown;           // objek asli untuk callback klik
}

export interface FpCard {
  slot: number;
  type: string;           // contoh GTGH, SMXA, PRWH
  present: boolean;
  role: 'pon' | 'uplink' | 'power' | 'other';
  healthy: boolean;       // kartu inservice
  temp?: number | null;
  ports: FpPort[];
  ref: unknown;
}

export interface FpFan { index: number; ok: boolean | null; tip: string }

interface Props {
  model: 'C320' | 'C300';
  cards: FpCard[];
  fans: FpFan[];
  online: boolean;
  onPortClick?: (card: FpCard, port: FpPort) => void;
}

export const LED: Record<FpState, string> = {
  online: '#22c55e', partial: '#a3e635', down: '#f59e0b', idle: '#2b3340', disabled: '#2b3340', unknown: '#64748b',
};
const NAVY_DARK = '#1b2542';
const SILVER = '#d5dae1';
const SILVER_DARK = '#aab2bd';

const STATE_TEXT: Record<FpState, string> = {
  online: 'Aktif — semua ONU online', partial: 'Aktif — sebagian ONU online', down: 'Ada ONU tapi semua offline / link down',
  idle: 'Aktif — belum ada ONU', disabled: 'Dinonaktifkan (admin down)', unknown: 'Status tidak diketahui',
};

/** Satu port (soket SFP/RJ45) + LED + lencana LOS/DG. Bisa diklik dan difokus keyboard. */
export function Port({ x, y, w, h, p, card, onClick, labelAbove = true, fontSize = 9, labelFill = '#2a3140' }: {
  x: number; y: number; w: number; h: number; p: FpPort; card: FpCard;
  onClick?: (card: FpCard, port: FpPort) => void; labelAbove?: boolean; fontSize?: number; labelFill?: string;
}) {
  const lit = p.state !== 'idle' && p.state !== 'disabled';
  const ledR = Math.max(2.2, Math.min(w, h) * 0.13);
  const act = () => onClick?.(card, p);
  return (
    <g role="button" tabIndex={0} aria-label={`${card.type} ${card.slot} port ${p.label}: ${STATE_TEXT[p.state]}`}
      style={{ cursor: onClick ? 'pointer' : 'default', outline: 'none' }}
      onClick={act}
      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); act(); } }}>
      <title>{`${p.tip}\n${STATE_TEXT[p.state]}`}</title>
      {labelAbove && <text x={x + w / 2} y={y - 4} textAnchor="middle" fontSize={fontSize} fill={labelFill} fontWeight={600}>{p.label}</text>}
      <rect x={x} y={y} width={w} height={h} rx={2} fill="#10151d" stroke={lit ? '#7b8798' : '#566071'} strokeWidth={1.2} />
      <rect x={x + 3} y={y + 4} width={w - 6} height={h - 8} rx={1.5} fill={p.kind === 'pon' ? '#1c2430' : '#161c26'} stroke="#3a4454" strokeWidth={0.8} />
      {p.kind !== 'pon' && <rect x={x + 5} y={y + h - 8} width={w - 10} height={3} fill="#c9a43a" opacity={lit ? 0.9 : 0.45} />}
      <circle cx={x + w - ledR - 2.5} cy={y + ledR + 2} r={ledR} fill={LED[p.state]} stroke="#0b0f16" strokeWidth={0.6}
        style={lit ? { filter: `drop-shadow(0 0 2.5px ${LED[p.state]})` } : undefined} />
      {p.state === 'disabled' && <line x1={x + 3} y1={y + h - 3} x2={x + w - 3} y2={y + 3} stroke="#ef4444" strokeWidth={1.6} strokeLinecap="round" />}
      {(p.los ?? 0) > 0 && (
        <g><circle cx={x + 2} cy={y + 2} r={5.5} fill="#ef4444" stroke="#fff" strokeWidth={0.8} />
          <text x={x + 2} y={y + 4.6} textAnchor="middle" fontSize={7} fontWeight={700} fill="#fff">{p.los}</text></g>
      )}
      {(p.dg ?? 0) > 0 && (
        <g><circle cx={x + w - 2} cy={y + h - 2} r={5.5} fill="#7c3aed" stroke="#fff" strokeWidth={0.8} />
          <text x={x + w - 2} y={y + h + 0.6} textAnchor="middle" fontSize={7} fontWeight={700} fill="#fff">{p.dg}</text></g>
      )}
    </g>
  );
}

export function Screw({ cx, cy, r = 6 }: { cx: number; cy: number; r?: number }) {
  return (
    <g>
      <circle cx={cx} cy={cy} r={r} fill="#c4cad2" stroke="#7d8794" strokeWidth={1} />
      <line x1={cx - r * 0.6} y1={cy} x2={cx + r * 0.6} y2={cy} stroke="#6b7480" strokeWidth={1.2} />
      <line x1={cx} y1={cy - r * 0.6} x2={cx} y2={cy + r * 0.6} stroke="#6b7480" strokeWidth={1.2} />
    </g>
  );
}

export function Led({ cx, cy, on, color = '#22c55e', label, labelDx = 8, labelFill = '#2a3140' }: { cx: number; cy: number; on: boolean; color?: string; label?: string; labelDx?: number; labelFill?: string }) {
  return (
    <g>
      <circle cx={cx} cy={cy} r={3.2} fill={on ? color : '#566071'} stroke="#0b0f16" strokeWidth={0.6}
        style={on ? { filter: `drop-shadow(0 0 2px ${color})` } : undefined} />
      {label && <text x={cx + labelDx} y={cy + 3} fontSize={8} fontWeight={600} fill={labelFill}>{label}</text>}
    </g>
  );
}

/** Pelat kartu kosong (filler) dengan dua sekrup. */
export function Blank({ x, y, w, h, text }: { x: number; y: number; w: number; h: number; text?: string }) {
  return (
    <g>
      <rect x={x} y={y} width={w} height={h} rx={2} fill={SILVER} stroke={SILVER_DARK} strokeWidth={1.2} />
      <Screw cx={x + 14} cy={y + h / 2} r={Math.min(6, h / 4)} />
      <Screw cx={x + w - 14} cy={y + h / 2} r={Math.min(6, h / 4)} />
      {text && <text x={x + w / 2} y={y + h / 2 + 3} textAnchor="middle" fontSize={9} fill="#7d8794" fontWeight={600}>{text}</text>}
    </g>
  );
}

function portOrder(a: FpPort, b: FpPort) {
  return a.key.localeCompare(b.key, undefined, { numeric: true });
}

/* ───────────────────────── C320 (2U) ───────────────────────── */

function C320({ cards, fans, online, onPortClick }: Omit<Props, 'model'>) {
  const gid = useId();
  const pon = cards.filter(c => c.role === 'pon');
  const uplinks = cards.filter(c => c.role === 'uplink').sort((a, b) => a.slot - b.slot);
  const slotNos = Array.from(new Set([1, 2, ...pon.map(c => c.slot)])).sort((a, b) => a - b);
  const ROW = 92, X0 = 96, W = 884, TOP = 18, GAP = 8;
  const rows = slotNos.length;
  const bottomY = TOP + rows * (ROW + GAP);
  const H = bottomY + ROW + 30;
  const smxaSlots = Array.from(new Set([3, 4, ...uplinks.map(c => c.slot)])).sort((a, b) => a - b).slice(0, 2);
  const PRAM_W = 196, SMXA_W = 480;
  const anyFault = cards.some(c => c.present && !c.healthy);

  return (
    <svg viewBox={`0 0 1000 ${H}`} className="w-full h-auto" role="img" aria-label="Panel depan ZTE ZXA10 C320">
      <defs>
        <linearGradient id={`${gid}-n`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#32426f" /><stop offset="1" stopColor={NAVY_DARK} /></linearGradient>
        <linearGradient id={`${gid}-s`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#e6eaef" /><stop offset="1" stopColor={SILVER} /></linearGradient>
      </defs>
      {/* sasis */}
      <rect x={2} y={2} width={996} height={H - 4} rx={10} fill={`url(#${gid}-n)`} stroke="#10172b" strokeWidth={2} />
      {/* telinga rack */}
      {[TOP + 20, H - 50].map(y => <rect key={y} x={10} y={y} width={22} height={14} rx={7} fill="#0e1424" stroke="#4a5880" />)}
      {/* strip kiri: logo + LED + kipas */}
      <rect x={34} y={TOP - 4} width={52} height={H - TOP - 20} rx={4} fill="#1b2542" stroke="#10172b" />
      <text x={60} y={TOP + 20} textAnchor="middle" fontSize={17} fontWeight={800} fill="#fff">ZTE</text>
      <text x={60} y={TOP + 34} textAnchor="middle" fontSize={7.5} fill="#f59e0b" fontWeight={700}>ZXA10 C320</text>
      <Led cx={44} cy={TOP + 56} on={online} label="RUN" labelDx={8} labelFill="#cfd8ee" />
      <Led cx={44} cy={TOP + 72} on={anyFault || !online} color="#ef4444" label="ALM" labelDx={8} labelFill="#cfd8ee" />
      {fans.slice(0, 4).map((f, i) => (
        <g key={f.index}>
          <title>{f.tip}</title>
          <circle cx={60} cy={TOP + 112 + i * 26} r={9} fill="#0e1424" stroke="#4a5880" />
          <circle cx={60} cy={TOP + 112 + i * 26} r={3.4} fill={f.ok === null ? '#64748b' : f.ok ? '#22c55e' : '#ef4444'} />
        </g>
      ))}
      {fans.length > 0 && <text x={60} y={TOP + 96} textAnchor="middle" fontSize={7} fill="#9fb0d6" fontWeight={700}>FAN</text>}

      {/* baris kartu layanan (PON) */}
      {slotNos.map((no, i) => {
        const y = TOP + i * (ROW + GAP);
        const c = pon.find(p => p.slot === no);
        if (!c || !c.present) return <Blank key={no} x={X0} y={y} w={W} h={ROW} text={`SLOT ${no} — KOSONG`} />;
        const ports = [...c.ports].sort(portOrder);
        const pw = 38, pg = 5, gsz = 8, groupGap = 26;
        const groups = Math.ceil(ports.length / gsz) || 1;
        const startX = X0 + 78;
        return (
          <g key={no}>
            <rect x={X0} y={y} width={W} height={ROW} rx={2} fill={`url(#${gid}-s)`} stroke={SILVER_DARK} strokeWidth={1.2} />
            <Screw cx={X0 + 14} cy={y + 14} /><Screw cx={X0 + W - 14} cy={y + 14} />
            <Screw cx={X0 + 14} cy={y + ROW - 14} /><Screw cx={X0 + W - 14} cy={y + ROW - 14} />
            <text x={X0 + 30} y={y + ROW / 2 + 4} fontSize={13} fontWeight={800} fill="#1f2937" transform={`rotate(-90 ${X0 + 30} ${y + ROW / 2})`} textAnchor="middle">{c.type}</text>
            <Led cx={X0 + 52} cy={y + ROW / 2 - 8} on={c.healthy} label="RUN" />
            <Led cx={X0 + 52} cy={y + ROW / 2 + 10} on={!c.healthy} color="#ef4444" label="ALM" />
            {Array.from({ length: groups }, (_, g) => ports.slice(g * gsz, g * gsz + gsz).map((p, j) => (
              <Port key={p.key} p={p} card={c} onClick={onPortClick}
                x={startX + 70 + g * (gsz * (pw + pg) + groupGap) + j * (pw + pg)} y={y + 34} w={pw} h={34} />
            )))}
            {c.temp != null && c.temp >= 50 && (
              <text x={X0 + W - 30} y={y + ROW - 10} textAnchor="end" fontSize={9} fontWeight={700} fill={c.temp >= 55 ? '#dc2626' : '#d97706'}>{c.temp}°C</text>
            )}
          </g>
        );
      })}

      {/* baris bawah: PRAM (daya AC) + kartu SMXA slot 3/4 (kontrol + uplink + input DC menyatu di kartu) */}
      <g>
        <rect x={X0} y={bottomY} width={PRAM_W} height={ROW} rx={2} fill={`url(#${gid}-s)`} stroke={SILVER_DARK} strokeWidth={1.2} />
        <Screw cx={X0 + 14} cy={bottomY + 14} /><Screw cx={X0 + PRAM_W - 14} cy={bottomY + ROW - 14} />
        <text x={X0 + 26} y={bottomY + ROW / 2} fontSize={13} fontWeight={800} fill="#1f2937" transform={`rotate(-90 ${X0 + 26} ${bottomY + ROW / 2})`} textAnchor="middle">PRAM</text>
        <rect x={X0 + 44} y={bottomY + 24} width={62} height={44} rx={3} fill="#10151d" stroke="#5a6678" />
        <rect x={X0 + 54} y={bottomY + 35} width={42} height={22} rx={2} fill="#232b38" />
        <rect x={X0 + 114} y={bottomY + 30} width={30} height={32} rx={3} fill="#10151d" stroke="#5a6678" />
        <rect x={X0 + 120} y={bottomY + 36} width={18} height={20} rx={2} fill={online ? '#2f7d4f' : '#3a4454'} />
        <Led cx={X0 + 158} cy={bottomY + 34} on={online} label="RUN" labelDx={7} />
        <Led cx={X0 + 158} cy={bottomY + 52} on={!online} color="#ef4444" label="ALM" labelDx={7} />
      </g>
      {smxaSlots.map((no, i) => {
        const c = uplinks.find(u => u.slot === no);
        const x = X0 + PRAM_W + 8 + (i === 0 ? 0 : SMXA_W + 8);
        const w = i === 0 ? SMXA_W : W - PRAM_W - SMXA_W - 16;
        if (!c || !c.present) {
          return <Blank key={no} x={x} y={bottomY} w={w} h={ROW} text={`SLOT ${no} — KOSONG`} />;
        }
        const ports = [...c.ports].sort(portOrder).slice(0, 8);
        const dcX = x + 82;
        return (
          <g key={no}>
            <rect x={x} y={bottomY} width={w} height={ROW} rx={2} fill={`url(#${gid}-s)`} stroke={SILVER_DARK} strokeWidth={1.2} />
            <Screw cx={x + 14} cy={bottomY + 14} /><Screw cx={x + w - 14} cy={bottomY + ROW - 14} />
            <text x={x + 24} y={bottomY + ROW / 2} fontSize={12} fontWeight={800} fill="#1f2937" transform={`rotate(-90 ${x + 24} ${bottomY + ROW / 2})`} textAnchor="middle">{`${c.type} ${no}`}</text>
            <Led cx={x + 44} cy={bottomY + 30} on={c.healthy} label="RUN" labelDx={7} />
            <Led cx={x + 44} cy={bottomY + 48} on={!c.healthy} color="#ef4444" label="ALM" labelDx={7} />
            {/* input daya DC -48V menyatu di kartu */}
            <g>
              <title>{`Input daya DC -48V — ${c.type} slot ${no}`}</title>
              <rect x={dcX} y={bottomY + 30} width={62} height={30} rx={3} fill="#10151d" stroke="#5a6678" />
              {[0, 1, 2].map(k => <circle key={k} cx={dcX + 13 + k * 18} cy={bottomY + 45} r={5.5} fill="#c9a43a" />)}
              <text x={dcX + 31} y={bottomY + 74} textAnchor="middle" fontSize={7.5} fontWeight={700} fill="#2a3140">-48V RTN</text>
            </g>
            {/* dua baris seperti kartu SMXA asli: 10G (XGE) di atas, GE di bawah (port slot 3 dan 4 digabung dalam satu kartu) */}
            {(['xge', 'ge'] as const).map((k, row) => ports.filter(p => (k === 'xge') === (p.kind === 'xge')).map((p, j) => (
              <Port key={p.key} p={p} card={c} onClick={onPortClick}
                x={dcX + 74 + j * 40} y={bottomY + (row === 0 ? 24 : 60)} w={35} h={24} fontSize={7.5} />
            )))}
            {c.temp != null && c.temp >= 50 && (
              <text x={x + w - 28} y={bottomY + ROW - 10} textAnchor="end" fontSize={9} fontWeight={700} fill={c.temp >= 55 ? '#dc2626' : '#d97706'}>{c.temp}°C</text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

/* ───────────────────────── C300 (sasis vertikal) ───────────────────────── */

function C300({ cards, fans, online, onPortClick }: Omit<Props, 'model'>) {
  const gid = useId();
  const bySlot = (n: number) => cards.find(c => c.slot === n);
  const CW = 46, SW = 54, TOPH = 48, CH = 340, PAD = 14;
  const mid = Array.from({ length: 17 }, (_, i) => i + 2);
  const totalW = PAD * 2 + SW + mid.length * CW + SW;
  const H = TOPH + CH + 54;

  const renderCard = (c: FpCard | undefined, x: number, y: number, w: number, h: number, n: number | string) => {
    if (!c || !c.present) return <Blank key={`b-${n}-${y}`} x={x} y={y} w={w - 2} h={h} />;
    const ports = [...c.ports].sort(portOrder);
    const avail = h - 52;
    const step = Math.max(11, Math.min(26, avail / Math.max(ports.length, 1)));
    const ph = Math.min(18, step - 3);
    return (
      <g key={`c-${c.slot}`}>
        <rect x={x} y={y} width={w - 2} height={h} rx={2} fill={`url(#${gid}-s)`} stroke={SILVER_DARK} strokeWidth={1.2} />
        <rect x={x + 3} y={y + 3} width={w - 8} height={17} rx={2} fill="#1d4f9c" />
        <text x={x + (w - 2) / 2} y={y + 15} textAnchor="middle" fontSize={8.5} fontWeight={800} fill="#fff">{c.type.slice(0, 6)}</text>
        <Led cx={x + 10} cy={y + 30} on={c.healthy} />
        <Led cx={x + w - 14} cy={y + 30} on={!c.healthy} color="#ef4444" />
        {ports.map((p, j) => (
          <Port key={p.key} p={p} card={c} onClick={onPortClick} labelAbove={false}
            x={x + 6} y={y + 42 + j * step} w={w - 14} h={ph} />
        ))}
        {c.temp != null && c.temp >= 50 && (
          <text x={x + (w - 2) / 2} y={y + h - 6} textAnchor="middle" fontSize={8} fontWeight={700} fill={c.temp >= 55 ? '#dc2626' : '#d97706'}>{c.temp}°</text>
        )}
      </g>
    );
  };

  const stacked = (a: number, b: number, x: number) => (
    <g>
      {renderCard(bySlot(a), x, TOPH, SW, CH / 2 - 2, a)}
      {renderCard(bySlot(b), x, TOPH + CH / 2 + 2, SW, CH / 2 - 2, b)}
    </g>
  );

  return (
    <svg viewBox={`0 0 ${totalW} ${H}`} className="w-full h-auto" style={{ minWidth: 640 }} role="img" aria-label="Panel depan ZTE ZXA10 C300">
      <defs>
        <linearGradient id={`${gid}-n`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#32426f" /><stop offset="1" stopColor={NAVY_DARK} /></linearGradient>
        <linearGradient id={`${gid}-s`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#e6eaef" /><stop offset="1" stopColor={SILVER} /></linearGradient>
      </defs>
      <rect x={2} y={2} width={totalW - 4} height={H - 4} rx={8} fill={`url(#${gid}-n)`} stroke="#10172b" strokeWidth={2} />
      <text x={PAD + 8} y={30} fontSize={20} fontWeight={800} fill="#fff">ZTE</text>
      <text x={totalW / 2} y={31} textAnchor="middle" fontSize={17} fontWeight={800} fill="#fff" fontStyle="italic">ZXA10 C300</text>
      <rect x={totalW / 2 + 70} y={15} width={34} height={17} rx={3} fill="#1d7bd8" />
      <text x={totalW / 2 + 87} y={27.5} textAnchor="middle" fontSize={10} fontWeight={800} fill="#fff">OLT</text>
      {/* kipas */}
      {fans.slice(0, 6).map((f, i) => (
        <g key={f.index}><title>{f.tip}</title>
          <circle cx={totalW - PAD - 14 - i * 22} cy={24} r={8} fill="#0e1424" stroke="#4a5880" />
          <circle cx={totalW - PAD - 14 - i * 22} cy={24} r={3} fill={f.ok === null ? '#64748b' : f.ok ? '#22c55e' : '#ef4444'} />
        </g>
      ))}
      <Led cx={PAD + 70} cy={24} on={online} label="RUN" labelFill="#cfd8ee" />

      {stacked(0, 1, PAD)}
      {mid.map((n, i) => renderCard(bySlot(n), PAD + SW + i * CW, TOPH, CW, CH, n))}
      {stacked(19, 20, PAD + SW + mid.length * CW)}

      {/* nomor slot */}
      <text x={PAD + SW / 2} y={TOPH + CH + 16} textAnchor="middle" fontSize={9} fill="#cfd8ee" fontWeight={600}>0/1</text>
      {mid.map((n, i) => <text key={n} x={PAD + SW + i * CW + CW / 2} y={TOPH + CH + 16} textAnchor="middle" fontSize={9} fill="#cfd8ee" fontWeight={600}>{n}</text>)}
      <text x={PAD + SW + mid.length * CW + SW / 2} y={TOPH + CH + 16} textAnchor="middle" fontSize={9} fill="#cfd8ee" fontWeight={600}>19/20</text>
    </svg>
  );
}

export function OltFaceplate({ model, ...rest }: Props) {
  return (
    <div className="w-full overflow-x-auto">
      {model === 'C320' ? <C320 {...rest} /> : <C300 {...rest} />}
    </div>
  );
}

/** Legenda warna LED yang dipakai faceplate. */
export function FaceplateLegend() {
  const items: [FpState, string][] = [
    ['online', 'Aktif (ONU online)'], ['partial', 'Sebagian ONU online'], ['down', 'ONU ada, semua offline / link down'],
    ['idle', 'Aktif, belum ada ONU'], ['disabled', 'Nonaktif (admin down)'],
  ];
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-tx2 px-1 pt-2">
      {items.map(([s, l]) => (
        <span key={s} className="inline-flex items-center gap-1.5">
          <svg width={12} height={12} aria-hidden><circle cx={6} cy={6} r={4.5} fill={LED[s]} stroke="#6b7480" strokeWidth={0.8} />
            {s === 'disabled' && <line x1={2} y1={10} x2={10} y2={2} stroke="#ef4444" strokeWidth={1.4} />}</svg>
          {l}
        </span>
      ))}
    </div>
  );
}
