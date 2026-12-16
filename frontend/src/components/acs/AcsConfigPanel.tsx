import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Plus, Save, Trash2, Wifi } from 'lucide-react';
import { Badge, Button, Card, EmptyState, ErrorState, LoadingOverlay, Modal, Notice } from '../ui';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { api, type AcsConfigField, type AcsConfigSection, type AcsHost } from '../../lib/api';

const ORDER = ['wifi', 'wan', 'wanlink', 'admin', 'lan', 'mgmt'];
const DEL_WORD = 'HAPUS OBJEK';

/** Nama pendek instans: dua segmen terakhir tabel, mis. "WLANConfiguration.1". */
function instanceLabel(base: string) {
  const parts = base.replace(/\.$/, '').split('.');
  return parts.slice(-2).join('.');
}

/** Objek koneksi WAN (…WANPPPConnection.n.) -> tabel induknya (…WANPPPConnection.). */
function wanTable(base: string) {
  return base.replace(/\d+\.$/, '');
}

function FieldInput({ f, value, onChange, disabled }: { f: AcsConfigField; value: string | undefined; onChange: (v: string) => void; disabled: boolean }) {
  const { t } = useTranslation();
  if (f.kind === 'bool') {
    const cur = value ?? f.value;
    return (
      <select className="input-field" value={cur === 'true' || cur === '1' ? 'true' : 'false'} disabled={disabled} onChange={e => onChange(e.target.value)}>
        <option value="true">{t('acsc.on')}</option>
        <option value="false">{t('acsc.off')}</option>
      </select>
    );
  }
  return (
    <input className="input-field" type={f.secret ? 'password' : f.kind === 'number' ? 'number' : 'text'} disabled={disabled} autoComplete="off"
      value={value ?? (f.secret ? '' : f.value)} placeholder={f.secret ? t('acsc.secretHint') : ''} onChange={e => onChange(e.target.value)} />
  );
}

function SectionCard({ sec, canEdit, busy, onSave, onAdd, onDelete }: {
  sec: AcsConfigSection; canEdit: boolean; busy: boolean;
  onSave: (sets: { name: string; value: string }[]) => void; onAdd?: (obj: string) => void; onDelete?: (obj: string) => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<Record<string, string>>({});
  const changed = useMemo(() => sec.fields.filter(f => f.editable && draft[f.name] !== undefined
    && (f.secret ? draft[f.name] !== '' : draft[f.name] !== f.value)), [sec.fields, draft]);
  const ssid = sec.section === 'wifi' ? sec.fields.find(f => f.label === 'SSID')?.value : '';
  const isWan = sec.section === 'wan';
  return (
    <Card title={`${t(`acsc.sec.${sec.section}`)} · ${instanceLabel(sec.base)}${ssid ? ` · ${ssid}` : ''}`}>
      <div className="space-y-2">
        {sec.fields.map(f => (
          <div key={f.name} className="grid grid-cols-1 sm:grid-cols-[minmax(0,12rem)_1fr] gap-x-3 gap-y-1 items-center text-xs">
            <span className="text-tx3 truncate" title={f.name}>{t(`acsc.f.${f.label}`, { defaultValue: f.label })}</span>
            {f.editable && canEdit
              ? <FieldInput f={f} value={draft[f.name]} disabled={busy} onChange={v => setDraft(d => ({ ...d, [f.name]: v }))} />
              : <span className="font-mono truncate">{f.secret ? '••••••' : f.value || '—'}</span>}
          </div>
        ))}
        {canEdit && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button variant="primary" icon={<Save size={14} />} loading={busy} disabled={changed.length === 0}
              onClick={() => onSave(changed.map(f => ({ name: f.name, value: draft[f.name] })))}>
              {t('acsc.save')}{changed.length ? ` (${changed.length})` : ''}
            </Button>
            {changed.length > 0 && <Button variant="ghost" onClick={() => setDraft({})}>{t('acsc.reset')}</Button>}
            {isWan && onAdd && <Button variant="ghost" icon={<Plus size={13} />} disabled={busy} onClick={() => onAdd(wanTable(sec.base))}>{t('acsc.addWan')}</Button>}
            {isWan && onDelete && <Button variant="ghost" icon={<Trash2 size={13} />} disabled={busy} onClick={() => onDelete(sec.base)}>{t('acsc.delWan')}</Button>}
          </div>
        )}
      </div>
    </Card>
  );
}

function useConfig(deviceId: number) {
  return useQuery({ queryKey: ['acs-config', deviceId], queryFn: () => api.acsDeviceConfig(deviceId), refetchInterval: 20_000 });
}

