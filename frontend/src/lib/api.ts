const BASE = '';

// Global CSRF protection: inject X-Requested-With header on all state-changing requests
const _origFetch = window.fetch.bind(window);
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const method = (init?.method || 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD') {
    const headers = new Headers(init?.headers);
    if (!headers.has('X-Requested-With')) {
      headers.set('X-Requested-With', 'XMLHttpRequest');
    }
    init = { ...init, headers };
  }
  return _origFetch(input, init);
};

export class ApiError extends Error {
  errorCode?: string;
  status?: number;
  /** Raw response body — carries extra fields like retry_after. */
  data?: Record<string, unknown>;
  constructor(message: string, errorCode?: string, status?: number, data?: Record<string, unknown>) {
    super(message);
    this.errorCode = errorCode;
    this.status = status;
    this.data = data;
  }
}

async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${url}`, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest', ...options.headers as Record<string, string> },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
  return data as T;
}

export interface IncidentSummary {
  id: number; title: string; status: string; cause: string; category: string;
  node_type: string; node_id: number; node_name: string; olt_id: number | null; olt_name: string;
  affected_count: number; peak_affected: number; assigned: string[];
  acknowledged_by: string; resolved_by: string;
  opened_at: string | null; acknowledged_at: string | null; en_route_at: string | null;
  on_site_at: string | null; resolved_at: string | null; recovered_at: string | null;
  resolution_note: string; merged_into_id: number | null; escalation_level: number;
  lat: number | null; lng: number | null;
}
export interface IncidentLogEntry { id: number; at: string | null; username: string; action: string; status: string; note: string; photo: string }
export interface IncidentDetail extends IncidentSummary {
  maps_url: string; onus: Array<{ id: number; name: string; serial: string; status: string; customer: string; phone: string }>;
  online_now: number; logs: IncidentLogEntry[]; can_handle: boolean;
}

export interface IncidentReport {
  success: boolean; days: number; ttr_hours: number; total: number; active: number;
  resolved_handled: number; resolved_self: number; mttr_minutes: number | null; mtta_minutes: number | null;
  ttr_breaches: number; causes: { power: number; fiber: number; mixed: number };
  top_nodes: Array<{ node_type: string; node_id: number; node_name: string; count: number; customers: number }>;
  technicians: Array<{ name: string; resolved: number; avg_minutes: number }>;
}


export interface FlowSettings { flow_enabled: number; flow_port: number; flow_local_nets: string; flow_bucket_days: number; flow_hour_days: number; flow_client_days: number; flow_dns_minutes: number; flow_rust_enabled: number }
export interface FlowExporterRow { ip: string; name: string; version: number; packets: number; flows: number; last_seen: string | null; age_seconds: number | null }
export interface FlowStatus { exporter_ip: string; flow_ip: string; success: boolean; settings: FlowSettings; exporters: FlowExporterRow[]; server_ip: string; ip_names: number; has_data: boolean; rust?: { state: string; message: string; pid: number | null; last_batch_age: number | null } }
export interface FlowServiceRow { service: string; down: number; up: number; total: number; share: number }
export type FlowPoint = { ts: string } & Record<string, [number, number] | string>;
export interface FlowOverview { success: boolean; range: string; step: number; down: number; up: number; services: FlowServiceRow[]; series_names: string[]; series: FlowPoint[]; clients: number; unresolved_share: number }
export interface FlowClientRow { ip: string; down: number; up: number; total: number; user: string; onu: string; top_services: { service: string; total: number }[] }
export interface FlowClientDetail { success: boolean; ip: string; user: string; onu: string; services: { service: string; down: number; up: number; total: number }[]; series_names: string[]; series: FlowPoint[]; step: number }
export interface FlowIfaces { success: boolean; exporters: { exporter: string; name: string; interfaces: { if_index: number; name: string }[] }[] }


// ---- Native ACS (Phase 8) ----
export interface AcsMapInfo { onu_id: number; onu_name: string | null; onu_serial: string | null; confidence: string; reason: string | null; pinned: boolean; stale: boolean; linked_at: string | null; linked_by: string | null; checked_at: string | null }
export interface AcsDeviceInfo { tags?: string[]; label?: string | null; id: number; device_key: string; manufacturer: string; oui: string; product_class: string; serial_number: string; mac_address: string | null; model_name: string | null; software_version: string | null; hardware_version: string | null; data_model: string | null; last_ip: string | null; inform_count: number; first_seen_at: string | null; last_inform_at: string | null; last_boot_at: string | null; profile: { key: string; version: number | null; status: string | null } | null; map: AcsMapInfo | null }
export interface AcsCandidate { device_id: number; device_key: string; confidence: string; reason: string }
export interface AcsParam { path: string; value: string; type: string; secret: boolean; updated_at: string | null }
export interface AcsEvent { code: string; command_key: string; detail: string | null; at: string | null }
export interface AcsTaskInfo { id: number; rpc: string; status: string; attempts: number; max_attempts: number; created_at: string | null; claimed_at: string | null; finished_at: string | null; fault_code: number | null; fault_string: string | null; created_by: string | null; result: Record<string, unknown> | null }
export interface AcsStateItem { domain: string; value: string | null; unit: string; valid: boolean; note: string | null; raw_value: string; raw_path: string; encoding: string; profile_key: string | null; profile_version: number | null; updated_at: string | null; age_seconds: number | null; stale: boolean }
export interface AcsConfigChangeInfo { id: number; domain: string; status: string; detail: string | null; expected: Record<string, string>; previous: Record<string, string>; secrets: number; created_by: string | null; created_at: string | null; finished_at: string | null }
export interface AcsConfigView { wlans: { key: string; ssid: string; band: string | null; can_set_password: boolean }[]; pppoe: { username: string } | null; owners: Record<string, { method: string; changed_at: string; changed_by: string | null }>; lock: { method: string; operation: string; holder: string | null; expires_at: string } | null; changes: AcsConfigChangeInfo[] }
export interface OnuAcsResponse { success: boolean; enabled: boolean; service_configured: boolean; device: AcsDeviceInfo | null; candidates: AcsCandidate[]; params: AcsParam[]; params_truncated?: boolean; events: AcsEvent[]; tasks: AcsTaskInfo[]; state?: { items: AcsStateItem[]; inform_interval: number | null; stale_after_seconds: number }; olt?: { onu_rx_power: number | null; status: string; last_seen: string | null }; config?: AcsConfigView }
export type AcsAction = 'refresh' | 'reboot' | 'factory_reset';


// ---- Menu Native ACS (Phase 11) ----
export interface AcsServiceInfo { configured: boolean; reachable: boolean; error?: string; status?: { version: string; uptime_seconds: number; database: string; schema: string; cwmp: { enabled: boolean; bind?: string; active_sessions?: number; auth?: boolean; enrolment?: string; pending_enrolment?: number; informs_per_min?: number; auth_fail_max?: number; blocked_ips?: number }; task_queue: { enabled: boolean; secret_encryption?: boolean }; connection_request?: { enabled: boolean; require_peer_match?: boolean; allow_cidrs?: number; deny_cidrs?: number } } }
export interface AcsServiceSettings { enabled: boolean; cwmp_bind_ip: string; cwmp_port: number; internal_port: number; cwmp_username: string; has_cwmp_password: boolean; enrolment: string; informs_per_min: number; cr_username: string; has_cr_password: boolean; cr_allow_cidrs: string }
export interface AcsSupervisorStatus { state: string; message: string; pid: number | null; uptime_seconds: number | null; binary: { source: string | null; tree: string | null; file: string | null }; restarts: number; last_exit: number | null; download_error: string | null; log_tail: string[]; platform_release: boolean }
export interface AcsServiceResponse { success: boolean; external: boolean; settings: AcsServiceSettings; supervisor: AcsSupervisorStatus }
export interface AcsCrResult { status: string; detail?: string }
export interface AcsPendingDevice { device_key: string; oui: string; product_class: string; serial_number: string; manufacturer: string; last_ip: string; first_seen: number; last_seen: number; attempts: number }
export interface AcsPresetAction { type: 'add_tag' | 'remove_tag' | 'refresh_params' | 'run_provision' | 'run_workflow'; tag?: string; rule_id?: number; kind?: string }
export interface AcsWorkflow {
  id: number; device_id: number; kind: string; status: 'running' | 'done' | 'failed' | 'cancelled'; note: string | null; steps: number
  args: Record<string, unknown>; has_password: boolean; created_at: string | null; finished_at: string | null; created_by: string | null
}
export interface AcsPreset {
  id: number; builtin_key?: string | null; description?: string; name: string; enabled: boolean; mode: 'dry_run' | 'apply'; events: string; require_tag: string; data_model: string
  manufacturers: string; products: string; skip_products: string; actions: AcsPresetAction[]
  matched: number; executed: number; last_run_at: string | null; updated_at: string | null; updated_by: string | null
}

export interface AcsTagRule { tag: string; field: string; op: 'equals' | 'contains'; value: string }

export interface AcsFileInfo { id: number; filename: string; file_type: string; description: string | null; size: number; sha256: string; downloads: number; last_download_at: string | null; created_at: string | null; created_by: string | null; url?: string }
export interface AcsFaultRow extends AcsTaskRow { device_id?: number; serial?: string; model?: string | null; name?: string | null }
export interface AcsFaultGroup { fault_code: number | null; fault_string: string | null; count: number }
export interface AcsTaskRow { id: number; device_key: string; rpc: string; status: string; attempts: number; fault_code: number | null; fault_string: string | null; created_by: string | null; created_at: string | null; finished_at: string | null; onu: { id: number; name: string } | null }
export interface AcsOverview { service: AcsServiceInfo; devices: { total: number; inform_1h: number; inform_24h: number; silent_24h: number; mapped: number; unmapped: number; stale_map: number }; profiles: { key: string | null; status: string | null; count: number }[]; models: { manufacturer: string; product_class: string; count: number }[]; tasks_24h: Record<string, number>; recent_faults: AcsTaskRow[]; pending_changes: number }
export interface AcsDeviceSummary { rx_dbm?: number | null; tx_dbm?: number | null; temp_c?: number | null; uptime_s?: number | null; clients_24?: number | null; clients_5?: number | null; lan_hosts?: number | null; wan_ip?: string; wan_status?: string; ssid_24?: string; ssid_5?: string; pppoe_user?: string }
export interface AcsPinnedValue { path: string; value: string | null; secret: boolean; known: boolean; updated_at: string | null }
export interface AcsDeviceDetail { success: boolean; pinned?: AcsPinnedValue[]; service_configured: boolean; device: AcsListDevice; candidates: AcsCandidate[]; params: AcsParam[]; params_truncated?: boolean; events: AcsEvent[]; tasks: AcsTaskInfo[]; state: { items: AcsStateItem[]; inform_interval: number | null; stale_after_seconds: number }; olt?: { onu_rx_power: number | null; status: string; last_seen: string | null }; classification?: string; onu_candidates?: { onu_id: number; onu_name: string | null; confidence: string; reason: string }[] }
export interface AcsConfigField { name: string; label: string; value: string; kind: 'text' | 'bool' | 'number'; secret: boolean; editable: boolean; xsd: string }
export interface AcsConfigSection { section: string; base: string; fields: AcsConfigField[] }
export interface AcsHost { id: string; name: string; ip: string; mac: string; iface: string; source: string; active: boolean }
export interface AcsProvVar { secret: boolean; has_value: boolean; value: string }
export interface AcsProvParam { path: string; value: string; type: string; secret: boolean; optional: boolean; manufacturers?: string; products?: string; skip_products?: string }
export interface AcsProvRule { id: number; builtin_key: string | null; name: string; description: string; enabled: boolean; mode: 'dry_run' | 'apply'; data_model: string; manufacturers: string; products: string; skip_products: string; vars: Record<string, AcsProvVar>; params: AcsProvParam[]; updated_at: string | null; updated_by: string | null; counts: Record<string, number> }
export interface AcsProvPreview { devices: number; would_change: number; ok: number; blocked: number; failed: number; sample: { device_id: number; serial: string; model: string; changes: { path: string; value: string | null; secret: boolean }[] }[] }
export interface AcsProvSettings { success: boolean; acs_url: string; acs_user: string; has_acs_pass: boolean; cr_user: string; has_cr_pass: boolean }
export interface AcsDeviceConfig { success: boolean; sections: AcsConfigSection[]; hosts: AcsHost[]; can_edit: boolean }
export interface AcsListDevice extends AcsDeviceInfo { online?: boolean; summary?: AcsDeviceSummary; classification?: string; candidates?: { onu_id: number; onu_name: string | null; confidence: string; reason: string }[] }
export interface AcsProfileInfo { key: string; version?: number; vendor?: string; status?: string; data_model?: string; generic?: boolean; domains?: string[]; refresh?: string[]; notes?: string; sources?: string[]; devices: number }

export const api = {
  // Auth
  login: (username: string, password: string) =>
    request<{ success: boolean; user: User }>('/api/auth/login', {
      method: 'POST', body: JSON.stringify({ username, password }),
    }),
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  me: () => request<{ user: User }>('/api/auth/me'),
  updateProfile: (data: { full_name?: string; sidebar_name?: string; password?: string; current_password?: string; theme?: 'dark' | 'light' | 'system'; language?: 'id' | 'en' }) =>
    request<{ success: boolean; must_change_password?: boolean }>('/api/profile', { method: 'POST', body: JSON.stringify(data) }),

  // Insiden gangguan (Fase 3)
  incidents: (status: 'active' | 'closed' | 'all' = 'active') =>
    request<{ success: boolean; incidents: IncidentSummary[]; active_count: number; closed_count: number }>(`/api/incidents?status=${status}`),
  incident: (id: number) => request<{ success: boolean; incident: IncidentDetail }>(`/api/incidents/${id}`),
  incidentReport: (days: number) => request<IncidentReport>(`/api/incidents/report?days=${days}`),
  incidentStatus: (id: number, status: string, note = '') =>
    request<{ success: boolean; incident: IncidentSummary }>(`/api/incidents/${id}/status`, { method: 'POST', body: JSON.stringify({ status, note }) }),
  incidentNote: (id: number, note: string) =>
    request<{ success: boolean }>(`/api/incidents/${id}/notes`, { method: 'POST', body: JSON.stringify({ note }) }),
  incidentPhoto: async (id: number, file: File, note = '') => {
    const fd = new FormData(); fd.append('photo', file); fd.append('note', note);
    const res = await fetch(`${BASE}/api/incidents/${id}/photos`, { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as { success: boolean; photo: string };
  },

  oltImageUpload: async (oltId: number, file: File) => {
    const fd = new FormData(); fd.append('image', file);
    const res = await fetch(`${BASE}/api/olt/${oltId}/image`, { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as { success: boolean; image_url: string; message?: string; background_removed?: boolean; bg?: BgStatus };
  },
  oltImageDelete: (oltId: number) =>
    request<{ success: boolean; message?: string }>(`/api/olt/${oltId}/image`, { method: 'DELETE' }),

  oltModels: () => request<{ success: boolean; models: OltModelPhoto[] }>('/api/olt-models'),
  oltModelImageUpload: async (vendor: string, model: string, file: File) => {
    const fd = new FormData(); fd.append('vendor', vendor); fd.append('model', model); fd.append('image', file);
    const res = await fetch(`${BASE}/api/olt-models/image`, { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as { success: boolean; key: string; image_url: string; background_removed?: boolean; bg?: BgStatus };
  },
  oltImageEngine: () => request<{ success: boolean; bg: BgStatus; install: EngineInstall }>('/api/olt-images/engine'),
  oltImageEngineInstall: () => request<{ success: boolean; started: boolean; bg: BgStatus; install: EngineInstall }>('/api/olt-images/engine/install', { method: 'POST' }),
  oltImagesReprocess: () => request<{ success: boolean; total: number; removed: number; failed: number; bg: BgStatus }>('/api/olt-images/reprocess', { method: 'POST' }),
  oltModelImageDelete: (key: string) =>
    request<{ success: boolean }>(`/api/olt-models/${encodeURIComponent(key)}/image`, { method: 'DELETE' }),

  // Dashboard
  dashboardPulse: (hours = 24) => request<DashboardPulse>(`/api/dashboard/pulse?hours=${hours}`),
  dashboard: (opts?: { nocache?: boolean } | unknown) => request<DashboardData>(`/api/dashboard${opts && typeof opts === 'object' && 'nocache' in opts && opts.nocache ? '?nocache=1' : ''}`),

  // All ONUs
  allOnus: (params?: { olt?: string; status?: string; signal?: string; vendor?: string; pon?: string; search?: string; page?: number; page_size?: number; sort_by?: string; sort_dir?: 'asc' | 'desc' }) => {
    const q = new URLSearchParams();
    if (params?.olt && params.olt !== 'all') q.set('olt', params.olt);
    if (params?.status && params.status !== 'all') q.set('status', params.status);
    if (params?.signal && params.signal !== 'all') q.set('signal', params.signal);
    if (params?.vendor && params.vendor !== 'all') q.set('vendor', params.vendor);
    if (params?.pon && params.pon !== 'all') q.set('pon', params.pon);
    if (params?.search) q.set('search', params.search);
    if (params?.page) q.set('page', String(params.page));
    if (params?.page_size) q.set('page_size', String(params.page_size));
    if (params?.sort_by) q.set('sort_by', params.sort_by);
    if (params?.sort_dir) q.set('sort_dir', params.sort_dir);
    const qs = q.toString();
    return request<AllOnusData>(`/api/all-onus${qs ? '?' + qs : ''}`);
  },

  // ONU actions
  updateOnu: (id: number, data: Record<string, unknown>) =>
    request<{ success: boolean }>(`/api/onu/${id}/update`, { method: 'POST', body: JSON.stringify(data) }),
  deleteOnu: (id: number) =>
    request<{ success: boolean; message?: string }>(`/api/onu/${id}/delete`, { method: 'POST' }),
  onuAction: (id: number, action: string) =>
    request<{ success: boolean; message?: string }>(`/api/onu/${id}/action`, { method: 'POST', body: JSON.stringify({ action }) }),
  onuReplace: (id: number, newSerial: string) =>
    request<{ success: boolean; message?: string }>(`/api/onu/${id}/replace`, { method: 'POST', body: JSON.stringify({ new_serial: newSerial }) }),
  onuDetail: (id: number) => request<OnuDetailData>(`/api/onu/${id}/detail`),
  onuLiveDetail: (id: number) => request<{ success: boolean; live_detail: Record<string, unknown> | null; live_detail_error: string | null; history: Array<{ date: string; event: string }>; wan_services_json: string }>(`/api/onu/${id}/live-detail`),
  onuRxHistory: (id: number, range: '24h' | '7d' | '30d' | '90d') => request<{ success: boolean; range: string; points: RxHistoryPoint[] }>(`/api/onu/${id}/rx-history?range=${range}`),
  genieacsStatus: () => request<{ success: boolean; configured: boolean }>('/api/genieacs/status'),
  genieacsGetSettings: () => request<{ nbi_url: string; nbi_user: string; has_password: boolean }>('/api/genieacs/settings'),
  genieacsSaveSettings: (data: { nbi_url: string; nbi_user: string; nbi_password?: string }) => request<{ success: boolean }>('/api/genieacs/settings', { method: 'POST', body: JSON.stringify(data) }),
  genieacsTest: () => request<{ success: boolean; device_count: number; error: string }>('/api/genieacs/test', { method: 'POST' }),
  genieacsFaults: () => request<{ success: boolean; faults: AcsFault[] }>('/api/genieacs/faults'),
  genieacsDeleteFault: (id: string) => request<{ success: boolean; message: string }>(`/api/genieacs/faults/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  genieacsStale: () => request<{ success: boolean; hours: number; devices: { onu_id: number; name: string; device_id: string; last_inform: string }[] }>('/api/genieacs/stale'),
  acsBulkOptions: () => request<{ success: boolean; olts: { id: number; name: string }[]; models: string[]; nodes: { type: string; id: number; name: string }[]; files: { name: string; type: string; oui: string; product_class: string; version: string }[]; max: number }>('/api/genieacs/bulk/options'),
  acsBulkPreview: (filters: AcsBulkFilters) => request<{ success: boolean; count: number; stale: number; too_many: boolean; max: number; items: { onu_id: number; name: string; olt: string; model: string; last_inform: string | null; stale: boolean }[] }>('/api/genieacs/bulk/preview', { method: 'POST', body: JSON.stringify({ filters }) }),
  acsBulkRun: (data: { filters: AcsBulkFilters; action: string; params: Record<string, unknown>; confirm_count: number }) => request<{ success: boolean; message?: string; job: AcsBulkJob }>('/api/genieacs/bulk/run', { method: 'POST', body: JSON.stringify(data) }),
  acsBulkJobs: () => request<{ success: boolean; jobs: AcsBulkJob[] }>('/api/genieacs/bulk/jobs'),
  acsBulkJob: (id: number) => request<{ success: boolean; job: AcsBulkJob }>(`/api/genieacs/bulk/jobs/${id}`),
  acsBulkCancel: (id: number) => request<{ success: boolean }>(`/api/genieacs/bulk/jobs/${id}/cancel`, { method: 'POST' }),
  vpsRoutes: () => request<{ success: boolean; helper: 'ok' | 'missing' | 'no_sudo'; setup_cmd: string; routes: VpsRoute[]; suggestions: { cidr: string; gateway: string; mikrotik_id: number | null; router: string | null; clients: number; covered: boolean }[] }>('/api/vps-routes'),
  vpsRouteAdd: (data: { cidr: string; gateway: string; note?: string; mikrotik_id?: number | null }) => request<{ success: boolean; message?: string; route: VpsRoute }>('/api/vps-routes', { method: 'POST', body: JSON.stringify(data) }),
  vpsRouteDelete: (id: number) => request<{ success: boolean; message?: string }>(`/api/vps-routes/${id}`, { method: 'DELETE' }),
  vpsRouteApply: (id: number) => request<{ success: boolean; message: string }>(`/api/vps-routes/${id}/apply`, { method: 'POST' }),
  vpsRouteTest: (ip: string) => request<{ success: boolean; message?: string; reachable: boolean; ping: { sent: number; received: number; loss_pct: number; avg_rtt_ms: number | null } }>('/api/vps-routes/test', { method: 'POST', body: JSON.stringify({ ip }) }),
  genieacsSync: () => request<{ success: boolean; matched: number; total: number; errors: string[] }>('/api/genieacs/sync', { method: 'POST' }),
  onuTr069: (id: number) => request<{ success: boolean; connected: boolean; match_method?: string; pinned?: boolean; last_synced?: string; params: Tr069Params | null; faults?: AcsFault[] }>(`/api/onu/${id}/tr069`),
  aiSettings: () => request<{ success: boolean; config: Record<string, unknown> }>('/api/ai/settings'),
  aiSaveSettings: (data: Record<string, unknown>) => request<{ success: boolean; config: Record<string, unknown> }>('/api/ai/settings', { method: 'POST', body: JSON.stringify(data) }),
  aiTest: () => request<{ success: boolean; message: string }>('/api/ai/test', { method: 'POST' }),
  aiTranscribe: async (audio: Blob, lang: string) => {
    const fd = new FormData(); fd.append('audio', audio, 'voice'); fd.append('lang', lang);
    const res = await fetch(`${BASE}/api/ai/transcribe`, { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as { success: boolean; text: string };
  },
  aiAsk: (question: string) => request<{ success: boolean; answer: string }>('/api/ai/ask', { method: 'POST', body: JSON.stringify({ question }) }),
  onuTr069Reboot: (id: number) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/reboot`, { method: 'POST' }),
  onuAcs: (id: number) => request<OnuAcsResponse>(`/api/onu/${id}/acs`),
  onuAcsAction: (id: number, action: AcsAction, confirm?: string) => request<{ success: boolean; message?: string; task: { id: number; status: string }; delivery: string; connection_request?: AcsCrResult }>(`/api/onu/${id}/acs/action`, { method: 'POST', body: JSON.stringify(confirm ? { action, confirm } : { action }) }),
  onuAcsConfig: (id: number, body: Record<string, unknown>) => request<{ success: boolean; change: AcsConfigChangeInfo; delivery: string; connection_request?: AcsCrResult }>(`/api/onu/${id}/acs/config`, { method: 'POST', body: JSON.stringify(body) }),
  acsOverview: () => request<AcsOverview & { success: boolean }>('/api/acs/overview'),
  ddOverview: () => request<DdOverview>('/api/downdetector/overview'),
  ddHistory: (id: number, hours: number) => request<DdHistory>(`/api/downdetector/targets/${id}/history?hours=${hours}`),
  ddAddTarget: (d: { name: string; host: string; category?: string; check_http?: boolean; check_icmp?: boolean }) => request<{ success: boolean; id: number }>('/api/downdetector/targets', { method: 'POST', body: JSON.stringify(d) }),
  ddUpdateTarget: (id: number, d: Partial<{ name: string; enabled: boolean; check_http: boolean; check_icmp: boolean }>) => request<{ success: boolean }>(`/api/downdetector/targets/${id}`, { method: 'PUT', body: JSON.stringify(d) }),
  ddDeleteTarget: (id: number) => request<{ success: boolean }>(`/api/downdetector/targets/${id}`, { method: 'DELETE' }),
  ddSaveSettings: (d: Partial<DdSettings>) => request<{ success: boolean; settings: DdSettings }>('/api/downdetector/settings', { method: 'PUT', body: JSON.stringify(d) }),
  ddRunNow: () => request<{ success: boolean; skipped?: boolean; message?: string }>('/api/downdetector/run', { method: 'POST' }),
  dnsOverview: () => request<DnsOverview>('/api/dnsmon/overview'),
  dnsAddResolver: (d: { name: string; ip: string; kind: string }) => request<{ success: boolean }>('/api/dnsmon/resolvers', { method: 'POST', body: JSON.stringify(d) }),
  dnsUpdateResolver: (id: number, enabled: boolean) => request<{ success: boolean }>(`/api/dnsmon/resolvers/${id}`, { method: 'PUT', body: JSON.stringify({ enabled }) }),
  dnsDeleteResolver: (id: number) => request<{ success: boolean }>(`/api/dnsmon/resolvers/${id}`, { method: 'DELETE' }),
  dnsAddDomain: (domain: string) => request<{ success: boolean }>('/api/dnsmon/domains', { method: 'POST', body: JSON.stringify({ domain }) }),
  dnsUpdateDomain: (id: number, enabled: boolean) => request<{ success: boolean }>(`/api/dnsmon/domains/${id}`, { method: 'PUT', body: JSON.stringify({ enabled }) }),
  dnsDeleteDomain: (id: number) => request<{ success: boolean }>(`/api/dnsmon/domains/${id}`, { method: 'DELETE' }),
  acsDevices: (p: { filter?: string; days?: number; tag?: string; q?: string; page?: number; per_page?: number; sort?: string }) => request<{ success: boolean; total: number; page: number; per_page: number; devices: AcsListDevice[] }>(`/api/acs/devices?${new URLSearchParams(Object.entries(p).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]))}`),
  acsTasks: (p: { status?: string; page?: number; per_page?: number }) => request<{ success: boolean; total: number; page: number; per_page: number; tasks: AcsTaskRow[] }>(`/api/acs/tasks?${new URLSearchParams(Object.entries(p).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]))}`),
  acsProfiles: () => request<{ success: boolean; reachable: boolean; message?: string; profiles: AcsProfileInfo[] }>('/api/acs/profiles'),
  acsSettings: () => request<{ success: boolean; service: AcsServiceInfo; map_minutes: number; autorefresh_hours: number; internal_url: string }>('/api/acs/settings'),
  acsSaveSettings: (map_minutes: number, autorefresh_hours?: number) => request<{ success: boolean; map_minutes: number; autorefresh_hours: number }>('/api/acs/settings', { method: 'PUT', body: JSON.stringify(autorefresh_hours === undefined ? { map_minutes } : { map_minutes, autorefresh_hours }) }),
  acsEnrolment: () => request<{ success: boolean; policy: string | null; pending: AcsPendingDevice[] }>('/api/acs/enrolment'),
  acsEnrolApprove: (body: { device_key?: string; oui?: string; product_class?: string; serial_number?: string; manufacturer?: string }) => request<{ success: boolean; device_key: string; created: boolean }>('/api/acs/enrolment/approve', { method: 'POST', body: JSON.stringify(body) }),
  acsEnrolDismiss: (device_key: string) => request<{ success: boolean; removed: boolean }>('/api/acs/enrolment/dismiss', { method: 'POST', body: JSON.stringify({ device_key }) }),
  acsService: () => request<AcsServiceResponse>('/api/acs/service'),
  acsSaveService: (body: Record<string, unknown>) => request<AcsServiceResponse>('/api/acs/service', { method: 'PUT', body: JSON.stringify(body) }),
  acsRestartService: () => request<{ success: boolean }>('/api/acs/service/restart', { method: 'POST' }),
  acsReconcile: () => request<{ success: boolean; stats: Record<string, number> }>('/api/acs/reconcile', { method: 'POST' }),
  acsTags: () => request<{ success: boolean; tags: { tag: string; count: number }[] }>('/api/acs/tags'),
  acsSetTags: (deviceId: number, tags: string[]) => request<{ success: boolean; tags: string[] }>(`/api/acs/devices/${deviceId}/tags`, { method: 'PUT', body: JSON.stringify({ tags }) }),
  acsTagsBulk: (body: { device_ids: number[]; add?: string[]; remove?: string[] }) => request<{ success: boolean; devices: number; added: number; removed: number; skipped: number }>('/api/acs/tags/bulk', { method: 'POST', body: JSON.stringify(body) }),
  acsPresets: () => request<{ success: boolean; presets: AcsPreset[]; builtins_missing: string[]; events: string[]; actions: AcsPresetAction['type'][]; max: number }>('/api/acs/presets'),
  acsPresetSave: (id: number | null, body: Record<string, unknown>) => request<{ success: boolean; preset: AcsPreset }>(id ? `/api/acs/presets/${id}` : '/api/acs/presets', { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) }),
  acsPresetSeed: () => request<{ success: boolean; created: number }>('/api/acs/presets/seed', { method: 'POST' }),
  acsWorkflows: (deviceId: number) => request<{ success: boolean; workflows: AcsWorkflow[] }>(`/api/acs/devices/${deviceId}/workflows`),
  acsWorkflowRun: (deviceId: number, body: Record<string, unknown>) => request<{ success: boolean; workflow: AcsWorkflow }>(`/api/acs/devices/${deviceId}/workflows`, { method: 'POST', body: JSON.stringify(body) }),
  acsWorkflowCancel: (id: number) => request<{ success: boolean }>(`/api/acs/workflows/${id}/cancel`, { method: 'POST' }),
  acsPresetDelete: (id: number) => request<{ success: boolean }>(`/api/acs/presets/${id}`, { method: 'DELETE' }),
  acsPresetPreview: (id: number) => request<{ success: boolean; total: number; matching: number; sample: { id: number; serial: string; model: string }[] }>(`/api/acs/presets/${id}/preview`, { method: 'POST' }),
  acsTagRules: () => request<{ success: boolean; rules: AcsTagRule[]; fields: string[]; max: number }>('/api/acs/tag-rules'),
  acsSetTagRules: (rules: AcsTagRule[]) => request<{ success: boolean; rules: AcsTagRule[] }>('/api/acs/tag-rules', { method: 'PUT', body: JSON.stringify({ rules }) }),
  acsApplyTagRules: () => request<{ success: boolean; added: number }>('/api/acs/tag-rules/apply', { method: 'POST' }),
  acsFaults: (p: { acked?: boolean; code?: string; page?: number; per_page?: number }) => request<{ success: boolean; total: number; page: number; per_page: number; groups: AcsFaultGroup[]; faults: AcsFaultRow[] }>(`/api/acs/faults?${new URLSearchParams(Object.entries({ acked: p.acked ? '1' : '', code: p.code ?? '', page: String(p.page ?? 1), per_page: String(p.per_page ?? 50) }).filter(([, v]) => v !== '') as [string, string][])}`),
  acsFaultsAck: (body: { task_ids?: number[]; all?: boolean; code?: string }) => request<{ success: boolean; acked: number }>('/api/acs/faults/ack', { method: 'POST', body: JSON.stringify(body) }),
  acsFirmware: (deviceId: number, src: { url?: string; file_id?: number }, confirm: string) => request<{ success: boolean; task: { id: number } }>(`/api/acs/devices/${deviceId}/firmware`, { method: 'POST', body: JSON.stringify({ ...src, confirm }) }),
  acsPins: () => request<{ success: boolean; pins: string[]; max: number }>('/api/acs/pins'),
  acsSavePins: (pins: string[]) => request<{ success: boolean; pins: string[] }>('/api/acs/pins', { method: 'PUT', body: JSON.stringify({ pins }) }),
  acsSilent: () => request<{ success: boolean; total: number; never: number; buckets: { days: number; count: number }[] }>('/api/acs/silent'),
  acsFiles: () => request<{ success: boolean; files: AcsFileInfo[]; max_mb: number; base_url: string }>('/api/acs/files'),
  // Unggah bertahap (potongan ≤ 512 KB) agar lolos batas body nginx bawaan 1 MB tanpa mengubah nginx.
  acsFileUpload: async (file: File, fileType: string, description: string, onProgress?: (pct: number) => void) => {
    const hdr = { 'X-Requested-With': 'XMLHttpRequest' };
    const call = async (url: string, init: RequestInit) => {
      const res = await fetch(`${BASE}${url}`, { credentials: 'include', ...init });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
      return data;
    };
    const st = await call('/api/acs/files/chunked', {
      method: 'POST', headers: { ...hdr, 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename: file.name, file_type: fileType, description, size: file.size }),
    }) as { upload_id: string; chunk_bytes: number };
    const base = `/api/acs/files/chunked/${st.upload_id}`;
    try {
      let off = 0, tries = 0;
      while (off < file.size) {
        const end = Math.min(off + st.chunk_bytes, file.size);
        try {
          const r = await call(`${base}?offset=${off}`, { method: 'PUT', headers: { ...hdr, 'Content-Type': 'application/octet-stream' }, body: file.slice(off, end) });
          off = r.received; tries = 0;
          onProgress?.(Math.round((off / file.size) * 100));
        } catch (e) {
          // 409 = server sudah punya lebih banyak/sedikit; sinkronkan lalu lanjut. Gangguan jaringan: ulang maks 3×.
          const received = e instanceof ApiError && e.status === 409 ? (e.data as { received?: number } | undefined)?.received : undefined;
          if (typeof received === 'number') { off = received; if (++tries > 3) throw e; continue; }
          if (e instanceof ApiError || ++tries > 3) throw e;
        }
      }
      return await call(`${base}/finish`, { method: 'POST', headers: hdr }) as { success: boolean; file: AcsFileInfo };
    } catch (e) {
      call(base, { method: 'DELETE', headers: hdr }).catch(() => undefined);
      throw e;
    }
  },
  acsFileDelete: (id: number) => request<{ success: boolean }>(`/api/acs/files/${id}`, { method: 'DELETE' }),
  acsFilesBaseUrl: (files_base_url: string) => request<{ success: boolean; files_base_url: string }>('/api/acs/settings', { method: 'PUT', body: JSON.stringify({ files_base_url }) }),
  onuAcsCancelTask: (id: number, taskId: number) => request<{ success: boolean; message?: string }>(`/api/onu/${id}/acs/tasks/${taskId}/cancel`, { method: 'POST' }),
  acsDevice: (id: number) => request<AcsDeviceDetail>(`/api/acs/devices/${id}`),
  acsDeviceAction: (id: number, action: AcsAction, confirm?: string) => request<{ success: boolean; task: { id: number; status: string }; delivery: string; connection_request?: AcsCrResult }>(`/api/acs/devices/${id}/action`, { method: 'POST', body: JSON.stringify(confirm ? { action, confirm } : { action }) }),
  acsProvRules: () => request<{ success: boolean; rules: AcsProvRule[]; builtins_missing: string[] }>('/api/acs/provision/rules'),
  acsProvSeed: () => request<{ success: boolean; created: number }>('/api/acs/provision/seed', { method: 'POST' }),
  acsProvSave: (id: number | null, body: Record<string, unknown>) => request<{ success: boolean; rule: AcsProvRule }>(id ? `/api/acs/provision/rules/${id}` : '/api/acs/provision/rules', { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) }),
  acsProvDelete: (id: number) => request<{ success: boolean }>(`/api/acs/provision/rules/${id}`, { method: 'DELETE' }),
  acsProvPreview: (id: number) => request<{ success: boolean; preview: AcsProvPreview }>(`/api/acs/provision/rules/${id}/preview`, { method: 'POST' }),
  acsProvSettings: () => request<AcsProvSettings>('/api/acs/provision/settings'),
  acsProvSetUrl: (acs_url: string) => request<AcsProvSettings>('/api/acs/provision/settings', { method: 'PUT', body: JSON.stringify({ acs_url }) }),
  acsDeviceCr: (id: number) => request<{ success: boolean; username: string; has_password: boolean }>(`/api/acs/devices/${id}/cr`),
  acsDeviceCrSave: (id: number, username: string, password: string) => request<{ success: boolean; username: string; has_password: boolean }>(`/api/acs/devices/${id}/cr`, { method: 'PUT', body: JSON.stringify({ username, password }) }),
  acsDeviceCrDelete: (id: number) => request<{ success: boolean }>(`/api/acs/devices/${id}/cr`, { method: 'DELETE' }),
  acsDeviceLabel: (id: number, label: string) => request<{ success: boolean; label: string | null }>(`/api/acs/devices/${id}/label`, { method: 'PUT', body: JSON.stringify({ label }) }),
  acsDeviceConfig: (id: number) => request<AcsDeviceConfig>(`/api/acs/devices/${id}/config`),
  acsDeviceConfigApply: (id: number, body: { set?: { name: string; value: string }[]; add?: string[]; delete?: string[]; confirm_delete?: string }) => request<{ success: boolean; tasks: number[]; delivery: string; connection_request?: AcsCrResult }>(`/api/acs/devices/${id}/config`, { method: 'POST', body: JSON.stringify({ confirm: 'UBAH KONFIGURASI', ...body }) }),
  acsDeviceCancelTask: (id: number, taskId: number) => request<{ success: boolean }>(`/api/acs/devices/${id}/tasks/${taskId}/cancel`, { method: 'POST' }),
  acsMapLink: (device_id: number, onu_id: number, replace = false) => request<{ success: boolean; message?: string }>('/api/acs/map', { method: 'POST', body: JSON.stringify({ device_id, onu_id, replace }) }),
  acsMapUnlink: (onu_id: number) => request<{ success: boolean; message?: string }>(`/api/acs/map/${onu_id}`, { method: 'DELETE' }),
  onuTr069Refresh: (id: number) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/refresh`, { method: 'POST' }),
  onuTr069SetWifi: (id: number, data: { ssid: string; password?: string; band?: string; index?: number }) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/wifi`, { method: 'POST', body: JSON.stringify(data) }),
  onuTr069AddObject: (id: number, object_name: string) => request<{ success: boolean; instance: string; message: string }>(`/api/onu/${id}/tr069/add-object`, { method: 'POST', body: JSON.stringify({ object_name }) }),
  onuTr069DelObject: (id: number, object_name: string) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/del-object`, { method: 'POST', body: JSON.stringify({ object_name }) }),
  onuTr069AddWan: (id: number, data: { type: string; vlan_id?: string; username?: string; password?: string; service?: string; nat?: boolean; addressing?: string }) => request<{ success: boolean; instance: string; message: string }>(`/api/onu/${id}/tr069/add-wan`, { method: 'POST', body: JSON.stringify(data) }),
  onuTr069WanBind: (id: number, conn_key: string, vlan_id: string) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/wan-bind`, { method: 'POST', body: JSON.stringify({ conn_key, vlan_id }) }),
  onuTr069SetParams: (id: number, params: Record<string, string>) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/params`, { method: 'POST', body: JSON.stringify({ params }) }),
  onuTr069SetPppoe: (id: number, data: { username: string; password?: string }) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/pppoe`, { method: 'POST', body: JSON.stringify(data) }),
  onuTr069FactoryReset: (id: number) => request<{ success: boolean; message: string; queued?: boolean }>(`/api/onu/${id}/tr069/factory-reset`, { method: 'POST' }),
  onuTr069Tasks: (id: number) => request<{ success: boolean; tasks: { _id: string; name: string; timestamp: string; retries: number }[] }>(`/api/onu/${id}/tr069/tasks`),
  onuMapLock: (id: number, locked: boolean) => request<{ success: boolean; map_locked: boolean }>(`/api/onu/${id}/map-lock`, { method: 'POST', body: JSON.stringify({ locked }) }),
  parseMapsLink: (text: string) => request<{ success: boolean; lat?: number; lng?: number; message?: string }>('/api/ftth/parse-maps-link', { method: 'POST', body: JSON.stringify({ text }) }),
  onuPinsLightweight: () => request<{ success: boolean; pins: OnuPin[] }>('/api/ftth/map/onu-pins'),
  apiTokensList: () => request<{ success: boolean; data: ApiTokenInfo[] }>('/api/v1/tokens'),
  apiTokenCreate: (data: { name: string; abilities?: string; expires_days?: number }) => request<{ success: boolean; data: { token: string; id: number; name: string } }>('/api/v1/tokens', { method: 'POST', body: JSON.stringify(data) }),
  apiTokenRevoke: (id: number) => request<{ success: boolean; data: { id: number; revoked: boolean } }>(`/api/v1/tokens/${id}/revoke`, { method: 'POST' }),
  onuTraffic: (id: number) => request<{ success: boolean; traffic: { downstream_kbps: string; upstream_kbps: string } }>(`/api/onu/${id}/traffic`),
  onuGetStatus: (id: number) => request<{ success: boolean; status?: Record<string, unknown>; data?: Record<string, unknown>; message?: string }>(`/api/onu/${id}/get-status`, { method: 'POST' }),
  onuLiveInfo: (id: number) => request(`/api/onu/${id}/live-info`),
  refreshSignal: (oltId: number) =>
    request<{ success: boolean; updated: number; total: number }>(`/api/olt/${oltId}/refresh-signal`, { method: 'POST' }),

  // RX Color Ranges
  getRxColors: () => request<{ ranges: RxColorRange[] }>('/api/customization/rx-colors'),
  saveRxColors: (ranges: RxColorRange[]) =>
    request<{ success: boolean; message?: string }>('/api/customization/rx-colors', { method: 'POST', body: JSON.stringify({ ranges }) }),

  // OLT
  syncOlt: (oltId: number) => request<{ success: boolean; queued?: boolean; message?: string }>(`/api/olt/${oltId}/sync`, { method: 'POST' }),
  syncAllOlts: () => request(`/api/olt/sync-all`, { method: 'POST' }),
  syncStatus: (oltId: number) => request<SyncStatus>(`/api/olt/${oltId}/sync-status`),
  getOlt: (oltId: number) => request<OltFullData>(`/api/olt/${oltId}`),
  oltLogs: (oltId: number, type: string, lines?: number) => {
    const qs = new URLSearchParams({ type });
    if (lines) qs.set('lines', String(lines));
    return request<{ success: boolean; type: string; total_lines: number; lines: string[]; message?: string }>(`/api/olt/${oltId}/olt-logs?${qs}`);
  },
  syncLogs: (oltId: number, lines?: number) => {
    const qs = new URLSearchParams();
    if (lines) qs.set('lines', String(lines));
    return request<{ success: boolean; total_lines: number; lines: string[]; message?: string }>(`/api/olt/${oltId}/sync-logs?${qs}`);
  },
  onuStatusHistory: (oltId: number, limit?: number, status?: string) => {
    const qs = new URLSearchParams();
    if (limit) qs.set('limit', String(limit));
    if (status && status !== 'all') qs.set('status', status);
    return request<{ success: boolean; total: number; records: OnuStatusHistoryRecord[] }>(`/api/olt/${oltId}/onu-status-history?${qs}`);
  },
  discoverSlots: (oltId: number) => request<{ success: boolean; message: string; cards: unknown[]; fans: unknown[]; temperature: number | null }>(`/api/olt/${oltId}/discover-slots`, { method: 'POST' }),
  testConnection: (oltId: number | null, data: Record<string, unknown>) => {
    const url = oltId ? `/api/olt/${oltId}/test-connection` : '/api/olt/test-connection';
    return request<TestConnectionResult>(url, { method: 'POST', body: JSON.stringify(data) });
  },

  // FTTH Infrastructure
  ftthStats: () => request<FTTHStats>('/api/ftth/stats'),
  ftthQuality: () => request<FTTHQualityReport>('/api/ftth/quality'),
  ftthMapConfig: () => request<{ success: boolean; google: boolean; google_key: string }>('/api/ftth/map-config'),
  ftthMapConfigSave: (data: { google_key?: string; clear?: boolean }) => request<{ success: boolean; google: boolean }>('/api/ftth/map-config', { method: 'PUT', body: JSON.stringify(data) }),
  ftthBudgetSettings: () => request<{ success: boolean; settings: Record<string, number>; defaults: Record<string, number>; splitter_loss: Record<string, number> }>('/api/ftth/budget-settings'),
  ftthBudgetSettingsSave: (data: Record<string, number>) => request<{ success: boolean; settings: Record<string, number> }>('/api/ftth/budget-settings', { method: 'PUT', body: JSON.stringify(data) }),
  ftthTree: () => request<{ success: boolean; tree: FTTHItem[] }>('/api/ftth/tree'),
  ftthMap: () => request<{ success: boolean; markers: FTTHMarker[]; lines: FTTHLine[] }>('/api/ftth/map'),
  ftthOtbList: () => request<{ success: boolean; items: FTTHOtb[] }>('/api/ftth/otb'),
  ftthOtbCreate: (data: Partial<FTTHOtb>) => request<{ success: boolean; item: FTTHOtb }>('/api/ftth/otb', { method: 'POST', body: JSON.stringify(data) }),
  ftthOtbUpdate: (id: number, data: Partial<FTTHOtb>) => request<{ success: boolean; item: FTTHOtb }>(`/api/ftth/otb/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthOtbDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/otb/${id}`, { method: 'DELETE' }),
  ftthOtbPorts: (otbId: number) => request<{ success: boolean; ports: FTTHOtbPort[] }>(`/api/ftth/otb/${otbId}/ports`),
  ftthOtbPortUpdate: (id: number, data: Partial<FTTHOtbPort>) => request<{ success: boolean; port: FTTHOtbPort }>(`/api/ftth/otb-port/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthOdcList: (otbId?: number) => request<{ success: boolean; items: FTTHOdc[] }>(`/api/ftth/odc${otbId ? '?otb_id=' + otbId : ''}`),
  ftthOdcCreate: (data: Partial<FTTHOdc>) => request<{ success: boolean; item: FTTHOdc }>('/api/ftth/odc', { method: 'POST', body: JSON.stringify(data) }),
  ftthOdcUpdate: (id: number, data: Partial<FTTHOdc>) => request<{ success: boolean; item: FTTHOdc }>(`/api/ftth/odc/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthOdcDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/odc/${id}`, { method: 'DELETE' }),
  ftthOdpList: (odcId?: number) => request<{ success: boolean; items: FTTHOdp[] }>(`/api/ftth/odp${odcId ? '?odc_id=' + odcId : ''}`),
  ftthOdpCreate: (data: Partial<FTTHOdp>) => request<{ success: boolean; item: FTTHOdp }>('/api/ftth/odp', { method: 'POST', body: JSON.stringify(data) }),
  ftthOdpUpdate: (id: number, data: Partial<FTTHOdp>) => request<{ success: boolean; item: FTTHOdp }>(`/api/ftth/odp/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthOdpDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/odp/${id}`, { method: 'DELETE' }),
  ftthOdpPorts: (odpId: number) => request<{ success: boolean; ports: FTTHOdpPort[] }>(`/api/ftth/odp/${odpId}/ports`),
  ftthOdpSeedOnuCoords: (odpId: number) => request<{ success: boolean; updated: number; skipped: number; message: string }>(`/api/ftth/odp/${odpId}/seed-onu-coords`, { method: 'POST' }),
  ftthOdpPortUpdate: (id: number, data: Partial<FTTHOdpPort> & { latitude?: number | null; longitude?: number | null }) => request<{ success: boolean; port: FTTHOdpPort; warning?: string | null }>(`/api/ftth/odp-port/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthOdpPortDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/odp-port/${id}`, { method: 'DELETE' }),
  ftthJcList: () => request<{ success: boolean; items: FTTHJc[] }>('/api/ftth/jc'),
  ftthJcCreate: (data: Partial<FTTHJc>) => request<{ success: boolean; item: FTTHJc }>('/api/ftth/jc', { method: 'POST', body: JSON.stringify(data) }),
  ftthJcUpdate: (id: number, data: Partial<FTTHJc>) => request<{ success: boolean; item: FTTHJc }>(`/api/ftth/jc/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthJcDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/jc/${id}`, { method: 'DELETE' }),
  ftthJcSpliceCreate: (jcId: number, data: { core_in: number; core_out: number; label?: string; tube_in_label?: string; tube_out_label?: string }) => request<{ success: boolean; splice: FTTHJcSplice }>(`/api/ftth/jc/${jcId}/splice`, { method: 'POST', body: JSON.stringify(data) }),
  ftthJcSpliceUpdate: (jcId: number, spliceId: number, data: Partial<{ core_in: number; core_out: number; label: string; tube_in_label: string; tube_out_label: string }>) => request<{ success: boolean; splice: FTTHJcSplice }>(`/api/ftth/jc/${jcId}/splice/${spliceId}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthJcSpliceDelete: (jcId: number, spliceId: number) => request<{ success: boolean }>(`/api/ftth/jc/${jcId}/splice/${spliceId}`, { method: 'DELETE' }),
  ftthAvailableOnus: (oltId?: number) => request<{ success: boolean; onus: FTTHAvailableOnu[] }>(`/api/ftth/available-onus${oltId ? '?olt_id=' + oltId : ''}`),
  ftthCores: (ownerType: 'otb' | 'odc' | 'jc', ownerId: number) => request<{ success: boolean; cores: FTTHFiberCore[] }>(`/api/ftth/cores/${ownerType}/${ownerId}`),
  ftthCoreHistory: (coreId: number) => request<{ success: boolean; history: FTTHCoreHistoryEntry[] }>(`/api/ftth/cores/${coreId}/history`),
  ftthTraceOnu: (onuId: number) => request<{ success: boolean; complete: boolean; hops: FTTHTraceHop[]; message?: string; total_attenuation_db: number | null; budget?: FTTHLossBudget | null }>(`/api/ftth/trace/onu/${onuId}`),

  // Mikrotik link-state monitoring
  mikrotikList: () => request<{ success: boolean; devices: MikrotikDevice[] }>('/api/mikrotik'),
  mikrotikCreate: (data: Partial<MikrotikDevice> & { api_password?: string }) => request<{ success: boolean; device: MikrotikDevice }>('/api/mikrotik', { method: 'POST', body: JSON.stringify(data) }),
  mikrotikUpdate: (id: number, data: Partial<MikrotikDevice> & { api_password?: string }) => request<{ success: boolean; device: MikrotikDevice }>(`/api/mikrotik/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  mikrotikDelete: (id: number) => request<{ success: boolean }>(`/api/mikrotik/${id}`, { method: 'DELETE' }),
  mikrotikTest: (id: number) => request<{ success: boolean; identity?: string; active_sessions?: number; message?: string }>(`/api/mikrotik/${id}/test`, { method: 'POST' }),
  mikrotikPollNow: () => request<{ success: boolean; devices: { name: string; ok: boolean; sessions?: number; error?: string }[]; states: Record<string, number>; reconciled: number; message?: string }>('/api/mikrotik/poll-now', { method: 'POST' }),
  mikrotikMacMatch: (strip = 0, offset = 0) => request<{ success: boolean; matches: MacMatchResult[]; collisions: number; sessions: number; onus_scanned: number; device_errors: string[] }>(`/api/mikrotik/mac-match?strip=${strip}&offset=${offset}`),
  mikrotikMacMatchApply: (pairs: { onu_id: number; name: string }[]) => request<{ success: boolean; updated: number; errors: string[] }>('/api/mikrotik/mac-match', { method: 'POST', body: JSON.stringify({ pairs }) }),
  onuDiagnosis: (onuId: number) => request<{ success: boolean; diagnosis: OnuDiagnosis }>(`/api/onu/${onuId}/diagnosis`),
  onuLinkState: (onuId: number) => request<{ success: boolean; state: OnuLinkState | null }>(`/api/onu/${onuId}/link-state`),
  onuPingClient: (onuId: number) => request<{ success: boolean; source: string; ip: string; ping: { sent: number; received: number; loss_pct: number; avg_rtt_ms: number | null }; state: OnuLinkState; message?: string }>(`/api/onu/${onuId}/ping`, { method: 'POST' }),
  ftthImpact: (nodeType: 'otb' | 'jc' | 'odc' | 'odp', nodeId: number) => request<{ success: boolean; name?: string; total: number; online: number; offline: number; customers: Array<{ id: number; name: string; serial: string; status: string }>; truncated: boolean }>(`/api/ftth/impact/${nodeType}/${nodeId}`),
  ftthPonList: () => request<{ success: boolean; items: FTTHPonPort[] }>('/api/ftth/pon'),
  ftthPonRealPorts: (oltId: number) => request<{ success: boolean; olt_name: string; ports: FTTHRealPonPort[] }>(`/api/ftth/pon/real/${oltId}`),
  ftthPonCreate: (data: Partial<FTTHPonPort>) => request<{ success: boolean; item: FTTHPonPort }>('/api/ftth/pon', { method: 'POST', body: JSON.stringify(data) }),
  ftthPonUpdate: (id: number, data: Partial<FTTHPonPort>) => request<{ success: boolean; item: FTTHPonPort }>(`/api/ftth/pon/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthPonDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/pon/${id}`, { method: 'DELETE' }),
  snmpDevices: () => request<{ success: boolean; devices: SnmpDevice[]; summary: Record<string, number> }>('/api/snmp/devices'),
  snmpDevice: (id: number) => request<{ success: boolean; device: SnmpDevice; ports: SnmpPort[]; sensors: SnmpSensor[]; events: SnmpEvent[]; neighbors: SnmpNeighbor[] }>(`/api/snmp/devices/${id}`),
  snmpDeviceCreate: (data: SnmpDeviceForm) => request<{ success: boolean; device: SnmpDevice }>('/api/snmp/devices', { method: 'POST', body: JSON.stringify(data) }),
  snmpDeviceUpdate: (id: number, data: Partial<SnmpDeviceForm>) => request<{ success: boolean; device: SnmpDevice }>(`/api/snmp/devices/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  snmpDeviceDelete: (id: number) => request<{ success: boolean }>(`/api/snmp/devices/${id}`, { method: 'DELETE' }),
  snmpDeviceDiscover: (id: number) => request<{ success: boolean; message: string }>(`/api/snmp/devices/${id}/discover`, { method: 'POST' }),
  snmpTest: (data: Partial<SnmpDeviceForm> & { device_id?: number }) =>
    request<{ success: boolean; ok: boolean; sys_name?: string; sys_descr?: string; vendor?: string; ms?: number; error?: string }>('/api/snmp/test', { method: 'POST', body: JSON.stringify(data) }),
  flowStatus: (deviceId: number) => request<FlowStatus>(`/api/flow/status?device_id=${deviceId}`),
  flowSettingsSave: (d: Partial<FlowSettings>) => request<{ success: boolean; settings: FlowSettings }>('/api/flow/settings', { method: 'PUT', body: JSON.stringify(d) }),
  flowInterfaces: (deviceId: number) => request<FlowIfaces>(`/api/flow/interfaces?device_id=${deviceId}`),
  flowOverview: (q: { device_id: number; range: string; if_index?: string }) => request<FlowOverview>(`/api/flow/overview?${new URLSearchParams(Object.entries(q).filter(([, v]) => v) as unknown as [string, string][])}`),
  flowClients: (q: { device_id: number; range: string; service?: string; q?: string }) => request<{ success: boolean; clients: FlowClientRow[] }>(`/api/flow/clients?${new URLSearchParams(Object.entries(q).filter(([, v]) => v) as unknown as [string, string][])}`),
  flowClient: (ip: string, q: { device_id: number; range: string }) => request<FlowClientDetail>(`/api/flow/client/${encodeURIComponent(ip)}?${new URLSearchParams(Object.entries(q).filter(([, v]) => v) as unknown as [string, string][])}`),
  snmpGraph: (q: { device_id: number; port_id?: number; metrics: string; range: string; compare?: boolean }) => {
    const qs = new URLSearchParams({ device_id: String(q.device_id), metrics: q.metrics, range: q.range });
    if (q.port_id) qs.set('port_id', String(q.port_id));
    if (q.compare) qs.set('compare', '1');
    return request<SnmpGraphData>(`/api/snmp/graph?${qs}`);
  },
  snmpDeviceMetrics: (id: number) => request<{ success: boolean; metrics: { metric: string; name: string }[] }>(`/api/snmp/devices/${id}/metrics`),
  snmpPortDetail: (portId: number) => request<{ success: boolean; port: SnmpPort; detail: SnmpPortDetail; macs?: SnmpPortMac[] }>(`/api/snmp/ports/${portId}`),
  snmpDeviceWireless: (id: number) => request<SnmpWirelessData>(`/api/snmp/devices/${id}/wireless`),
  snmpDiscovery: () => request<SnmpDiscoveryData>('/api/snmp/discovery'),
  snmpDiscoveryScan: (cidr: string) => request<{ success: boolean; message: string }>('/api/snmp/discovery/scan', { method: 'POST', body: JSON.stringify({ cidr }) }),
  snmpDiscoveryAdd: (ip: string, name: string) => request<{ success: boolean }>('/api/snmp/discovery/add', { method: 'POST', body: JSON.stringify({ ip, name }) }),
  snmpDeviceVlans: (id: number) => request<SnmpVlanData>(`/api/snmp/devices/${id}/vlans`),
  snmpDeviceTables: (id: number) => request<{ success: boolean; tables_at: string | null; note: string; arp: SnmpMacRow[]; fdb: SnmpMacRow[]; truncated: boolean }>(`/api/snmp/devices/${id}/tables`),
  snmpDeviceTablesRefresh: (id: number) => request<{ success: boolean; tables_at: string | null; note: string }>(`/api/snmp/devices/${id}/tables/refresh`, { method: 'POST' }),
  snmpSearch: (q: string) => request<{ success: boolean; kind: 'mac' | 'ip' | 'text'; results: SnmpSearchRow[] }>(`/api/snmp/search?q=${encodeURIComponent(q)}`),
  snmpSparks: (deviceId: number) =>
    request<{ success: boolean; points: number; step_s: number; ports: Record<string, { in: (number | null)[]; out: (number | null)[] }> }>(`/api/snmp/devices/${deviceId}/sparks`),
  snmpPortLive: (portId: number) =>
    request<{ success: boolean; ts: number; in: number; out: number; pin: number | null; pout: number | null; in_err: number | null; out_err: number | null; oper: string; hc: boolean; speed_mbps: number | null }>(`/api/snmp/ports/${portId}/live`),
  snmpTopology: (deviceId?: number) => request<{ success: boolean; nodes: TopoNode[]; links: TopoLink[]; deps?: TopoDep[]; groups?: TopoGroup[] }>(`/api/snmp/topology${deviceId ? `?device_id=${deviceId}` : ''}`),
  snmpOltLinks: () => request<OltLinkOptions>('/api/snmp/olt-links'),
  snmpOltLinkAdd: (d: { olt_id: number; device_id: number; port_id?: number | null }) => request<{ success: boolean }>('/api/snmp/olt-links', { method: 'POST', body: JSON.stringify(d) }),
  snmpOltLinkDelete: (id: number) => request<{ success: boolean }>(`/api/snmp/olt-links/${id}`, { method: 'DELETE' }),
  snmpSummary: () => request<SnmpSummary>('/api/snmp/summary'),
  snmpSettings: () => request<SnmpSettingsData>('/api/snmp/settings'),
  snmpSettingsSave: (data: Record<string, number | string | Record<string, Record<string, number>>>) => request<{ success: boolean; settings: Record<string, number>; general: Record<string, number> }>('/api/snmp/settings', { method: 'PUT', body: JSON.stringify(data) }),
  snmpReport: (q: { month: string; scope: string; tz: number; device_id?: number }) =>
    request<SnmpReportData>(`/api/snmp/report?${new URLSearchParams(Object.entries(q).filter(([, v]) => v != null).map(([k, v]) => [k, String(v)]))}`),
  snmpBilling: (q: { month: string; tz: number; customer?: string }) =>
    request<SnmpReportData & { customers: string[] }>(`/api/snmp/billing?${new URLSearchParams(Object.entries(q).filter(([, v]) => v).map(([k, v]) => [k, String(v)]))}`),
  snmpBillingCsvUrl: (q: { month: string; tz: number; customer?: string }) =>
    `/api/snmp/billing?${new URLSearchParams({ month: q.month, tz: String(q.tz), format: 'csv', ...(q.customer ? { customer: q.customer } : {}) })}`,
  snmpReportCsvUrl: (q: { month: string; scope: string; tz: number }) =>
    `/api/snmp/report?${new URLSearchParams({ month: q.month, scope: q.scope, tz: String(q.tz), format: 'csv' })}`,
  snmpRules: (deviceId: number) => request<{ success: boolean; rules: SnmpRule[]; sensors: SnmpRuleSensor[] }>(`/api/snmp/devices/${deviceId}/rules`),
  snmpRuleSave: (deviceId: number, id: number | null, data: Partial<Omit<SnmpRule, 'id' | 'device_id' | 'status' | 'last_value' | 'status_since'>>) =>
    request<{ success: boolean; rule: SnmpRule }>(id ? `/api/snmp/rules/${id}` : `/api/snmp/devices/${deviceId}/rules`, { method: id ? 'PUT' : 'POST', body: JSON.stringify(data) }),
  snmpRuleDelete: (id: number) => request<{ success: boolean }>(`/api/snmp/rules/${id}`, { method: 'DELETE' }),
  snmpMaintenance: (deviceId?: number) => request<{ success: boolean; items: SnmpMaintenance[] }>(`/api/snmp/maintenance${deviceId ? `?device_id=${deviceId}` : ''}`),
  snmpMaintenanceCreate: (data: { device_id: number | null; start?: string; end: string; reason?: string }) =>
    request<{ success: boolean; item: SnmpMaintenance }>('/api/snmp/maintenance', { method: 'POST', body: JSON.stringify(data) }),
  snmpMaintenanceDelete: (id: number) => request<{ success: boolean }>(`/api/snmp/maintenance/${id}`, { method: 'DELETE' }),
  systemHealth: () => request<SystemHealth>('/api/system/health'),
  systemSelfCheck: (olts: boolean) => request<SelfCheckResult>(`/api/system/self-check${olts ? '?olts=1' : ''}`),
  systemServerThresholds: (body: Record<string, number>) => request<{ success: boolean; thresholds: Record<string, number> }>('/api/system/server-thresholds', { method: 'PUT', body: JSON.stringify(body) }),
  trapStatus: () => request<TrapStatus>('/api/traps/status'),
  trapSettings: (body: Record<string, string | number>) => request<{ success: boolean }>('/api/traps/settings', { method: 'PUT', body: JSON.stringify(body) }),
  systemBackupAuto: (enabled: boolean) => request<{ success: boolean; auto_enabled: boolean }>('/api/system/backup-auto', { method: 'PUT', body: JSON.stringify({ enabled }) }),
  systemDeleteBackup: (name: string) => request<{ success: boolean; freed_bytes: number }>(`/api/system/backups/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  systemCleanupBackups: (keep: number) => request<{ success: boolean; deleted: number; freed_bytes: number }>('/api/system/backups/cleanup', { method: 'POST', body: JSON.stringify({ keep }) }),
  systemBackupDb: () => request<{ success: boolean; filename: string; size_bytes: number; remote_uploaded: boolean; remote_error: string }>('/api/system/backup-db', { method: 'POST' }),
  systemRestoreFromBackup: (filename: string) =>
    request<RestoreResult>('/api/system/restore-from-backup', { method: 'POST', body: JSON.stringify({ filename, confirm: 'RESTORE' }) }),
  systemRestoreUpload: async (file: File): Promise<RestoreResult> => {
    const fd = new FormData();
    fd.append('backup_file', file);
    fd.append('restart', '1');
    const res = await fetch('/api/system/restore-db', { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as RestoreResult;
  },
  snmpReportSend: () => request<{ success: boolean; message: string }>('/api/snmp/report/send', { method: 'POST' }),
  snmpDigestSend: () => request<{ success: boolean; message: string }>('/api/snmp/digest/send', { method: 'POST' }),
  snmpPortUpdate: (id: number, data: { ignored?: boolean; watched?: boolean; customer?: string; commit_mbps?: number | null; overage_rate?: number | null }) => request<{ success: boolean; port: SnmpPort }>(`/api/snmp/ports/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthExport: () => '/api/ftth/export',
  ftthExportJson: () => '/api/ftth/export.json',
  ftthCoreSetStatus: (ownerType: 'otb' | 'odc' | 'jc', ownerId: number, core: number, data: { status?: 'available' | 'reserved' | 'damaged'; attenuation_db?: number | null; notes?: string }) =>
    request<{ success: boolean; core: FTTHFiberCore; warning?: string | null }>(`/api/ftth/cores/${ownerType}/${ownerId}/${core}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthPhotos: (kind: string, id: number) => request<{ success: boolean; photos: FTTHPhoto[]; max: number }>(`/api/ftth/photos/${kind}/${id}`),
  ftthPhotoUpload: async (kind: string, id: number, file: Blob) => {
    const fd = new FormData(); fd.append('photo', file, 'photo.jpg');
    const res = await fetch(`${BASE}/api/ftth/photos/${kind}/${id}`, { method: 'POST', body: fd, credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(data.message || `HTTP ${res.status}`, data.error_code, res.status, data);
    return data as { success: boolean; photos: FTTHPhoto[] };
  },
  ftthPhotoDelete: (kind: string, id: number, name: string) =>
    request<{ success: boolean; photos: FTTHPhoto[] }>(`/api/ftth/photos/${kind}/${id}/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  ftthPathsList: () => request<{ success: boolean; paths: FTTHFiberPath[] }>('/api/ftth/paths'),
  ftthPathCreate: (data: { from_type: string; from_id: number; to_type: string; to_id: number; coordinates: [number, number][]; path_type?: string }) => request<{ success: boolean; id: number }>('/api/ftth/paths', { method: 'POST', body: JSON.stringify(data) }),
  ftthPathUpdate: (id: number, data: Partial<{ coordinates: [number, number][]; path_type: string }>) => request<{ success: boolean }>(`/api/ftth/paths/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  ftthPathDelete: (id: number) => request<{ success: boolean }>(`/api/ftth/paths/${id}`, { method: 'DELETE' }),
  ftthAutoRoute: (data: { from_lat: number; from_lng: number; to_lat: number; to_lng: number; from_type?: string; from_id?: number; to_type?: string; to_id?: number }) => request<{ success: boolean; id: number; coordinates: [number, number][] }>('/api/ftth/auto-route', { method: 'POST', body: JSON.stringify(data) }),
  ftthImport: (file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return request<{ success: boolean; imported: Record<string, number> }>('/api/ftth/import', { method: 'POST', body: formData });
  },
  allOnusExport: () => '/api/all-onus/export',

  metricsHistory: (params: { type: string; olt_id?: number; onu_id?: number; hours?: number }) => {
    const qs = new URLSearchParams({ type: params.type });
    if (params.olt_id) qs.set('olt_id', String(params.olt_id));
    if (params.onu_id) qs.set('onu_id', String(params.onu_id));
    if (params.hours) qs.set('hours', String(params.hours));
    return request<{ success: boolean; data: Array<{ value: number; time: string; type: string }> }>(`/api/metrics/history?${qs}`);
  },

  // Traffic Monitoring
  trafficMeta: () => request<TrafficMetaResponse>('/api/traffic/meta'),
  trafficGrid: (params: { olt_id: number; port_type: 'uplink' | 'pon'; period: string; search?: string }) => {
    const qs = new URLSearchParams({ olt_id: String(params.olt_id), port_type: params.port_type, period: params.period });
    if (params.search) qs.set('search', params.search);
    return request<TrafficGridResponse>(`/api/traffic/grid?${qs}`);
  },
  trafficHistory: (params: { olt_id: number; port_type: 'uplink' | 'pon'; port_name: string; period: string }) => {
    const qs = new URLSearchParams({ olt_id: String(params.olt_id), port_type: params.port_type, port_name: params.port_name, period: params.period });
    return request<TrafficHistoryResponse>(`/api/traffic/history?${qs}`);
  },
  trafficLive: (params: { olt_id: number; port_type: 'uplink' | 'pon'; port_name: string }) => {
    const qs = new URLSearchParams({ olt_id: String(params.olt_id), port_type: params.port_type, port_name: params.port_name });
    return request<TrafficLiveResponse>(`/api/traffic/live?${qs}`);
  },

  // User & Role Management
  users: () => request<{ users: UserData[]; roles: RoleData[] }>('/api/users'),
  technicians: () => request<{ technicians: TechnicianData[] }>('/api/technicians'),
  permissions: () => request<{ permissions: Record<string, string> }>('/api/permissions'),
  createUser: (data: { full_name: string; username: string; password: string; role_id: number | null; phone?: string }) =>
    request<{ success: boolean; message?: string }>('/api/user', { method: 'POST', body: JSON.stringify(data) }),
  getUser: (id: number) => request<{ success: boolean; user: { id: number; full_name: string; username: string; role_id: number | null; phone: string } }>(`/api/user/${id}`),
  updateUser: (id: number, data: { full_name?: string; role_id?: number | null; password?: string; phone?: string }) =>
    request<{ success: boolean; message?: string }>(`/api/user/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteUser: (id: number) =>
    request<{ success: boolean; message?: string }>(`/api/user/${id}`, { method: 'DELETE' }),
  createRole: (data: { name: string; description: string; permissions: string[] }) =>
    request<{ success: boolean; message?: string }>('/api/role', { method: 'POST', body: JSON.stringify(data) }),
  updateRole: (id: number, data: { name?: string; description?: string; permissions?: string[] }) =>
    request<{ success: boolean; message?: string }>(`/api/role/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteRole: (id: number) =>
    request<{ success: boolean; message?: string }>(`/api/role/${id}`, { method: 'DELETE' }),

  // Action Logs
  actionLogs: (params: { page?: number; per_page?: number; category?: string; search?: string; username?: string; ip?: string }) => {
    const qs = new URLSearchParams();
    if (params.page) qs.set('page', String(params.page));
    if (params.per_page) qs.set('per_page', String(params.per_page));
    if (params.category) qs.set('category', params.category);
    if (params.search) qs.set('search', params.search);
    if (params.username) qs.set('username', params.username);
    if (params.ip) qs.set('ip', params.ip);
    return request<ActionLogsResponse>(`/api/action-logs?${qs}`);
  },
  actionLogsVerify: () => request<{ verified: boolean; checked: number; first_bad_id: number | null; archived: boolean; detail: string }>('/api/action-logs/verify'),
  mtSecurity: (hours = 24, deviceId?: number) =>
    request<MtSecSummary & { success: boolean }>(`/api/mikrotik/security?hours=${hours}${deviceId ? `&device_id=${deviceId}` : ''}`),
  mtSecuritySettings: () => request<{ success: boolean; settings: MtSecSettings; limits: Record<string, [number, number]>; ai_enabled: boolean }>('/api/mikrotik/security/settings'),
  mtSecuritySave: (data: Partial<MtSecSettings>) =>
    request<{ success: boolean; changed: string[]; invalid: string[]; settings: MtSecSettings }>('/api/mikrotik/security/settings', { method: 'PUT', body: JSON.stringify(data) }),
  mtSecurityAudit: (deviceId: number) =>
    request<{ success: boolean; audit: MtAudit; message?: string }>(`/api/mikrotik/security/audit/${deviceId}`, { method: 'POST' }),
  ipLookupSettings: () => request<IpLookupConfig & { success: boolean }>('/api/ip-lookup/settings'),
  ipLookupSave: (data: { provider?: IpLookupConfig['provider']; token?: string }) =>
    request<IpLookupConfig & { success: boolean }>('/api/ip-lookup/settings', { method: 'PUT', body: JSON.stringify(data) }),
  actionLogsArchive: (days: number) => request<{ success: boolean; archived: number; file: string | null; detail: string }>('/api/action-logs/archive', { method: 'POST', body: JSON.stringify({ days }) }),

  // Web Push (VAPID) — Fase 14
  pushVapidKey: () => request<{ success: boolean; public_key: string }>('/api/push/vapid-key'),
  pushSubscribe: (sub: { endpoint: string; keys: Record<string, string> }) =>
    request<{ success: boolean }>('/api/push/subscribe', { method: 'POST', body: JSON.stringify(sub) }),
  pushUnsubscribe: (endpoint: string) =>
    request<{ success: boolean }>('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint }) }),
  pushTest: () => request<{ success: boolean; sent: number }>('/api/push/test', { method: 'POST' }),

  // Notifications (bell alerts)
  notifications: (params?: { limit?: number; type?: 'alarm' | 'unregister' | 'general' }) => {
    const qs = new URLSearchParams();
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.type) qs.set('type', params.type);
    return request<NotificationsResponse>(`/api/notifications?${qs}`);
  },

  // System Config
  getSystemConfig: () => request<{ success: boolean; config: Record<string, string> }>('/api/system-config'),
  updateSystemConfig: (data: Record<string, string>) =>
    request<{ success: boolean }>('/api/system-config', { method: 'PUT', body: JSON.stringify(data) }),

};

export interface UserData {
  id: number; full_name: string; username: string; role: string; role_id: number; phone: string;
  /** server lama tidak mengirim */
  is_super_admin?: boolean;
}
export interface RoleData {
  id: number; name: string; description: string; permissions: string; is_system: boolean;
}
export interface TechnicianData {
  id: number; full_name: string; username: string; phone: string;
}

export interface RxColorRange {
  min: number; max: number; color: string; label?: string;
}

export interface RxHistoryPoint {
  t: string;
  rx?: number | null;
  tx?: number | null;
  onu_rx?: number | null;
  rx_min?: number | null;
  rx_avg?: number | null;
  rx_max?: number | null;
  tx_avg?: number | null;
  onu_rx_avg?: number | null;
  samples?: number;
}

export interface PulseOlt { drops: number[]; recovers: number[]; online: number[]; level: number[]; total: number }
export interface DashboardPulse {
  success: boolean; hours: number; start: string; buckets: string[]; total_onu: number;
  online: number[]; drops: number[]; olts: Record<number, PulseOlt>;
}

export interface VpsRoute {
  id: number; cidr: string; gateway: string; mikrotik_id: number | null; note: string; enabled: boolean;
  status: 'pending' | 'ok' | 'error'; last_error: string; applied_at: string | null; active?: boolean | null;
}

export interface AcsBulkFilters { olt_id?: number; model?: string; node_type?: string; node_id?: number; status?: string }
export interface AcsBulkJob {
  id: number; action: string; params: Record<string, unknown>; filters: AcsBulkFilters;
  total: number; done: number; queued: number; failed: number;
  status: 'running' | 'finished' | 'cancelled'; created_by: string; created_at: string | null; finished_at: string | null;
  items?: { onu_id: number; name: string; status: string; message: string }[];
}

export interface AcsFault {
  _id: string; device: string; channel: string; code: string; message: string; retries: number; timestamp: string;
  onu_id?: number | null; onu_name?: string | null;
}

export interface Tr069Params {
  _id: string;
  last_inform: string;
  software_version: string;
  hardware_version?: string;
  uptime?: string;
  model: string;
  vendor: string;
  wifi_clients?: number;
  ssids?: { ssid: string; band: string; active: boolean; index: number; channel?: number | string | null }[];
  hosts?: { name: string; ip: string; mac: string; via: string; active: boolean | null }[];
  optical_rx_dbm?: number | null;
  wan_conns?: { key: string; index: number; type: string; username: string; ip: string; status: string; enabled: boolean | null; service: string }[];
  wan_ip: string;
  pppoe_username: string;
  ssid_24g: string;
  ssid_5g: string;
  data_model?: 'tr098' | 'tr181';
}

export interface OnuPin {
  id: number;
  lat: number;
  lng: number;
  status: string;
  name: string;
  map_locked: boolean;
}

export interface ApiTokenInfo {
  id: number;
  name: string;
  prefix: string;
  user: string;
  abilities: string;
  revoked: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  last_used_ip: string;
  created_at: string | null;
}

export interface TrafficPortMeta {
  port_name: string;
  admin_status: string;
  onu_count?: number;
  onu_online?: number;
}
export interface TrafficOltMeta {
  id: number;
  name: string;
  uplinks: TrafficPortMeta[];
  pon_ports: TrafficPortMeta[];
}
export interface TrafficMetaResponse {
  success: boolean;
  olts: TrafficOltMeta[];
}
export interface TrafficPoint {
  t: string;
  rx: number;
  tx: number;
}
export interface TrafficCard {
  port_name: string;
  points: TrafficPoint[];
  current_rx: number;
  current_tx: number;
  has_data: boolean;
}
export interface TrafficGridResponse {
  success: boolean;
  olt_name: string;
  port_type: string;
  period: string;
  cards: TrafficCard[];
}
export interface TrafficHistoryResponse {
  success: boolean;
  period: string;
  points: TrafficPoint[];
  has_data: boolean;
}
export interface TrafficLiveResponse {
  success: boolean;
  rx_mbps: number;
  tx_mbps: number;
  ts: number;
}

/** Info IP dari cache server: publik → ISP/ASN/negara; non-publik → scope. */
export interface IpInfoData {
  scope?: 'private' | 'loopback' | 'cgnat';
  asn?: string; as_name?: string; as_domain?: string;
  country_code?: string; country?: string; region?: string; city?: string;
}
export type MtSecKind = 'bruteforce' | 'distributed' | 'success_after_fail' | 'new_ip' | 'user_change' | 'fw_list' | 'audit';
export interface MtAuditFinding { id: string; severity: 'critical' | 'warning' | 'info'; title: string; detail: string; fix: string }
export interface MtAudit { at: string | null; score: number | null; version: string; findings: MtAuditFinding[]; error: string }
export interface MtSecSettings {
  mt_sec_enabled: number; mt_sec_interval: number; mt_sec_bf_threshold: number; mt_sec_bf_minutes: number;
  mt_sec_dist_threshold: number; mt_sec_quiet_minutes: number; mt_sec_alert_success: number;
  mt_sec_alert_new_ip: number; mt_sec_alert_user_change: number; mt_sec_ai_analysis: number;
  mt_sec_retention_days: number; mt_sec_whitelist: string;
  mt_sec_alert_fw: number; mt_sec_fw_digest_minutes: number; mt_sec_alert_audit: number; mt_audit_hours: number;
  mt_sec_fw_lists: string;
}
export interface MtSecSummary {
  hours: number;
  ip_lookup?: IpLookupConfig['provider'];
  totals: { fails: number; attackers: number; logins: number; user_changes: number; open_alerts: number; fw_new: number };
  fw_lists: { list: string; router: string; active: number; seen: number;
    recent: { ip: string; active: boolean; first_seen: string | null; last_seen: string | null; times: number;
      comment: string; customer: string; info?: IpInfoData | null }[] }[];
  routers: { id: number; name: string; host: string; enabled: boolean; reachable: boolean; fails: number;
    attackers: number; logins: number; open_alerts: number; last_read_at: string | null; learning: boolean; error: string;
    audit: MtAudit | null }[];
  attackers: { ip: string; count: number; users: string[]; via: string[]; routers: string[]; last: string | null;
    info?: IpInfoData | null }[];
  alerts: { id: number; router: string; kind: MtSecKind; key: string; severity: string; count: number; detail: string;
    opened_at: string | null; last_seen_at: string | null; closed_at: string | null; ai_text: string }[];
  events: { id: number; router: string; kind: 'login_fail' | 'login_ok' | 'user_change' | 'fw_list' | 'audit'; user: string; ip: string;
    via: string; by: string; new_ip: boolean; message: string; at: string | null }[];
}
export interface IpLookupConfig { provider: 'off' | 'ipinfo' | 'ip-api'; has_token: boolean }
export interface ActionLogEntry {
  id: number; username: string; action: string; category: string;
  target: string; detail: string; ip_address: string; created_at: string | null;
  /** negara dari Cloudflare saat kejadian (CF-IPCountry) */
  ip_country?: string;
  user_agent?: string;
  ip_info?: IpInfoData | null;
}
export interface ActionLogsResponse {
  logs: ActionLogEntry[];
  total: number; page: number; per_page: number; pages: number;
  categories: string[];
  ip_lookup?: IpLookupConfig & { can_edit: boolean };
}

export interface NotificationEntry {
  id: number;
  severity: string;
  category: string;
  type: 'alarm' | 'unregister' | 'general';
  title: string;
  message: string;
  is_read: boolean;
  acknowledged: boolean;
  resolved: boolean;
  olt_id?: number;
  onu_id?: number;
  created_at: string | null;
}

export interface NotificationsResponse {
  notifications: NotificationEntry[];
  unread_count: number;
  alarm_unread: number;
  unregister_unread: number;
  general_unread: number;
}

// Types
export interface User {
  id: number;
  full_name: string;
  username: string;
  role: string;
  permissions: string[];
  sidebar_name: string;
  logo_url?: string | null;
  is_super_admin?: boolean;
  must_change_password?: boolean;
  theme?: 'dark' | 'light' | 'system';
  language?: 'id' | 'en';
  phone?: string;
  tenant_id?: number | null;
  subscription?: {
    is_active: boolean;
    days_remaining: number;
    max_olts: number;
    package_name: string;
    end_date: string | null;
  } | null;
}

export interface FanInfo {
  number: number;
  status: string;
  rpm: number;
  speed_level: string;
}

export interface OltModelPhoto {
  key: string; vendor: string; model: string; olt_count: number; image_url: string | null;
}

export interface FTTHQualityIssue { kind: string; id: number; name: string; message: string }
export interface FTTHQualityReport {
  success: boolean;
  total: number;
  counts: Record<string, number>;
  issues: Record<string, FTTHQualityIssue[]>;
  onus_unassigned: number;
  onus_total: number;
}

export interface CardInfo {
  slot: number;
  card_type: string;
  status: string;
  total_ports: number;
  ports_up?: number;
  ports_down?: number;
  cpu_usage?: number;
  memory_usage?: number;
  memory_total?: number;
  temperature?: number | null;
}

export interface OltInfo {
  id: number;
  name: string;
  ip_address: string;
  model: string;
  firmware_version: string;
  vendor?: string;
  is_online: boolean;
  total_onu: number;
  online_onu: number;
  los_onu: number;
  dyinggasp_onu: number;
  offline_onu: number;
  temperature: number | null;
  last_sync: string | null;
  connection_status: string;
  snmp_status?: string;
  telnet_status?: string;
  ssh_enabled?: boolean;
  uptime?: number;
  serial_number?: string;
  polling_interval?: number;
  total_fan?: number;
  fans: FanInfo[];
  cards: CardInfo[];
  uplink_count: number;
  image_url?: string | null;
  image_source?: 'olt' | 'model' | null;
}

export interface DashboardData {
  stats: {
    total_olts: number;
    total_onu: number;
    online: number;
    online_pct: number;
    los: number;
    los_pct: number;
    dyinggasp: number;
    dyinggasp_pct: number;
    offline: number;
    offline_pct: number;
    other: number;
  };
  olts: OltInfo[];
  subscription?: {
    is_active: boolean;
    days_remaining: number;
    max_olts: number;
    used_olts: number;
    remaining_olts: number;
    package_name: string;
    start_date: string | null;
    end_date: string | null;
    renewal_ref?: string;
  } | null;
}

/** Anomali RX: sinyal turun tajam dibanding kebiasaan ONU itu sendiri (backend rx_anomaly.py). */
export interface RxAnomaly {
  baseline: number;
  current: number;
  /** baseline − current; positif = turun */
  delta: number;
  metric: 'onu_rx' | 'rx';
  detected_at: string | null;
}

export interface ONUData {
  id: number;
  rx_anomaly?: RxAnomaly | null;
  olt_id: number;
  olt_name: string;
  olt_vendor: string;
  name: string;
  description: string;
  pppoe: string;
  onu_id_str: string;
  status: string;
  rx_power: number | null;
  onu_rx_power: number | null;
  tx_power: number | null;
  serial_number: string;
  actual_type: string;
  onu_type: string;
  frame: number;
  slot: number;
  port: number;
  onu_id: number;
  card: string;
  distance: number | null;
  technician_id: number | null;
  technician_name: string;
  technician_phone: string;
  odp_name: string;
  odp_port_number: number | null;
  odp_port_id: number | null;
  customer_name: string;
  customer_phone: string;
  latitude: number | null;
  longitude: number | null;
  map_locked?: boolean;
  last_seen: string | null;
  last_online: string | null;
  last_offline: string | null;
  wifi_config: string;
}

export interface SignalStats {
  [key: string]: number | undefined | { count: number; pct: number; label?: string; min?: number; max?: number; rx_olt?: number; rx_onu?: number };
  los: number;
  na: number;
  na_pct: number;
  /** jumlah unik LOS atau tanpa RX (kartu "LOS / N/A"); server lama tidak mengirim */
  los_na?: number;
  los_na_pct?: number;
  /** jumlah ONU dengan anomali RX terbuka */
  anomaly?: number;
  online: number;
  offline: number;
  dyinggasp: number;
  total: number;
}

export interface PonPortEntry {
  value: string;
  label: string;
  port: number;
}

export interface PonSlotGroup {
  slot: number;
  card_type: string;
  card_status: string;
  ports: PonPortEntry[];
}

export interface AllOnusData {
  onus: ONUData[];
  signal_stats: SignalStats;
  olts: OltInfo[];
  pon_ports: PonSlotGroup[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface OnuDetailData {
  onu: ONUData;
  live_detail: Record<string, unknown> | null;
  history: Array<{ date: string; event: string }>;
  wan_services_json: string;
}

export interface SyncStatus {
  progress: number;
  status: string;
  message: string;
}

export interface OltFullData {
  success: boolean;
  id: number;
  name: string;
  ip_address: string;
  vendor: string;
  model: string;
  firmware_version: string;
  snmp_enabled: boolean;
  snmp_community: string;
  snmp_community_write: string;
  snmp_port: number;
  telnet_enabled: boolean;
  telnet_port: number;
  web_port: number;
  ssh_enabled: boolean;
  ssh_port: number;
  cli_username: string;
  cli_password: string;
  monitoring_enabled: boolean;
  polling_interval: number;
  is_online: boolean;
  connection_status: string;
  snmp_status: string;
  telnet_status: string;
}

export interface TestConnectionResult {
  success: boolean;
  results: {
    snmp: { ok: boolean; message: string };
    telnet: { ok: boolean; message: string };
    web?: { ok: boolean; message: string };
  };
}

// FTTH Types
export interface FTTHStats {
  success: boolean;
  onu_stats: {
    total: number;
    online: number;
    offline: number;
    los: number;
    dyinggasp: number;
    unregister: number;
  };
  per_olt: {
    olt_id: number;
    olt_name: string;
    total: number;
    online: number;
    offline: number;
    los: number;
    dyinggasp: number;
    unregister: number;
    is_online: boolean;
  }[];
  per_pon: {
    port_id: number;
    port_name: string;
    olt_id: number;
    olt_name: string;
    total: number;
    online: number;
    offline: number;
    admin_status: string;
  }[];
  infrastructure: {
    total_otb: number;
    total_odc: number;
    total_odp: number;
    total_odp_ports: number;
    used_odp_ports: number;
    available_odp_ports: number;
  };
  orphans: {
    total: number;
    onus_without_odp: number;
    odps_without_odc: number;
    odcs_without_otb: number;
    otbs_without_olt: number;
    onus_without_technician: number;
    onus_without_coordinates: number;
  };
}

export interface SnmpDevice {
  id: number; name: string; host: string; port: number; snmp_version: '1' | '2c' | '3';
  v3_user: string; v3_level: string; v3_auth_proto: string; v3_priv_proto: string;
  has_community: boolean; community?: string; has_auth_pass: boolean; has_priv_pass: boolean;
  enabled: boolean; location: string; group: string; notes: string;
  sys_name: string; sys_descr: string; sys_location: string; sys_contact: string;
  vendor: string; os_name: string; hardware: string; os_version: string; serial: string;
  discovered_at: string | null;
  status: 'up' | 'down' | 'warn' | 'unknown'; status_reason: string; status_changed_at: string | null;
  last_poll_at: string | null; last_ok_at: string | null; poll_ms: number | null;
  uptime_s: number | null; cpu_pct: number | null; mem_pct: number | null; temperature: number | null;
  ports_total: number; ports_up: number; ports_down: number;
  parent_id?: number | null; in_maintenance?: boolean; parent_down?: string;
}
export interface SnmpRule {
  id: number; device_id: number; port_id: number | null; metric: string; name: string; op: 'gt' | 'lt';
  warn: number | null; crit: number | null; minutes: number; enabled: boolean;
  status: 'unknown' | 'ok' | 'warning' | 'down'; last_value: number | null; status_since: string | null;
}
export interface SnmpRuleSensor { metric: string; name: string; kind: string; unit: string }
export interface SnmpMaintenance {
  id: number; device_id: number | null; device_name: string; start: string | null; end: string | null;
  reason: string; created_by: string; active: boolean;
}
export interface SnmpDeviceForm {
  flow_ip?: string;
  name: string; host: string; port?: number; snmp_version: '1' | '2c' | '3'; community?: string;
  v3_user?: string; v3_level?: string; v3_auth_proto?: string; v3_auth_pass?: string; v3_priv_proto?: string; v3_priv_pass?: string;
  location?: string; group?: string; notes?: string; enabled?: boolean; parent_id?: number | null;
}
export interface SnmpPortDetail {
  mtu: number | null; duplex: string; ip_addrs: string[];
  sfp: { vendor: string; part: string; serial: string; type: string; connector: number | null; wavelength_nm: number | null; link_m: number | null; rates: string } | null;
  optical: { rx_dbm: number | null; tx_dbm: number | null; temp_c: number | null; volt: number | null; bias_ma: number | null; rx_loss: boolean | null; tx_fault: boolean | null; at: string | null } | null;
  stats: Record<string, number>; stats_at: string | null;
}
export interface SnmpPort {
  id: number; if_index: number; name: string; descr: string; alias: string; if_type: number | null;
  speed_mbps: number | null; mac: string; admin_status: string; oper_status: string; status_changed_at: string | null;
  ignored: boolean; in_bps: number | null; out_bps: number | null; in_err_rate: number | null; out_err_rate: number | null;
  customer?: string; commit_mbps?: number | null; overage_rate?: number | null;
  in_pps?: number | null; out_pps?: number | null; has_counters?: boolean;
  rx_dbm?: number | null; tx_dbm?: number | null; rx_loss?: boolean | null; sfp_type?: string | null;
  in_errors: number | null; out_errors: number | null; util_pct: number | null; watched: boolean;
}
export interface TopoNode {
  id: string; device_id: number | null; name: string; host: string; status: string; vendor: string; hardware: string; external: boolean;
  parent_id?: number | null; in_maintenance?: boolean; rules_warn?: number; rules_down?: number;
  kind?: 'olt'; olt_id?: number;
}
export interface TopoGroup { device_id: number; name: string; nodes: number; device_ids: number[] }
export interface TopoDep { id: string; source: string; target: string }
export interface TopoLink {
  id: string; source: string; target: string;
  source_port: { port_id: number | null; port: string; alias: string }; target_port: { port_id: number | null; port: string; alias: string };
  protocols: string[]; speed_mbps: number | null; util_pct: number | null; in_bps: number | null; out_bps: number | null;
  oper_status: string; last_seen: string | null; olt_link_id?: number | null;
}
export interface OltLinkItem { id: number | null; olt_id: number; olt_name: string; device_id: number; device_name: string; port_id: number | null; port: string; source: 'manual' | 'arp' | 'lldp' }
export interface OltLinkOptions { success: boolean; links: OltLinkItem[]; olts: { id: number; name: string; ip: string }[]; devices: { id: number; name: string; ports: { id: number; name: string; alias: string }[] }[] }
export interface SnmpNeighbor {
  id: number; protocol: string; local_port: string; local_port_id: number | null; remote_name: string; remote_ip: string;
  remote_chassis: string; remote_port: string; remote_platform: string; remote_device_id: number | null;
  remote_device_name: string; last_seen: string | null;
}
export interface SnmpProblem {
  category: string; severity: string; title: string; device_id: number; device_name: string; port_id: number | null; since: string | null;
}
export interface SnmpPortBrief {
  port_id: number; device_id: number; device_name: string; name: string; alias: string; speed_mbps: number | null;
  oper_status: string; in_bps: number | null; out_bps: number | null; util_pct: number | null; watched: boolean; err_rate: number;
}
export interface SnmpSummary {
  success: boolean;
  counts: { total: number; up: number; warn: number; down: number; unknown: number; disabled: number };
  problems: SnmpProblem[]; top_ports: SnmpPortBrief[]; watched_ports: SnmpPortBrief[];
}
export interface SnmpReportDir { avg_bps: number | null; max_bps: number | null; p95_bps: number | null; volume_bytes: number }
export interface SnmpReportPort {
  port_id: number; device_id: number; device_name: string; port: string; alias: string; speed_mbps: number | null; watched: boolean;
  in: SnmpReportDir; out: SnmpReportDir; peak_util_pct: number | null; p95_util_pct: number | null; coverage_pct: number;
  customer?: string; commit_mbps?: number | null; overage_rate?: number | null; billing_p95_mbps?: number;
  overage_mbps?: number | null; overage_cost?: number | null;
}
export interface SnmpReportData {
  success: boolean; month: string; start: string; end: string; ports: SnmpReportPort[];
  devices: { device_id: number; device_name: string; host: string; availability_pct: number | null; downtime_min: number | null;
    cpu_avg: number | null; cpu_max: number | null; temp_max: number | null }[];
}
export interface SnmpGraphStat { current: number | null; avg: number | null; max: number | null; p95: number | null; samples: number }
export interface SnmpGraphData {
  success: boolean; source: 'raw' | 'hourly'; range: string;
  series: Record<string, { t: string; avg: number; max: number | null }[]>;
  stats: Record<string, SnmpGraphStat>;
}
export interface SnmpSensor { id: number; kind: string; name: string; value: number | null; unit: string; updated_at: string | null }
export interface SnmpEvent { id: number; kind: string; severity: string; message: string; port_id: number | null; created_at: string | null }

export interface FTTHFieldInfo {
  cable_label: string;
  cable_type: string;
  cable_cores: number | null;
  cable_route: string;
  node_status: 'planned' | 'active' | 'maintenance' | 'retired';
  installed_at: string | null;
}

export interface FTTHPhoto { name: string; size: number; mtime: number; url: string }

export interface FTTHOtb extends Partial<FTTHFieldInfo> {
  id: number;
  name: string;
  type: string;
  model: string;
  location: string;
  latitude: number | null;
  longitude: number | null;
  olt_id: number | null;
  olt_name: string;
  pon_port: string;
  total_cores: number;
  fibers_per_tube: number;
  feed_source: 'pon' | 'jc';
  jc_id: number | null;
  jc_name: string;
  jc_core_number: number | null;
  cable_length_meters: number | null;
  cable_attenuation_per_km: number;
  cable_attenuation_db: number | null;
  description: string;
  odc_count: number;
  used_cores: number;
  available_cores: number;
  is_active: boolean;
}

export interface FTTHOtbPort {
  id: number;
  otb_id: number;
  port_number: number;
  label: string;
  description: string;
  status: string;
  odc_id: number | null;
  odc_name: string;
}

export interface FTTHOdc extends Partial<FTTHFieldInfo> {
  id: number;
  name: string;
  model: string;
  location: string;
  latitude: number | null;
  longitude: number | null;
  otb_id: number | null;
  otb_name: string;
  otb_core_number: number;
  feed_source: 'otb' | 'jc';
  jc_id: number | null;
  jc_name: string;
  jc_core_number: number | null;
  total_cores: number;
  fibers_per_tube: number;
  splitter_model: string;
  splitter_ratio_type: 'even' | 'uneven';
  splitter_tap_loss_db: number | null;
  splitter_through_loss_db: number | null;
  cable_length_meters: number | null;
  cable_attenuation_per_km: number;
  cable_attenuation_db: number | null;
  description: string;
  odp_count: number;
  used_cores: number;
  available_cores: number;
  is_active: boolean;
}

export interface FTTHOdp extends Partial<FTTHFieldInfo> {
  id: number;
  name: string;
  model: string;
  location: string;
  latitude: number | null;
  longitude: number | null;
  odc_id: number | null;
  odc_name: string;
  odc_core_number: number;
  feed_source: 'odc' | 'jc' | 'odp';
  jc_id: number | null;
  jc_name: string;
  jc_core_number: number | null;
  parent_odp_port_id: number | null;
  parent_odp_id: number | null;
  parent_odp_name: string;
  parent_odp_port_number: number | null;
  total_ports: number;
  splitter_model: string;
  splitter_ratio_type: 'even' | 'uneven';
  splitter_tap_loss_db: number | null;
  splitter_through_loss_db: number | null;
  cable_length_meters: number | null;
  cable_attenuation_per_km: number;
  cable_attenuation_db: number | null;
  description: string;
  used_ports: number;
  available_ports: number;
  is_active: boolean;
}

export interface FTTHJc extends Partial<FTTHFieldInfo> {
  id: number;
  name: string;
  closure_type: string;
  location: string;
  latitude: number | null;
  longitude: number | null;
  total_cores: number;
  fibers_per_tube: number;
  parent_type: 'pon' | 'otb' | 'odc' | 'odp_port' | 'jc' | null;
  parent_id: number | null;
  parent_name: string;
  cable_length_meters: number | null;
  cable_attenuation_per_km: number;
  cable_attenuation_db: number | null;
  description: string;
  splice_count: number;
  splices: FTTHJcSplice[];
}

export interface FTTHJcSplice {
  id: number;
  jc_id: number;
  core_in: number;
  core_out: number;
  label: string;
  tube_in_label: string;
  tube_out_label: string;
}

export interface FTTHOdpPort {
  id: number;
  odp_id: number;
  port_number: number;
  onu_id: number | null;
  status: string;
  customer_name: string;
  customer_phone: string;
  description: string;
  feed_source: 'direct' | 'jc';
  jc_id: number | null;
  jc_name: string;
  jc_core_number: number | null;
  onu_name: string;
  onu_serial: string;
  onu_status: string;
  onu_id_str: string;
  fed_odp_id: number | null;
  fed_odp_name: string;
  onu_latitude?: number | null;
  onu_longitude?: number | null;
  cable_length_meters: number | null;
  cable_attenuation_per_km: number;
  cable_attenuation_db: number | null;
}

export interface FTTHAvailableOnu {
  id: number;
  name: string;
  serial: string;
  onu_id_str: string;
  olt_id: number;
  olt_name: string;
}

export interface FTTHLossBudget {
  items: { kind: 'cable' | 'splitter' | 'connector' | 'splice'; label: string; db: number; assumed: boolean }[];
  total_db: number;
  assumed_count: number;
  missing: string[];
  olt_tx_dbm: number;
  olt_tx_assumed: boolean;
  expected_rx_dbm: number;
  measured_rx_dbm: number | null;
  delta_db: number | null;
  tolerance_db: number;
  verdict: 'ok' | 'worse' | 'better' | 'incomplete' | 'unknown';
}

export interface FTTHTraceHop {
  type: 'olt' | 'otb' | 'jc' | 'odc' | 'odp' | 'onu' | 'gap';
  id?: number;
  name?: string;
  detail?: string;      // olt: PON identifier
  core?: number;        // otb / odc: which core is used
  core_in?: number;     // jc: incoming core
  core_out?: number;    // jc: outgoing core
  splice_label?: string;
  port?: number;        // odp: port number
  serial?: string;      // onu
  status?: string;      // onu
  message?: string;     // gap: what's missing
  cable_attenuation_db?: number | null;       // otb/odc/jc/odp: this segment's own incoming-cable loss
  drop_cable_attenuation_db?: number | null;  // odp: the ODP-port's own drop-cable loss to the customer
}

export interface FTTHFiberCore {
  id: number;
  owner_type: 'otb' | 'odc' | 'jc';
  owner_id: number;
  core_number: number;
  status: 'available' | 'used' | 'reserved' | 'damaged';
  assigned_to_type: string | null;
  assigned_to_id: number | null;
  attenuation_db: number | null;
  notes: string;
  updated_at: string | null;
}

export interface FTTHCoreHistoryEntry {
  id: number;
  action: 'assigned' | 'unassigned' | 'status_change';
  previous_status: string | null;
  new_status: string | null;
  assigned_to_type: string | null;
  assigned_to_id: number | null;
  performed_by: string;
  reason: string;
  created_at: string | null;
}

export interface FTTHOdpTree extends FTTHOdp { ports: FTTHOdpPort[]; odps: FTTHOdpTree[] }
export interface FTTHOdcTree extends FTTHOdc { odps: FTTHOdpTree[]; jcs: FTTHJcTree[] }
export interface FTTHJcTree extends FTTHJc { splices: FTTHJcSplice[]; odcs: FTTHOdcTree[]; odps: FTTHOdpTree[]; jcs: FTTHJcTree[] }

export interface FTTHItem extends FTTHOtb {
  odcs: FTTHOdcTree[];
  jcs: FTTHJcTree[];
}

export interface FTTHMarker {
  type: string;
  id: number;
  name: string;
  lat: number;
  lng: number;
  subtype?: string;
  status?: string;
  serial?: string;
  olt_id?: number;
  olt_name?: string;
  onu_id_str?: string;
  rx_power?: number | null;
  tx_power?: number | null;
  onu_rx_power?: number | null;
}

export interface FTTHLine {
  from_lat: number;
  from_lng: number;
  to_lat: number;
  to_lng: number;
  from_type: string;
  to_type: string;
  from_id?: number;
  to_id?: number;
  label: string;
  link_state?: 'ok' | 'slow' | 'down' | 'no_session' | 'unknown';
  pppoe_ip?: string;
  rtt_ms?: number | null;
  loss_pct?: number | null;
  session_uptime?: string;
  link_checked_at?: string | null;
}

export interface MikrotikDevice {
  id: number;
  name: string;
  host: string;
  api_mode: 'api' | 'rest';
  api_port: number;
  api_ssl: boolean;
  api_user: string;
  has_password: boolean;
  enabled: boolean;
  ping_enabled: boolean;
  ping_batch: number;
  ping_source?: 'mikrotik' | 'vps';
  cpu_load?: number | null;
  mem_used_pct?: number | null;
  temperature?: number | null;
  ros_uptime?: string;
  ros_version?: string;
  board?: string;
  health_at?: string | null;
  last_ok: boolean;
  last_error: string;
  last_polled_at: string | null;
}

export interface MacMatchResult {
  onu_id: number;
  onu_index: string;
  onu_name: string;
  serial: string;
  olt_id: number;
  session_name: string;
  caller_id: string;
  address: string;
  uptime: string;
  device: string;
  match: string;
  delta?: number;
  collision: boolean;
}

export type DiagLevel = 'ok' | 'info' | 'warning' | 'critical';
export interface OnuDiagnosis {
  level: DiagLevel;
  code: string;
  title: string;
  action: string | null;
  findings: { code: string; level: DiagLevel; text: string }[];
  pppoe: { user: string | null; ip: string | null; session_up: boolean; uptime: string | null; link_state: string;
           rtt_ms: number | null; loss_pct: number | null; router: string | null; checked_at: string | null } | null;
  events_24h: { pppoe_drops: number; onu_drops: number };
  recent_events: { event: 'up' | 'down' | 'reconnect'; at: string; ip: string | null; prev_uptime: string | null }[];
}

export interface OnuLinkState {
  link_state: 'ok' | 'slow' | 'down' | 'no_session' | 'unknown';
  pppoe_user: string;
  pppoe_ip: string;
  session_up: boolean;
  session_uptime: string;
  rtt_ms: number | null;
  loss_pct: number | null;
  checked_at: string | null;
  ping_checked_at: string | null;
}

export interface FTTHFiberPath {
  id: number;
  from_type: string;
  from_id: number;
  to_type: string;
  to_id: number;
  coordinates: [number, number][];
  path_type: string;
}

export interface FTTHPonPort {
  id: number;
  olt_id: number | null;
  olt_name: string;
  frame: number;
  slot: number;
  port: number;
  pon_name: string;
  otb_id: number | null;
  otb_name: string;
  otb_core_number: number;
  description: string;
  total_onu: number;
  online_onu: number;
  offline_onu: number;
}

export interface FTTHRealPonPort {
  port_name: string;
  frame: number;
  slot: number;
  port: number;
  onu_count: number;
  onu_online: number;
  already_mapped: boolean;
}

export interface OnuStatusHistoryRecord {
  id: number;
  onu_id: number;
  onu_name: string;
  onu_index: string;
  serial_number: string;
  old_status: string;
  new_status: string;
  dereg_reason: string;
  rx_power: number | null;
  distance: number | null;
  source: string;
  created_at: string | null;
}

// (methods appended below inside api object)

export interface SnmpSettingsData {
  success: boolean;
  settings: Record<string, number>;
  defaults: Record<string, number>;
  group_overrides?: Record<string, Record<string, number>>;
  flow_anomaly?: { flow_anomaly_enabled: number; flow_anomaly_min_gb: number; flow_anomaly_factor: number };
  groups?: string[];
  general: Record<string, number>;
  digest?: { snmp_digest_enabled: number; snmp_digest_day: number; snmp_digest_hour: number; snmp_digest_pdf: number };
  general_defaults: Record<string, number>;
  general_limits: Record<string, [number, number]>;
  /** community hanya dikirim ke pengelola perangkat (settings_ip_olts) */
  new_device: { snmp_version: '1' | '2c' | '3'; has_community: boolean; community?: string };
  last_cycle: { at: string | null; secs: number | null; devices: number; failed: number };
  volume: { raw: number; hourly: number; events: number; arp?: number; fdb?: number } | null;
}

/** Baris tabel ARP / MAC (FDB) perangkat SNMP. */
export interface SnmpMacRow {
  mac: string;
  ip?: string;
  vlan?: number | null;
  port_id: number | null;
  port: string;
  port_alias: string;
  first_seen: string | null;
  last_seen: string | null;
  /** masih ada di pembacaan terakhir perangkat */
  active: boolean;
}

export interface SnmpSearchRow extends SnmpMacRow {
  type: 'arp' | 'fdb';
  device_id: number;
  device: string;
  ip: string;
  /** pelanggan PPPoE yang caller-id / IP sesinya cocok */
  onu: { id: number; name: string; pppoe: string } | null;
}

export interface SnmpPortMac {
  mac: string;
  vlan: number | null;
  ip: string;
  source: 'fdb' | 'arp';
  last_seen: string | null;
  active: boolean;
}


export type ServerLevel = 'ok' | 'warn' | 'crit' | null;
export interface ServerMetric { value: number | null; unit: string; level: ServerLevel; warn: number; crit: number; path?: string | null }
export interface ProcessStats {
  available: boolean; error?: string; pid?: number; rss?: number; cpus?: number; window_seconds?: number;
  cpu_pct_total?: number; uptime_seconds?: number;
  threads?: { name: string; cpu_pct: number | null; cpu_seconds: number; threads: number }[];
  children?: { name: string; pid: number; rss: number; cpu_pct: number }[];
  top?: { name: string; cpu_pct: number; rss: number; procs: number; read_bps: number | null; write_bps: number | null }[];
  iowait_pct?: number | null;
  cpu_breakdown?: { user?: number; system?: number; irq?: number; steal?: number; iowait?: number; idle?: number } | null;
  disk?: { read_bps: number; write_bps: number; util_pct?: number } | null;
}

export interface ServerHealth {
  error?: string;
  snapshot?: {
    psutil: boolean; cpus: number; cpu_pct: number | null; swap_pct: number | null; uptime_seconds: number | null;
    mem: { total: number; used: number; pct: number } | null;
    load: { l1: number; l5: number; l15: number; per_core: number } | null;
    disks: { path: string; total: number; used: number; free: number; pct: number | null }[];
  };
  metrics?: Record<'cpu' | 'mem' | 'disk' | 'load', ServerMetric>;
  thresholds?: Record<string, number>;
}

export interface TrapLogRow {
  id: number; at: string | null; source_ip: string; olt: string | null; version: string; trap_oid: string;
  event: string; label: string; resync: boolean; varbinds: [string, string][];
}
export interface TrapStatus {
  success: boolean;
  status: { bound: number | null; received: number; stored: number; duplicates: number; dropped_unknown: number; dropped_rate: number;
    dropped_community: number; dropped_invalid: number; resyncs: number; last_at: number | null; unknown_sources: string[]; error: string | null };
  settings: { trap_enabled: number; trap_port: number; trap_resync_seconds: number; trap_rate_limit: number; trap_keep_days: number;
    trap_allowed_sources: string; has_community: boolean };
  log: TrapLogRow[];
}

export interface SelfCheckItem { ok: boolean; ms: number; error?: string; [k: string]: unknown }
export interface SelfCheckResult {
  success: boolean;
  ok: boolean;
  checked_at: string;
  checks: {
    database: SelfCheckItem;
    websocket: SelfCheckItem & { ws_clients?: number; port?: number };
    jobs: SelfCheckItem & { late?: string[]; total?: number };
    olts?: { ok: boolean; total: number; down: number; items: { id: number; name: string; ip: string; port?: number; kind?: string; ok?: boolean; ms?: number; error?: string; skipped?: boolean }[] };
  };
}

export interface SystemHealth {
  success: boolean;
  server?: ServerHealth;
  process?: ProcessStats;
  jobs: { name: string; title: string; age_seconds: number | null; limit_seconds: number; ok: boolean }[];
  backup: {
    auto_enabled: boolean;
    db: { count: number; total_bytes?: number; latest: { name: string; size: number; age_seconds: number } | null; files: { name: string; size: number; age_seconds: number }[] };
    remote: { configured: boolean; target: string; last_ok: string | null; status: string | null; error: string | null };
    olt: { olt_id: number; name: string; interval_hours: number; last_backup_at: string | null; age_hours: number | null; stale: boolean }[];
    disk: { free_pct: number; free_bytes: number } | null;
  };
}

export interface RestoreResult { success: boolean; message: string; pre_restore_backup?: string; restarting?: boolean }

export interface BgStatus { engine: 'model' | 'fallback'; onnxruntime: boolean; model_file: boolean; error: string }
export interface EngineInstall { state: 'idle' | 'running' | 'done' | 'failed'; step: string; log: string; started: number; finished: number }

export interface SnmpVlanData {
  success: boolean;
  vlans: { vlan: number; name: string; untagged: string[]; tagged: string[] }[];
  ports: { if_index: number; port_id: number; port: string; alias: string; pvid: number | null; member: { vlan: number; tagged: boolean }[]; seen: number[] }[];
}

export interface SnmpWirelessData {
  success: boolean;
  radios: { if_index: number; name: string; ssid: string; freq: number | null; clients: number | null; noise: number | null; ccq: number | null }[];
  clients: { mac: string; iface: string; signal: number | null; snr: number | null; tx_bps: number | null; rx_bps: number | null; uptime_s: number | null; customer: string }[];
}

export interface SnmpSuggestion { ip: string; name: string; platform: string; source: 'neighbor' | 'scan'; seen_from?: string; protocol?: string; descr?: string }
export interface SnmpDiscoveryData {
  success: boolean; neighbors: SnmpSuggestion[];
  scan: { running: boolean; cidr: string; total: number; done: number; found: SnmpSuggestion[]; error: string };
}

export type DdStatus = 'up' | 'slow' | 'degraded' | 'down' | 'unknown';
export type DdVerdict = 'ok' | 'slow' | 'degraded' | 'down' | 'isp_issue' | 'nms_issue' | 'unknown' | 'off';
export interface DdSourceState { status: DdStatus; latency_ms: number | null; detail: string; since: string | null; spark: (number | null)[] }
export interface DdTarget {
  id: number; key: string; name: string; host: string; category: string; enabled: boolean; builtin: boolean;
  check_http: boolean; check_icmp: boolean; verdict: DdVerdict; sources: Record<string, DdSourceState>;
}
export interface DdSettings { enabled: boolean; interval: number; fail_threshold: number; slow_ms: number; dns_slow_ms: number; retention_hours: number }
export interface DdOverview {
  success: boolean; settings: DdSettings; sources: { source: string; name: string }[]; targets: DdTarget[];
  summary: { total: number; down: number; isp_issue: number; slow: number; ok: number }; server_time: string;
}
export interface DdHistory {
  success: boolean; target: { id: number; name: string; host: string }; sources: { source: string; name: string }[];
  series: Record<string, { ts: string; ok: boolean; ms: number | null; detail: string }[]>;
}
export interface DnsCell { ok: boolean; ms: number | null; rcode: string; answers: string; flag: string; detail: string; ts: string; slow: boolean; spark: (number | null)[] }
export interface DnsOverview {
  success: boolean; settings: DdSettings;
  resolvers: { id: number | null; name: string; ip: string; kind: string; enabled: boolean; builtin: boolean }[];
  domains: { id: number; domain: string; enabled: boolean; builtin: boolean }[];
  cells: Record<string, DnsCell>;
  resolver_stats: Record<string, { checked: number; failed: number; suspect: number; avg_ms: number | null }>;
  server_time: string;
}
