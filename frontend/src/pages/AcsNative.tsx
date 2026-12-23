import { useState } from 'react';
import { linkAcs } from '../lib/acsLink';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link2, RefreshCw, Router, Search, Tag } from 'lucide-react';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Badge, Button, Card, EmptyState, LoadingOverlay, Modal, Notice, Tabs } from '../components/ui';
import { toast } from '../components/Toast';
import { api, type AcsOverview, type AcsServiceInfo, type AcsTaskRow } from '../lib/api';
import { timeAgo } from '../lib/utils';
import { useHasPerm } from '../hooks/useHasPerm';
import { OnlineDot, RxValue, useRxRanges } from '../components/acs/AcsParts';

type TabKey = 'overview' | 'devices' | 'tasks' | 'faults' | 'settings';
const TABS: TabKey[] = ['overview', 'devices', 'tasks', 'faults', 'settings'];
const TASK_VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'accent' | 'neutral'> = {
  queued: 'info', running: 'accent', completed: 'success', failed: 'danger', unknown: 'warning', expired: 'neutral', cancelled: 'neutral',
};
/** Kolom daftar perangkat (md ke atas); di HP kartu 2 kolom. */
const DEV_COLS = 'md:grid-cols-[2rem_minmax(0,2.2fr)_minmax(0,1.1fr)_minmax(0,1fr)_4.5rem_4rem_minmax(0,1fr)_minmax(0,2.2fr)_11rem] xl:grid-cols-[2rem_minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_4.5rem_4rem_3.5rem_minmax(0,1fr)_minmax(0,1fr)_5rem_minmax(0,1fr)_minmax(0,1.8fr)_11rem]';
const PER_OPTIONS = [25, 50, 100, 200];

function fmtUptime(sec?: number | null) {
  if (sec == null) return '—';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d > 0 ? `${d}d ${h}j` : h > 0 ? `${h}j ${m}m` : `${m}m`;
}

/** Daftar halaman bernomor dengan elipsis: 1 … 4 5 [6] 7 8 … 20 */
function pageList(cur: number, total: number): (number | '…')[] {
  const set = new Set([1, total, cur - 1, cur, cur + 1, cur - 2, cur + 2].filter(n => n >= 1 && n <= total));
  const out: (number | '…')[] = [];
  [...set].sort((a, b) => a - b).forEach((n, i, arr) => { if (i > 0 && n - arr[i - 1] > 1) out.push('…'); out.push(n); });
  return out;
}

/** Menu Native ACS (Phase 11). Semua angka dari DB/layanan; tidak ada data tiruan. */
export function AcsNative() {
  const { t } = useTranslation();
  const [tab, setTab] = useState<TabKey>(() => {
    const q = new URLSearchParams(window.location.search).get('tab') as TabKey | null;
    return q && TABS.includes(q) ? q : 'overview';
  });
  const [preset, setPreset] = useState<{ filter: string; days: number } | undefined>();
  const ov = useQuery({ queryKey: ['acs-overview'], queryFn: api.acsOverview, refetchInterval: 30_000 });
  return (
    <PageContainer>
      <PageHeader title={t('acsm.title')} description={t('acsm.desc')} icon={<Router size={20} />}
        live={{ updatedAt: ov.dataUpdatedAt, fetching: ov.isFetching }} />
      <Tabs tabs={TABS.map(k => ({ key: k, label: t(`acsm.tab.${k}`) }))} active={tab} onChange={k => setTab(k as TabKey)} mobileGrid={3} className="mb-4" />
      {tab === 'overview' && (ov.isLoading ? <LoadingOverlay /> : ov.data ? <Overview data={ov.data} onSilent={days => { setPreset({ filter: 'silent', days }); setTab('devices'); }} /> : null)}
      {tab === 'devices' && <Devices preset={preset} />}
      {tab === 'tasks' && <Tasks />}
      {tab === 'faults' && <Faults />}
      {tab === 'settings' && <Settings />}
    </PageContainer>
  );
}

/** Data ACS lama masih ada di NMS tetapi server Native ACS belum diatur (ACS bawaan sudah dibuang). */
function MigrationNotice() {
  const { t } = useTranslation();
  return <Notice tone="warn">{t('acsm.moveNotice')}</Notice>;
}

