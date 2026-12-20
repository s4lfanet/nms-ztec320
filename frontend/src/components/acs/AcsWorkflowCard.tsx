import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Badge, Button, Card, Notice } from '../ui';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { api, type AcsWorkflow } from '../../lib/api';

const CONFIRM_WORD = 'JALANKAN WORKFLOW';
const VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'neutral'> = { running: 'info', done: 'success', failed: 'danger', cancelled: 'neutral' };

/** Alur pembuatan objek per modem (padanan provision nokia_pppoe / ACL FiberHome / aturan web ZTE). Aman: hanya atas aksi operator. */
export function AcsWorkflowCard({ deviceId, manufacturer, canWrite }: { deviceId: number; manufacturer: string; canWrite: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const m = (manufacturer || '').toUpperCase();
  const nokia = m === 'ALCL';
  const fh = m.includes('FIBERHOME');
  const zte = m === 'ZTE';
  const [vlan, setVlan] = useState('');
  const [user, setUser] = useState('');
  const [pw, setPw] = useState('');
  const q = useQuery({
    queryKey: ['acs-workflows', deviceId], queryFn: () => api.acsWorkflows(deviceId), staleTime: 0,
    refetchInterval: res => (res.state.data?.workflows.some(w => w.status === 'running') ? 5000 : false),
  });
  const run = useMutation({
    mutationFn: (b: { kind: string; args?: Record<string, unknown> }) => api.acsWorkflowRun(deviceId, { ...b, confirm: CONFIRM_WORD }),
    onSuccess: () => { toast.success(t('acsw.started')); setPw(''); qc.invalidateQueries({ queryKey: ['acs-workflows', deviceId] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const cancel = useMutation({
    mutationFn: (id: number) => api.acsWorkflowCancel(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['acs-workflows', deviceId] }),
    onError: (e: Error) => toast.error(e.message),
  });
  const start = async (kind: string, args?: Record<string, unknown>) => {
    if (await confirm({ title: t(`acsw.k.${kind}`), message: t('acsw.confirm'), variant: 'danger' })) run.mutate({ kind, args });
  };
  const list: AcsWorkflow[] = q.data?.workflows ?? [];
  if (!nokia && !fh && !zte && list.length === 0) return null;
  return (
    <Card>
      <div className="space-y-3 text-xs">
        <strong className="text-sm">{t('acsw.title')}</strong>
        <Notice tone="info">{t('acsw.hint')}</Notice>
        {canWrite && nokia && (
          <div className="grid grid-cols-2 gap-2">
            <input className="input-field" inputMode="numeric" placeholder={t('acsw.vlan')} value={vlan} onChange={e => setVlan(e.target.value)} aria-label={t('acsw.vlan')} />
            <input className="input-field" placeholder={t('acsw.user')} value={user} onChange={e => setUser(e.target.value)} aria-label={t('acsw.user')} autoComplete="off" />
            <input className="input-field" type="password" placeholder={t('acsw.pass')} value={pw} onChange={e => setPw(e.target.value)} aria-label={t('acsw.pass')} autoComplete="new-password" />
            <Button loading={run.isPending} disabled={!vlan || !user}
              onClick={() => start('nokia_pppoe', { vlan: Number(vlan), username: user, password: pw || undefined })}>{t('acsw.k.nokia_pppoe')}</Button>
          </div>
        )}
        {canWrite && fh && <Button variant="secondary" loading={run.isPending} onClick={() => start('fh_acl_rules')}>{t('acsw.k.fh_acl_rules')}</Button>}
        {canWrite && zte && <Button variant="secondary" loading={run.isPending} onClick={() => start('zte_http_wan')}>{t('acsw.k.zte_http_wan')}</Button>}
        {list.map(w => (
          <div key={w.id} className="flex flex-wrap items-center gap-2 rounded border border-line p-2">
            <Badge variant={VARIANT[w.status] ?? 'neutral'}>{t(`acsw.s.${w.status}`)}</Badge>
            <span>{t(`acsw.k.${w.kind}`)}</span>
            <span className="text-tx3 flex-1 min-w-[8rem]">{w.note ?? ''} · {t('acsw.steps', { n: w.steps })}</span>
            {canWrite && w.status === 'running' && <Button variant="secondary" onClick={() => cancel.mutate(w.id)}>{t('common.cancel')}</Button>}
          </div>
        ))}
      </div>
    </Card>
  );
}
