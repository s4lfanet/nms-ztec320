/**
 * Panel Native ACS di View ONU (Fase 8): tidak tampil bila ACS tidak dipakai,
 * nilai rahasia tidak pernah tampil, factory reset butuh kata konfirmasi,
 * dan perintah dimatikan untuk tautan stale.
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import '../i18n';
import i18n from '../i18n';
import type { OnuAcsResponse } from '../lib/api';

const onuAcs = vi.fn();
const onuAcsAction = vi.fn();
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, onuAcs: (...a: unknown[]) => onuAcs(...a), onuAcsAction: (...a: unknown[]) => onuAcsAction(...a) } };
});
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));

import { AcsNativePanel } from '../components/acs/AcsNativePanel';

function base(over: Partial<OnuAcsResponse> = {}): OnuAcsResponse {
  return {
    success: true, enabled: true, service_configured: true, candidates: [], events: [], tasks: [],
    params: [
      { path: 'Device.WiFi.AccessPoint.1.Security.KeyPassphrase', value: '***', type: 'xsd:string', secret: true, updated_at: null },
      { path: 'Device.DeviceInfo.SoftwareVersion', value: 'V9.9', type: 'xsd:string', secret: false, updated_at: null },
    ],
    device: {
      id: 1, device_key: 'ZTEG-F670L-ZTEGC0FFEE01', manufacturer: 'ZTE', oui: 'ZTEG', product_class: 'F670L',
      serial_number: 'ZTEGC0FFEE01', model_name: 'F670L', software_version: 'V9.9', hardware_version: null, data_model: 'tr181',
      last_ip: '10.0.0.2', inform_count: 3, first_seen_at: null, last_inform_at: null, last_boot_at: null,
      profile: { key: 'generic-tr181', version: 1, status: 'unverified' },
      map: { onu_id: 7, onu_name: 'pel-1', onu_serial: 'ZTEGC0FFEE01', confidence: 'exact', reason: 'serial', pinned: false, stale: false, linked_at: null, linked_by: null, checked_at: null },
    },
    state: { inform_interval: 300, stale_after_seconds: 600, items: [
      { domain: 'optical.rx_power', value: '-21.5', unit: 'dBm', valid: true, note: 'satuan ditebak (profil belum terverifikasi)', raw_value: '-215', raw_path: 'X.RXPower', encoding: 'auto_dbm', profile_key: 'generic-tr181', profile_version: 1, updated_at: null, age_seconds: 5, stale: false },
      { domain: 'optical.tx_power', value: null, unit: '', valid: false, note: 'bukan angka', raw_value: 'N/A', raw_path: 'X.TXPower', encoding: 'auto_dbm', profile_key: 'generic-tr181', profile_version: 1, updated_at: null, age_seconds: 5, stale: false },
    ] },
    olt: { onu_rx_power: -22.1, status: 'online', last_seen: null },
    ...over,
  };
}

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><AcsNativePanel onuId={7} /></MemoryRouter></QueryClientProvider>);
}

describe('AcsNativePanel', () => {
  beforeEach(() => { onuAcs.mockReset(); onuAcsAction.mockReset(); i18n.changeLanguage('id'); });

  it('tidak merender apa pun bila Native ACS tidak dipakai', async () => {
    onuAcs.mockResolvedValue({ ...base(), enabled: false, device: null, params: [] });
    const { container } = renderPanel();
    await waitFor(() => expect(onuAcs).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });

  it('menyamarkan parameter rahasia dan menampilkan yang biasa', async () => {
    onuAcs.mockResolvedValue(base());
    renderPanel();
    await screen.findByText('Native ACS');
    expect(screen.getByText('•••• (disembunyikan)')).toBeTruthy();
    expect(screen.queryByText('***')).toBeNull();
    expect(screen.getAllByText('V9.9').length).toBeGreaterThan(0);
    expect(screen.getByText('generic-tr181 v1 · belum terverifikasi')).toBeTruthy();
    // Nilai ternormalisasi: RX ACS dan RX OLT berdampingan, nilai tak valid menampilkan mentahnya.
    expect(screen.getByText('-21.5 dBm')).toBeTruthy();
    expect(screen.getByText('-22.1 dBm')).toBeTruthy();
    expect(screen.getByText('tidak valid')).toBeTruthy();
    expect(screen.getByText('mentah: N/A')).toBeTruthy();
  });

  it('factory reset hanya terkirim setelah kata konfirmasi diketik', async () => {
    onuAcs.mockResolvedValue(base());
    onuAcsAction.mockResolvedValue({ success: true, task: { id: 1, status: 'queued' }, delivery: 'next_inform' });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: /Factory reset/ }));
    const dialogButtons = await screen.findAllByRole('button', { name: /Factory reset/ });
    const submit = dialogButtons[dialogButtons.length - 1] as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByRole('textbox', { name: /FACTORY RESET/ }), { target: { value: 'FACTORY RESET' } });
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);
    await waitFor(() => expect(onuAcsAction).toHaveBeenCalledWith(7, 'factory_reset', 'FACTORY RESET'));
  });

  it('mematikan perintah bila tautan stale', async () => {
    const b = base();
    b.device!.map!.stale = true;
    onuAcs.mockResolvedValue(b);
    renderPanel();
    expect(await screen.findByText(/kedaluwarsa/)).toBeTruthy();
    expect((screen.getByRole('button', { name: /Reboot/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});
