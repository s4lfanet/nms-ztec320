import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';
import { ApiError, type AcsConfigView } from '../lib/api';

const onuAcsConfig = vi.fn();
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, onuAcsConfig: (...a: unknown[]) => onuAcsConfig(...a) } };
});
import { AcsConfigSection } from '../components/acs/AcsConfigSection';

const cfg: AcsConfigView = {
  wlans: [{ key: 'IGD.WLAN.1.SSID', ssid: 'Rumah', band: '2.4GHz', can_set_password: true }],
  pppoe: { username: 'lama@isp' },
  owners: { wifi: { method: 'omci', changed_at: '2026-12-11T00:00:00Z', changed_by: 'admin' } },
  lock: null,
  changes: [{ id: 1, domain: 'wifi', status: 'mismatch', detail: 'nilai setelah baca-ulang berbeda', expected: {}, previous: {}, secrets: 0, created_by: 'admin', created_at: null, finished_at: null }],
};
const ok = { success: true, change: { ...cfg.changes[0], status: 'pending' }, delivery: 'next_inform' };

function renderIt(c: AcsConfigView = cfg) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AcsConfigSection onuId={7} config={c} canEdit /></QueryClientProvider>);
}

describe('AcsConfigSection', () => {
  beforeEach(() => { onuAcsConfig.mockReset(); i18n.changeLanguage('id'); });

  it('menampilkan pemilik, status perubahan, dan meminta konfirmasi saat pemilik berbeda', async () => {
    window.confirm = vi.fn(() => true);
    onuAcsConfig
      .mockRejectedValueOnce(new ApiError('terakhir diubah lewat OMCI', 'owner_conflict', 409, { error_code: 'owner_conflict' }))
      .mockResolvedValueOnce(ok);
    renderIt();
    expect(screen.getByText(/terakhir via OMCI/)).toBeTruthy();
    expect(screen.getByText('Tidak cocok')).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: /Ubah/ })[0]);
    fireEvent.change(screen.getByDisplayValue('Rumah'), { target: { value: 'Rumah-Baru' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kirim' }));
    await waitFor(() => expect(onuAcsConfig).toHaveBeenCalledTimes(2));
    expect(onuAcsConfig.mock.calls[0][1]).toEqual({ domain: 'wifi', key: 'IGD.WLAN.1.SSID', ssid: 'Rumah-Baru', password: undefined });
    expect(onuAcsConfig.mock.calls[1][1]).toMatchObject({ override_owner: true, ssid: 'Rumah-Baru' });
  });

  it('PPPoE hanya bisa dikirim setelah kata konfirmasi diketik', async () => {
    onuAcsConfig.mockResolvedValue(ok);
    renderIt();
    fireEvent.click(screen.getAllByRole('button', { name: /Ubah/ })[1]);
    fireEvent.change(screen.getByDisplayValue('lama@isp'), { target: { value: 'baru@isp' } });
    const send = screen.getByRole('button', { name: 'Kirim' }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.change(screen.getByRole('textbox', { name: /UBAH PPPOE/ }), { target: { value: 'UBAH PPPOE' } });
    expect(send.disabled).toBe(false);
    fireEvent.click(send);
    await waitFor(() => expect(onuAcsConfig).toHaveBeenCalledWith(7, { domain: 'wan', username: 'baru@isp', password: undefined, confirm: 'UBAH PPPOE' }));
  });

  it('tombol ubah mati saat ONU terkunci', () => {
    renderIt({ ...cfg, lock: { method: 'omci', operation: 'POST section-config', holder: 'admin', expires_at: '' } });
    expect(screen.getByText(/Sedang dikonfigurasi lewat OMCI \(CLI OLT\)/)).toBeTruthy();
    expect((screen.getAllByRole('button', { name: /Ubah/ })[0] as HTMLButtonElement).disabled).toBe(true);
  });
});
