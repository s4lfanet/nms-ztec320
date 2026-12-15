import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { OltFaceplate, type FpCard, type FpPort } from '../components/rack/OltFaceplate';
import { ponState, linkState } from '../components/rack/faceplateState';

const port = (n: number, state: FpPort['state'], extra: Partial<FpPort> = {}): FpPort => ({
  key: String(n).padStart(3, '0'), label: String(n), kind: 'pon', state, tip: `PON 1/${n}`, ref: { n }, ...extra,
});
const gtgh: FpCard = {
  slot: 1, type: 'GTGH', present: true, role: 'pon', healthy: true, ref: 's1',
  ports: [port(1, 'online'), port(2, 'idle'), port(3, 'disabled'), port(4, 'down', { los: 3 })],
};
const smxa: FpCard = {
  slot: 3, type: 'SMXA', present: true, role: 'uplink', healthy: true, ref: 's3',
  ports: [{ key: '001', label: 'GE1', kind: 'ge', state: 'online', tip: 'GE1', ref: 'g1' }],
};

describe('status LED port', () => {
  it('PON: nonaktif, tanpa ONU, sebagian, semua online, semua offline', () => {
    expect(ponState(true, 5, 5)).toBe('disabled');
    expect(ponState(false, 0, 0)).toBe('idle');
    expect(ponState(false, 10, 4)).toBe('partial');
    expect(ponState(false, 10, 10)).toBe('online');
    expect(ponState(false, 10, 0)).toBe('down');
  });
  it('uplink: admin down, link up, link down, tidak diketahui', () => {
    expect(linkState(true, true)).toBe('disabled');
    expect(linkState(false, true)).toBe('online');
    expect(linkState(false, false)).toBe('down');
    expect(linkState(false, null)).toBe('unknown');
  });
});

describe('OltFaceplate', () => {
  it('C320 menggambar tiap port dan memanggil callback saat diklik', () => {
    const onPortClick = vi.fn();
    render(<OltFaceplate model="C320" cards={[gtgh, smxa]} fans={[]} online onPortClick={onPortClick} />);
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(5); // 4 PON + 1 uplink
    fireEvent.click(screen.getByLabelText(/GTGH 1 port 1:/));
    expect(onPortClick).toHaveBeenCalledWith(gtgh, gtgh.ports[0]);
  });
  it('status tiap port tertulis di label aksesibilitas', () => {
    render(<OltFaceplate model="C320" cards={[gtgh]} fans={[]} online />);
    expect(screen.getByLabelText(/port 3:.*admin down/)).toBeTruthy();
    expect(screen.getByLabelText(/port 2:.*belum ada ONU/)).toBeTruthy();
    expect(screen.getByLabelText(/port 1:.*semua ONU online/)).toBeTruthy();
  });
  it('slot kosong digambar sebagai pelat kosong tanpa port', () => {
    render(<OltFaceplate model="C320" cards={[]} fans={[]} online={false} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });
  it('SMXA slot 3 memuat input DC dan port uplink; slot 4 kosong digambar kosong', () => {
    const { container } = render(<OltFaceplate model="C320" cards={[gtgh, smxa]} fans={[]} online />);
    const text = container.textContent ?? '';
    expect(text).toContain('SLOT 4 — KOSONG');
    expect(text).not.toContain('SLOT 3 — KOSONG');
    expect(container.querySelector('title')).toBeTruthy();
    expect(Array.from(container.querySelectorAll('title')).some(t => /Input daya DC.*SMXA slot 3/.test(t.textContent ?? ''))).toBe(true);
    expect(screen.getByLabelText(/SMXA 3 port GE1:/)).toBeTruthy();
  });
  it('port uplink dua baris: 10G di atas sejajar, GE di bawah sejajar, slot 3 dan 4 satu kartu', () => {
    const mk = (n: number, label: string, kind: 'ge' | 'xge'): FpPort => ({ key: `${kind === 'xge' ? 1 : 0}-03-${String(n).padStart(3, '0')}`, label, kind, state: 'online', tip: label, ref: label });
    const card: FpCard = { ...smxa, ports: [mk(1, 'GE3.1', 'ge'), mk(3, 'GE3.3', 'ge'), mk(1, 'GE4.1', 'ge'), mk(2, '10G3.2', 'xge'), mk(2, '10G4.2', 'xge')] };
    const { container } = render(<OltFaceplate model="C320" cards={[card, { ...smxa, slot: 4, present: false, ports: [] }]} fans={[]} online />);
    const by = (kind: string) => Array.from(container.querySelectorAll('[role="button"]'))
      .filter(g => (g.getAttribute('aria-label') ?? '').includes(kind)).map(g => g.querySelector('rect')!);
    const ge = by(' port GE'), xg = by(' port 10G');
    expect(ge).toHaveLength(3); expect(xg).toHaveLength(2);
    expect(new Set(ge.map(r => r.getAttribute('y'))).size).toBe(1);
    expect(new Set(xg.map(r => r.getAttribute('y'))).size).toBe(1);
    expect(Number(ge[0].getAttribute('y'))).toBeGreaterThan(Number(xg[0].getAttribute('y')));
    expect(container.textContent).toContain('SLOT 4 — KOSONG');
  });
  it('C300 menggambar port kartu di slot tengah', () => {
    const card: FpCard = { ...gtgh, slot: 4 };
    render(<OltFaceplate model="C300" cards={[card]} fans={[]} online />);
    expect(screen.getAllByRole('button')).toHaveLength(4);
  });
});
