import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsOverview: vi.fn(), acsDevices: vi.fn(), acsFirmware: vi.fn(), acsFiles: vi.fn(), acsTags: vi.fn(), acsSilent: vi.fn(), acsTagRules: vi.fn(), acsPresets: vi.fn(), acsPresetSave: vi.fn(), acsProvRules: vi.fn(), acsSetTagRules: vi.fn(), acsApplyTagRules: vi.fn(), acsTasks: vi.fn(), acsProfiles: vi.fn(), acsSettings: vi.fn(), acsEnrolment: vi.fn(), acsEnrolApprove: vi.fn(), acsEnrolDismiss: vi.fn(), acsService: vi.fn(), acsSaveService: vi.fn(), acsRestartService: vi.fn() }));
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

const svc = { success: true, external: false,
  settings: { enabled: true, cwmp_bind_ip: '0.0.0.0', cwmp_port: 7547, internal_port: 7549, cwmp_username: 'cpe', has_cwmp_password: true, enrolment: 'open', informs_per_min: 20, cr_username: '', has_cr_password: false, cr_allow_cidrs: '' },
  supervisor: { state: 'running', message: '', pid: 4242, uptime_seconds: 600, binary: { source: 'release', tree: 'abcdefabcdef', file: 'salfanet-acs-abcdefabcdef' }, restarts: 0, last_exit: null, download_error: null, log_tail: ['INFO pool database disiapkan'], platform_release: true } };

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><AcsNative /></MemoryRouter></QueryClientProvider>);
}

