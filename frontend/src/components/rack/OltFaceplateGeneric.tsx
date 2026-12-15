/**
 * GenericFaceplate — panel depan OLT realistis (SVG) untuk model selain ZTE C320/C300:
 *   - box   : kotak 1U/2U (HiOSO, HSGQ, VSOL, C-Data, BDCOM, Raisecom, Dasan)
 *   - cage-h: chassis slot mendatar (ZTE C300 Mini, Huawei MA5608T, FiberHome AN5516-04)
 *   - cage-v: chassis slot berdiri (ZTE C600/C650, Huawei MA5683T, FiberHome AN5516-06)
 * Jumlah slot/port diambil dari data perangkat, bukan angka tetap; tata letak mengikuti
 * spesifikasi umum tiap keluarga produk. Status LED sama dengan faceplate C320/C300.
 */
import type { FpCard, FpFan, FpPort } from './OltFaceplate';
import { Port, Screw, Led, Blank } from './OltFaceplate';
import { brandOf, pickLayout, type FpLayout, type BrandTheme } from './faceplateLayout';

export interface GenericProps {
  vendor?: string | null;
  model?: string | null;
  layout?: FpLayout;
  cards: FpCard[];
  fans: FpFan[];
  online: boolean;
  onPortClick?: (card: FpCard, port: FpPort) => void;
}

const byKey = (a: FpPort, b: FpPort) => a.key.localeCompare(b.key, undefined, { numeric: true });
const EAR = 24;

function Ears({ w, h }: { w: number; h: number }) {
  return (
    <g>
      <rect x={0} y={0} width={EAR} height={h} fill="#aeb6c1" stroke="#7d8794" />
      <rect x={w - EAR} y={0} width={EAR} height={h} fill="#aeb6c1" stroke="#7d8794" />
      {[h * 0.25, h * 0.75].map(y => (
        <g key={y}><Screw cx={EAR / 2} cy={y} r={5} /><Screw cx={w - EAR / 2} cy={y} r={5} /></g>
      ))}
    </g>
  );
}

function Fans({ fans, x, y, ink }: { fans: FpFan[]; x: number; y: number; ink: string }) {
  if (!fans.length) return null;
  return (
    <g>
      <text x={x} y={y + 3} fontSize={8} fontWeight={600} fill={ink}>FAN</text>
      {fans.slice(0, 8).map((f, i) => (
        <g key={f.index}><title>{f.tip}</title>
          <Led cx={x + 30 + i * 12} cy={y} on={f.ok === true} color={f.ok === false ? '#ef4444' : '#22c55e'} /></g>
      ))}
    </g>
  );
}

function Brand({ th, model, x, y }: { th: BrandTheme; model?: string | null; x: number; y: number }) {
  return (
    <g>
      <rect x={x} y={y - 14} width={4} height={32} fill={th.accent} />
      <text x={x + 12} y={y + 2} fontSize={15} fontWeight={800} fill={th.ink} letterSpacing={0.5}>{th.name}</text>
      {model && <text x={x + 12} y={y + 16} fontSize={9.5} fontWeight={600} fill={th.ink} opacity={0.75}>{model}</text>}
    </g>
  );
}

/* ───────────────────────── Box 1U/2U ───────────────────────── */

