import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsDeviceConfig: vi.fn(), acsDeviceConfigApply: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
import { AcsConfigPanel, AcsHostsPanel } from '../components/acs/AcsConfigPanel';

const B = 'InternetGatewayDevice.';
const cfg = {
  success: true, can_edit: true,
  sections: [
    { section: 'wifi', base: B + 'LANDevice.1.WLANConfiguration.1.', fields: [
      { name: B + 'LANDevice.1.WLANConfiguration.1.SSID', label: 'SSID', value: 'PMYNET', kind: 'text', secret: false, editable: true, xsd: 'string' },
      { name: B + 'LANDevice.1.WLANConfiguration.1.KeyPassphrase', label: 'KeyPassphrase', value: '', kind: 'text', secret: true, editable: true, xsd: 'string' },
      { name: B + 'LANDevice.1.WLANConfiguration.1.Standard', label: 'Standard', value: 'n', kind: 'text', secret: false, editable: false, xsd: 'string' }] },
    { section: 'wan', base: B + 'WANDevice.1.WANConnectionDevice.2.WANPPPConnection.1.', fields: [
      { name: B + 'WANDevice.1.WANConnectionDevice.2.WANPPPConnection.1.VLANID', label: 'VLANID', value: '100', kind: 'number', secret: false, editable: true, xsd: 'unsignedInt' }] },
  ],
  hosts: [{ id: 'h1', name: 'laptop', ip: '192.168.1.10', mac: 'aa:bb', iface: '802.11', source: 'DHCP', active: true }],
};

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('Konfigurasi perangkat Native ACS', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.acsDeviceConfig.mockResolvedValue(cfg); });

  it('hanya mengirim field yang berubah, password kosong tidak ikut', async () => {
    m.acsDeviceConfigApply.mockResolvedValue({ success: true, tasks: [1], delivery: 'next_inform' });
    wrap(<AcsConfigPanel deviceId={5} canManage serviceReady />);
    const ssid = await screen.findByDisplayValue('PMYNET');
    fireEvent.change(ssid, { target: { value: 'BARU' } });
    fireEvent.click(screen.getAllByRole('button', { name: /Simpan/ })[0]);
    await waitFor(() => expect(m.acsDeviceConfigApply).toHaveBeenCalled());
    expect(m.acsDeviceConfigApply.mock.calls[0][1]).toEqual({ set: [{ name: B + 'LANDevice.1.WLANConfiguration.1.SSID', value: 'BARU' }] });
  });

  it('mode baca saja tanpa input dan tombol simpan', async () => {
    wrap(<AcsConfigPanel deviceId={5} canManage={false} serviceReady />);
    expect(await screen.findByText('PMYNET')).toBeTruthy();
    expect(screen.queryByDisplayValue('PMYNET')).toBeNull();
    expect(screen.queryByRole('button', { name: /Simpan/ })).toBeNull();
  });

  it('daftar host LAN bernomor', async () => {
    wrap(<AcsHostsPanel deviceId={5} />);
    expect(await screen.findByText('laptop')).toBeTruthy();
    expect(screen.getByText('192.168.1.10')).toBeTruthy();
  });
});