function ServiceNotice({ s }: { s: AcsServiceInfo }) {
  const { t } = useTranslation();
  if (!s.configured) return <Notice tone="info">{t('acsm.svcNotConfigured')}</Notice>;
  if (!s.reachable) return <Notice tone="crit">{s.error || t('acsm.svcDown')}</Notice>;
  const st = s.status!;
  return (
    <Notice tone={st.database === 'ok' && st.schema === 'ok' ? 'ok' : 'warn'}>
      {t('acsm.svcOk', { v: st.version, db: st.database, schema: st.schema })}
      {' · '}{st.cwmp.enabled ? t('acsm.cwmpOn', { bind: st.cwmp.bind, n: st.cwmp.active_sessions ?? 0 }) : t('acsm.cwmpOff')}
      {st.cwmp.enabled && !st.cwmp.auth && <> · <b>{t('acsm.noAuth')}</b></>}
    </Notice>
  );
}

function Stat({ label, value, tone }: { label: string; value: number | string; tone?: string }) {
  return (
    <div className="px-3 py-2 rounded bg-glass">
      <div className="text-[11px] text-tx3">{label}</div>
      <div className={`text-lg font-semibold ${tone ?? ''}`}>{value}</div>
    </div>
  );
}

function Overview({ data, onSilent }: { data: AcsOverview; onSilent: (days: number) => void }) {
  const { t } = useTranslation();
  const d = data.devices;
  const silent = useQuery({ queryKey: ['acs-silent'], queryFn: api.acsSilent, refetchInterval: 60_000 });
  return (
    <div className="space-y-4">
      <ServiceNotice s={data.service} />
      {data.needs_migration && <MigrationNotice />}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <Stat label={t('acsm.devTotal')} value={d.total} />
        <Stat label={t('acsm.inform1h')} value={d.inform_1h} />
        <Stat label={t('acsm.silent24h')} value={d.silent_24h} tone={d.silent_24h ? 'text-warning' : ''} />
        <Stat label={t('acsm.unmapped')} value={d.unmapped} tone={d.unmapped ? 'text-warning' : ''} />
        <Stat label={t('acsm.mapped')} value={d.mapped} />
        <Stat label={t('acsm.staleMap')} value={d.stale_map} tone={d.stale_map ? 'text-danger' : ''} />
        <Stat label={t('acsm.tasksFailed24h')} value={(data.tasks_24h.failed ?? 0) + (data.tasks_24h.unknown ?? 0)} tone={data.tasks_24h.failed ? 'text-danger' : ''} />
        <Stat label={t('acsm.pendingChanges')} value={data.pending_changes} />
      </div>
      {(silent.data?.buckets.some(b => b.count > 0) ?? false) && (
        <Card title={t('acsm.silent.title')}>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {silent.data!.buckets.map(b => (
              <button key={b.days} type="button" disabled={b.count === 0} onClick={() => onSilent(b.days)}
                className="rounded bg-glass px-3 py-2 text-left text-xs hover:bg-glass-hover disabled:opacity-50 disabled:hover:bg-glass">
                <div className="text-tx3">{t('acsm.silent.over', { n: b.days })}</div>
                <div className={`text-lg font-semibold ${b.count ? 'text-warning' : ''}`}>{b.count}</div>
              </button>
            ))}
          </div>
          <p className="text-xs text-tx3 mt-2">{t('acsm.silent.hint', { n: silent.data!.never })}</p>
        </Card>
      )}
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={t('acsm.byProfile')}>
          {data.profiles.length === 0 ? <p className="text-xs text-tx3">{t('acsm.none')}</p> : data.profiles.map(p => (
            <div key={`${p.key}-${p.status}`} className="flex justify-between text-xs px-2 py-1 rounded bg-glass mb-1">
              <span className="font-mono">{p.key || t('acsm.noProfile')}{p.status ? ` · ${t(`acsn.pst.${p.status}`, p.status)}` : ''}</span><span>{p.count}</span>
            </div>
          ))}
        </Card>
        <Card title={t('acsm.byModel')}>
          {data.models.length === 0 ? <p className="text-xs text-tx3">{t('acsm.none')}</p> : data.models.map(m => (
            <div key={`${m.manufacturer}-${m.product_class}`} className="flex justify-between text-xs px-2 py-1 rounded bg-glass mb-1">
              <span className="truncate">{m.manufacturer} · {m.product_class}</span><span>{m.count}</span>
            </div>
          ))}
        </Card>
      </div>
      <Card title={t('acsm.recentFaults')}>
        {data.recent_faults.length === 0 ? <p className="text-xs text-tx3">{t('acsm.noFaults')}</p> : <TaskRows rows={data.recent_faults} />}
      </Card>
    </div>
  );
}

