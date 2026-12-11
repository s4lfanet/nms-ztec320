import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsOverview: vi.fn(), acsDevices: vi.fn(), acsFirmware: vi.fn(), acsTasks: vi.fn(), acsProfiles: vi.fn(), acsSettings: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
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
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.acsOverview.mockResolvedValue(overview); });

  it('ringkasan menampilkan angka nyata dan status layanan tidak terjangkau', async () => {
    renderIt();
    expect(await screen.findByText(/tidak dapat dihubungi: ReadTimeout/)).toBeTruthy();
    expect(screen.getByText('12')).toBeTruthy();
    expect(screen.getByText('zte-tr098 · belum terverifikasi')).toBeTruthy();
  });

  it('daftar perangkat menampilkan kandidat dan firmware butuh kata konfirmasi', async () => {
    m.acsDevices.mockResolvedValue({ success: true, total: 1, page: 1, per_page: 50, devices: [device] });
    m.acsFirmware.mockResolvedValue({ success: true, task: { id: 1 } });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Perangkat' }));
    expect(await screen.findByText(/pel-3/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Firmware/ }));
    fireEvent.change(screen.getByPlaceholderText('https://…/firmware.bin'), { target: { value: 'https://fw/x.bin' } });
    const btns = screen.getAllByRole('button', { name: /Firmware/ });
    const submit = btns[btns.length - 1] as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByRole('textbox', { name: /UPGRADE FIRMWARE/ }), { target: { value: 'UPGRADE FIRMWARE' } });
    fireEvent.click(submit);
    await waitFor(() => expect(m.acsFirmware).toHaveBeenCalledWith(5, 'https://fw/x.bin', 'UPGRADE FIRMWARE'));
  });
});
