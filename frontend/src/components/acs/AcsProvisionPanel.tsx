import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Eye, Pencil, Plus, Trash2 } from 'lucide-react';
import { Badge, Button, Card, EmptyState, LoadingOverlay, Modal, Notice } from '../ui';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { api, type AcsProvParam, type AcsProvPreview, type AcsProvRule } from '../../lib/api';
import { useHasPerm } from '../../hooks/useHasPerm';

const CONFIRM_WORD = 'AKTIFKAN PROVISIONING';
const ST_VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'neutral'> = {
  ok: 'success', pending: 'info', applied: 'info', dry_run: 'warning', failed: 'danger', blocked: 'neutral',
};
const ST_ORDER = ['dry_run', 'pending', 'failed', 'blocked', 'ok'];

interface VarRow { name: string; value: string; secret: boolean; keep: boolean }
interface Draft { id: number | null; name: string; data_model: string; manufacturers: string; products: string; skip_products: string; vars: VarRow[]; params: AcsProvParam[] }

function toDraft(r: AcsProvRule | null): Draft {
  if (!r) return { id: null, name: '', data_model: '', manufacturers: '', products: '', skip_products: '', vars: [], params: [] };
  return {
    id: r.id, name: r.name, data_model: r.data_model, manufacturers: r.manufacturers, products: r.products, skip_products: r.skip_products,
    vars: Object.entries(r.vars).map(([name, v]) => ({ name, value: v.secret ? '' : v.value, secret: v.secret, keep: v.secret && v.has_value })),
    params: r.params.map(p => ({ ...p })),
  };
}

