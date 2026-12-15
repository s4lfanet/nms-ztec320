import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { GenericFaceplate } from '../components/rack/OltFaceplateGeneric';
import { pickLayout, brandOf } from '../components/rack/faceplateLayout';
import { rackToFpCards } from '../components/rack/fpAdapter';
import type { SlotCard, CardPort } from '../types/rack';

const cp = (i: number, o: Partial<CardPort> = {}): CardPort => ({
  portIndex: i, isUplink: false, adminUp: true, operUp: true, description: null, total: 4, online: 4, offline: 0, los: 0,
  dyinggasp: 0, unconfigCount: 0, authfail: 0, sfpTxPower: null, sfpRxPower: null, sfpBiasCurrent: null, sfpVoltage: null,
  sfpTemperature: null, sfpWavelength: null, sfpVendor: null, sfpModel: null, inOctets: null, outOctets: null, source: null,
  portId: i, uplinkId: null, ...o,
});
const slot = (idx: number, type: string, ports: CardPort[], present = true): SlotCard => ({
  slotIndex: idx, cardType: type, isPresent: present, cardStatus: present ? 'inservice' : 'empty', cardRole: null,
  operStatus: 'up', cpuUsage: null, memoryUsage: null, temperature: null, currentMa: null, voltageMv: null, ports,
});
const box = [slot(1, 'PON', [cp(1), cp(2), cp(3, { adminUp: false }), cp(4, { total: 0, online: 0, operUp: false }),
  cp(1, { isUplink: true, description: 'GE uplink' }), cp(2, { isUplink: true, description: 'GE uplink' }),
  cp(3, { isUplink: true, description: '10G SFP+' })])];

describe('pickLayout', () => {
  it('kotak untuk vendor non-chassis dan perangkat satu slot', () => {
    expect(pickLayout('hioso', 'HA7304', 1)).toBe('box');
    expect(pickLayout('vsol', 'V1600D8', 5)).toBe('box');
    expect(pickLayout('huawei', 'MA5608T', 1)).toBe('box');
  });
  it('chassis mendatar/berdiri menurut model', () => {
    expect(pickLayout('huawei', 'MA5608T', 4)).toBe('cage-h');
    expect(pickLayout('huawei', 'MA5683T', 8)).toBe('cage-v');
    expect(pickLayout('fiberhome', 'AN5516-04', 4)).toBe('cage-h');
    expect(pickLayout('fiberhome', 'AN5516-06', 6)).toBe('cage-v');
    expect(pickLayout('zte', 'C300-M', 4)).toBe('cage-h');
    expect(pickLayout('zte', 'C600', 8)).toBe('cage-v');
  });
  it('tema merek dikenali dan punya cadangan', () => {
    expect(brandOf('C-Data').name).toBe('C-Data');
    expect(brandOf('xyz').name).toBe('XYZ');
  });
});

describe('GenericFaceplate', () => {
  it('box: menggambar semua port, XGE di baris atas GE, dan klik memanggil callback', () => {
    const cards = rackToFpCards(box);
    const onPortClick = vi.fn();
    const { container } = render(<GenericFaceplate vendor="vsol" model="V1600D4" cards={cards} fans={[]} online onPortClick={onPortClick} />);
    expect(screen.getAllByRole('button')).toHaveLength(7);
    const y = (label: string) => Number(screen.getByLabelText(new RegExp(`port ${label}:`)).querySelector('rect')!.getAttribute('y'));
    expect(y('GE1')).toBeGreaterThan(y('10G3'));
    fireEvent.click(screen.getByLabelText(/port 2:/));
    expect(onPortClick).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-layout="box"]')).toBeTruthy();
  });
  it('chassis mendatar: slot kosong tampil sebagai pelat KOSONG', () => {
    const cards = rackToFpCards([slot(1, 'GPFD', [cp(1), cp(2)]), slot(2, '', [], false), slot(3, 'SCUN', [cp(1, { isUplink: true })])]);
    const { container } = render(<GenericFaceplate vendor="huawei" model="MA5608T" cards={cards} fans={[]} online />);
    expect(container.querySelector('[data-layout="cage-h"]')).toBeTruthy();
    expect(container.textContent).toContain('SLOT 2 — KOSONG');
    expect(screen.getAllByRole('button')).toHaveLength(3);
  });
  it('chassis berdiri merender port tiap kartu', () => {
    const cards = rackToFpCards([slot(1, 'GPBD', [cp(1), cp(2), cp(3)]), slot(2, 'GPBD', [cp(1)]), slot(9, 'MCUD', [cp(1, { isUplink: true })])]);
    const { container } = render(<GenericFaceplate vendor="huawei" model="MA5683T" cards={cards} fans={[]} online />);
    expect(container.querySelector('[data-layout="cage-v"]')).toBeTruthy();
    expect(screen.getAllByRole('button')).toHaveLength(5);
  });
  it('HiOSO ≤8 PON memakai panel kotak lebar dengan MGMT/CONSOLE dan semua port tetap bisa diklik', () => {
    const onPortClick = vi.fn();
    const { container } = render(<GenericFaceplate vendor="hioso" model="HA7304C" cards={rackToFpCards(box)} fans={[]} online onPortClick={onPortClick} />);
    expect(container.textContent).toContain('GEPON OLT');
    expect(container.textContent).toContain('CONSOLE');
    expect(screen.getAllByRole('button')).toHaveLength(7);
    fireEvent.click(screen.getByLabelText(/port 1:/));
    expect(onPortClick).toHaveBeenCalledTimes(1);
  });
});
