import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Globe, Play, Plus, Trash2 } from 'lucide-react';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Badge, Button, Card, EmptyState, Input, LoadingOverlay, Modal, Notice, Select, Tabs } from '../components/ui';
import { toast } from '../components/Toast';
import { confirm } from '../components/ConfirmDialog';
import { api, type DdHistory, type DdSettings, type DdStatus, type DdTarget, type DdVerdict, type DnsCell, type DnsOverview } from '../lib/api';
import { useHasPerm } from '../hooks/useHasPerm';
import { cn } from '../lib/utils';

type TabKey = 'detector' | 'dns' | 'settings';
const REFRESH_MS = 5000;
const CATEGORIES = ['social', 'video', 'messaging', 'search', 'game', 'cloud', 'shop', 'custom'];
const VERDICT_BADGE: Record<DdVerdict, 'success' | 'warning' | 'danger' | 'info' | 'neutral'> = {
  ok: 'success', slow: 'warning', degraded: 'warning', down: 'danger', isp_issue: 'danger', nms_issue: 'info', unknown: 'neutral', off: 'neutral',
};
const DOT: Record<DdStatus, string> = { up: 'bg-success', slow: 'bg-warning', degraded: 'bg-warning', down: 'bg-danger', unknown: 'bg-tx3' };

