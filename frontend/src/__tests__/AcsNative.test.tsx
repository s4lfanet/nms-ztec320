import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsOverview: vi.fn(), acsDevices: vi.fn(), acsTags: vi.fn(), acsSilent: vi.fn(), acsSettings: vi.fn(), acsRemote: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));
import { AcsNative } from '../pages/AcsNative';

const overview = {
  success: true, service: { configured: true, reachable: false, error: 'layanan Native ACS tidak dapat dihubungi: ReadTimeout' },
  devices: { total: 12, inform_1h: 9, inform_24h: 10, silent_24h: 2, mapped: 8, unmapped: 4, stale_map: 1 },
  profiles: [{ key: 'zte-tr098', status: 'unverified', count: 7 }], models: [{ manufacturer: 'ZTE', product_class: 'F670L', count: 7 }],
  tasks_24h: { failed: 1, unknown: 1 }, recent_faults: [], pending_changes: 0,
};
const device = { id: 5, device_key: 'K', manufacturer: 'ZTE', oui: 'F46D04', product_class: 'F670L', serial_number: 'ZTEGAA', model_name: 'ZXHN F670L', software_version: 'V9', hardware_version: null, data_model: 'tr098', last_ip: null, inform_count: 1, first_seen_at: null, last_inform_at: null, last_boot_at: null, profile: null, map: null, classification: 'possible', candidates: [{ onu_id: 3, onu_name: 'pel-3', confidence: 'possible', reason: 'PPPoE u' }] };

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><AcsNative /></MemoryRouter></QueryClientProvider>);
}

describe('Halaman Native ACS', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.acsOverview.mockResolvedValue(overview); m.acsTags.mockResolvedValue({ success: true, tags: [] }); m.acsSilent.mockResolvedValue({ success: true, total: 0, never: 0, buckets: [] }); });

  it('ringkasan menampilkan angka nyata dan status layanan tidak terjangkau', async () => {
    renderIt();
    expect(await screen.findByText(/tidak dapat dihubungi: ReadTimeout/)).toBeTruthy();
    expect(screen.getByText('12')).toBeTruthy();
    expect(screen.getByText('zte-tr098 · belum terverifikasi')).toBeTruthy();
  });

  it('daftar perangkat tidak lagi menawarkan upgrade firmware', async () => {
    m.acsDevices.mockResolvedValue({ success: true, total: 1, page: 1, per_page: 50, devices: [device] });
    renderIt();
    expect(screen.queryByRole('tab', { name: 'Berkas' })).toBeNull();
    fireEvent.click(await screen.findByRole('tab', { name: 'Perangkat' }));
    expect(await screen.findByText(/pel-3/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Firmware/ })).toBeNull();
  });

  it('laporan modem diam: klik ambang membuka daftar dengan filter diam dan jumlah hari', async () => {
    m.acsSilent.mockResolvedValue({ success: true, total: 9, never: 1, buckets: [{ days: 1, count: 5 }, { days: 3, count: 4 }, { days: 7, count: 2 }, { days: 30, count: 0 }] });
    m.acsDevices.mockResolvedValue({ success: true, total: 0, page: 1, per_page: 50, devices: [] });
    renderIt();
    fireEvent.click(await screen.findByRole('button', { name: /> 3 hari/ }));
    await waitFor(() => expect(m.acsDevices).toHaveBeenCalledWith(expect.objectContaining({ filter: 'silent', days: 3 })));
  });

  it('daftar perangkat menampilkan status, RX dan tautan ke halaman detail', async () => {
    m.acsDevices.mockResolvedValue({ success: true, total: 1, page: 1, per_page: 50, devices: [{ ...device, online: true, map: null, classification: 'none', candidates: [], summary: { rx_dbm: -18.25, temp_c: 39, clients_24: 2, clients_5: 1, wan_ip: '10.9.9.9' } }] });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Perangkat' }));
    expect(await screen.findByText('-18.25 dBm')).toBeTruthy();
    expect(screen.getByText('39 °C')).toBeTruthy();
    expect(screen.getByText('10.9.9.9')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Detail' }).getAttribute('href')).toBe('/dashboard/acs/devices/5');
  });

  it('data lama tanpa server ACS: tampil panduan pindah', async () => {
    m.acsOverview.mockResolvedValue({ ...overview, needs_migration: true, service: { configured: false, reachable: false } });
    renderIt();
    expect(await screen.findByText(/ACS bawaan sudah tidak ada/)).toBeTruthy();
  });

  it('pengaturan: tautan ke web Native ACS, tanpa pengaturan layanan bawaan', async () => {
    m.acsSettings.mockResolvedValue({ success: true, map_minutes: 10, internal_url: 'http://10.0.0.9:7549', service: { configured: false, reachable: false } });
    m.acsRemote.mockResolvedValue({ url: 'http://10.0.0.9:7549', token_set: true, active: true, env_override: false, sync: null });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Pengaturan' }));
    expect((await screen.findByRole('link', { name: 'Buka web Native ACS' })).getAttribute('href')).toBe('http://10.0.0.9:7549');
    expect(screen.queryByRole('tab', { name: 'Preset' })).toBeNull();
    expect(screen.queryByText('Kata sandi CWMP')).toBeNull();
  });
});
