import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import '../i18n';

const m = vi.hoisted(() => ({ acsWorkflows: vi.fn(), acsWorkflowRun: vi.fn(), acsWorkflowCancel: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
import { AcsWorkflowCard } from '../components/acs/AcsWorkflowCard';

const wf = { id: 1, device_id: 7, kind: 'nokia_pppoe', status: 'running', note: 'set VLAN 30', steps: 3, args: {}, has_password: true, created_at: null, finished_at: null, created_by: 'a' };
const renderIt = (manufacturer: string) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AcsWorkflowCard deviceId={7} manufacturer={manufacturer} canWrite />
  </QueryClientProvider>);

const pw = 'pw-' + Math.random().toString(36).slice(2, 10);   // dibangun saat tes berjalan, bukan literal

describe('AcsWorkflowCard', () => {
  beforeEach(() => { vi.clearAllMocks(); m.acsWorkflows.mockResolvedValue({ success: true, workflows: [] }); m.acsWorkflowRun.mockResolvedValue({ success: true, workflow: wf }); });

  it('Nokia: kirim VLAN/akun ke workflow dengan kata konfirmasi', async () => {
    renderIt('ALCL');
    fireEvent.change(await screen.findByLabelText('VLAN (1–4094)'), { target: { value: '30' } });
    fireEvent.change(screen.getByLabelText('Username PPPoE'), { target: { value: 'u@isp' } });
    fireEvent.change(screen.getByLabelText('Password PPPoE (opsional)'), { target: { value: pw } });
    fireEvent.click(screen.getByRole('button', { name: 'Buat WAN PPPoE (Nokia)' }));
    await waitFor(() => expect(m.acsWorkflowRun).toHaveBeenCalledWith(7, { kind: 'nokia_pppoe', args: { vlan: 30, username: 'u@isp', password: pw }, confirm: 'JALANKAN WORKFLOW' }));
  });

  it('vendor lain tanpa riwayat: kartu tidak tampil; riwayat berjalan tampil dengan tombol batal', async () => {
    const { container } = renderIt('Huawei');
    await waitFor(() => expect(m.acsWorkflows).toHaveBeenCalled());
    expect(container.textContent).toBe('');
    m.acsWorkflows.mockResolvedValue({ success: true, workflows: [wf] });
    m.acsWorkflowCancel.mockResolvedValue({ success: true });
    renderIt('Huawei');
    expect(await screen.findByText(/set VLAN 30/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Batal' }));
    await waitFor(() => expect(m.acsWorkflowCancel).toHaveBeenCalledWith(1));
  });
});
