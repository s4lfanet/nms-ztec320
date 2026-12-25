import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { RefreshCw } from 'lucide-react';
import { Button, Card, LoadingOverlay, Notice } from '../ui';
import { toast } from '../Toast';
import { api, type AcsServiceInfo } from '../../lib/api';
import { useHasPerm } from '../../hooks/useHasPerm';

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

/** Modem baru yang menunggu persetujuan. Disembunyikan bila ACS menerima semua modem dan antrean kosong. */
function EnrolmentCard() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { data, error } = useQuery({ queryKey: ['acs-enrolment'], queryFn: api.acsEnrolment, refetchInterval: 30000 });
  const act = useMutation({
    mutationFn: (v: { action: 'approve' | 'dismiss'; key: string }) => api.acsEnrolmentAction(v.action, v.key),
    onSuccess: (_, v) => { toast.success(t(v.action === 'approve' ? 'acsm.enrol.approved' : 'acsm.enrol.dismissed')); qc.invalidateQueries({ queryKey: ['acs-enrolment'] }); },
    onError: e => toast.error((e as Error).message),
  });
  if (error) return null;
  if (!data || (!data.pending.length && ['open', 'disabled', null].includes(data.policy))) return null;
  return (
    <Card title={t('acsm.enrol.title')}>
      {!data.pending.length && <p className="text-xs text-tx3">{t('acsm.enrol.empty')}</p>}
      <ul className="space-y-2">
        {data.pending.map(p => (
          <li key={p.device_key} className="flex flex-wrap items-center justify-between gap-2 rounded bg-glass px-2 py-2 text-xs">
            <span className="min-w-0">
              <span className="block font-mono break-all">{p.serial_number}</span>
              <span className="block text-tx3">{[p.manufacturer, p.product_class, p.last_ip].filter(Boolean).join(', ')}</span>
              <span className="block text-tx3">{t('acsm.enrol.seen', { t: new Date(p.last_seen * 1000).toLocaleString(), n: p.attempts })}</span>
            </span>
            <span className="flex gap-2">
              <Button loading={act.isPending && act.variables?.key === p.device_key} onClick={() => act.mutate({ action: 'approve', key: p.device_key })}>{t('acsm.enrol.approve')}</Button>
              <Button variant="secondary" disabled={act.isPending} onClick={() => act.mutate({ action: 'dismiss', key: p.device_key })}>{t('acsm.enrol.dismiss')}</Button>
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** Server Native ACS terpisah: koneksi, migrasi data lama, dan pemetaan modem ke ONU. */
export function NativeAcsSettings() {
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
    onSuccess: r => { toast.success(t('acsm.reconciled', { n: r.stats.linked ?? 0 })); qc.invalidateQueries({ queryKey: ['acs-settings'] }); },
    onError: e => toast.error((e as Error).message),
  });
  if (isLoading || !data) return <LoadingOverlay />;
  const webUrl = remote.data?.url;
  return (
    <div className="space-y-4">
      <h2 className="text-sm font-semibold">Native ACS</h2>
      {data.needs_migration && <MigrationNotice />}
      <ServiceNotice s={data.service} />
      {hasPerm('genieacs_manage') && <RemoteAcsCard />}
      {hasPerm('genieacs_manage') && <EnrolmentCard />}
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
