import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Eye, Pencil, Plus, Trash2 } from 'lucide-react';
import { Badge, Button, Card, EmptyState, LoadingOverlay, Modal, Notice } from '../ui';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { api, type AcsPreset, type AcsPresetAction } from '../../lib/api';
import { useHasPerm } from '../../hooks/useHasPerm';

const CONFIRM_WORD = 'AKTIFKAN PRESET';
type Draft = Omit<AcsPreset, 'id' | 'enabled' | 'mode' | 'matched' | 'executed' | 'last_run_at' | 'updated_at' | 'updated_by'> & { id: number | null };
const EMPTY: Draft = { id: null, name: '', events: '', require_tag: '', data_model: '', manufacturers: '', products: '', skip_products: '', actions: [{ type: 'add_tag', tag: '' }] };

/** Preset Native ACS: kondisi (event Inform + filter modem) → aksi aman. Mulai dry-run; tidak pernah menulis parameter modem. */
export function AcsPresetPanel() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canWrite = hasPerm('genieacs_manage') && hasPerm('configure_onu');
  const q = useQuery({ queryKey: ['acs-presets'], queryFn: api.acsPresets });
  const rules = useQuery({ queryKey: ['acs-prov-rules'], queryFn: api.acsProvRules, enabled: canWrite });
  const [draft, setDraft] = useState<Draft | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ['acs-presets'] });
  const seed = useMutation({
    mutationFn: api.acsPresetSeed,
    onSuccess: r => { toast.success(t('acsr.seeded', { n: r.created })); refresh(); qc.invalidateQueries({ queryKey: ['acs-prov-rules'] }); },
    onError: (e: Error) => toast.error(e.message),
  });

  const save = useMutation({
    mutationFn: (d: Draft) => { const { id, ...body } = d; return api.acsPresetSave(id, body); },
    onSuccess: () => { toast.success(t('acsr.saved')); setDraft(null); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });

  const toggle = async (p: AcsPreset, patch: { enabled?: boolean; mode?: 'dry_run' | 'apply' }) => {
    const next = { enabled: patch.enabled ?? p.enabled, mode: patch.mode ?? p.mode };
    const body: Record<string, unknown> = { ...patch };
    if (next.enabled && next.mode === 'apply' && !(p.enabled && p.mode === 'apply')) {
      if (!(await confirm({ title: p.name, message: t('acsr.confirmApply'), variant: 'danger' }))) return;
      body.confirm = CONFIRM_WORD;
    }
    try { await api.acsPresetSave(p.id, body); refresh(); } catch (e) { toast.error((e as Error).message); }
  };
  const remove = async (p: AcsPreset) => {
    if (!(await confirm({ title: p.name, message: t('acsr.deleteConfirm'), variant: 'danger' }))) return;
    try { await api.acsPresetDelete(p.id); refresh(); } catch (e) { toast.error((e as Error).message); }
  };
  const preview = async (p: AcsPreset) => {
    try {
      const r = await api.acsPresetPreview(p.id);
      toast.success(t('acsr.previewResult', { n: r.matching, total: r.total }));
    } catch (e) { toast.error((e as Error).message); }
  };
  const setAct = (i: number, a: AcsPresetAction) => setDraft(d => d && { ...d, actions: d.actions.map((x, j) => (j === i ? a : x)) });
  const events = q.data?.events ?? [];
  const toggleEvent = (code: string) => setDraft(d => {
    if (!d) return d;
    const cur = d.events.split(',').map(s => s.trim()).filter(Boolean);
    return { ...d, events: (cur.includes(code) ? cur.filter(c => c !== code) : [...cur, code]).join(',') };
  });

  if (q.isLoading) return <LoadingOverlay />;
  const list = q.data?.presets ?? [];
  return (
    <div className="space-y-3">
      <Notice tone="info">{t('acsr.intro')}</Notice>
      {canWrite && (
        <div className="flex flex-wrap justify-end gap-2">
          {(q.data?.builtins_missing.length ?? 0) > 0 && <Button variant="secondary" loading={seed.isPending} onClick={() => seed.mutate()}>{t('acsr.seed')}</Button>}
          <Button icon={<Plus size={14} />} onClick={() => setDraft({ ...EMPTY, actions: [{ type: 'add_tag', tag: '' }] })}>{t('acsr.add')}</Button>
        </div>
      )}
      {list.length === 0 ? <EmptyState icon={Plus} title={t('acsr.empty')} description={t('acsr.emptyDesc')} /> : list.map(p => (
        <Card key={p.id}>
          <div className="space-y-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="text-sm">{p.name}</strong>
              <Badge variant={p.enabled ? (p.mode === 'apply' ? 'success' : 'warning') : 'neutral'}>
                {!p.enabled ? t('acsr.off') : p.mode === 'apply' ? t('acsr.live') : t('acsr.dry')}
              </Badge>
            </div>
            {p.description && <p className="text-tx3">{p.description}</p>}
            <p className="text-tx3">
              {t('acsr.when')}: {p.events || t('acsr.anyEvent')}
              {p.require_tag && ` · ${t('acsr.tag')} "${p.require_tag}"`}
              {p.manufacturers && ` · ${p.manufacturers}`}{p.products && ` · ${p.products}`}
            </p>
            <p>{t('acsr.then')}: {p.actions.map(a => t(`acsr.a.${a.type}`) + (a.tag ? ` "${a.tag}"` : a.rule_id ? ` #${a.rule_id}` : a.kind ? ` (${t(`acsw.k.${a.kind}`)})` : '')).join(', ')}</p>
            <p className="text-tx3">{t('acsr.stats', { m: p.matched, e: p.executed })}</p>
            {canWrite && (
              <div className="flex flex-wrap gap-2">
                <Button variant="secondary" icon={<Eye size={14} />} onClick={() => preview(p)}>{t('acsr.preview')}</Button>
                <Button variant="secondary" icon={<Pencil size={14} />} onClick={() => setDraft({ id: p.id, name: p.name, events: p.events, require_tag: p.require_tag, data_model: p.data_model, manufacturers: p.manufacturers, products: p.products, skip_products: p.skip_products, actions: p.actions.map(a => ({ ...a })) })}>{t('common.edit')}</Button>
                <Button variant="secondary" onClick={() => toggle(p, { enabled: !p.enabled })}>{p.enabled ? t('acsr.disable') : t('acsr.enable')}</Button>
                {p.enabled && <Button variant="secondary" onClick={() => toggle(p, { mode: p.mode === 'apply' ? 'dry_run' : 'apply' })}>{p.mode === 'apply' ? t('acsr.toDry') : t('acsr.toLive')}</Button>}
                <Button variant="secondary" icon={<Trash2 size={14} />} onClick={() => remove(p)} aria-label={t('common.delete')} />
              </div>
            )}
          </div>
        </Card>
      ))}
      <Modal open={!!draft} onClose={() => setDraft(null)} size="2xl" title={draft?.id ? t('acsr.edit') : t('acsr.add')}>
        {draft && (
          <div className="space-y-3 text-xs">
            <div className="grid gap-4 lg:grid-cols-2 items-start">
            <div className="space-y-3">
            <label className="block"><span className="label-sm">{t('acsr.name')}</span>
              <input className="input-field" value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
            <div><span className="label-sm">{t('acsr.events')}</span>
              <div className="flex flex-wrap gap-1.5 mt-1">
                {events.map(c => {
                  const on = draft.events.split(',').map(s => s.trim()).includes(c);
                  return <button key={c} type="button" onClick={() => toggleEvent(c)} aria-pressed={on}
                    className={`px-2 py-1 rounded border text-[11px] ${on ? 'border-brand bg-brand/10' : 'border-line'}`}>{c}</button>;
                })}
              </div>
              <p className="text-tx3 mt-1">{t('acsr.eventsHint')}</p></div>
            <div className="grid grid-cols-2 gap-2">
              <label className="block"><span className="label-sm">{t('acsr.manufacturers')}</span>
                <input className="input-field" value={draft.manufacturers} onChange={e => setDraft({ ...draft, manufacturers: e.target.value })} placeholder="zte, huawei" /></label>
              <label className="block"><span className="label-sm">{t('acsr.products')}</span>
                <input className="input-field" value={draft.products} onChange={e => setDraft({ ...draft, products: e.target.value })} placeholder="f670" /></label>
              <label className="block"><span className="label-sm">{t('acsr.skip')}</span>
                <input className="input-field" value={draft.skip_products} onChange={e => setDraft({ ...draft, skip_products: e.target.value })} /></label>
              <label className="block"><span className="label-sm">{t('acsr.requireTag')}</span>
                <input className="input-field" value={draft.require_tag} onChange={e => setDraft({ ...draft, require_tag: e.target.value })} /></label>
            </div>
            </div>
            <div className="space-y-2"><span className="label-sm">{t('acsr.actions')}</span>
              {draft.actions.map((a, i) => (
                <div key={i} className="flex flex-wrap gap-2">
                  <select className="input-field w-auto" value={a.type} aria-label={t('acsr.actionType')}
                    onChange={e => setAct(i, { type: e.target.value as AcsPresetAction['type'] })}>
                    {(q.data?.actions ?? []).map(x => <option key={x} value={x}>{t(`acsr.a.${x}`)}</option>)}
                  </select>
                  {(a.type === 'add_tag' || a.type === 'remove_tag') && (
                    <input className="input-field" placeholder={t('acsr.tagName')} value={a.tag ?? ''} onChange={e => setAct(i, { ...a, tag: e.target.value })} />)}
                  {a.type === 'run_workflow' && (
                    <select className="input-field" value={a.kind ?? ''} aria-label={t('acsr.workflow')} onChange={e => setAct(i, { ...a, kind: e.target.value })}>
                      <option value="">{t('acsr.pickWorkflow')}</option>
                      <option value="fh_acl_rules">{t('acsw.k.fh_acl_rules')}</option>
                      <option value="zte_http_wan">{t('acsw.k.zte_http_wan')}</option>
                    </select>)}
                  {a.type === 'run_provision' && (
                    <select className="input-field" value={a.rule_id ?? ''} aria-label={t('acsr.rule')} onChange={e => setAct(i, { ...a, rule_id: Number(e.target.value) })}>
                      <option value="">{t('acsr.pickRule')}</option>
                      {(rules.data?.rules ?? []).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
                    </select>)}
                  <Button variant="secondary" icon={<Trash2 size={14} />} aria-label={t('common.delete')}
                    onClick={() => setDraft({ ...draft, actions: draft.actions.filter((_, j) => j !== i) })} />
                </div>
              ))}
              <Button variant="secondary" disabled={draft.actions.length >= 6} onClick={() => setDraft({ ...draft, actions: [...draft.actions, { type: 'add_tag', tag: '' }] })}>{t('acsr.addAction')}</Button>
            </div>
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setDraft(null)}>{t('common.cancel')}</Button>
              <Button loading={save.isPending} onClick={() => save.mutate(draft)}>{t('common.save')}</Button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