function Box({ vendor, model, cards, fans, online, onPortClick }: GenericProps) {
  const th = brandOf(vendor);
  const all = cards.filter(c => c.present).flatMap(c => c.ports.map(p => ({ c, p })));
  const pon = all.filter(x => x.p.kind === 'pon').sort((a, b) => byKey(a.p, b.p));
  const xge = all.filter(x => x.p.kind === 'xge').sort((a, b) => byKey(a.p, b.p));
  const ge = all.filter(x => x.p.kind === 'ge').sort((a, b) => byKey(a.p, b.p));
  const PITCH = 40, PW = 35, PH = 24, ROW = PH + 24;
  const perRow = pon.length > 8 ? 8 : Math.max(pon.length, 1);
  const ponRows = Math.max(1, Math.ceil(pon.length / perRow));
  const upRows = [xge, ge].filter(r => r.length > 0);
  const upCols = Math.max(0, ...upRows.map(r => r.length));
  const LEFT = EAR + 168, GAP = 34, PWR = 84;
  const ponW = perRow * PITCH;
  const upX = LEFT + ponW + GAP;
  const W = upX + (upCols ? upCols * PITCH + GAP : 0) + PWR + EAR + 8;
  const H = Math.max(104, 30 + Math.max(ponRows, upRows.length) * ROW + 14);
  const anyFault = cards.some(c => c.present && !c.healthy);
  const tag = `${model ?? ''}`.trim();
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ minWidth: Math.min(W, 760), maxWidth: W }} role="group" aria-label={`Panel depan ${th.name} ${tag}`}>
      <rect x={0} y={0} width={W} height={H} rx={3} fill={th.body} stroke="#0b0f16" strokeWidth={1.5} />
      <Ears w={W} h={H} />
      <rect x={EAR} y={0} width={W - EAR * 2} height={4} fill={th.accent} />
      <Brand th={th} model={tag} x={EAR + 14} y={36} />
      <g>
        <Led cx={EAR + 22} cy={H - 40} on={online} label="PWR" labelFill={th.ink} />
        <Led cx={EAR + 72} cy={H - 40} on={online} label="RUN" labelFill={th.ink} />
        <Led cx={EAR + 122} cy={H - 40} on={anyFault} color="#ef4444" label="ALM" labelFill={th.ink} />
      </g>
      <Fans fans={fans} x={EAR + 14} y={H - 20} ink={th.ink} />
      {/* PON */}
      <text x={LEFT} y={20} fontSize={9} fontWeight={700} fill={th.ink} opacity={0.8}>PON</text>
      {pon.map(({ c, p }, i) => (
        <Port key={`${c.slot}-${p.key}`} p={p} card={c} onClick={onPortClick} labelAbove
          x={LEFT + (i % perRow) * PITCH} y={34 + Math.floor(i / perRow) * ROW} w={PW} h={PH} fontSize={9} labelFill={th.ink} />
      ))}
      {/* Uplink */}
      {upCols > 0 && (
        <g>
          <line x1={upX - GAP / 2} y1={12} x2={upX - GAP / 2} y2={H - 12} stroke={th.ink} opacity={0.25} />
          <text x={upX} y={20} fontSize={9} fontWeight={700} fill={th.ink} opacity={0.8}>UPLINK</text>
          {upRows.map((row, r) => row.map(({ c, p }, j) => (
            <Port key={`${c.slot}-${p.key}`} p={p} card={c} onClick={onPortClick}
              x={upX + j * PITCH} y={34 + r * ROW} w={PW} h={PH} fontSize={7.5} labelFill={th.ink} />
          )))}
        </g>
      )}
      {/* catu daya */}
      <g>
        <rect x={W - EAR - PWR - 4} y={14} width={PWR} height={H - 28} rx={3} fill="#b8bfc9" stroke="#7d8794" />
        <rect x={W - EAR - PWR + 10} y={H / 2 - 12} width={PWR - 28} height={24} rx={2} fill="#10151d" stroke="#566071" />
        <text x={W - EAR - PWR / 2 - 4} y={H - 22} textAnchor="middle" fontSize={8} fontWeight={700} fill="#3a4454">AC / DC</text>
      </g>
    </svg>
  );
}


/* ───────────────────────── HiOSO kotak lebar 1U (HA73xx) ───────────────────────── */

function Decor({ x, y, w, h, label }: { x: number; y: number; w: number; h: number; label: string }) {
  return (
    <g>
      <rect x={x} y={y} width={w} height={h} rx={2} fill="#14171c" stroke="#6b7480" strokeWidth={1.1} />
      <rect x={x + 4} y={y + 4} width={w - 8} height={h - 10} rx={1.5} fill="#22272f" />
      <text x={x + w / 2} y={y + h + 11} textAnchor="middle" fontSize={7} fontWeight={600} fill="#aab2bd">{label}</text>
    </g>
  );
}