function TaskRows({ rows }: { rows: AcsTaskRow[] }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-1">
      {rows.map(r => (
        <div key={r.id} className="text-xs px-2 py-1.5 rounded bg-glass">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="font-medium">#{r.id} {t(`acsn.rpc.${r.rpc}`, r.rpc)}</span>
            <Badge variant={TASK_VARIANT[r.status] ?? 'neutral'}>{t(`acsn.st.${r.status}`, r.status)}</Badge>
            {r.onu ? <Link className="text-accent" to={`/dashboard/onus/${r.onu.id}`}>{r.onu.name}</Link> : <span className="font-mono text-tx3 truncate">{r.device_key}</span>}
          </div>
          <div className="text-tx3">{r.created_by || '-'} · {r.created_at ? timeAgo(r.created_at) : ''}{r.fault_string ? ` · ${r.fault_code ? `[${r.fault_code}] ` : ''}${r.fault_string}` : ''}</div>
        </div>
      ))}
    </div>
  );
}

function Devices({ preset }: { preset?: { filter: string; days: number } }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canManage = hasPerm('genieacs_manage');
  const rx = useRxRanges();
  const [filter, setFilter] = useState(preset?.filter ?? 'all');
  const [days, setDays] = useState(preset?.days ?? 7);
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const [per, setPer] = useState(50);
  const [sort, setSort] = useState('inform');
  const [tag, setTag] = useState('');
  const [bulk, setBulk] = useState<{ add: string; remove: string } | null>(null);
  const tagsQ = useQuery({ queryKey: ['acs-tags'], queryFn: () => api.acsTags() });
  const { data, isLoading, isFetching } = useQuery({ queryKey: ['acs-devices', filter, days, tag, q, page, per, sort], queryFn: () => api.acsDevices({ filter, days: filter === 'silent' ? days : undefined, tag, q, page, per_page: per, sort }), placeholderData: prev => prev });
  const bulkTags = useMutation({
    mutationFn: () => api.acsTagsBulk({ device_ids: (data?.devices ?? []).map(d => d.id), add: splitTags(bulk?.add), remove: splitTags(bulk?.remove) }),
    onSuccess: r => { toast.success(t('acsm.tag.bulkDone', { add: r.added, rem: r.removed })); setBulk(null); qc.invalidateQueries({ queryKey: ['acs-devices'] }); qc.invalidateQueries({ queryKey: ['acs-tags'] }); },
    onError: e => toast.error((e as Error).message),
  });
  const link = useMutation({
    mutationFn: ({ d, onu }: { d: number; onu: number }) => linkAcs(d, onu, t),
    onSuccess: r => { if (r.success) { toast.success(t('acsn.linked')); qc.invalidateQueries({ queryKey: ['acs-devices'] }); } },
    onError: e => toast.error((e as Error).message),
  });
  const pages = data ? Math.max(1, Math.ceil(data.total / per)) : 1;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <select className="input-field w-auto" value={filter} onChange={e => { setFilter(e.target.value); setPage(1); }}>
          {['all', 'online', 'offline', 'silent', 'mapped', 'unmapped', 'stale', 'manual'].map(f => <option key={f} value={f}>{t(`acsm.filter.${f}`)}</option>)}
        </select>
        {filter === 'silent' && (
          <select className="input-field w-auto" value={days} onChange={e => { setDays(Number(e.target.value)); setPage(1); }} aria-label={t('acsm.silent.days')}>
            {[1, 3, 7, 30].map(n => <option key={n} value={n}>{t('acsm.silent.over', { n })}</option>)}
          </select>
        )}
        {(tagsQ.data?.tags.length ?? 0) > 0 && (
          <select className="input-field w-auto" value={tag} onChange={e => { setTag(e.target.value); setPage(1); }} aria-label={t('acsm.tag.filter')}>
            <option value="">{t('acsm.tag.all')}</option>
            {tagsQ.data!.tags.map(x => <option key={x.tag} value={x.tag}>{x.tag} ({x.count})</option>)}
          </select>
        )}
        <select className="input-field w-auto" value={sort} onChange={e => { setSort(e.target.value); setPage(1); }} aria-label={t('acsd.sort')}>
          {['inform', 'model', 'serial', 'vendor'].map(k => <option key={k} value={k}>{t('acsd.sort')}: {t(`acsd.sortBy.${k}`)}</option>)}
        </select>
        <select className="input-field w-auto" value={per} onChange={e => { setPer(Number(e.target.value)); setPage(1); }} aria-label={t('acsd.perPage')}>
          {PER_OPTIONS.map(n => <option key={n} value={n}>{t('acsd.perPageN', { n })}</option>)}
        </select>
        <div className="relative flex-1 min-w-[12rem]">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-tx3" />
          <input className="input-field pl-8" placeholder={t('acsm.searchDev')} value={q} onChange={e => { setQ(e.target.value); setPage(1); }} />
        </div>
        {canManage && data && data.devices.length > 0 && (
          <Button variant="secondary" icon={<Tag size={14} />} onClick={() => setBulk({ add: '', remove: '' })}>{t('acsm.tag.bulk')}</Button>
        )}
      </div>
      <Modal open={!!bulk} onClose={() => setBulk(null)} title={t('acsm.tag.bulkTitle', { n: data?.devices.length ?? 0 })}>
        <div className="space-y-3 text-xs">
          <label className="block"><span className="label-sm">{t('acsm.tag.add')}</span>
            <input className="input-field" value={bulk?.add ?? ''} onChange={e => setBulk(b => b && { ...b, add: e.target.value })} placeholder="vip, rumah" /></label>
          <label className="block"><span className="label-sm">{t('acsm.tag.remove')}</span>
            <input className="input-field" value={bulk?.remove ?? ''} onChange={e => setBulk(b => b && { ...b, remove: e.target.value })} /></label>
          <p className="text-tx3">{t('acsm.tag.bulkHint')}</p>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setBulk(null)}>{t('common.cancel')}</Button>
            <Button loading={bulkTags.isPending} disabled={splitTags(bulk?.add).length + splitTags(bulk?.remove).length === 0} onClick={() => bulkTags.mutate()}>{t('acsm.tag.apply')}</Button>
          </div>
        </div>
      </Modal>
      {data?.sync && !data.sync.ok && <p className="text-xs text-warning" role="alert">{t('acsm.syncStale', { e: data.sync.error ?? '' })}</p>}
      {isLoading ? <LoadingOverlay /> : !data || data.devices.length === 0 ? (
        <EmptyState icon={Router} title={t('acsm.noDevices')} description={t('acsm.noDevicesDesc')} />
      ) : (
        <div className="space-y-1.5">
          <div className={`hidden md:grid ${DEV_COLS} gap-x-3 px-3 text-[11px] font-bold text-tx3`}>
            <span>#</span><span>{t('acsd.col.device')}</span>
            <span className="hidden xl:block">{t('acsd.col.firmware')}</span>
            <span>{t('acsd.col.ip')}</span><span>{t('acsd.col.rx')}</span>
            <span>{t('acsd.col.temp')}</span><span>{t('acsd.col.clients')}</span>
            <span className="hidden xl:block">SSID</span><span className="hidden xl:block">PPPoE</span><span className="hidden xl:block">{t('acsd.col.uptime')}</span>
            <span>{t('acsd.col.inform')}</span><span>{t('acsd.col.onu')}</span><span />
          </div>
          {data.devices.map((d, idx) => {
            const sm = d.summary ?? {};
            const clients = sm.clients_24 != null || sm.clients_5 != null ? (sm.clients_24 ?? 0) + (sm.clients_5 ?? 0) : null;
            return (
            <div key={d.id} className={`grid grid-cols-2 ${DEV_COLS} gap-x-3 gap-y-1 items-center text-xs px-3 py-2 rounded bg-glass`}>
              <div className="hidden md:block text-tx3 tabular-nums">{(page - 1) * per + idx + 1}</div>
              <div className="col-span-2 md:col-span-1 flex items-center gap-2 min-w-0">
                <span className="md:hidden text-tx3 tabular-nums">{(page - 1) * per + idx + 1}.</span>
                <OnlineDot online={d.online} />
                <div className="min-w-0">
                  <Link className="font-medium text-accent truncate block" to={`/dashboard/acs/devices/${d.id}`}>{d.model_name || d.product_class}</Link>
                  <div className="text-tx3 truncate">{d.manufacturer} · <span className="font-mono">{d.serial_number}</span>{d.mac_address ? <> · <span className="font-mono">{d.mac_address}</span></> : null}{d.profile ? ` · ${d.profile.key}` : ''}</div>
                  {(d.tags?.length ?? 0) > 0 && (
                    <div className="flex flex-wrap gap-1 mt-0.5">{d.tags!.map(x => <button key={x} type="button" onClick={() => { setTag(x); setPage(1); }} className="rounded px-1.5 py-px text-[10px] bg-accent/10 text-accent hover:bg-accent/20">{x}</button>)}</div>
                  )}
                </div>
              </div>
              <div className="hidden xl:block text-tx3 truncate" title={d.software_version ?? ''}>{d.software_version || '—'}</div>
              <div className="font-mono truncate" title={t('acsd.col.ip')}>{sm.wan_ip || d.last_ip || '—'}</div>
              <div title={t('acsd.col.rx')}><RxValue value={sm.rx_dbm} ranges={rx} /></div>
              <div title={t('acsd.col.temp')}>{sm.temp_c != null ? `${sm.temp_c} °C` : '—'}</div>
              <div title={t('acsd.col.clients')}>{clients ?? '—'}</div>
              <div className="hidden xl:block truncate" title={[sm.ssid_24, sm.ssid_5].filter(Boolean).join(' / ')}>{[sm.ssid_24, sm.ssid_5].filter(Boolean).join(' / ') || '—'}</div>
              <div className="hidden xl:block font-mono truncate" title={sm.pppoe_user}>{sm.pppoe_user || '—'}</div>
              <div className="hidden xl:block text-tx3">{fmtUptime(sm.uptime_s)}</div>
              <div className="text-tx3 truncate" title={t('acsd.col.inform')}>{d.last_inform_at ? timeAgo(d.last_inform_at) : t('acsm.never')}</div>
              <div className="col-span-2 md:col-span-1 min-w-0">
              {d.map ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <Link className="text-accent truncate" to={`/dashboard/onus/${d.map.onu_id}`}>{d.map.onu_name || `ONU ${d.map.onu_id}`}</Link>
                  <Badge variant={d.map.stale ? 'danger' : 'success'}>{d.map.stale ? t('acsm.staleMapOne') : t(`acsn.conf.${d.map.confidence}`, d.map.confidence)}</Badge>
                </div>
              ) : (
                <div className="space-y-1">
                  {d.label && <div className="font-medium text-tx1 truncate" title={d.label}>{d.label}</div>}
                  <span className="text-warning">{t(`acsm.cls.${d.classification ?? 'none'}`, d.classification ?? '')}</span>
                  {(d.candidates ?? []).map(c => (
                    <div key={c.onu_id} className="flex items-center justify-between gap-2">
                      <span className="truncate">{c.onu_name || `ONU ${c.onu_id}`} · {t(`acsn.conf.${c.confidence}`, c.confidence)} · {c.reason}</span>
                      {canManage && <Button variant="ghost" icon={<Link2 size={13} />} loading={link.isPending} onClick={() => link.mutate({ d: d.id, onu: c.onu_id })}>{t('acsn.link')}</Button>}
                    </div>
                  ))}
                </div>
              )}
              </div>
              <div className="col-span-2 md:col-span-1 flex items-center justify-end gap-1">
                <Link className="btn-secondary" to={`/dashboard/acs/devices/${d.id}`}>{t('acsd.detail')}</Link>
              </div>
            </div>
            );
          })}
          <div className={`flex flex-wrap items-center justify-between gap-2 text-xs pt-2 ${isFetching ? 'opacity-70' : ''}`}>
            <span className="text-tx3">{t('acsd.showing', { from: (page - 1) * per + 1, to: Math.min(page * per, data.total), total: data.total })}</span>
            {pages > 1 && (
              <div className="flex items-center gap-1">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>{t('acsm.prev')}</Button>
                {pageList(page, pages).map((n, i) => n === '…'
                  ? <span key={`e${i}`} className="px-1 text-tx3">…</span>
                  : <button key={n} type="button" onClick={() => setPage(n)} aria-current={n === page ? 'page' : undefined}
                      className={`min-w-8 h-8 px-2 rounded text-xs ${n === page ? 'bg-accent text-white font-bold' : 'bg-glass hover:bg-glass-hover'}`}>{n}</button>)}
                <Button variant="secondary" disabled={page >= pages} onClick={() => setPage(p => p + 1)}>{t('acsm.next')}</Button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function splitTags(v?: string): string[] {
  return [...new Set((v ?? '').split(/[,\n]/).map(x => x.trim().toLowerCase()).filter(Boolean))];
}

function Faults() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const canManage = useHasPerm()('genieacs_manage');
  const [acked, setAcked] = useState(false);
  const [code, setCode] = useState('');
  const [page, setPage] = useState(1);
  const per = 50;
  const { data, isLoading } = useQuery({ queryKey: ['acs-faults', acked, code, page], queryFn: () => api.acsFaults({ acked, code, page, per_page: per }), refetchInterval: 30_000 });
  const ack = useMutation({
    mutationFn: (body: { task_ids?: number[]; all?: boolean; code?: string }) => api.acsFaultsAck(body),
    onSuccess: r => { toast.success(t('acsm.faults.acked', { n: r.acked })); qc.invalidateQueries({ queryKey: ['acs-faults'] }); },
    onError: e => toast.error((e as Error).message),
  });
  const pages = data ? Math.max(1, Math.ceil(data.total / per)) : 1;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select className="input-field w-auto" value={acked ? '1' : '0'} onChange={e => { setAcked(e.target.value === '1'); setPage(1); }}>
          <option value="0">{t('acsm.faults.open')}</option>
          <option value="1">{t('acsm.faults.done')}</option>
        </select>
        {code && <Button variant="secondary" onClick={() => { setCode(''); setPage(1); }}>{t('acsm.faults.clearCode', { code })}</Button>}
        {canManage && !acked && (data?.total ?? 0) > 0 && (
          <Button variant="secondary" loading={ack.isPending} onClick={() => ack.mutate({ all: true, code })}>{t('acsm.faults.ackAll', { n: data?.total ?? 0 })}</Button>
        )}
      </div>
      {isLoading ? <LoadingOverlay /> : !data || data.total === 0 ? <p className="text-xs text-tx3">{t('acsm.faults.none')}</p> : (
        <>
          {!code && data.groups.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {data.groups.map(g => (
                <button key={String(g.fault_code)} type="button" onClick={() => { setCode(String(g.fault_code ?? '')); setPage(1); }}
                  className="rounded bg-glass px-2.5 py-1.5 text-xs text-left hover:bg-glass-hover" title={g.fault_string ?? ''}>
                  <span className="font-mono text-danger">{g.fault_code ?? '—'}</span> <span className="text-tx2">{g.fault_string || ''}</span> <Badge variant="neutral">{g.count}</Badge>
                </button>
              ))}
            </div>
          )}
          <div className="space-y-1.5">
            {data.faults.map(f => (
              <div key={f.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded bg-glass px-3 py-2 text-xs">
                <div className="min-w-0 flex-1">
                  {f.device_id ? <Link className="font-medium text-accent" to={`/dashboard/acs/devices/${f.device_id}`}>{f.name || f.model || f.serial || f.device_key}</Link> : <span>{f.device_key}</span>}
                  <div className="text-tx3 truncate">{f.rpc} · <span className="font-mono">{f.serial}</span> · {f.finished_at ? timeAgo(f.finished_at) : '—'}</div>
                </div>
                <div className="min-w-0 sm:max-w-[40%]"><span className="font-mono text-danger">{f.fault_code ?? '—'}</span> <span className="text-tx2">{f.fault_string}</span></div>
                {canManage && !acked && <Button variant="ghost" onClick={() => ack.mutate({ task_ids: [f.id] })}>{t('acsm.faults.ack')}</Button>}
              </div>
            ))}
          </div>
          {pages > 1 && (
            <div className="flex items-center justify-between text-xs">
              <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>{t('acsm.prev')}</Button>
              <span className="text-tx3">{t('acsm.page', { p: page, n: pages, total: data.total })}</span>
              <Button variant="secondary" disabled={page >= pages} onClick={() => setPage(p => p + 1)}>{t('acsm.next')}</Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Tasks() {
  const { t } = useTranslation();
  const [status, setStatus] = useState('');
  const [page, setPage] = useState(1);
  const per = 50;
  const { data, isLoading } = useQuery({ queryKey: ['acs-tasks', status, page], queryFn: () => api.acsTasks({ status, page, per_page: per }), refetchInterval: 15_000 });
  const pages = data ? Math.max(1, Math.ceil(data.total / per)) : 1;
  return (
    <div className="space-y-3">
      <select className="input-field w-auto" value={status} onChange={e => { setStatus(e.target.value); setPage(1); }}>
        <option value="">{t('acsm.allStatus')}</option>
        {Object.keys(TASK_VARIANT).map(s => <option key={s} value={s}>{t(`acsn.st.${s}`)}</option>)}
      </select>
      {isLoading ? <LoadingOverlay /> : !data || data.tasks.length === 0 ? <p className="text-xs text-tx3">{t('acsn.noTasks')}</p> : (
        <>
          <TaskRows rows={data.tasks} />
          {pages > 1 && (
            <div className="flex items-center justify-between text-xs">
              <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>{t('acsm.prev')}</Button>
              <span className="text-tx3">{t('acsm.page', { p: page, n: pages, total: data.total })}</span>
              <Button variant="secondary" disabled={page >= pages} onClick={() => setPage(p => p + 1)}>{t('acsm.next')}</Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function RemoteAcsCard() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['acs-remote'], queryFn: api.acsRemote });
  const [url, setUrl] = useState<string | null>(null);
  const [token, setToken] = useState('');
  const [result, setResult] = useState<{ ok: boolean; msg: string } | null>(null);
  const body = () => ({ url: url ?? data?.url ?? '', token });
  const save = useMutation({
    mutationFn: () => api.acsRemoteSet(body()),
    onSuccess: r => { toast.success(t('acsm.remote.saved')); setToken(''); setUrl(null); qc.setQueryData(['acs-remote'], r); },
    onError: e => toast.error((e as Error).message),
  });
  const clear = useMutation({
    mutationFn: () => api.acsRemoteSet({ clear: true }),
    onSuccess: r => { setToken(''); setUrl(null); setResult(null); qc.setQueryData(['acs-remote'], r); },
    onError: e => toast.error((e as Error).message),
  });
  const test = useMutation({
    mutationFn: () => api.acsRemoteTest(body()),
    onSuccess: r => setResult(r.success ? { ok: true, msg: t('acsm.remote.ok', { v: String((r.info as { version?: string } | undefined)?.version ?? '') }) } : { ok: false, msg: r.error ?? '' }),
    onError: e => setResult({ ok: false, msg: (e as Error).message }),
  });
  const migrate = useMutation({
    mutationFn: () => api.acsRemoteMigrate(),
    onSuccess: r => setResult(r.success
      ? { ok: true, msg: t('acsm.remote.migrated', { n: Object.values(r.sent ?? {}).reduce((a, b) => a + b, 0), l: r.local_total ?? 0, r: r.remote_total ?? '?' }) }
      : { ok: false, msg: r.error ?? '' }),
    onError: e => setResult({ ok: false, msg: (e as Error).message }),
  });
  if (!data) return null;
  return (
    <Card title={t('acsm.remote.title')}>
      <div className="space-y-2 text-xs">
        <p className="text-tx2">{t('acsm.remote.desc')}</p>
        <div className="flex justify-between gap-2 px-2 py-1 rounded bg-glass"><span className="text-tx3">{t('acsm.remote.mode')}</span><span className="font-mono">{data.active ? t('acsm.remote.modeRemote') : t('acsm.remote.modeLocal')}</span></div>
        {data.env_override && <p className="text-warning">{t('acsm.remote.env')}</p>}
        <label className="block"><span className="text-tx3">{t('acsm.remote.url')}</span>
          <input className="input-field" placeholder="http://192.168.54.140:7549" value={url ?? data.url} onChange={e => setUrl(e.target.value)} /></label>
        <label className="block"><span className="text-tx3">{t('acsm.remote.token')}</span>
          <input className="input-field" type="password" autoComplete="new-password" placeholder={data.token_set ? t('acsm.remote.tokenKeep') : ''} value={token} onChange={e => setToken(e.target.value)} /></label>
        {data.active && (
          <div className="px-2 py-1 rounded bg-glass">
            <span className="text-tx3">{t('acsm.remote.sync')}: </span>
            {data.sync?.at
              ? <span className={data.sync.ok ? 'text-success' : 'text-danger'}>{data.sync.ok ? t('acsm.remote.syncOk', { n: Object.values(data.sync.counts ?? {}).reduce((a, b) => a + b, 0), t: new Date(data.sync.at).toLocaleString() }) : t('acsm.remote.syncFail', { e: data.sync.error ?? '' })}</span>
              : <span>{t('acsm.remote.syncNone')}</span>}
          </div>
        )}
        {result && <p className={result.ok ? 'text-success' : 'text-danger'}>{result.msg}</p>}
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" loading={test.isPending} onClick={() => test.mutate()}>{t('acsm.remote.test')}</Button>
          <Button loading={save.isPending} onClick={() => save.mutate()}>{t('acsm.remote.save')}</Button>
          {data.active && <Button variant="secondary" loading={migrate.isPending} onClick={() => { if (window.confirm(t('acsm.remote.migrateConfirm'))) migrate.mutate(); }}>{t('acsm.remote.migrate')}</Button>}
          {(data.url || data.token_set) && <Button variant="secondary" loading={clear.isPending} onClick={() => { if (window.confirm(t('acsm.remote.clearConfirm'))) clear.mutate(); }}>{t('acsm.remote.clear')}</Button>}
        </div>
        <p className="text-tx3">{t('acsm.remote.hint')}</p>
      </div>
    </Card>
  );
}

function Settings() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const isAdmin = hasPerm('super_admin');
  const { data, isLoading } = useQuery({ queryKey: ['acs-settings'], queryFn: api.acsSettings });
  const remote = useQuery({ queryKey: ['acs-remote'], queryFn: api.acsRemote, enabled: hasPerm('genieacs_manage') });
  const [mins, setMins] = useState<number | null>(null);
  const save = useMutation({
    mutationFn: () => api.acsSaveSettings(mins ?? data!.map_minutes),
    onSuccess: r => { toast.success(t('acsm.saved')); setMins(r.map_minutes); qc.invalidateQueries({ queryKey: ['acs-settings'] }); },
    onError: e => toast.error((e as Error).message),
  });
  const rec = useMutation({
    mutationFn: api.acsReconcile,
    onSuccess: r => { toast.success(t('acsm.reconciled', { n: r.stats.linked ?? 0 })); qc.invalidateQueries({ queryKey: ['acs-devices'] }); qc.invalidateQueries({ queryKey: ['acs-overview'] }); },
    onError: e => toast.error((e as Error).message),
  });
  if (isLoading || !data) return <LoadingOverlay />;
  const webUrl = remote.data?.url;
  return (
    <div className="space-y-4">
      {data.needs_migration && <MigrationNotice />}
      <ServiceNotice s={data.service} />
      {hasPerm('genieacs_manage') && <RemoteAcsCard />}
      {webUrl && (
        <Card title={t('acsm.web.title')}>
          <p className="text-xs text-tx2 mb-2">{t('acsm.web.desc')}</p>
          <a className="btn-secondary inline-block text-xs" href={webUrl} target="_blank" rel="noreferrer">{t('acsm.web.open')}</a>
        </Card>
      )}
      <Card title={t('acsm.mapping')}>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <label className="block"><span className="label-sm">{t('acsm.mapMinutes')}</span>
            <input className="input-field w-32" type="number" min={0} max={1440} disabled={!isAdmin} value={mins ?? data.map_minutes} onChange={e => setMins(Number(e.target.value))} /></label>
          {isAdmin && <Button loading={save.isPending} onClick={() => save.mutate()}>{t('acsm.save')}</Button>}
          {hasPerm('genieacs_manage') && <Button variant="secondary" icon={<RefreshCw size={14} />} loading={rec.isPending} onClick={() => rec.mutate()}>{t('acsm.reconcileNow')}</Button>}
        </div>
        <p className="text-xs text-tx3 mt-2">{t('acsm.mapHint')}</p>
      </Card>
    </div>
  );
}
