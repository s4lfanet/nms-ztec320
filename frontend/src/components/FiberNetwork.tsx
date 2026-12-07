/**
 * Ilustrasi jaringan serat optik untuk halaman masuk: OLT → splitter → ODP → ONU.
 * Cahaya biru mengalir turun (downstream), cahaya kuning naik (upstream).
 * Gerak berhenti jika pengguna meminta reduced motion (lihat auth.css).
 */
import '../auth.css';

interface Run { d: string; down: number; up?: number; delay: number }

// Tiap jalur: kurva bezier sedikit tidak simetris supaya terlihat digambar tangan.
const RUNS: Run[] = [
  { d: 'M135 124 C135 190 320 170 320 241', down: 3.2, delay: 0 },
  { d: 'M320 259 C320 330 170 325 170 413', down: 3.6, up: 6.1, delay: 0.5 },
  { d: 'M320 259 C320 330 470 305 470 393', down: 4.1, up: 7.4, delay: 1.1 },
  { d: 'M170 427 C165 500 95 520 92 592', down: 3.0, up: 5.2, delay: 1.6 },
  { d: 'M170 427 C175 520 188 560 190 632', down: 3.9, delay: 2.0 },
  { d: 'M170 427 C190 500 270 530 282 582', down: 3.4, up: 6.6, delay: 0.9 },
  { d: 'M470 407 C465 480 405 540 402 602', down: 3.7, up: 5.8, delay: 1.9 },
  { d: 'M470 407 C478 520 515 570 522 642', down: 4.3, delay: 0.3 },
  { d: 'M470 407 C490 470 570 500 580 562', down: 3.3, up: 7.0, delay: 1.3 },
];

const ONUS: { x: number; y: number; cls: string }[] = [
  { x: 92, y: 600, cls: '' }, { x: 190, y: 640, cls: 'flap' }, { x: 282, y: 590, cls: '' },
  { x: 402, y: 610, cls: '' }, { x: 522, y: 650, cls: 'slow' }, { x: 580, y: 570, cls: '' },
];

export function FiberNetwork({ className, fit = 'meet', viewBox = '0 -60 640 820' }: { className?: string; fit?: 'meet' | 'slice'; viewBox?: string }) {
  return (
    <svg
      className={`fiber-net ${className ?? ''}`}
      viewBox={viewBox}
      preserveAspectRatio={`xMidYMid ${fit}`}
      aria-hidden="true"
      focusable="false"
    >
      {/* jalur serat: digambar sekali saat halaman dibuka */}
      {RUNS.map((r, i) => (
        <path key={`f${i}`} className="fiber" d={r.d} pathLength={100} style={{ animationDelay: `${i * 0.12}s` }} />
      ))}
      {/* cahaya downstream (biru) dan upstream (kuning) */}
      {RUNS.map((r, i) => (
        <path key={`d${i}`} className="pulse down" d={r.d} pathLength={100}
          style={{ ['--dur' as string]: `${r.down}s`, ['--delay' as string]: `${2.2 + r.delay}s` }} />
      ))}
      {RUNS.filter(r => r.up).map((r, i) => (
        <path key={`u${i}`} className="pulse up" d={r.d} pathLength={100}
          style={{ ['--dur' as string]: `${r.up}s`, ['--delay' as string]: `${3 + r.delay}s` }} />
      ))}

      {/* OLT */}
      <g className="node-in">
        <rect x="60" y="70" width="150" height="54" rx="4" className="olt-body" />
        <text x="76" y="92" className="olt-label">OLT</text>
        {[0, 1, 2, 3].map(i => (
          <rect key={i} x={76 + i * 22} y={102} width="12" height="6" rx="1" className={`port p${i}`} />
        ))}
      </g>

      {/* splitter dan ODP */}
      <circle cx="320" cy="250" r="9" className="split" />
      <circle cx="170" cy="420" r="7" className="split" />
      <circle cx="470" cy="400" r="7" className="split" />
      <text x="336" y="246" className="tag">splitter</text>
      <text x="184" y="408" className="tag">ODP</text>
      <text x="484" y="388" className="tag">ODP</text>

      {/* ONU pelanggan */}
      {ONUS.map((o, i) => (
        <g key={i} className="node-in" style={{ animationDelay: `${0.8 + i * 0.1}s` }}>
          <rect x={o.x - 11} y={o.y - 8} width="22" height="16" rx="3" className="onu-body" />
          <circle cx={o.x} cy={o.y} r="3" className={`dot ${o.cls}`} />
        </g>
      ))}
    </svg>
  );
}
