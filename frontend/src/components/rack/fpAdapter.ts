/** Adapter data rack ternormalisasi (/api/olt/:id/rack) → model faceplate generik. */
import type { SlotCard, CardPort, FanStatus } from '../../types/rack';
import type { FpCard, FpFan, FpPort } from './OltFaceplate';
import { ponState, linkState } from './faceplateState';

const CONTROL = /MCU|SCU|MPU|SMX|HUV|CONTROL|MAIN|SRU|SCUN|MCUD/;
const POWER = /PWR|PSU|POWER|PRA|PRW|PAM/;

export function uplinkKind(p: CardPort): 'ge' | 'xge' {
  return /10g|xge|xgei|sfp\+|ten ?gig/i.test(p.description || '') ? 'xge' : 'ge';
}

export function rackToFpCards(slots: SlotCard[]): FpCard[] {
  const cards: FpCard[] = slots.map(sl => {
    const ct = (sl.cardType ?? '').toUpperCase();
    const hasUp = sl.ports.some(p => p.isUplink);
    const role: FpCard['role'] = POWER.test(ct) && sl.ports.length === 0 ? 'power'
      : hasUp || CONTROL.test(ct) ? 'uplink' : sl.ports.length > 0 ? 'pon' : 'other';
    const ports: FpPort[] = sl.ports.filter(p => p.portIndex >= 0).map(p => {
      const name = p.description ? ` — ${p.description}` : '';
      if (p.isUplink) {
        const kind = uplinkKind(p);
        return { key: `${kind === 'xge' ? 1 : 0}${String(p.portIndex).padStart(3, '0')}`, label: `${kind === 'xge' ? '10G' : 'GE'}${p.portIndex}`,
          kind, state: linkState(p.adminUp === false, p.operUp), tip: `Uplink ${sl.slotIndex}/${p.portIndex}${name}`, ref: p } as FpPort;
      }
      return { key: String(p.portIndex).padStart(3, '0'), label: String(p.portIndex), kind: 'pon',
        state: ponState(p.adminUp === false, p.total, p.online), los: p.los, dg: p.dyinggasp,
        tip: `PON ${sl.slotIndex}/${p.portIndex}${name}\nONU: ${p.online}/${p.total}${p.los > 0 ? ` · LOS ${p.los}` : ''}${p.dyinggasp > 0 ? ` · DG ${p.dyinggasp}` : ''}`, ref: p } as FpPort;
    });
    return { slot: sl.slotIndex, type: sl.cardType ?? '', present: sl.isPresent, role,
      healthy: sl.isPresent && sl.cardStatus === 'inservice', temp: sl.temperature, ports, ref: sl };
  });
  // Label uplink ganda antar-kartu dibedakan dengan nomor slot.
  const seen = new Map<string, number>();
  cards.forEach(c => c.ports.forEach(p => { if (p.kind !== 'pon') seen.set(p.label, (seen.get(p.label) ?? 0) + 1); }));
  cards.forEach(c => c.ports.forEach(p => { if (p.kind !== 'pon' && (seen.get(p.label) ?? 0) > 1) p.label = `${p.label}.${c.slot}`; }));
  return cards;
}

export function rackFansToFp(fans: FanStatus[]): FpFan[] {
  return fans.map(f => ({ index: f.index, ok: f.status === 'active' ? true : f.status === 'inactive' ? false : null,
    tip: `FAN ${f.index}: ${f.status}${f.rpm != null ? ` · ${f.rpm} RPM` : ''}` }));
}

export function readRackView(): 'real' | 'classic' {
  try { return localStorage.getItem('rack-view') === 'classic' ? 'classic' : 'real'; } catch { return 'real'; }
}
export function writeRackView(v: 'real' | 'classic') {
  try { localStorage.setItem('rack-view', v); } catch { /* abaikan */ }
}
