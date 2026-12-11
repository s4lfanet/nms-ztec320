import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Lock, Pencil, TriangleAlert } from 'lucide-react';
import { api, ApiError, type AcsConfigView } from '../../lib/api';
import { timeAgo } from '../../lib/utils';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { Badge, Button, Modal, Notice } from '../ui';

const STATUS_VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'neutral'> = {
  pending: 'info', verified: 'success', applied: 'success', mismatch: 'danger', failed: 'danger',
  unknown: 'warning', expired: 'neutral', cancelled: 'neutral',
};
const PPPOE_WORD = 'UBAH PPPOE';

type Editing = { kind: 'wifi'; key: string; ssid: string; band: string | null; canPw: boolean } | { kind: 'wan'; username: string };

/** Ubah WiFi/PPPoE lewat Native ACS. Perubahan dikirim saat Inform berikutnya lalu dibaca ulang. */
export function AcsConfigSection({ onuId, config, canEdit }: { onuId: number; config: AcsConfigView; canEdit: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [edit, setEdit] = useState<Editing | null>(null);
  const [ssid, setSsid] = useState('');
  const [user, setUser] = useState('');
  const [pw, setPw] = useState('');
  const [word, setWord] = useState('');

  const send = useMutation({
    mutationFn: async (body: Record<string, unknown>) => {
      try {
        return await api.onuAcsConfig(onuId, body);
      } catch (e) {
        // Domain terakhir diubah lewat OMCI: minta konfirmasi lalu kirim ulang.
        if (e instanceof ApiError && e.status === 409 && e.data?.error_code === 'owner_conflict') {
          const ok = await confirm({ title: t('acsn.ownerTitle'), message: e.message, confirmLabel: t('acsn.ownerContinue'), variant: 'warning' });
          if (ok) return api.onuAcsConfig(onuId, { ...body, override_owner: true });
          return null;
        }
        throw e;
      }
    },
    onSuccess: (r) => {
      if (!r) return;
      if (r.delivery === 'connection_request') toast.success(t('acsn.cfgSentNow')); else toast.info(t('acsn.cfgQueued'));
      setEdit(null);
      qc.invalidateQueries({ queryKey: ['onu-acs', onuId] });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const open = (e: Editing) => {
    setEdit(e); setPw(''); setWord('');
    if (e.kind === 'wifi') setSsid(e.ssid); else setUser(e.username);
  };
  const submit = () => {
    if (!edit) return;
    if (edit.kind === 'wifi') send.mutate({ domain: 'wifi', key: edit.key, ssid: ssid !== edit.ssid ? ssid : undefined, password: pw || undefined });
    else send.mutate({ domain: 'wan', username: user !== edit.username ? user : undefined, password: pw || undefined, confirm: word });
  };
  const owner = (d: string) => config.owners[d] ? t(`acsn.via.${config.owners[d].method}`) : null;
  const locked = !!config.lock;
  const noChange = edit?.kind === 'wifi' ? ssid === edit.ssid && !pw : edit?.kind === 'wan' ? user === edit.username && !pw : true;

  return (
    <div className="space-y-1.5">
      <div className="text-[11px] font-bold text-tx3">{t('acsn.cfgTitle')}</div>
      {config.lock && (
        <Notice tone="info">
          <span className="inline-flex items-center gap-1"><Lock size={12} />{t('acsn.locked', { how: t(`acsn.method.${config.lock.method}`), op: config.lock.operation })}</span>
        </Notice>
      )}
      {config.wlans.length === 0 && !config.pppoe && <p className="text-xs text-tx3">{t('acsn.cfgEmpty')}</p>}
      {config.wlans.map(w => (
        <div key={w.key} className="flex items-center justify-between gap-2 text-xs px-2 py-1.5 rounded bg-glass">
          <div className="min-w-0">
            <div className="font-medium truncate">{w.ssid || '—'}</div>
            <div className="text-tx3">{w.band || t('acsn.bandUnknown')}{owner('wifi') ? ` · ${owner('wifi')}` : ''}</div>
          </div>
          {canEdit && <Button variant="ghost" icon={<Pencil size={13} />} disabled={locked} onClick={() => open({ kind: 'wifi', key: w.key, ssid: w.ssid, band: w.band, canPw: w.can_set_password })}>{t('acsn.edit')}</Button>}
        </div>
      ))}
      {config.pppoe && (
        <div className="flex items-center justify-between gap-2 text-xs px-2 py-1.5 rounded bg-glass">
          <div className="min-w-0">
            <div className="font-medium truncate">{config.pppoe.username || '—'}</div>
            <div className="text-tx3">{t('acsn.pppoe')}{owner('wan') ? ` · ${owner('wan')}` : ''}</div>
          </div>
          {canEdit && <Button variant="ghost" icon={<Pencil size={13} />} disabled={locked} onClick={() => open({ kind: 'wan', username: config.pppoe!.username })}>{t('acsn.edit')}</Button>}
        </div>
      )}
      {config.changes.length > 0 && (
        <div className="space-y-1 pt-1">
          {config.changes.slice(0, 5).map(c => (
            <div key={c.id} className="text-xs px-2 py-1 rounded bg-glass">
              <div className="flex items-center gap-1.5 flex-wrap">
                <span>{t(`acsn.cfgDomain.${c.domain}`, c.domain)}</span>
                <Badge variant={STATUS_VARIANT[c.status] ?? 'neutral'}>{t(`acsn.cst.${c.status}`, c.status)}</Badge>
                <span className="text-tx3">{c.created_by || '-'} · {c.created_at ? timeAgo(c.created_at) : ''}</span>
              </div>
              {c.detail && <div className="text-tx3">{c.detail}</div>}
            </div>
          ))}
        </div>
      )}

      <Modal open={!!edit} onClose={() => !send.isPending && setEdit(null)} size="sm"
        title={edit?.kind === 'wan' ? t('acsn.editPppoe') : t('acsn.editWifi')}
        icon={edit?.kind === 'wan' ? <TriangleAlert size={18} className="text-warning" /> : undefined}
        footer={<div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={() => setEdit(null)} disabled={send.isPending}>{t('common.cancel')}</Button>
          <Button loading={send.isPending} disabled={noChange || (edit?.kind === 'wan' && word !== PPPOE_WORD)} onClick={submit}>{t('acsn.send')}</Button>
        </div>}>
        {edit?.kind === 'wifi' && (
          <div className="space-y-3 text-sm">
            <label className="block"><span className="label-sm">SSID {edit.band ? `(${edit.band})` : ''}</span>
              <input className="input-field" value={ssid} maxLength={32} onChange={e => setSsid(e.target.value)} /></label>
            {edit.canPw ? (
              <label className="block"><span className="label-sm">{t('acsn.newPassword')}</span>
                <input className="input-field" type="password" autoComplete="new-password" value={pw} maxLength={63} onChange={e => setPw(e.target.value)} placeholder={t('acsn.pwKeep')} /></label>
            ) : <p className="text-xs text-tx3">{t('acsn.pwUnknownPath')}</p>}
            <p className="text-xs text-tx3">{t('acsn.cfgHint')}</p>
          </div>
        )}
        {edit?.kind === 'wan' && (
          <div className="space-y-3 text-sm">
            <p className="text-tx2">{t('acsn.pppoeWarn')}</p>
            <label className="block"><span className="label-sm">{t('acsn.pppoeUser')}</span>
              <input className="input-field" value={user} maxLength={64} onChange={e => setUser(e.target.value)} autoComplete="off" /></label>
            <label className="block"><span className="label-sm">{t('acsn.newPassword')}</span>
              <input className="input-field" type="password" autoComplete="new-password" value={pw} maxLength={64} onChange={e => setPw(e.target.value)} placeholder={t('acsn.pwKeep')} /></label>
            <label className="block"><span className="label-sm">{t('acsn.factoryType', { word: PPPOE_WORD })}</span>
              <input className="input-field" value={word} onChange={e => setWord(e.target.value)} autoComplete="off" /></label>
          </div>
        )}
      </Modal>
    </div>
  );
}
