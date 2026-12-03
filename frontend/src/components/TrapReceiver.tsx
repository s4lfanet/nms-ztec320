import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RadioTower } from 'lucide-react';
import { Badge, Button, Card } from './ui';
import { toast } from './Toast';
import { api } from '../lib/api';

/** Penerima SNMP trap dari OLT: aktif/nonaktif, sumber yang diizinkan, dan log trap terakhir. */
export function TrapReceiver() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['trap-status'], queryFn: api.trapStatus, refetchInterval: 15_000 });
  const [form, setForm] = useState<Record<string, string>>({});
  const [community, setCommunity] = useState('');
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (data?.settings && !dirty) {
      setForm(Object.fromEntries(Object.entries(data.settings)
        .filter(([k]) => k !== 'has_community').map(([k, v]) => [k, String(v)])));
    }
  }, [data, dirty]);

  const save = useMutation({
    mutationFn: (override?: Record<string, number>) => {
      const body: Record<string, string | number> = {
        trap_port: Number(form.trap_port), trap_resync_seconds: Number(form.trap_resync_seconds),
        trap_rate_limit: Number(form.trap_rate_limit), trap_keep_days: Number(form.trap_keep_days),
        trap_allowed_sources: form.trap_allowed_sources ?? '', ...override,
      };
      if (community) body.trap_community = community;
      return api.trapSettings(body);
    },
    onSuccess: () => { toast.success(t('trapRx.saved')); setDirty(false); setCommunity(''); qc.invalidateQueries({ queryKey: ['trap-status'] }); },
    onError: (e) => toast.error((e as Error).message),
  });
  if (!data?.success) return null;
  const { status: st, settings: s, log } = data;
  const enabled = s.trap_enabled === 1;
  const listening = st.bound != null;
  const field = (k: string, label: string, type = 'number') => (
    <label key={k} className="block min-w-0">
      <span className="label-sm">{label}</span>
      <input className="input-field" type={type} inputMode={type === 'number' ? 'numeric' : undefined} value={form[k] ?? ''}
        onChange={e => { setDirty(true); setForm(f => ({ ...f, [k]: e.target.value })); }} />
    </label>
  );
  return (
    <Card title={t('trapRx.title')} icon={<RadioTower size={16} />}
      action={<Badge variant={st.error ? 'danger' : listening ? 'success' : 'neutral'}>
        {st.error ? t('trapRx.error') : listening ? `${t('trapRx.listening')} udp/${st.bound}` : t('trapRx.off')}</Badge>}>
      <p className="text-xs text-tx3 mb-2">{t('trapRx.hint')}</p>
      <p className="text-xs text-tx3 mb-3">{t('trapRx.limit')}</p>
      {st.error && <p className="text-xs text-danger mb-3 break-all">{st.error}</p>}

      <div className="flex items-center justify-between gap-3 text-sm mb-3">
        <span className="text-tx2">{t('trapRx.enable')}</span>
        <button type="button" role="switch" aria-checked={enabled} aria-label={t('trapRx.enable')} disabled={save.isPending}
          onClick={() => save.mutate({ trap_enabled: enabled ? 0 : 1 })}
          className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${enabled ? 'bg-accent' : 'bg-brd'}`}>
          <span className={`inline-block h-5 w-5 rounded-full bg-white shadow transition-transform ${enabled ? 'translate-x-5' : 'translate-x-0.5'}`} />
        </button>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-3">
        {field('trap_port', t('trapRx.port'))}{field('trap_resync_seconds', t('trapRx.resync'))}
        {field('trap_rate_limit', t('trapRx.rate'))}{field('trap_keep_days', t('trapRx.keep'))}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mb-3">
        {field('trap_allowed_sources', t('trapRx.sources'), 'text')}
        <label className="block min-w-0">
          <span className="label-sm">{t('trapRx.community')}</span>
          <input className="input-field" type="password" autoComplete="new-password" value={community}
            placeholder={s.has_community ? t('trapRx.communitySet') : t('trapRx.communityNone')}
            onChange={e => { setDirty(true); setCommunity(e.target.value); }} />
        </label>
      </div>
      <p className="text-xs text-tx3 mb-3">{t('trapRx.sourcesHint')}</p>
      {dirty && <div className="flex justify-end mb-3"><Button variant="primary" onClick={() => save.mutate(undefined)} loading={save.isPending}>{t('trapRx.save')}</Button></div>}

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-tx3 mb-3">
        <span>{t('trapRx.received')}: <strong className="text-tx1">{st.received}</strong></span>
        <span>{t('trapRx.stored')}: <strong className="text-tx1">{st.stored}</strong></span>
        <span>{t('trapRx.resyncs')}: <strong className="text-tx1">{st.resyncs}</strong></span>
        <span title={t('trapRx.duplicatesHint')}>{t('trapRx.duplicates')}: <strong className="text-tx1">{st.duplicates ?? 0}</strong></span>
        <span>{t('trapRx.dropped')}: <strong className="text-tx1">{st.dropped_unknown + st.dropped_rate + st.dropped_invalid + st.dropped_community}</strong></span>
      </div>
      {st.unknown_sources.length > 0 && (
        <p className="text-xs text-warning mb-3">{t('trapRx.unknown')}: <span className="font-mono">{st.unknown_sources.join(', ')}</span></p>
      )}

      {log.length === 0 ? <p className="text-xs text-tx3">{t('trapRx.empty')}</p> : (
        <div className="divide-y divide-brd">
          {log.slice(0, 15).map(r => (
            <div key={r.id} className="py-2 text-xs min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium text-tx1 min-w-0 truncate">{r.olt || r.source_ip} · {r.label || r.event}</span>
                <span className="flex items-center gap-2 shrink-0 text-tx3">
                  {r.resync && <Badge variant="info">{t('trapRx.syncTriggered')}</Badge>}
                  {r.at ? new Date(r.at).toLocaleString() : ''}
                </span>
              </div>
              <div className="font-mono text-[11px] text-tx3 break-all">{r.trap_oid}{r.varbinds.length ? ` · ${r.varbinds.slice(0, 2).map(v => `${v[0]}=${v[1]}`).join(' ')}` : ''}</div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
