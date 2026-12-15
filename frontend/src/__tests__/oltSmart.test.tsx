import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import '../i18n';
import { onuSegments, levelOf, formatUptime, hardwareOf, slotOfPort } from '../lib/oltStats';
import { OnuBar } from '../components/olt/OnuBar';
import { OltCard } from '../components/olt/OltCard';
import { OltSummary } from '../components/olt/OltSummary';
import { PonBoard } from '../components/olt/PonBoard';
import type { OltInfo } from '../lib/api';

describe('oltStats', () => {
  it('onuSegments membagi status dan menghitung sisa sebagai lainnya', () => {
    const s = onuSegments({ total: 100, online: 80, los: 5, dyinggasp: 3, offline: 10 });
    expect(s.map(x => x.key)).toEqual(['online', 'los', 'dyinggasp', 'offline', 'other']);
    expect(s.find(x => x.key === 'other')!.value).toBe(2);
    expect(s.reduce((a, x) => a + x.pct, 0)).toBeCloseTo(100, 0);
    expect(onuSegments({ total: 0 })).toEqual([]);
    expect(onuSegments({ total: 'x' })).toEqual([]);
  });
  it('levelOf, formatUptime, slotOfPort', () => {
    expect(levelOf(45, 50, 60)).toBe('ok'); expect(levelOf(55, 50, 60)).toBe('warn'); expect(levelOf(60, 50, 60)).toBe('crit');
    expect(levelOf(0, 50, 60)).toBe('none'); expect(levelOf(null, 50, 60)).toBe('none');
    expect(formatUptime(90061)).toBe('1d 1h 1m'); expect(formatUptime(0)).toBe('N/A'); expect(formatUptime(3700)).toBe('1h 1m');
    expect(slotOfPort('gpon-olt_1/2/3')).toBe(2); expect(slotOfPort('epon-olt_1/4/1')).toBe(4); expect(slotOfPort('PON 3')).toBeNull();
  });
  it('hardwareOf mengambil nilai tertinggi dari semua kartu', () => {
    const hw = hardwareOf({ temperature: 48, cards: [{ cpu_usage: 10, memory_usage: 50 }, { cpu_usage: 35, memory_usage: 20, memory_total: 512 }] });
    expect(hw).toEqual({ cpu: 35, mem: 50, memMb: 512, temp: 48 });
  });
});

const olt = {
  id: 7, name: 'OLT-A', ip_address: '10.0.0.2', model: 'C320', firmware_version: 'V2.1', vendor: 'zte', is_online: true,
  total_onu: 10, online_onu: 8, los_onu: 1, dyinggasp_onu: 0, offline_onu: 1, temperature: 44, last_sync: null,
  connection_status: 'ok', snmp_status: 'connected', telnet_status: 'connected', uptime: 90000, fans: [], cards: [{ cpu_usage: 20, memory_usage: 40 }], uplink_count: 4,
} as unknown as OltInfo;

describe('komponen OLT bergaya SmartOLT', () => {
  it('OnuBar punya label aksesibel dengan angka tiap status', () => {
    render(<OnuBar counts={{ total: 10, online: 8, los: 1, offline: 1 }} />);
    expect(screen.getByRole('img').getAttribute('aria-label')).toMatch(/Online 8/);
  });
  it('OltCard: aksi Sync/Konfigurasi memanggil callback; progres sync tampil', () => {
    const onSync = vi.fn(), onConfigure = vi.fn();
    const { rerender } = render(<OltCard olt={olt} canManage menu={[]} syncing={null} onSync={onSync} onConfigure={onConfigure} />);
    expect(screen.getByText('OLT-A')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Sync/i }));
    expect(onSync).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getAllByRole('button', { name: /Konfigurasi|Configure/i })[0]);
    expect(onConfigure).toHaveBeenCalled();
    rerender(<OltCard olt={olt} canManage menu={[]} syncing={{ progress: 40, message: 'baca ONU' }} onSync={onSync} onConfigure={onConfigure} />);
    expect(screen.getByRole('status').textContent).toContain('40%');
  });
  it('OltCard tanpa izin kelola tidak menampilkan Sync', () => {
    render(<OltCard olt={olt} canManage={false} menu={[]} syncing={null} onSync={() => {}} onConfigure={() => {}} />);
    expect(screen.queryByRole('button', { name: /Sync/i })).toBeNull();
  });
  it('OltSummary menampilkan total, persen online, dan meter perangkat', () => {
    render(<OltSummary olt={olt as unknown as Parameters<typeof OltSummary>[0]['olt']} />);
    expect(screen.getByText('80%')).toBeTruthy();
    expect(screen.getAllByRole('progressbar')).toHaveLength(3);
  });
  it('PonBoard mengelompokkan port per slot dan klik memanggil onSelect', async () => {
    const ports = [
      { id: 1, port_name: 'gpon-olt_1/1/1', port_number: 1, admin_status: 'up', onu_count: 4, onu_online: 4, card_type: 'GTGH' },
      { id: 2, port_name: 'gpon-olt_1/1/2', port_number: 2, admin_status: 'down', onu_count: 0, onu_online: 0, card_type: 'GTGH' },
      { id: 3, port_name: 'gpon-olt_1/2/1', port_number: 1, admin_status: 'up', onu_count: 3, onu_online: 1, card_type: 'GTGO' },
    ];
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({ ports }) })));
    const onSelect = vi.fn();
    render(<QueryClientProvider client={new QueryClient()}><PonBoard oltId={7} onSelect={onSelect} /></QueryClientProvider>);
    const btn = await screen.findByLabelText(/gpon-olt_1\/1\/1: ONU 4\/4/);
    expect(screen.getByText('Slot 1')).toBeTruthy();
    expect(screen.getByText('Slot 2')).toBeTruthy();
    expect(screen.getByLabelText(/gpon-olt_1\/1\/2.*\(/)).toBeTruthy();
    fireEvent.click(btn);
    expect(onSelect).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });
});
