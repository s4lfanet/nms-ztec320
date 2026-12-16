import { useMemo, useState } from 'react';
import { linkAcs } from '../../lib/acsLink';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { ExternalLink, Link2, Link2Off, Power, RefreshCw, RotateCcw, Router, TriangleAlert } from 'lucide-react';
import { api, type AcsAction } from '../../lib/api';
import { timeAgo } from '../../lib/utils';
import { crNotify } from '../../lib/acsCr';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { useHasPerm } from '../../hooks/useHasPerm';
import { Button, Card, Modal, Notice } from '../ui';
import { Rows, StateList, TaskList } from './AcsParts';
import { AcsConfigSection } from './AcsConfigSection';

const ACTIVE = new Set(['queued', 'running']);
const PARAM_SHOWN = 200;
const FACTORY_WORD = 'FACTORY RESET';

/** Panel Native ACS di detail ONU. Tidak tampil sama sekali bila Native ACS belum pernah menerima perangkat. */
export function AcsNativePanel({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canManage = hasPerm('genieacs_manage');
  const [filter, setFilter] = useState('');
  const [factoryOpen, setFactoryOpen] = useState(false);
  const [word, setWord] = useState('');

  const { data } = useQuery({
    queryKey: ['onu-acs', onuId],
    queryFn: () => api.onuAcs(onuId),
    enabled: !!onuId,
    staleTime: 15_000,
    // Selama ada tugas yang menunggu, perbarui status tanpa perlu muat ulang.
    refetchInterval: (q) => (q.state.data?.tasks?.some(x => ACTIVE.has(x.status)) ? 15_000 : false),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ['onu-acs', onuId] });

  const send = useMutation({
    mutationFn: ({ action, confirmWord }: { action: AcsAction; confirmWord?: string }) => api.onuAcsAction(onuId, action, confirmWord),
    onSuccess: (r) => { crNotify(r, t, 'acsn.sentNow', 'acsn.queued'); setFactoryOpen(false); setWord(''); refresh(); },
    onError: (e) => toast.error((e as Error).message),
  });
  const cancel = useMutation({
    mutationFn: (taskId: number) => api.onuAcsCancelTask(onuId, taskId),
    onSuccess: () => { toast.success(t('acsn.cancelled')); refresh(); },
    onError: (e) => toast.error((e as Error).message),
  });
  const link = useMutation({
    mutationFn: (deviceId: number) => linkAcs(deviceId, onuId, t),
    onSuccess: r => { if (r.success) { toast.success(t('acsn.linked')); refresh(); } },
    onError: (e) => toast.error((e as Error).message),
  });
  const unlink = useMutation({
    mutationFn: () => api.acsMapUnlink(onuId),
    onSuccess: () => { toast.success(t('acsn.unlinked')); refresh(); },
    onError: (e) => toast.error((e as Error).message),
  });

  const params = useMemo(() => {
    const all = data?.params ?? [];
    const f = filter.trim().toLowerCase();
    return f ? all.filter(p => p.path.toLowerCase().includes(f) || (!p.secret && p.value.toLowerCase().includes(f))) : all;
  }, [data?.params, filter]);

  if (!data?.enabled) return null;
  const d = data.device;
  const map = d?.map;
  const canSend = canManage && !!d && !map?.stale && data.service_configured;
  const busy = send.isPending;

  return (
    <Card title={t('acsn.title')} icon={<Router size={16} />}>
      {!d ? (
        <div className="space-y-2">
          <p className="text-xs text-tx3">{data.candidates.length ? t('acsn.candidatesHint') : t('acsn.noDevice')}</p>
          {data.candidates.map(c => (
            <div key={c.device_id} className="flex items-center justify-between gap-2 text-xs px-2 py-1.5 rounded bg-glass">
              <div className="min-w-0">
                <div className="font-mono truncate">{c.device_key}</div>
                <div className="text-tx3">{t(`acsn.conf.${c.confidence}`, c.confidence)} · {c.reason}</div>
              </div>
              {canManage && (
                <Button variant="secondary" icon={<Link2 size={14} />} loading={link.isPending} onClick={() => link.mutate(c.device_id)}>
                  {t('acsn.link')}
                </Button>
              )}
            </div>
          ))}
        </div>
      ) : (
        <div className="space-y-3">
          {map?.stale && <Notice tone="warn">{t('acsn.stale')}</Notice>}
          {!data.service_configured && <Notice tone="info">{t('acsn.serviceMissing')}</Notice>}

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <Rows label={t('acsn.device')} rows={[
              [t('acsn.model'), d.model_name || d.product_class || '-'],
              [t('acsn.vendor'), d.manufacturer || '-'],
              [t('acsn.serial'), d.serial_number],
              [t('acsn.software'), d.software_version || '-'],
            ]} />
            <Rows label={t('acsn.status')} rows={[
              [t('acsn.lastInform'), d.last_inform_at ? timeAgo(d.last_inform_at) : '-'],
              [t('acsn.lastBoot'), d.last_boot_at ? timeAgo(d.last_boot_at) : '-'],
              [t('acsn.dataModel'), d.data_model === 'tr181' ? 'TR-181' : d.data_model === 'tr098' ? 'TR-098' : '-'],
              [t('acsn.ip'), d.last_ip || '-'],
              [t('acsn.profile'), d.profile ? `${d.profile.key} v${d.profile.version ?? '?'} · ${t(`acsn.pst.${d.profile.status}`, d.profile.status ?? '')}` : '-'],
            ]} />
            <Rows label={t('acsn.mapping')} rows={[
              [t('acsn.confidence'), map ? t(`acsn.conf.${map.confidence}`, map.confidence) : '-'],
              [t('acsn.reason'), map?.reason || '-'],
              [t('acsn.linkedBy'), map?.linked_by || t('acsn.auto')],
            ]} />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] text-tx3">{t('acsn.source')}</p>
            <Link to={`/dashboard/acs/devices/${d.id}`} className="inline-flex items-center gap-1 text-xs text-accent">
              <ExternalLink size={12} />{t('acsd.openAcs')}
            </Link>
          </div>

          {data.state && data.state.items.length > 0 && (
            <StateList items={data.state.items} oltRx={data.olt?.onu_rx_power ?? null} />
          )}

          {canManage && (
            <div className="flex flex-wrap gap-2 pt-1">
              <Button variant="secondary" icon={<RefreshCw size={14} />} disabled={!canSend || busy} onClick={() => send.mutate({ action: 'refresh' })}>
                {t('acsn.refresh')}
              </Button>
              <Button variant="secondary" icon={<Power size={14} />} disabled={!canSend || busy}
                onClick={() => confirm({ title: t('acsn.rebootTitle'), message: t('acsn.rebootMsg'), confirmLabel: t('acsn.reboot'), variant: 'danger' })
                  .then(ok => ok && send.mutate({ action: 'reboot' }))}>
                {t('acsn.reboot')}
              </Button>
              <Button variant="danger" icon={<RotateCcw size={14} />} disabled={!canSend || busy} onClick={() => setFactoryOpen(true)}>
                {t('acsn.factory')}
              </Button>
              <Button variant="ghost" icon={<Link2Off size={14} />} loading={unlink.isPending}
                onClick={() => confirm({ title: t('acsn.unlinkTitle'), message: t('acsn.unlinkMsg'), confirmLabel: t('acsn.unlink'), variant: 'danger' })
                  .then(ok => ok && unlink.mutate())}>
                {t('acsn.unlink')}
              </Button>
            </div>
          )}
          {canSend && <p className="text-[11px] text-tx3">{t('acsn.deliveryHint')}</p>}

          {data.config && (
            <AcsConfigSection onuId={onuId} config={data.config} canEdit={canSend && hasPerm('configure_onu')} />
          )}

          <TaskList tasks={data.tasks} canCancel={canManage && data.service_configured} onCancel={(id) => cancel.mutate(id)} />

          <details>
            <summary className="text-xs text-tx3 cursor-pointer">{t('acsn.params', { n: data.params.length })}</summary>
            <div className="mt-2 space-y-1.5">
              <input className="input-field" placeholder={t('acsn.paramSearch')} value={filter} onChange={e => setFilter(e.target.value)} />
              {params.length === 0 ? <p className="text-xs text-tx3">{t('acsn.paramNone')}</p> : (
                <div className="max-h-80 overflow-y-auto divide-y divide-line rounded border border-line">
                  {params.slice(0, PARAM_SHOWN).map(p => (
                    <div key={p.path} className="px-2 py-1 text-xs">
                      <div className="font-mono text-tx3 break-all">{p.path}</div>
                      <div className="break-all">{p.secret ? <span className="text-tx3">{t('acsn.secret')}</span> : (p.value || <span className="text-tx3">—</span>)}</div>
                    </div>
                  ))}
                </div>
              )}
              {(params.length > PARAM_SHOWN || data.params_truncated) && <p className="text-[11px] text-tx3">{t('acsn.paramMore', { n: PARAM_SHOWN })}</p>}
            </div>
          </details>

          {data.events.length > 0 && (
            <details>
              <summary className="text-xs text-tx3 cursor-pointer">{t('acsn.events', { n: data.events.length })}</summary>
              <div className="mt-1.5 space-y-0.5">
                {data.events.map((e, i) => (
                  <div key={i} className="flex justify-between gap-2 text-xs px-2 py-1 rounded bg-glass">
                    <span className="font-mono">{e.code}{e.detail ? ` · ${e.detail}` : ''}</span>
                    <span className="text-tx3 shrink-0">{e.at ? timeAgo(e.at) : ''}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
      )}

      <Modal open={factoryOpen} onClose={() => !busy && setFactoryOpen(false)} title={t('acsn.factoryTitle')}
        icon={<TriangleAlert size={18} className="text-danger" />} size="sm"
        footer={<div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={() => setFactoryOpen(false)} disabled={busy}>{t('common.cancel')}</Button>
          <Button variant="danger" loading={busy} disabled={word !== FACTORY_WORD}
            onClick={() => send.mutate({ action: 'factory_reset', confirmWord: word })}>{t('acsn.factory')}</Button>
        </div>}>
        <div className="space-y-3 text-sm">
          <p className="text-tx2">{t('acsn.factoryWarn')}</p>
          <label className="block"><span className="label-sm">{t('acsn.factoryType', { word: FACTORY_WORD })}</span>
            <input className="input-field" value={word} onChange={e => setWord(e.target.value)} autoComplete="off" /></label>
        </div>
      </Modal>
    </Card>
  );
}
