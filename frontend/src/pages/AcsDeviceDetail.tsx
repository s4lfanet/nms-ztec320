import { useState } from 'react';
import { linkAcs } from '../lib/acsLink';
import { Link, useParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Link2, Power, RefreshCw, RotateCcw, Router, TriangleAlert } from 'lucide-react';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Button, Card, EmptyState, ErrorState, LoadingOverlay, Modal, Notice, Tabs } from '../components/ui';
import { crNotify } from '../lib/acsCr';
import { toast } from '../components/Toast';
import { confirm } from '../components/ConfirmDialog';
import { useHasPerm } from '../hooks/useHasPerm';
import { AcsWorkflowCard } from '../components/acs/AcsWorkflowCard';
import { api, type AcsAction } from '../lib/api';
import { timeAgo } from '../lib/utils';
import { AcsConfigPanel, AcsHostsPanel } from '../components/acs/AcsConfigPanel';
import { EventList, OnlineDot, ParamBrowser, Rows, StateList, SummaryTiles, TaskList, useRxRanges } from '../components/acs/AcsParts';

type TabKey = 'summary' | 'config' | 'hosts' | 'params' | 'tasks' | 'events';
const TABS: TabKey[] = ['summary', 'config', 'hosts', 'params', 'tasks', 'events'];
const ACTIVE = new Set(['queued', 'running']);
const FACTORY_WORD = 'FACTORY RESET';