function BoxWide({ model, cards, fans, online, onPortClick }: GenericProps) {
  const th = brandOf('hioso');
  const all = cards.filter(c => c.present).flatMap(c => c.ports.map(p => ({ c, p })));
  const pon = all.filter(x => x.p.kind === 'pon').sort((a, b) => byKey(a.p, b.p));
  const up = [...all.filter(x => x.p.kind === 'ge'), ...all.filter(x => x.p.kind === 'xge')].map(x => x).sort((a, b) => byKey(a.p, b.p));
  const PITCH = 50, PW = 44, PH = 26, Y = 46;
  const x0 = 120;
  const upX = x0 + pon.length * PITCH + 28;
  const decX = upX + up.length * PITCH + 24;
  const W = decX + 56 + 14 + 100 + 14 + 22 + 190;
  const H = 108;
  const anyFault = cards.some(c => c.present && !c.healthy);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ minWidth: Math.min(W, 760), maxWidth: W }} role="group" aria-label={`Panel depan HiOSO ${model ?? ''}`}>
      <rect x={0} y={0} width={W} height={H} rx={5} fill="#2b2e33" stroke="#0b0f16" strokeWidth={1.5} />
      <rect x={0} y={0} width={W} height={15} rx={5} fill="#3b4047" />
      <text x={24} y={44} fontSize={9} fontWeight={800} fontStyle="italic" fill="#d5d9df">GEPON OLT</text>
      <Led cx={30} cy={62} on={online} label="PWR" labelFill="#d5d9df" />
      <Led cx={30} cy={78} on={online} label="RUN" labelFill="#d5d9df" />
      <Led cx={72} cy={62} on={anyFault} color="#ef4444" label="ALM" labelFill="#d5d9df" />
      {fans.length > 0 && <Led cx={72} cy={78} on={fans.every(f => f.ok !== false)} label="FAN" labelFill="#d5d9df" />}
      <text x={x0} y={30} fontSize={8.5} fontWeight={700} fill="#aab2bd">PON</text>
      {pon.map(({ c, p }, i) => (
        <Port key={`${c.slot}-${p.key}`} p={p} card={c} onClick={onPortClick} x={x0 + i * PITCH} y={Y} w={PW} h={PH} fontSize={8.5} labelFill="#d5d9df" />
      ))}
      {up.length > 0 && <text x={upX} y={30} fontSize={8.5} fontWeight={700} fill="#aab2bd">UPLINK</text>}
      {up.map(({ c, p }, i) => (
        <Port key={`${c.slot}-${p.key}`} p={p} card={c} onClick={onPortClick} x={upX + i * PITCH} y={Y} w={PW} h={PH} fontSize={7.5} labelFill="#d5d9df" />
      ))}
      <Decor x={decX} y={Y} w={56} h={PH} label="MGMT" />
      <Decor x={decX + 70} y={Y} w={44} h={PH} label="CONSOLE" />
      <Decor x={decX + 118} y={Y} w={34} h={PH} label="USB" />
      <circle cx={decX + 176} cy={Y + 14} r={3.5} fill="#0b0f16" stroke="#6b7480" />
      <text x={decX + 176} y={Y + PH + 11} textAnchor="middle" fontSize={7} fontWeight={600} fill="#aab2bd">RESET</text>
      <text x={W - 24} y={50} textAnchor="end" fontSize={9} fontWeight={600} fill="#d5d9df">{model ?? ''}</text>
      <text x={W - 24} y={78} textAnchor="end" fontSize={22} fontWeight={800} fill="#f3f5f8">{th.name}</text>
    </svg>
  );
}

/* ───────────────────────── Chassis slot ───────────────────────── */

function cardTone(c: FpCard, th: BrandTheme) {
  if (!c.present) return { fill: '#d5dae1', ink: '#7d8794' };
  if (c.role === 'uplink') return { fill: th.body === '#1b2542' ? '#26345e' : '#37404c', ink: '#e9edf2' };
  if (c.role === 'power') return { fill: '#4b5563', ink: '#e9edf2' };
  return { fill: '#2f3947', ink: '#e9edf2' };
}