/** Tab Konfigurasi: WiFi, WAN/VLAN/PPPoE, admin web, LAN, manajemen. Semua lewat antrean tugas ACS. */
export function AcsConfigPanel({ deviceId, canManage, serviceReady }: { deviceId: number; canManage: boolean; serviceReady: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { data, isLoading, error } = useConfig(deviceId);
  const [del, setDel] = useState<string | null>(null);
  const [word, setWord] = useState('');
  const canEdit = canManage && serviceReady && !!data?.can_edit;
  const done = (r: { delivery: string }) => {
    toast[r.delivery === 'connection_request' ? 'success' : 'info'](t(r.delivery === 'connection_request' ? 'acsn.sentNow' : 'acsn.queued'));
    qc.invalidateQueries({ queryKey: ['acs-device', deviceId] });
    qc.invalidateQueries({ queryKey: ['acs-config', deviceId] });
  };
  const apply = useMutation({
    mutationFn: (b: Parameters<typeof api.acsDeviceConfigApply>[1]) => api.acsDeviceConfigApply(deviceId, b),
    onSuccess: r => { done(r); setDel(null); setWord(''); },
    onError: e => toast.error((e as Error).message),
  });
  if (isLoading) return <LoadingOverlay />;
  if (error || !data) return <ErrorState message={(error as Error)?.message} />;
  const secs = [...data.sections].sort((a, b) => ORDER.indexOf(a.section) - ORDER.indexOf(b.section));
  if (secs.length === 0) return <EmptyState icon={Wifi} title={t('acsc.empty')} description={t('acsc.emptyDesc')} />;
  return (
    <div className="space-y-3">
      <Notice tone="info">{t('acsc.hint')}</Notice>
      {!canEdit && <Notice tone="warn">{t('acsc.readonly')}</Notice>}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        {secs.map(sec => (
          <SectionCard key={sec.base} sec={sec} canEdit={canEdit} busy={apply.isPending}
            onSave={sets => confirm({ title: t('acsc.confirmTitle'), message: t('acsc.confirmMsg', { n: sets.length, names: sets.map(s => s.name.split('.').pop()).join(', ') }), confirmLabel: t('acsc.save') })
              .then(ok => ok && apply.mutate({ set: sets }))}
            onAdd={obj => confirm({ title: t('acsc.addTitle'), message: t('acsc.addMsg'), confirmLabel: t('acsc.addWan') }).then(ok => ok && apply.mutate({ add: [obj] }))}
            onDelete={obj => { setDel(obj); setWord(''); }} />
        ))}
      </div>
      <Modal open={!!del} onClose={() => !apply.isPending && setDel(null)} size="sm" title={t('acsc.delTitle')}
        footer={<div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={() => setDel(null)} disabled={apply.isPending}>{t('common.cancel')}</Button>
          <Button variant="danger" loading={apply.isPending} disabled={word !== DEL_WORD} onClick={() => apply.mutate({ delete: [del!], confirm_delete: DEL_WORD })}>{t('acsc.delWan')}</Button>
        </div>}>
        <div className="space-y-3 text-sm">
          <p className="text-tx2">{t('acsc.delWarn', { obj: del ?? '' })}</p>
          <label className="block"><span className="label-sm">{t('acsn.factoryType', { word: DEL_WORD })}</span>
            <input className="input-field" value={word} onChange={e => setWord(e.target.value)} autoComplete="off" /></label>
        </div>
      </Modal>
    </div>
  );
}

/** Tab Host LAN: perangkat yang terhubung ke modem (baca saja). */
export function AcsHostsPanel({ deviceId }: { deviceId: number }) {
  const { t } = useTranslation();
  const { data, isLoading, error } = useConfig(deviceId);
  if (isLoading) return <LoadingOverlay />;
  if (error || !data) return <ErrorState message={(error as Error)?.message} />;
  const hosts: AcsHost[] = data.hosts;
  if (hosts.length === 0) return <p className="text-xs text-tx3">{t('acsc.noHosts')}</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead><tr className="text-left text-tx3">
          <th className="py-1.5 pr-3 w-10">#</th><th className="pr-3">{t('acsc.host.name')}</th><th className="pr-3">IP</th><th className="pr-3">MAC</th>
          <th className="pr-3">{t('acsc.host.iface')}</th><th className="pr-3">{t('acsc.host.source')}</th><th>{t('acsc.host.state')}</th>
        </tr></thead>
        <tbody>
          {hosts.map((h, i) => (
            <tr key={h.id} className="border-t border-line">
              <td className="py-1.5 pr-3 text-tx3">{i + 1}</td>
              <td className="pr-3">{h.name || '—'}</td>
              <td className="pr-3 font-mono">{h.ip || '—'}</td>
              <td className="pr-3 font-mono">{h.mac || '—'}</td>
              <td className="pr-3">{h.iface || '—'}</td>
              <td className="pr-3">{h.source || '—'}</td>
              <td><Badge variant={h.active ? 'success' : 'neutral'}>{h.active ? t('acsc.host.active') : t('acsc.host.idle')}</Badge></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