/** Halaman perangkat Native ACS yang berdiri sendiri (tidak butuh ONU tertaut); bila tertaut, ada tautan ke detail ONU. */
export function AcsDeviceDetail() {
  const { t } = useTranslation();
  const { id } = useParams();
  const deviceId = Number(id);
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canManage = hasPerm('genieacs_manage');
  const ranges = useRxRanges();
  const [tab, setTab] = useState<TabKey>(() => {
    const q = new URLSearchParams(window.location.search).get('tab') as TabKey | null;
    return q && TABS.includes(q) ? q : 'summary';
  });
  const [factoryOpen, setFactoryOpen] = useState(false);
  const [word, setWord] = useState('');

  const { data, isLoading, error, dataUpdatedAt, isFetching } = useQuery({
    queryKey: ['acs-device', deviceId],
    queryFn: () => api.acsDevice(deviceId),
    enabled: Number.isFinite(deviceId),
    retry: false,
    refetchInterval: q => (q.state.data?.tasks?.some(x => ACTIVE.has(x.status)) ? 10_000 : 60_000),
  });
  const pinsQ = useQuery({ queryKey: ['acs-pins'], queryFn: api.acsPins });
  const pins = pinsQ.data?.pins ?? [];
  const savePins = useMutation({
    mutationFn: (next: string[]) => api.acsSavePins(next),
    onSuccess: () => { toast.success(t('acsd.pinsSaved')); qc.invalidateQueries({ queryKey: ['acs-pins'] }); qc.invalidateQueries({ queryKey: ['acs-device', deviceId] }); },
    onError: e => toast.error((e as Error).message),
  });
  const refresh = () => { qc.invalidateQueries({ queryKey: ['acs-device', deviceId] }); qc.invalidateQueries({ queryKey: ['acs-devices'] }); };

  const send = useMutation({
    mutationFn: ({ action, confirmWord }: { action: AcsAction; confirmWord?: string }) => api.acsDeviceAction(deviceId, action, confirmWord),
    onSuccess: r => { crNotify(r, t, 'acsn.sentNow', 'acsn.queued'); setFactoryOpen(false); setWord(''); refresh(); },
    onError: e => toast.error((e as Error).message),
  });
  const cancel = useMutation({
    mutationFn: (taskId: number) => api.acsDeviceCancelTask(deviceId, taskId),
    onSuccess: () => { toast.success(t('acsn.cancelled')); refresh(); },
    onError: e => toast.error((e as Error).message),
  });
  const link = useMutation({
    mutationFn: (onuId: number) => linkAcs(deviceId, onuId, t),
    onSuccess: r => { if (r.success) { toast.success(t('acsn.linked')); refresh(); } },
    onError: e => toast.error((e as Error).message),
  });

  const back = <Link to="/dashboard/acs?tab=devices" className="inline-flex items-center gap-1 text-xs text-accent mb-3"><ArrowLeft size={14} />{t('acsd.back')}</Link>;
  if (isLoading) return <PageContainer>{back}<LoadingOverlay /></PageContainer>;
  if (error || !data) {
    const notFound = /tidak ditemukan|404/i.test((error as Error | null)?.message ?? '');
    return <PageContainer>{back}{notFound ? <EmptyState icon={Router} title={t('acsd.notFound')} /> : <ErrorState message={(error as Error)?.message} />}</PageContainer>;
  }

  const d = data.device;
  const s = d.summary ?? {};
  const map = d.map;
  const canSend = canManage && !map?.stale && data.service_configured;
  const busy = send.isPending;
  const title = map?.onu_name || d.label || `${d.model_name || d.product_class || d.device_key}`;

  return (
    <PageContainer>
      {back}
      <PageHeader title={title} description={`${d.manufacturer} · ${d.serial_number}`} icon={<Router size={20} />}
        live={{ updatedAt: dataUpdatedAt, fetching: isFetching }}
        action={<div className="flex flex-wrap items-center gap-2">
          <OnlineDot online={d.online} withLabel />
          {map && <Link className="btn-secondary" to={`/dashboard/onus/${map.onu_id}`}>{t('acsd.openOnu')}: {map.onu_name || `ONU ${map.onu_id}`}</Link>}
        </div>} />

      {canManage && !map && <LabelEditor deviceId={d.id} label={d.label ?? ''} />}
      <TagEditor deviceId={d.id} tags={d.tags ?? []} canManage={canManage} />
      <AcsWorkflowCard deviceId={d.id} manufacturer={d.manufacturer} canWrite={canManage && hasPerm('configure_onu')} />
      {map?.stale && <Notice tone="warn" className="mb-3">{t('acsn.stale')}</Notice>}
      {!data.service_configured && <Notice tone="info" className="mb-3">{t('acsn.serviceMissing')}</Notice>}

      {canManage && (
        <div className="flex flex-wrap gap-2 mb-4">
          <Button variant="secondary" icon={<RefreshCw size={14} />} disabled={!canSend || busy} onClick={() => send.mutate({ action: 'refresh' })}>{t('acsn.refresh')}</Button>
          <Button variant="secondary" icon={<Power size={14} />} disabled={!canSend || busy}
            onClick={() => confirm({ title: t('acsn.rebootTitle'), message: t('acsn.rebootMsg'), confirmLabel: t('acsn.reboot'), variant: 'danger' }).then(ok => ok && send.mutate({ action: 'reboot' }))}>{t('acsn.reboot')}</Button>
          <Button variant="danger" icon={<RotateCcw size={14} />} disabled={!canSend || busy} onClick={() => setFactoryOpen(true)}>{t('acsn.factory')}</Button>
          {canSend && <p className="basis-full text-[11px] text-tx3">{t('acsn.deliveryHint')}</p>}
        </div>
      )}

      <Tabs tabs={TABS.map(k => ({ key: k, label: t(`acsd.tab.${k}`) }))} active={tab} onChange={k => setTab(k as TabKey)} mobileGrid={3} className="mb-4" />

      {tab === 'summary' && (
        <div className="space-y-4">
          <SummaryTiles s={s} ranges={ranges} oltRx={data.olt?.onu_rx_power ?? null} />
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <Rows label={t('acsn.device')} rows={[
              [t('acsn.model'), d.model_name || d.product_class || '-'],
              [t('acsn.vendor'), d.manufacturer || '-'],
              [t('acsn.serial'), d.serial_number],
              [t('acsn.mac'), d.mac_address || '-'],
              ['OUI', d.oui || '-'],
              [t('acsn.software'), d.software_version || '-'],
              [t('acsd.hardware'), d.hardware_version || '-'],
            ]} />
            <Rows label={t('acsn.status')} rows={[
              [t('acsn.lastInform'), d.last_inform_at ? timeAgo(d.last_inform_at) : '-'],
              [t('acsn.lastBoot'), d.last_boot_at ? timeAgo(d.last_boot_at) : '-'],
              [t('acsd.firstSeen'), d.first_seen_at ? timeAgo(d.first_seen_at) : '-'],
              [t('acsd.informCount'), String(d.inform_count)],
              [t('acsn.dataModel'), d.data_model === 'tr181' ? 'TR-181' : d.data_model === 'tr098' ? 'TR-098' : '-'],
              [t('acsn.ip'), d.last_ip || '-'],
              [t('acsn.profile'), d.profile ? `${d.profile.key} v${d.profile.version ?? '?'} · ${t(`acsn.pst.${d.profile.status}`, d.profile.status ?? '')}` : '-'],
            ]} />
            <Rows label={t('acsn.mapping')} rows={map ? [
              ['ONU', map.onu_name || `ONU ${map.onu_id}`],
              [t('acsn.confidence'), t(`acsn.conf.${map.confidence}`, map.confidence)],
              [t('acsn.reason'), map.reason || '-'],
              [t('acsn.linkedBy'), map.linked_by || t('acsn.auto')],
            ] : [[t('acsn.mapping'), t('acsd.unlinked')]]} />
          </div>

          {!map && (data.onu_candidates?.length ?? 0) > 0 && (
            <Card title={t('acsn.candidatesHint')}>
              <div className="space-y-1.5">
                {data.onu_candidates!.map(c => (
                  <div key={c.onu_id} className="flex items-center justify-between gap-2 text-xs px-2 py-1.5 rounded bg-glass">
                    <span className="truncate">{c.onu_name || `ONU ${c.onu_id}`} · {t(`acsn.conf.${c.confidence}`, c.confidence)} · {c.reason}</span>
                    {canManage && <Button variant="ghost" icon={<Link2 size={13} />} loading={link.isPending} onClick={() => link.mutate(c.onu_id)}>{t('acsn.link')}</Button>}
                  </div>
                ))}
              </div>
            </Card>
          )}

          {data.state.items.length > 0 && (
            <details open className="rounded border border-line p-3">
              <summary className="text-xs text-tx3 cursor-pointer mb-2">{t('acsd.readings')}</summary>
              <StateList items={data.state.items} oltRx={data.olt?.onu_rx_power ?? null} />
            </details>
          )}
          {(data.pinned?.length ?? 0) > 0 && (
            <div className="rounded border border-line p-3">
              <div className="text-xs text-tx3 mb-2">{t('acsd.pinned')}</div>
              <div className="space-y-1 text-xs">
                {data.pinned!.map(x => (
                  <div key={x.path} className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-glass">
                    <span className="font-mono text-tx3 break-all" title={x.path}>{x.path.split('.').slice(-2).join('.')}</span>
                    <span className="font-mono shrink-0">{x.known ? (x.value || '—') : <span className="text-tx3">{t('acsd.pinUnknown')}</span>}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
          <p className="text-[11px] text-tx3">{t('acsn.source')}</p>
        </div>
      )}

      {tab === 'config' && <AcsConfigPanel deviceId={deviceId} canManage={canManage && !map?.stale} serviceReady={data.service_configured} />}
      {tab === 'hosts' && <Card title={t('acsd.tab.hosts')}><AcsHostsPanel deviceId={deviceId} /></Card>}
      {tab === 'params' && <Card title={t('acsn.params', { n: data.params.length })}><ParamBrowser params={data.params} truncated={data.params_truncated} pins={pins} onPin={canManage ? (path, on) => savePins.mutate(on ? [...pins, path] : pins.filter(x => x !== path)) : undefined} /></Card>}
      {tab === 'tasks' && <Card><TaskList tasks={data.tasks} canCancel={canManage && data.service_configured} onCancel={id2 => cancel.mutate(id2)} /></Card>}
      {tab === 'events' && <Card title={t('acsn.events', { n: data.events.length })}><EventList events={data.events} /></Card>}

      <Modal open={factoryOpen} onClose={() => !busy && setFactoryOpen(false)} title={t('acsn.factoryTitle')}
        icon={<TriangleAlert size={18} className="text-danger" />} size="sm"
        footer={<div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={() => setFactoryOpen(false)} disabled={busy}>{t('common.cancel')}</Button>
          <Button variant="danger" loading={busy} disabled={word !== FACTORY_WORD} onClick={() => send.mutate({ action: 'factory_reset', confirmWord: word })}>{t('acsn.factory')}</Button>
        </div>}>
        <div className="space-y-3 text-sm">
          <p className="text-tx2">{t('acsn.factoryWarn')}</p>
          <label className="block"><span className="label-sm">{t('acsn.factoryType', { word: FACTORY_WORD })}</span>
            <input className="input-field" value={word} onChange={e => setWord(e.target.value)} autoComplete="off" /></label>
        </div>
      </Modal>
    </PageContainer>
  );
}

/** Label modem — dipakai bila modem belum tertaut ke ONU (bila tertaut, nama ONU dari daftar ONU yang dipakai). */
function LabelEditor({ deviceId, label }: { deviceId: number; label: string }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [val, setVal] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (v: string) => api.acsDeviceLabel(deviceId, v),
    onSuccess: () => { toast.success(t('acsd.labelSaved')); setVal(null); qc.invalidateQueries({ queryKey: ['acs-device', deviceId] }); qc.invalidateQueries({ queryKey: ['acs-devices'] }); },
    onError: e => toast.error((e as Error).message),
  });
  const cur = val ?? label;
  return (
    <div className="flex flex-wrap items-end gap-2 mb-3">
      <label className="text-sm flex-1 min-w-[14rem] max-w-md"><span className="text-tx2 block mb-1">{t('acsd.label')}</span>
        <input className="input w-full" maxLength={100} value={cur} placeholder={t('acsd.labelHint')} onChange={e => setVal(e.target.value)} /></label>
      <Button loading={save.isPending} disabled={val === null || val === label} onClick={() => save.mutate(cur)}>{t('acsd.labelSave')}</Button>
    </div>
  );
}

/** Tag modem: chip + isian; Enter atau koma menambah, ✕ menghapus. Tersimpan langsung. */
function TagEditor({ deviceId, tags, canManage }: { deviceId: number; tags: string[]; canManage: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [val, setVal] = useState('');
  const save = useMutation({
    mutationFn: (next: string[]) => api.acsSetTags(deviceId, next),
    onSuccess: () => { setVal(''); qc.invalidateQueries({ queryKey: ['acs-device', deviceId] }); qc.invalidateQueries({ queryKey: ['acs-devices'] }); qc.invalidateQueries({ queryKey: ['acs-tags'] }); },
    onError: e => toast.error((e as Error).message),
  });
  const add = () => {
    const v = val.trim().toLowerCase();
    if (v && !tags.includes(v)) save.mutate([...tags, v]);
    else setVal('');
  };
  if (!canManage && tags.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-1.5 mb-3 text-xs">
      <span className="text-tx2">{t('acsm.tag.edit')}</span>
      {tags.map(x => (
        <span key={x} className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 bg-accent/10 text-accent">
          {x}
          {canManage && <button type="button" aria-label={`${t('common.delete')} ${x}`} disabled={save.isPending} onClick={() => save.mutate(tags.filter(y => y !== x))}>✕</button>}
        </span>
      ))}
      {canManage && (
        <input className="input-field w-44 py-1" maxLength={32} value={val} placeholder={t('acsm.tag.placeholder')} disabled={save.isPending}
          onChange={e => setVal(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(); } }} />
      )}
    </div>
  );
}