export function AcsProvisionPanel() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canWrite = hasPerm('genieacs_manage') && hasPerm('configure_onu');
  const rules = useQuery({ queryKey: ['acs-prov-rules'], queryFn: api.acsProvRules });
  const settings = useQuery({ queryKey: ['acs-prov-settings'], queryFn: api.acsProvSettings });
  const [url, setUrl] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [preview, setPreview] = useState<{ rule: AcsProvRule; data: AcsProvPreview } | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ['acs-prov-rules'] });

  const seed = useMutation({ mutationFn: api.acsProvSeed, onSuccess: r => { toast.success(t('acsp.seeded', { n: r.created })); refresh(); }, onError: (e: Error) => toast.error(e.message) });
  const saveUrl = useMutation({ mutationFn: (u: string) => api.acsProvSetUrl(u), onSuccess: () => { toast.success(t('acsp.saved')); setUrl(null); qc.invalidateQueries({ queryKey: ['acs-prov-settings'] }); }, onError: (e: Error) => toast.error(e.message) });

  const toggle = async (r: AcsProvRule, patch: { enabled?: boolean; mode?: 'dry_run' | 'apply' }) => {
    const next = { enabled: patch.enabled ?? r.enabled, mode: patch.mode ?? r.mode };
    const body: Record<string, unknown> = { ...patch };
    if (next.enabled && next.mode === 'apply' && !(r.enabled && r.mode === 'apply')) {
      const ok = await confirm({ title: t('acsp.title'), message: t('acsp.confirmApply'), variant: 'danger' });
      if (!ok) return;
      body.confirm = CONFIRM_WORD;
    }
    try { await api.acsProvSave(r.id, body); refresh(); } catch (e) { toast.error((e as Error).message); }
  };

  const remove = async (r: AcsProvRule) => {
    if (!(await confirm({ title: r.name, message: t('acsp.deleteConfirm'), variant: 'danger' }))) return;
    try { await api.acsProvDelete(r.id); refresh(); } catch (e) { toast.error((e as Error).message); }
  };

  const runPreview = async (r: AcsProvRule) => {
    try { setPreview({ rule: r, data: (await api.acsProvPreview(r.id)).preview }); } catch (e) { toast.error((e as Error).message); }
  };

  const save = useMutation({
    mutationFn: (d: Draft) => {
      const vars: Record<string, { value: string; secret: boolean }> = {};
      d.vars.filter(v => v.name.trim()).forEach(v => { vars[v.name.trim()] = { value: v.value, secret: v.secret }; });
      return api.acsProvSave(d.id, {
        name: d.name, data_model: d.data_model, manufacturers: d.manufacturers, products: d.products, skip_products: d.skip_products,
        vars, params: d.params.filter(p => p.path.trim()),
      });
    },
    onSuccess: () => { toast.success(t('acsp.saved')); setDraft(null); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });

  if (rules.isLoading) return <LoadingOverlay />;
  const list = rules.data?.rules ?? [];

  return (
    <div className="space-y-4">
      <Notice tone="info" title={t('acsp.title')}>{t('acsp.desc')} {t('acsp.vendorNote')}</Notice>
      {!canWrite && <Notice tone="warn">{t('acsp.readonly')}</Notice>}

      <Card>
        <label className="block text-sm font-medium text-tx1 mb-1" htmlFor="acsp-url">{t('acsp.urlLabel')}</label>
        <div className="flex flex-wrap gap-2">
          <input id="acsp-url" className="input flex-1 min-w-[16rem]" disabled={!canWrite} placeholder="http://acs.contoh.id:7547"
            value={url ?? settings.data?.acs_url ?? ''} onChange={e => setUrl(e.target.value)} />
          <Button disabled={!canWrite || url === null} loading={saveUrl.isPending} onClick={() => saveUrl.mutate(url ?? '')}>{t('acsp.urlSave')}</Button>
        </div>
        <p className="text-xs text-tx3 mt-1">{t('acsp.urlHint')}</p>
      </Card>

      <div className="flex flex-wrap gap-2">
        {canWrite && (rules.data?.builtins_missing.length ?? 0) > 0 && (
          <Button variant="secondary" loading={seed.isPending} onClick={() => seed.mutate()}>{t('acsp.seed')}</Button>
        )}
        {canWrite && <Button icon={<Plus size={14} />} onClick={() => setDraft(toDraft(null))}>{t('acsp.new')}</Button>}
      </div>

      {list.length === 0 ? <EmptyState title={t('acsp.empty')} /> : list.map(r => (
        <Card key={r.id}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="font-medium text-tx1">{r.name}</p>
              {r.description && <p className="text-xs text-tx3 mt-0.5">{r.description}</p>}
              <div className="flex flex-wrap gap-1.5 mt-2">
                {ST_ORDER.filter(k => r.counts[k]).map(k => <Badge key={k} variant={ST_VARIANT[k]}>{t(`acsp.st.${k}`)} {r.counts[k]}</Badge>)}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-1.5 text-sm text-tx2">
                <input type="checkbox" checked={r.enabled} disabled={!canWrite} onChange={e => toggle(r, { enabled: e.target.checked })} />
                {t('acsp.enabled')}
              </label>
              <select className="input w-auto" aria-label={t('acsp.mode')} value={r.mode} disabled={!canWrite}
                onChange={e => toggle(r, { mode: e.target.value as 'dry_run' | 'apply' })}>
                <option value="dry_run">{t('acsp.dry_run')}</option>
                <option value="apply">{t('acsp.apply')}</option>
              </select>
              <Button variant="secondary" icon={<Eye size={14} />} onClick={() => runPreview(r)}>{t('acsp.preview')}</Button>
              {canWrite && <Button variant="secondary" icon={<Pencil size={14} />} onClick={() => setDraft(toDraft(r))}>{t('acsp.edit')}</Button>}
              {canWrite && <Button variant="danger" aria-label={t('acsp.delete')} icon={<Trash2 size={14} />} onClick={() => remove(r)} />}
            </div>
          </div>
        </Card>
      ))}

      <Modal open={!!preview} onClose={() => setPreview(null)} title={preview ? `${t('acsp.pv.title')} — ${preview.rule.name}` : ''} size="lg">
        {preview && (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap gap-2">
              <Badge variant="neutral">{t('acsp.pv.devices')} {preview.data.devices}</Badge>
              <Badge variant="warning">{t('acsp.pv.change')} {preview.data.would_change}</Badge>
              <Badge variant="success">{t('acsp.pv.ok')} {preview.data.ok}</Badge>
              <Badge variant="neutral">{t('acsp.pv.blocked')} {preview.data.blocked}</Badge>
              <Badge variant="danger">{t('acsp.pv.failed')} {preview.data.failed}</Badge>
            </div>
            {preview.data.sample.length === 0 ? <p className="text-tx3">{t('acsp.pv.none')}</p> : preview.data.sample.map(s => (
              <div key={s.device_id} className="rounded-lg border border-line p-2">
                <p className="font-medium text-tx1">{s.serial} <span className="text-tx3 font-normal">{s.model}</span></p>
                <ul className="mt-1 space-y-0.5 text-xs font-mono text-tx2 break-all">
                  {s.changes.map(c => <li key={c.path}>{c.path.replace(/^(InternetGatewayDevice|Device)\./, '')} → {c.secret ? '***' : c.value}</li>)}
                </ul>
              </div>
            ))}
          </div>
        )}
      </Modal>

      <Modal open={!!draft} onClose={() => setDraft(null)} size="2xl" title={draft?.id ? t('acsp.edit') : t('acsp.new')}
        footer={draft && (<>
          <Button variant="secondary" onClick={() => setDraft(null)}>{t('acsp.f.cancel')}</Button>
          <Button loading={save.isPending} onClick={() => save.mutate(draft)}>{t('acsp.f.save')}</Button>
        </>)}>
        {draft && <RuleForm d={draft} set={setDraft} />}
      </Modal>
    </div>
  );
}