function sorted(c: FpCard) {
  return [...c.ports].sort((a, b) => (a.kind === 'pon' ? 0 : a.kind === 'xge' ? 1 : 2) - (b.kind === 'pon' ? 0 : b.kind === 'xge' ? 1 : 2) || byKey(a, b));
}

function CageH({ vendor, model, cards, fans, online, onPortClick }: GenericProps) {
  const th = brandOf(vendor);
  const list = [...cards].sort((a, b) => a.slot - b.slot);
  const maxPorts = Math.max(8, ...list.map(c => c.ports.length));
  const LABEL = 92, W = 940, HEAD = 46, ROW = 64;
  const avail = W - EAR * 2 - LABEL - 36;
  const pitch = Math.min(48, Math.floor(avail / maxPorts));
  const pw = pitch - 5;
  const H = HEAD + list.length * ROW + 12;
  const anyFault = list.some(c => c.present && !c.healthy);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ minWidth: 640, maxWidth: W }} role="group" aria-label={`Chassis ${th.name} ${model ?? ''}`}>
      <rect x={0} y={0} width={W} height={H} rx={3} fill={th.body} stroke="#0b0f16" strokeWidth={1.5} />
      <Ears w={W} h={H} />
      <rect x={EAR} y={0} width={W - EAR * 2} height={4} fill={th.accent} />
      <Brand th={th} model={model} x={EAR + 14} y={24} />
      <Led cx={W - EAR - 200} cy={22} on={online} label="RUN" labelFill={th.ink} />
      <Led cx={W - EAR - 150} cy={22} on={anyFault} color="#ef4444" label="ALM" labelFill={th.ink} />
      <Fans fans={fans} x={W - EAR - 100} y={22} ink={th.ink} />
      {list.map((c, i) => {
        const y = HEAD + i * ROW, tone = cardTone(c, th);
        if (!c.present) return <Blank key={c.slot} x={EAR + 8} y={y + 4} w={W - EAR * 2 - 16} h={ROW - 8} text={`SLOT ${c.slot} — KOSONG`} />;
        const ports = sorted(c);
        return (
          <g key={c.slot}>
            <rect x={EAR + 8} y={y + 4} width={W - EAR * 2 - 16} height={ROW - 8} rx={2} fill={tone.fill} stroke="#0b0f16" />
            <text x={EAR + 18} y={y + 28} fontSize={11} fontWeight={800} fill={tone.ink}>{c.type || 'CARD'}</text>
            <text x={EAR + 18} y={y + 42} fontSize={9} fill={tone.ink} opacity={0.75}>SLOT {c.slot}{c.temp != null ? ` · ${c.temp}°C` : ''}</text>
            <Led cx={EAR + LABEL - 10} cy={y + 14} on={c.healthy} color={c.healthy ? '#22c55e' : '#ef4444'} />
            {ports.map((p, j) => (
              <Port key={p.key} p={p} card={c} onClick={onPortClick} labelAbove={false}
                x={EAR + LABEL + 8 + j * pitch} y={y + 20} w={pw} h={24} fontSize={8} />
            ))}
            {ports.map((p, j) => (
              <text key={`l${p.key}`} x={EAR + LABEL + 8 + j * pitch + pw / 2} y={y + 17} textAnchor="middle" fontSize={7.5} fontWeight={600} fill={tone.ink}>{p.label}</text>
            ))}
          </g>
        );
      })}
    </svg>
  );
}

