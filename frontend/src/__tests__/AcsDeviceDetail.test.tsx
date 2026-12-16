import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsDevice: vi.fn(), acsDeviceAction: vi.fn(), acsDeviceCancelTask: vi.fn(), acsMapLink: vi.fn(), getRxColors: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));
import { AcsDeviceDetail } from '../pages/AcsDeviceDetail';

const base = {
  id: 5, device_key: 'K', manufacturer: 'Huawei', oui: '00259E', product_class: 'HG8145V5', serial_number: 'HWTC0000A001',
  model_name: 'HG8145V5', software_version: 'V5R020', hardware_version: '1A', data_model: 'tr098', last_ip: '10.1.1.9',
  inform_count: 4, first_seen_at: null, last_inform_at: new Date().toISOString(), last_boot_at: null, profile: null, online: true,
  summary: { rx_dbm: -19.5, temp_c: 41, uptime_s: 90000, clients_24: 2, clients_5: 1, wan_ip: '10.9.9.9', pppoe_user: 'pel-1' },
};
const detail = (over: Record<string, unknown> = {}) => ({
  success: true, service_configured: true, device: { ...base, map: null }, candidates: [],
  params: [
    { path: 'InternetGatewayDevice.WANDevice.1.X', value: 'wanval', type: 'string', secret: false, updated_at: null },
    { path: 'InternetGatewayDevice.LANDevice.1.Y', value: 'lanval', type: 'string', secret: false, updated_at: null },
    { path: 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase', value: '***', type: 'string', secret: true, updated_at: null },
  ],
  events: [{ code: '1 BOOT', command_key: '', detail: null, at: null }],
  tasks: [{ id: 3, rpc: 'Reboot', status: 'queued', attempts: 0, max_attempts: 3, created_at: null, claimed_at: null, finished_at: null, fault_code: null, fault_string: null, created_by: 'admin', result: null }],
  state: { items: [], inform_interval: 3600, stale_after_seconds: 7200 },
  onu_candidates: [{ onu_id: 9, onu_name: 'pel-9', confidence: 'possible', reason: 'PPPoE' }],
  ...over,
});

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={['/dashboard/acs/devices/5']}>
    <Routes><Route path="/dashboard/acs/devices/:id" element={<AcsDeviceDetail />} /></Routes></MemoryRouter></QueryClientProvider>);
}

describe('Halaman perangkat Native ACS', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.getRxColors.mockResolvedValue({ ranges: [{ min: -25, max: 0, color: 'green' }] }); });

  it('menampilkan ringkasan nyata, kandidat ONU, dan bisa menautkan tanpa ONU tertaut', async () => {
    m.acsDevice.mockResolvedValue(detail());
    m.acsMapLink.mockResolvedValue({ success: true });
    renderIt();
    expect(await screen.findByText('-19.50 dBm')).toBeTruthy();
    expect(screen.getByText('10.9.9.9')).toBeTruthy();
    expect(screen.getByText('pel-1')).toBeTruthy();
    expect(screen.getByText('1 hr 1 jam')).toBeTruthy();
    expect(screen.getByText(/Belum tertaut ke ONU/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Hubungkan/ }));
    await waitFor(() => expect(m.acsMapLink).toHaveBeenCalledWith(5, 9));
  });

  it('tab parameter menyaring per kelompok dan rahasia tidak pernah tampil', async () => {
    m.acsDevice.mockResolvedValue(detail());
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Parameter' }));
    expect(screen.getByText('wanval')).toBeTruthy();
    expect(screen.queryByText(/KeyPassphrase.*\*\*\*/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'WAN' }));
    expect(screen.getByText('wanval')).toBeTruthy();
    expect(screen.queryByText('lanval')).toBeNull();
  });

  it('reboot dari halaman perangkat memanggil API perangkat (bukan ONU)', async () => {
    m.acsDevice.mockResolvedValue(detail());
    m.acsDeviceAction.mockResolvedValue({ success: true, task: { id: 1, status: 'queued' }, delivery: 'next_inform' });
    renderIt();
    await screen.findByText('-19.50 dBm');
    fireEvent.click(screen.getAllByRole('button', { name: /Reboot/ })[0]);
    await waitFor(() => expect(m.acsDeviceAction).toHaveBeenCalledWith(5, 'reboot', undefined));
  });

  it('perangkat tidak ada → pesan tidak ditemukan', async () => {
    m.acsDevice.mockRejectedValue(new Error('perangkat tidak ditemukan'));
    renderIt();
    expect(await screen.findByText('Perangkat tidak ditemukan')).toBeTruthy();
  });
});