describe('Halaman Native ACS', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.acsOverview.mockResolvedValue(overview); m.acsService.mockResolvedValue(svc); m.acsFiles.mockResolvedValue({ success: true, files: [], max_mb: 256, base_url: '' }); m.acsTags.mockResolvedValue({ success: true, tags: [] }); m.acsSilent.mockResolvedValue({ success: true, total: 0, never: 0, buckets: [] }); });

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
    await waitFor(() => expect(m.acsFirmware).toHaveBeenCalledWith(5, { url: 'https://fw/x.bin' }, 'UPGRADE FIRMWARE'));
  });

  it('laporan modem diam: klik ambang membuka daftar dengan filter diam dan jumlah hari', async () => {
    m.acsSilent.mockResolvedValue({ success: true, total: 9, never: 1, buckets: [{ days: 1, count: 5 }, { days: 3, count: 4 }, { days: 7, count: 2 }, { days: 30, count: 0 }] });
    m.acsDevices.mockResolvedValue({ success: true, total: 0, page: 1, per_page: 50, devices: [] });
    renderIt();
    fireEvent.click(await screen.findByRole('button', { name: /> 3 hari/ }));
    await waitFor(() => expect(m.acsDevices).toHaveBeenCalledWith(expect.objectContaining({ filter: 'silent', days: 3 })));
  });

  it('aturan tag otomatis: tambah aturan, simpan lalu terapkan', async () => {
    m.acsDevices.mockResolvedValue({ success: true, total: 0, page: 1, per_page: 50, devices: [] });
    m.acsTagRules.mockResolvedValue({ success: true, rules: [], fields: [], max: 30 });
    m.acsSetTagRules.mockResolvedValue({ success: true, rules: [] });
    m.acsApplyTagRules.mockResolvedValue({ success: true, added: 3 });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Perangkat' }));
    fireEvent.click(await screen.findByRole('button', { name: /Aturan tag/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Tambah aturan' }));
    fireEvent.change(screen.getByPlaceholderText('Nilai'), { target: { value: 'zte' } });
    fireEvent.change(screen.getByPlaceholderText('Tag'), { target: { value: 'zte' } });
    fireEvent.click(screen.getByRole('button', { name: 'Simpan & terapkan' }));
    await waitFor(() => expect(m.acsApplyTagRules).toHaveBeenCalled());
    expect(m.acsSetTagRules).toHaveBeenCalledWith([{ tag: 'zte', field: 'manufacturer', op: 'contains', value: 'zte' }]);
  });

  it('preset: tampil dry-run, membuat preset baru, dan mengaktifkan butuh konfirmasi', async () => {
    const pre = { id: 3, name: 'Tag baru', enabled: true, mode: 'dry_run', events: '0 BOOTSTRAP', require_tag: '', data_model: '', manufacturers: 'huawei', products: '', skip_products: '',
      actions: [{ type: 'add_tag', tag: 'baru' }], matched: 4, executed: 0, last_run_at: null, updated_at: null, updated_by: null };
    m.acsPresets.mockResolvedValue({ success: true, presets: [pre], builtins_missing: [], events: ['0 BOOTSTRAP', '1 BOOT'], actions: ['add_tag', 'remove_tag', 'refresh_params', 'run_provision'], max: 30 });
    m.acsProvRules.mockResolvedValue({ success: true, rules: [], builtins_missing: [] });
    m.acsPresetSave.mockResolvedValue({ success: true, preset: pre });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Preset' }));
    expect(await screen.findByText('Tag baru')).toBeTruthy();
    expect(screen.getByText(/Cocok \(dry-run\): 4/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Jalankan sungguhan' }));
    await waitFor(() => expect(m.acsPresetSave).toHaveBeenCalledWith(3, { mode: 'apply', confirm: 'AKTIFKAN PRESET' }));
  });

  it('firmware bisa dipilih dari repositori berkas (kirim file_id, bukan URL)', async () => {
    m.acsDevices.mockResolvedValue({ success: true, total: 1, page: 1, per_page: 50, devices: [device] });
    m.acsFiles.mockResolvedValue({ success: true, max_mb: 256, base_url: 'http://x', files: [{ id: 7, filename: 'HG8145V5.bin', file_type: '1 Firmware Upgrade Image', description: null, size: 2097152, sha256: 'ab'.repeat(32), downloads: 0, last_download_at: null, created_at: null, created_by: 'a' }] });
    m.acsFirmware.mockResolvedValue({ success: true, task: { id: 2 } });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Perangkat' }));
    expect(await screen.findByText(/pel-3/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Firmware/ }));
    fireEvent.change(await screen.findByRole('combobox', { name: /Berkas firmware/ }), { target: { value: '7' } });
    expect(screen.queryByPlaceholderText('https://…/firmware.bin')).toBeNull();
    const btns = screen.getAllByRole('button', { name: /Firmware/ });
    fireEvent.change(screen.getByRole('textbox', { name: /UPGRADE FIRMWARE/ }), { target: { value: 'UPGRADE FIRMWARE' } });
    fireEvent.click(btns[btns.length - 1]);
    await waitFor(() => expect(m.acsFirmware).toHaveBeenCalledWith(5, { file_id: 7 }, 'UPGRADE FIRMWARE'));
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

  it('pengaturan: daftar tunggu known_only bisa disetujui dan didaftarkan lebih dulu', async () => {
    m.acsSettings.mockResolvedValue({ success: true, map_minutes: 10, internal_url: 'http://127.0.0.1:7549',
      service: { configured: true, reachable: true, status: { version: '0.1', uptime_seconds: 1, database: 'ok', schema: 'ok',
        cwmp: { enabled: true, bind: '0.0.0.0:7547', active_sessions: 0, auth: true, enrolment: 'known_only', pending_enrolment: 1, informs_per_min: 20, auth_fail_max: 10, blocked_ips: 2 },
        task_queue: { enabled: true, secret_encryption: true }, connection_request: { enabled: true, require_peer_match: true } } } });
    m.acsEnrolment.mockResolvedValue({ success: true, policy: 'known_only', pending: [
      { device_key: '00E0FC-HG8245-X1', oui: '00E0FC', product_class: 'HG8245', serial_number: 'X1', manufacturer: 'Huawei', last_ip: '10.1.1.9', first_seen: 1, last_seen: 2, attempts: 3 }] });
    m.acsEnrolApprove.mockResolvedValue({ success: true, device_key: '00E0FC-HG8245-X1', created: true });
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Pengaturan' }));
    expect(await screen.findByText('Hanya yang disetujui')).toBeTruthy();
    expect(screen.getByText('setelah 10 gagal (2 IP diblokir)')).toBeTruthy();
    expect(screen.getByText('Aktif (hanya ke IP asal Inform)')).toBeTruthy();
    expect(await screen.findByText(/3× mencoba/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Setujui' }));
    await waitFor(() => expect(m.acsEnrolApprove).toHaveBeenCalledWith({ device_key: '00E0FC-HG8245-X1' }));
    fireEvent.change(screen.getByLabelText('OUI'), { target: { value: 'F46D04' } });
    fireEvent.change(screen.getByLabelText('Serial number'), { target: { value: 'ZTEG1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Daftarkan lebih dulu' }));
    await waitFor(() => expect(m.acsEnrolApprove).toHaveBeenLastCalledWith({ oui: 'F46D04', product_class: '', serial_number: 'ZTEG1' }));
  });

  it('layanan: status proses, kata sandi tidak ditampilkan, simpan hanya field yang diubah', async () => {
    m.acsSettings.mockResolvedValue({ success: true, map_minutes: 10, internal_url: 'http://127.0.0.1:7549', service: { configured: true, reachable: true, status: { version: '0.1', uptime_seconds: 1, database: 'ok', schema: 'ok', cwmp: { enabled: true }, task_queue: { enabled: true } } } });
    m.acsEnrolment.mockResolvedValue({ success: true, policy: 'open', pending: [] });
    m.acsSaveService.mockResolvedValue(svc);
    renderIt();
    fireEvent.click(await screen.findByRole('tab', { name: 'Pengaturan' }));
    expect(await screen.findByText('Berjalan')).toBeTruthy();
    expect(screen.getByText(/PID 4242/)).toBeTruthy();
    expect(screen.getByText('Biner rilis (acs-abcdefabcdef)')).toBeTruthy();
    const pw = screen.getByLabelText('Kata sandi CWMP') as HTMLInputElement;
    expect(pw.value).toBe('');
    expect(pw.placeholder).toMatch(/tersimpan/);
    fireEvent.change(screen.getByLabelText('Port CWMP (untuk modem)'), { target: { value: '7550' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Simpan' })[0]);
    await waitFor(() => expect(m.acsSaveService).toHaveBeenCalledWith({ cwmp_port: 7550 }));
    fireEvent.click(screen.getByRole('button', { name: 'Lihat log' }));
    expect(screen.getByText('INFO pool database disiapkan')).toBeTruthy();
  });
});