function CageV({ vendor, model, cards, fans, online, onPortClick }: GenericProps) {
  const th = brandOf(vendor);
  const list = [...cards].sort((a, b) => a.slot - b.slot);
  const CW = 54, GAP = 4, HEAD = 46, PH = 17, PP = 20;
  const maxPorts = Math.max(8, ...list.map(c => c.ports.length));
  const bodyH = 34 + maxPorts * PP + 30;
  const W = EAR * 2 + 16 + list.length * (CW + GAP);
  const H = HEAD + bodyH + 12;
  const anyFault = list.some(c => c.present && !c.healthy);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ minWidth: Math.min(W, 760), maxWidth: Math.max(W, 760) }} role="group" aria-label={`Chassis ${th.name} ${model ?? ''}`}>
      <rect x={0} y={0} width={W} height={H} rx={3} fill={th.body} stroke="#0b0f16" strokeWidth={1.5} />
      <Ears w={W} h={H} />
      <rect x={EAR} y={0} width={W - EAR * 2} height={4} fill={th.accent} />
      <Brand th={th} model={model} x={EAR + 14} y={24} />
      <Led cx={W - EAR - 190} cy={22} on={online} label="RUN" labelFill={th.ink} />
      <Led cx={W - EAR - 140} cy={22} on={anyFault} color="#ef4444" label="ALM" labelFill={th.ink} />
      <Fans fans={fans} x={W - EAR - 90} y={22} ink={th.ink} />
      {list.map((c, i) => {
        const x = EAR + 8 + i * (CW + GAP), y = HEAD, tone = cardTone(c, th);
        if (!c.present) return (
          <g key={c.slot}>
            <rect x={x} y={y} width={CW} height={bodyH} rx={2} fill="#d5dae1" stroke="#aab2bd" />
            <Screw cx={x + CW / 2} cy={y + 12} r={5} /><Screw cx={x + CW / 2} cy={y + bodyH - 28} r={5} />
            <text x={x + CW / 2} y={y + bodyH - 10} textAnchor="middle" fontSize={9} fontWeight={600} fill="#cfd8ee" />
            <text x={x + CW / 2} y={y + bodyH + 10} textAnchor="middle" fontSize={9} fontWeight={600} fill="#cfd8ee">{c.slot}</text>
          </g>
        );
        const ports = sorted(c);
        return (
          <g key={c.slot}>
            <rect x={x} y={y} width={CW} height={bodyH} rx={2} fill={tone.fill} stroke="#0b0f16" />
            <text x={x + CW / 2} y={y + 13} textAnchor="middle" fontSize={8} fontWeight={800} fill={tone.ink}>{(c.type || 'CARD').slice(0, 8)}</text>
            <Led cx={x + 9} cy={y + 24} on={c.healthy} color={c.healthy ? '#22c55e' : '#ef4444'} />
            {c.temp != null && <text x={x + CW - 5} y={y + 27} textAnchor="end" fontSize={7} fill={tone.ink} opacity={0.75}>{c.temp}°</text>}
            {ports.map((p, j) => (
              <g key={p.key}>
                <Port p={p} card={c} onClick={onPortClick} labelAbove={false} x={x + 6} y={y + 34 + j * PP} w={CW - 12} h={PH} fontSize={7} />
                <text x={x + 10} y={y + 34 + j * PP + (p.kind === 'pon' ? 11.5 : 8.2)} fontSize={p.kind === 'pon' ? 7 : 6.2} fontWeight={600} fill="#9aa6b8" pointerEvents="none">{p.label}</text>
              </g>
            ))}
            <text x={x + CW / 2} y={y + bodyH + 10} textAnchor="middle" fontSize={9} fontWeight={600} fill={th.ink}>{c.slot}</text>
          </g>
        );
      })}
    </svg>
  );
}

function wideHioso(p: GenericProps) {
  if (brandOf(p.vendor).name !== 'HiOSO') return false;
  const pon = p.cards.filter(c => c.present).flatMap(c => c.ports).filter(x => x.kind === 'pon').length;
  return pon > 0 && pon <= 8;
}

export function GenericFaceplate(props: GenericProps) {
  const layout = props.layout ?? pickLayout(props.vendor, props.model, props.cards.length);
  return (
    <div className="w-full overflow-x-auto" data-layout={layout}>
      {layout === 'box' && wideHioso(props) ? <BoxWide {...props} /> : layout === 'cage-h' ? <CageH {...props} /> : layout === 'cage-v' ? <CageV {...props} /> : <Box {...props} />}
    </div>
  );
}
