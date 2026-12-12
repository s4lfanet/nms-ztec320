import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ ddOverview: vi.fn(), dnsOverview: vi.fn(), ddHistory: vi.fn(), ddSaveSettings: vi.fn(), ddRunNow: vi.fn(), ddAddTarget: vi.fn(), ddUpdateTarget: vi.fn(), ddDeleteTarget: vi.fn(), dnsAddResolver: vi.fn(), dnsAddDomain: vi.fn(), dnsUpdateResolver: vi.fn(), dnsUpdateDomain: vi.fn(), dnsDeleteResolver: vi.fn(), dnsDeleteDomain: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));
import { DownDetector } from '../pages/DownDetector';

const settings = { enabled: true, interval: 30, fail_threshold: 3, slow_ms: 1500, dns_slow_ms: 300, retention_hours: 48 };
const src = (status: string, ms: number | null, detail = '') => ({ status, latency_ms: ms, detail, since: null, spark: [120, 130, null, 110] });
const target = (id: number, key: string, name: string, verdict: string, sources: Record<string, unknown>) => ({ id, key, name, host: `www.${key}.com`, category: 'social', enabled: true, builtin: true, check_http: true, check_icmp: true, verdict, sources });
const overview = {
  success: true, settings, server_time: '', sources: [{ source: 'nms', name: 'Server NMS' }, { source: 'mt:1', name: 'Router Pusat' }],
  summary: { total: 2, ok: 1, slow: 0, down: 0, isp_issue: 1 },
  targets: [
    target(1, 'facebook', 'Facebook', 'ok', { nms: src('up', 120), 'mt:1': src('up', 18) }),
    target(2, 'x', 'X (Twitter)', 'isp_issue', { nms: src('up', 140), 'mt:1': src('down', null, 'tidak ada balasan') }),
  ],
};
const dns = {
  success: true, settings, server_time: '',
  resolvers: [{ id: 1, name: 'Google DNS', ip: '8.8.8.8', kind: 'public', enabled: true, builtin: true }, { id: null, name: 'Router Pusat (MikroTik)', ip: '10.0.0.1', kind: 'router', enabled: true, builtin: true }],
  domains: [{ id: 1, domain: 'facebook.com', enabled: true, builtin: true }],
  cells: {
    '8.8.8.8|facebook.com': { ok: true, ms: 22, rcode: 'NOERROR', answers: '157.240.1.35', flag: '', detail: '', ts: '', slow: false, spark: [22] },
    '10.0.0.1|facebook.com': { ok: false, ms: 20, rcode: 'NOERROR', answers: '0.0.0.0', flag: 'suspect', detail: 'jawaban mencurigakan', ts: '', slow: false, spark: [null] },
  },
  resolver_stats: { '8.8.8.8': { checked: 1, failed: 0, suspect: 0, avg_ms: 22 }, '10.0.0.1': { checked: 1, failed: 1, suspect: 1, avg_ms: null } },
};

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><DownDetector /></MemoryRouter></QueryClientProvider>);
}

describe('Halaman Down Detector', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.ddOverview.mockResolvedValue(overview); m.dnsOverview.mockResolvedValue(dns); });

  it('menampilkan kartu situs dengan vonis dan peringatan masalah ISP', async () => {
    renderIt();
    expect(await screen.findByText('Facebook')).toBeTruthy();
    expect(screen.getByText('X (Twitter)')).toBeTruthy();
    expect(screen.getAllByText('Masalah di jaringan ISP').length).toBeGreaterThan(0);
    expect(screen.getByText('tidak ada balasan')).toBeTruthy();
  });

  it('DNS Monitor menandai jawaban yang dibelokkan', async () => {
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'DNS Monitor' }));
    expect(await screen.findByText('Google DNS')).toBeTruthy();
    expect(screen.getByText('22 ms')).toBeTruthy();
    expect(screen.getByText('dibelokkan ke 0.0.0.0')).toBeTruthy();
  });

  it('tab Pengaturan menyimpan interval', async () => {
    m.ddSaveSettings.mockResolvedValue({ success: true, settings });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Pengaturan' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Simpan' }));
    await vi.waitFor(() => expect(m.ddSaveSettings).toHaveBeenCalledWith(expect.objectContaining({ interval: 30, fail_threshold: 3 })));
  });
});