function RuleForm({ d, set }: { d: Draft; set: (d: Draft) => void }) {
  const { t } = useTranslation();
  const up = (patch: Partial<Draft>) => set({ ...d, ...patch });
  const field = (label: string, key: 'name' | 'manufacturers' | 'products' | 'skip_products') => (
    <label className="block text-sm">
      <span className="text-tx2">{label}</span>
      <input className="input mt-1 w-full" value={d[key]} onChange={e => up({ [key]: e.target.value })} />
    </label>
  );
  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {field(t('acsp.f.name'), 'name')}
        <label className="block text-sm">
          <span className="text-tx2">{t('acsp.f.model')}</span>
          <select className="input mt-1 w-full" value={d.data_model} onChange={e => up({ data_model: e.target.value })}>
            <option value="">{t('acsp.f.any')}</option><option value="tr098">TR-098</option><option value="tr181">TR-181</option>
          </select>
        </label>
        {field(t('acsp.f.mfr'), 'manufacturers')}
        {field(t('acsp.f.prod'), 'products')}
        {field(t('acsp.f.skip'), 'skip_products')}
      </div>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] items-start">
      <section>
        <h4 className="text-sm font-medium text-tx1 mb-2">{t('acsp.f.vars')}</h4>
        <div className="space-y-2">
          {d.vars.map((v, i) => (
            <div key={i} className="grid gap-2 grid-cols-1 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto_auto] sm:items-center rounded-lg border border-line p-2 sm:border-0 sm:p-0">
              <input className="input" aria-label={t('acsp.f.varName')} placeholder={t('acsp.f.varName')} value={v.name}
                onChange={e => up({ vars: d.vars.map((x, j) => j === i ? { ...x, name: e.target.value } : x) })} />
              <input className="input" aria-label={t('acsp.f.varValue')} type={v.secret ? 'password' : 'text'} autoComplete="new-password"
                placeholder={v.keep ? t('acsp.f.varKeep') : t('acsp.f.varValue')} value={v.value}
                onChange={e => up({ vars: d.vars.map((x, j) => j === i ? { ...x, value: e.target.value } : x) })} />
              <div className="flex items-center justify-between gap-2 sm:contents">
              <label className="flex items-center gap-1 text-xs text-tx2">
                <input type="checkbox" checked={v.secret} onChange={e => up({ vars: d.vars.map((x, j) => j === i ? { ...x, secret: e.target.checked } : x) })} />
                {t('acsp.f.varSecret')}
              </label>
              <Button variant="danger" aria-label={t('acsp.delete')} icon={<Trash2 size={14} />} onClick={() => up({ vars: d.vars.filter((_, j) => j !== i) })} />
              </div>
            </div>
          ))}
          <Button variant="secondary" icon={<Plus size={14} />} onClick={() => up({ vars: [...d.vars, { name: '', value: '', secret: false, keep: false }] })}>{t('acsp.f.addVar')}</Button>
        </div>
      </section>

      <section>
        <h4 className="text-sm font-medium text-tx1 mb-2">{t('acsp.f.params')} ({d.params.length})</h4>
        <div className="space-y-2">
          {d.params.map((p, i) => (
            <div key={i} className="grid gap-2 grid-cols-1 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_auto_auto] sm:items-center rounded-lg border border-line p-2 sm:border-0 sm:p-0">
              <input className="input font-mono text-xs w-full break-all" aria-label={t('acsp.f.path')} placeholder={t('acsp.f.path')} value={p.path}
                onChange={e => up({ params: d.params.map((x, j) => j === i ? { ...x, path: e.target.value } : x) })} />
              <input className="input font-mono text-xs w-full" aria-label={t('acsp.f.value')} placeholder={t('acsp.f.value')} value={p.value}
                onChange={e => up({ params: d.params.map((x, j) => j === i ? { ...x, value: e.target.value } : x) })} />
              <div className="flex items-center justify-between gap-2 sm:contents">
              <label className="flex items-center gap-1 text-xs text-tx2">
                <input type="checkbox" checked={p.secret} onChange={e => up({ params: d.params.map((x, j) => j === i ? { ...x, secret: e.target.checked } : x) })} />
                {t('acsp.f.secretParam')}
              </label>
              <Button variant="danger" aria-label={t('acsp.delete')} icon={<Trash2 size={14} />} onClick={() => up({ params: d.params.filter((_, j) => j !== i) })} />
              </div>
            </div>
          ))}
          <Button variant="secondary" icon={<Plus size={14} />}
            onClick={() => up({ params: [...d.params, { path: '{root}.', value: '', type: 'string', secret: false, optional: true }] })}>{t('acsp.f.addParam')}</Button>
        </div>
      </section>
      </div>
    </div>
  );
}