function ms(v: number | null | undefined) {
  if (v === null || v === undefined) return '—';
  return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`;
}

/** Strip riwayat: satu batang per pengecekan (hijau = ok, kuning = lambat, merah = gagal). */
function Bars({ values, slowMs, label }: { values: (number | null)[]; slowMs: number; label: string }) {
  const pad = Math.max(0, 40 - values.length);
  return (
    <div className="flex items-end gap-px h-5" role="img" aria-label={label}>
      {Array.from({ length: pad }).map((_, i) => <span key={`p${i}`} className="flex-1 h-1 rounded-sm bg-line" />)}
      {values.slice(-40).map((v, i) => (
        <span key={i} className={cn('flex-1 rounded-sm', v === null ? 'bg-danger h-full' : v > slowMs ? 'bg-warning h-4' : 'bg-success h-3')} />
      ))}
    </div>
  );
}

export function DownDetector() {
  const { t } = useTranslation();
  const canManage = useHasPerm()('settings_ip_olts');
  const [tab, setTab] = useState<TabKey>('detector');
  const ov = useQuery({ queryKey: ['dd-overview'], queryFn: api.ddOverview, refetchInterval: REFRESH_MS });
  const tabs: TabKey[] = canManage ? ['detector', 'dns', 'settings'] : ['detector', 'dns'];
  return (
    <PageContainer>
      <PageHeader title={t('ddm.title')} description={t('ddm.desc')} icon={<Globe size={20} />}
        live={{ updatedAt: ov.dataUpdatedAt, fetching: ov.isFetching }} />
      <Tabs tabs={tabs.map(k => ({ key: k, label: t(`ddm.tab.${k}`) }))} active={tab} onChange={k => setTab(k as TabKey)} mobileGrid={3} className="mb-4" />
      {ov.isError && <Notice tone="crit" title={t('ddm.loadFailed')}>{(ov.error as Error).message}</Notice>}
      {ov.data && !ov.data.settings.enabled && <Notice tone="warn" className="mb-4">{t('ddm.disabled')}</Notice>}
      {tab === 'detector' && (ov.isLoading ? <LoadingOverlay /> : ov.data ? <Detector data={ov.data} /> : null)}
      {tab === 'dns' && <Dns />}
      {tab === 'settings' && ov.data && <Settings settings={ov.data.settings} targets={ov.data.targets} />}
    </PageContainer>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone?: string }) {
  return (
    <div className="px-3 py-2 rounded bg-glass">
      <div className="text-xs text-tx3">{label}</div>
      <div className={cn('text-xl font-semibold tabular-nums', tone)}>{value}</div>
    </div>
  );
}

function Detector({ data }: { data: NonNullable<ReturnType<typeof useQuery<import('../lib/api').DdOverview>>['data']> }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState<DdTarget | null>(null);
  const [cat, setCat] = useState('all');
  const s = data.summary;
  const cats = ['all', ...Array.from(new Set(data.targets.filter(x => x.enabled).map(x => x.category)))];
  const list = data.targets.filter(x => x.enabled && (cat === 'all' || x.category === cat));
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
        <Stat label={t('ddm.sum.total')} value={s.total} />
        <Stat label={t('ddm.sum.ok')} value={s.ok} tone="text-success" />
        <Stat label={t('ddm.sum.slow')} value={s.slow} tone="text-warning" />
        <Stat label={t('ddm.sum.down')} value={s.down} tone="text-danger" />
        <Stat label={t('ddm.sum.isp')} value={s.isp_issue} tone="text-danger" />
      </div>
      {data.sources.length < 2 && <Notice tone="info">{t('ddm.noRouter')}</Notice>}
      {s.isp_issue > 0 && <Notice tone="crit" title={t('ddm.verdict.isp_issue')}>{t('ddm.hint.isp_issue')}</Notice>}
      <div className="flex flex-wrap gap-1.5">
        {cats.map(c => (
          <button key={c} type="button" onClick={() => setCat(c)} aria-pressed={cat === c}
            className={cn('px-2.5 py-1 rounded-full text-xs border', cat === c ? 'border-accent text-accent bg-accent/10' : 'border-line text-tx2')}>
            {c === 'all' ? t('ddm.all') : t(`ddm.cat.${c}`)}
          </button>
        ))}
      </div>
      {list.length === 0 ? <EmptyState title={t('ddm.empty')} /> : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {list.map(tg => (
            <Card key={tg.id} className="p-3">
              <button type="button" onClick={() => setOpen(tg)} className="w-full text-left" aria-label={t('ddm.openHistory', { name: tg.name })}>
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-medium truncate">{tg.name}</div>
                    <div className="text-xs text-tx3 truncate">{tg.host}</div>
                  </div>
                  <Badge variant={VERDICT_BADGE[tg.verdict]}>{t(`ddm.verdict.${tg.verdict}`)}</Badge>
                </div>
                <div className="mt-2 space-y-2">
                  {data.sources.map(src => {
                    const st = tg.sources[src.source];
                    if (!st) return (
                      <div key={src.source} className="text-xs text-tx3">{src.source === 'nms' ? t('ddm.source.nms') : src.name}: {t('ddm.noData')}</div>
                    );
                    return (
                      <div key={src.source}>
                        <div className="flex items-center justify-between text-xs mb-0.5">
                          <span className="flex items-center gap-1.5 min-w-0">
                            <span className={cn('inline-block h-2 w-2 rounded-full shrink-0', DOT[st.status])} />
                            <span className="truncate">{src.source === 'nms' ? t('ddm.source.nms') : src.name}</span>
                          </span>
                          <span className="tabular-nums text-tx2 shrink-0">{st.status === 'down' || st.status === 'degraded' ? t(`ddm.status.${st.status}`) : ms(st.latency_ms)}</span>
                        </div>
                        <Bars values={st.spark} slowMs={data.settings.slow_ms} label={`${tg.name} ${src.name}`} />
                        {(st.status === 'down' || st.status === 'degraded') && st.detail && <div className="text-xs text-danger mt-0.5 break-words">{st.detail}</div>}
                      </div>
                    );
                  })}
                </div>
              </button>
              {tg.verdict !== 'ok' && tg.verdict !== 'unknown' && tg.verdict !== 'off' && t(`ddm.hint.${tg.verdict}`, { defaultValue: '' }) !== '' && (
                <div className="mt-2 text-xs text-tx2">{t(`ddm.hint.${tg.verdict}`, { defaultValue: '' })}</div>
              )}
            </Card>
          ))}
        </div>
      )}
      <div className="text-xs text-tx3">{t('ddm.methodNote')}</div>
      {open && <HistoryModal target={open} onClose={() => setOpen(null)} slowMs={data.settings.slow_ms} />}
    </div>
  );
}

function HistoryModal({ target, onClose, slowMs }: { target: DdTarget; onClose: () => void; slowMs: number }) {
  const { t } = useTranslation();
  const [hours, setHours] = useState(1);
  const q = useQuery<DdHistory>({ queryKey: ['dd-history', target.id, hours], queryFn: () => api.ddHistory(target.id, hours), refetchInterval: 10_000 });
  return (
    <Modal open onClose={onClose} title={`${target.name} · ${target.host}`}>
      <div className="flex gap-1.5 mb-3">
        {[1, 6, 24, 48].map(h => (
          <button key={h} type="button" onClick={() => setHours(h)} aria-pressed={hours === h}
            className={cn('px-2.5 py-1 rounded text-xs border', hours === h ? 'border-accent text-accent bg-accent/10' : 'border-line text-tx2')}>
            {t('ddm.hours', { n: h })}
          </button>
        ))}
      </div>
      {q.isLoading ? <LoadingOverlay /> : !q.data ? null : (
        <div className="space-y-4">
          {q.data.sources.map(src => {
            const pts = q.data!.series[src.source] || [];
            if (!pts.length) return null;
            const step = Math.max(1, Math.ceil(pts.length / 80));
            const buckets: (number | null)[] = [];
            for (let i = 0; i < pts.length; i += step) {
              const g = pts.slice(i, i + step);
              const failed = g.some(p => !p.ok);
              const okv = g.filter(p => p.ok && p.ms !== null).map(p => p.ms as number);
              buckets.push(failed ? null : okv.length ? okv.reduce((a, b) => a + b, 0) / okv.length : 0);
            }
            const oks = pts.filter(p => p.ok);
            const avg = oks.filter(p => p.ms !== null).reduce((a, p) => a + (p.ms as number), 0) / Math.max(1, oks.filter(p => p.ms !== null).length);
            return (
              <div key={src.source}>
                <div className="flex justify-between text-sm mb-1">
                  <span>{src.source === 'nms' ? t('ddm.source.nms') : src.name}</span>
                  <span className="text-tx2 tabular-nums">{t('ddm.avg')} {ms(avg || null)} · {t('ddm.fails')} {pts.length - oks.length}/{pts.length}</span>
                </div>
                <Bars values={buckets} slowMs={slowMs} label={src.name} />
              </div>
            );
          })}
          {Object.keys(q.data.series).length === 0 && <EmptyState title={t('ddm.noData')} />}
        </div>
      )}
    </Modal>
  );
}

function Dns() {
  const { t } = useTranslation();
  const q = useQuery<DnsOverview>({ queryKey: ['dns-overview'], queryFn: api.dnsOverview, refetchInterval: REFRESH_MS });
  if (q.isLoading) return <LoadingOverlay />;
  if (!q.data) return null;
  const d = q.data;
  const doms = d.domains.filter(x => x.enabled);
  const rs = d.resolvers.filter(r => r.enabled);
  if (!rs.length || !doms.length) return <EmptyState title={t('ddm.dns.empty')} />;
  const tone = (c?: DnsCell) => !c ? 'text-tx3' : c.flag ? 'text-danger' : !c.ok ? 'text-danger' : c.slow ? 'text-warning' : 'text-success';
  return (
    <div className="space-y-3">
      <Notice tone="info">{t('ddm.dns.note')}</Notice>
      {rs.map(r => {
        const st = d.resolver_stats[r.ip];
        return (
          <Card key={r.ip} className="p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <div className="min-w-0">
                <span className="font-medium">{r.name}</span>
                <span className="text-xs text-tx3 ml-2">{r.ip} · {t(`ddm.kind.${r.kind}`)}</span>
              </div>
              <div className="flex gap-3 text-xs text-tx2 tabular-nums">
                <span>{t('ddm.dns.avg')} {ms(st?.avg_ms)}</span>
                <span className={st?.failed ? 'text-danger' : ''}>{t('ddm.dns.failed')} {st?.failed ?? 0}</span>
                {!!st?.suspect && <span className="text-danger">{t('ddm.dns.suspect')} {st.suspect}</span>}
              </div>
            </div>
            <div className="grid gap-1.5 grid-cols-1 sm:grid-cols-2 lg:grid-cols-3">
              {doms.map(dm => {
                const c = d.cells[`${r.ip}|${dm.domain}`];
                return (
                  <div key={dm.domain} title={c ? `${c.rcode} ${c.answers} ${c.detail}`.trim() : ''}
                    className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-glass text-xs">
                    <span className="truncate">{dm.domain}</span>
                    <span className={cn('tabular-nums shrink-0 text-right', tone(c))}>
                      {!c ? t('ddm.noData') : c.flag ? t('ddm.dns.flagged', { a: c.answers }) : c.ok ? ms(c.ms) : (c.rcode || 'ERR')}
                    </span>
                  </div>
                );
              })}
            </div>
          </Card>
        );
      })}
    </div>
  );
}

function Settings({ settings, targets }: { settings: DdSettings; targets: DdTarget[] }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const dns = useQuery<DnsOverview>({ queryKey: ['dns-overview'], queryFn: api.dnsOverview });
  const [form, setForm] = useState<DdSettings>(settings);
  const [nt, setNt] = useState({ name: '', host: '', category: 'custom' });
  const [nr, setNr] = useState({ name: '', ip: '', kind: 'isp' });
  const [nd, setNd] = useState('');
  const refresh = () => { qc.invalidateQueries({ queryKey: ['dd-overview'] }); qc.invalidateQueries({ queryKey: ['dns-overview'] }); };
  const err = (e: unknown) => toast.error((e as Error).message);
  const save = useMutation({ mutationFn: () => api.ddSaveSettings(form), onSuccess: () => { toast.success(t('ddm.set.saved')); refresh(); }, onError: err });
  const run = useMutation({ mutationFn: () => api.ddRunNow(), onSuccess: r => { toast.success(r.skipped ? (r.message || '') : t('ddm.set.ran')); refresh(); }, onError: err });
  const addT = useMutation({ mutationFn: () => api.ddAddTarget(nt), onSuccess: () => { setNt({ name: '', host: '', category: 'custom' }); toast.success(t('ddm.added')); refresh(); }, onError: err });
  const addR = useMutation({ mutationFn: () => api.dnsAddResolver(nr), onSuccess: () => { setNr({ name: '', ip: '', kind: 'isp' }); toast.success(t('ddm.added')); refresh(); }, onError: err });
  const addD = useMutation({ mutationFn: () => api.dnsAddDomain(nd), onSuccess: () => { setNd(''); toast.success(t('ddm.added')); refresh(); }, onError: err });
  const num = (k: keyof DdSettings) => (e: React.ChangeEvent<HTMLInputElement>) => setForm(f => ({ ...f, [k]: Number(e.target.value) }));
  const del = async (label: string, fn: () => Promise<unknown>) => {
    const ok = await confirm({ title: t('ddm.confirmDelete', { name: label }), message: label, variant: 'danger' });
    if (!ok) return;
    try { await fn(); refresh(); } catch (e) { err(e); }
  };
  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label className="flex items-center gap-2 text-sm sm:col-span-2 lg:col-span-3">
            <input type="checkbox" checked={form.enabled} onChange={e => setForm(f => ({ ...f, enabled: e.target.checked }))} />
            {t('ddm.set.enabled')}
          </label>
          <Input type="number" label={t('ddm.set.interval')} min={10} max={300} value={form.interval} onChange={num('interval')} />
          <Input type="number" label={t('ddm.set.threshold')} min={1} max={20} value={form.fail_threshold} onChange={num('fail_threshold')} helperText={t('ddm.set.thresholdHelp')} />
          <Input type="number" label={t('ddm.set.slow')} min={100} max={30000} value={form.slow_ms} onChange={num('slow_ms')} />
          <Input type="number" label={t('ddm.set.dnsSlow')} min={20} max={10000} value={form.dns_slow_ms} onChange={num('dns_slow_ms')} />
          <Input type="number" label={t('ddm.set.retention')} min={1} max={720} value={form.retention_hours} onChange={num('retention_hours')} />
        </div>
        <div className="flex flex-wrap gap-2 mt-4">
          <Button onClick={() => save.mutate()} disabled={save.isPending}>{t('ddm.set.save')}</Button>
          <Button variant="secondary" onClick={() => run.mutate()} disabled={run.isPending} icon={<Play size={14} />}>{run.isPending ? t('ddm.set.running') : t('ddm.set.runNow')}</Button>
        </div>
      </Card>

      <Card className="p-4">
        <h3 className="font-medium mb-3">{t('ddm.targets')}</h3>
        <div className="grid gap-2 sm:grid-cols-[1fr_1fr_10rem_auto] items-end mb-3">
          <Input label={t('ddm.name')} value={nt.name} maxLength={80} onChange={e => setNt({ ...nt, name: e.target.value })} />
          <Input label={t('ddm.host')} value={nt.host} placeholder="www.contoh.com" onChange={e => setNt({ ...nt, host: e.target.value })} />
          <Select label={t('ddm.category')} value={nt.category} onChange={e => setNt({ ...nt, category: e.target.value })}
            options={CATEGORIES.map(c => ({ value: c, label: t(`ddm.cat.${c}`) }))} />
          <Button onClick={() => addT.mutate()} disabled={addT.isPending || !nt.name || !nt.host} icon={<Plus size={14} />}>{t('ddm.add')}</Button>
        </div>
        <ul className="divide-y divide-line">
          {targets.map(tg => (
            <li key={tg.id} className="py-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
              <label className="flex items-center gap-2 min-w-0 flex-1">
                <input type="checkbox" checked={tg.enabled} aria-label={t('ddm.set.enabled')}
                  onChange={e => api.ddUpdateTarget(tg.id, { enabled: e.target.checked }).then(refresh).catch(err)} />
                <span className="truncate">{tg.name} <span className="text-xs text-tx3">{tg.host}</span></span>
              </label>
              <label className="flex items-center gap-1 text-xs text-tx2">
                <input type="checkbox" checked={tg.check_icmp} onChange={e => api.ddUpdateTarget(tg.id, { check_icmp: e.target.checked }).then(refresh).catch(err)} />
                {t('ddm.icmp')}
              </label>
              <label className="flex items-center gap-1 text-xs text-tx2">
                <input type="checkbox" checked={tg.check_http} onChange={e => api.ddUpdateTarget(tg.id, { check_http: e.target.checked }).then(refresh).catch(err)} />
                {t('ddm.http')}
              </label>
              {tg.builtin ? <Badge variant="neutral">{t('ddm.builtin')}</Badge> : (
                <button type="button" aria-label={t('ddm.remove')} className="text-danger p-1" onClick={() => del(tg.name, () => api.ddDeleteTarget(tg.id))}><Trash2 size={14} /></button>
              )}
            </li>
          ))}
        </ul>
        <div className="text-xs text-tx3 mt-2">{t('ddm.icmpNote')}</div>
      </Card>

      <Card className="p-4">
        <h3 className="font-medium mb-3">{t('ddm.resolvers')}</h3>
        <div className="grid gap-2 sm:grid-cols-[1fr_1fr_9rem_auto] items-end mb-3">
          <Input label={t('ddm.name')} value={nr.name} maxLength={80} onChange={e => setNr({ ...nr, name: e.target.value })} />
          <Input label="IP" value={nr.ip} placeholder="10.0.0.1" onChange={e => setNr({ ...nr, ip: e.target.value })} />
          <Select label={t('ddm.category')} value={nr.kind} onChange={e => setNr({ ...nr, kind: e.target.value })}
            options={['public', 'isp', 'custom'].map(c => ({ value: c, label: t(`ddm.kind.${c}`) }))} />
          <Button onClick={() => addR.mutate()} disabled={addR.isPending || !nr.name || !nr.ip} icon={<Plus size={14} />}>{t('ddm.add')}</Button>
        </div>
        <ul className="divide-y divide-line">
          {(dns.data?.resolvers || []).map(r => (
            <li key={r.ip} className="py-2 flex items-center gap-3 text-sm">
              {r.id !== null ? (
                <input type="checkbox" checked={r.enabled} aria-label={t('ddm.set.enabled')}
                  onChange={e => api.dnsUpdateResolver(r.id as number, e.target.checked).then(refresh).catch(err)} />
              ) : <span className="w-[13px]" />}
              <span className="flex-1 min-w-0 truncate">{r.name} <span className="text-xs text-tx3">{r.ip} · {t(`ddm.kind.${r.kind}`)}</span></span>
              {r.id !== null && !r.builtin && (
                <button type="button" aria-label={t('ddm.remove')} className="text-danger p-1" onClick={() => del(r.name, () => api.dnsDeleteResolver(r.id as number))}><Trash2 size={14} /></button>
              )}
            </li>
          ))}
        </ul>
        <div className="text-xs text-tx3 mt-2">{t('ddm.routerDnsNote')}</div>
      </Card>

      <Card className="p-4">
        <h3 className="font-medium mb-3">{t('ddm.domains')}</h3>
        <div className="grid gap-2 sm:grid-cols-[1fr_auto] items-end mb-3">
          <Input label={t('ddm.domain')} value={nd} placeholder="contoh.co.id" onChange={e => setNd(e.target.value)} />
          <Button onClick={() => addD.mutate()} disabled={addD.isPending || !nd} icon={<Plus size={14} />}>{t('ddm.add')}</Button>
        </div>
        <div className="flex flex-wrap gap-2">
          {(dns.data?.domains || []).map(x => (
            <span key={x.id} className={cn('inline-flex items-center gap-1.5 px-2 py-1 rounded-full text-xs border border-line', !x.enabled && 'opacity-60')}>
              <input type="checkbox" checked={x.enabled} aria-label={t('ddm.set.enabled')}
                onChange={e => api.dnsUpdateDomain(x.id, e.target.checked).then(refresh).catch(err)} />
              {x.domain}
              {!x.builtin && <button type="button" aria-label={t('ddm.remove')} className="text-danger" onClick={() => del(x.domain, () => api.dnsDeleteDomain(x.id))}><Trash2 size={12} /></button>}
            </span>
          ))}
        </div>
      </Card>
    </div>
  );
}
