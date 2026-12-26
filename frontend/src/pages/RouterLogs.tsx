import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from '../components/Toast';
import { Copy, RefreshCw, ScrollText, Settings2, Trash2 } from 'lucide-react';
import { api } from '../lib/api';
import type { SyslogSettings } from '../lib/api';
import { cn } from '../lib/utils';
import { confirm } from '../components/ConfirmDialog';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Button, Card, EmptyState, ErrorState, Input, LoadingOverlay, Notice, Select } from '../components/ui';
import { mikrotikCommands, rangeBounds, RANGES, severityTone } from '../lib/syslog';

const fmtSize = (b: number) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${(b / 1e6).toFixed(1)} MB`);
const fmtTime = (ts: number) =>
  new Date(ts * 1000).toLocaleString('id-ID', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' });

function SettingsForm({ value, onSaved }: { value: SyslogSettings; onSaved: () => void }) {
  const { t } = useTranslation();
  const [form, setForm] = useState(value);
  const save = useMutation({
    mutationFn: () => api.syslogSave(form),
    onSuccess: () => { toast.success(t('pg_syslog.saved')); onSaved(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const num = (k: 'logd_port' | 'logd_keep_days' | 'logd_max_mb', label: string) => (
    <Input type="number" label={label} value={form[k]} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
  );
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <label className="flex items-center gap-2 text-sm text-tx1">
        <input type="checkbox" checked={!!form.logd_enabled} onChange={(e) => setForm({ ...form, logd_enabled: e.target.checked ? 1 : 0 })} />
        {t('pg_syslog.enable')}
      </label>
      <div className="grid gap-3 sm:grid-cols-3">
        {num('logd_port', t('pg_syslog.port'))}
        {num('logd_keep_days', t('pg_syslog.keep'))}
        {num('logd_max_mb', t('pg_syslog.maxMb'))}
      </div>
      <Input label={t('pg_syslog.allow')} helperText={t('pg_syslog.allowHint')} value={form.logd_allow}
        onChange={(e) => setForm({ ...form, logd_allow: e.target.value })} />
      <Button type="submit" disabled={save.isPending}>{t('pg_syslog.save')}</Button>
    </form>
  );
}

function ClearForm({ onCleared }: { onCleared: () => void }) {
  const { t } = useTranslation();
  const [keep, setKeep] = useState('7');
  const clear = useMutation({
    mutationFn: () => api.syslogClear(Number(keep)),
    onSuccess: (r) => { toast.success(t('pg_syslog.cleared', { n: r.removed })); onCleared(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const run = async () => {
    const ok = await confirm({ title: t('pg_syslog.clear'), message: t(`pg_syslog.clearAsk_${keep}`), confirmLabel: t('pg_syslog.clearNow'), variant: 'danger' });
    if (ok) clear.mutate();
  };
  return (
    <div className="space-y-3">
      <Select label={t('pg_syslog.clearWhat')} value={keep} onChange={(e) => setKeep(e.target.value)}
        options={['30', '7', '1', '0'].map((v) => ({ value: v, label: t(`pg_syslog.clear_${v}`) }))} />
      <Button variant="danger" icon={<Trash2 size={14} />} onClick={run} disabled={clear.isPending}>{t('pg_syslog.clearNow')}</Button>
    </div>
  );
}

function Setup({ serverIp, port }: { serverIp: string; port: number }) {
  const { t } = useTranslation();
  const [ip, setIp] = useState(serverIp);
  const commands = mikrotikCommands(ip.trim(), port);
  const copy = () => {
    const done = navigator.clipboard?.writeText(commands);
    if (done) done.then(() => toast.success(t('pg_syslog.copied')), () => toast.error(t('pg_syslog.copyFail')));
    else toast.error(t('pg_syslog.copyFail'));
  };
  return (
    <div className="space-y-3">
      <Input label={t('pg_syslog.serverIp')} value={ip} placeholder="192.168.x.x" onChange={(e) => setIp(e.target.value)} />
      <p className="text-xs text-tx3">{t('pg_syslog.setupHint')}</p>
      <pre className="text-xs font-mono whitespace-pre-wrap break-words rounded border border-border bg-bg3 p-3">{commands}</pre>
      <Button variant="secondary" icon={<Copy size={14} />} onClick={copy}>{t('pg_syslog.copy')}</Button>
    </div>
  );
}

export function RouterLogs() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [panel, setPanel] = useState<'settings' | 'setup' | 'clear' | null>(null);
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [src, setSrc] = useState('');
  const [severity, setSeverity] = useState('');
  const [range, setRange] = useState<string>('24h');
  const [date, setDate] = useState('');

  const status = useQuery({ queryKey: ['syslog-status'], queryFn: api.syslogStatus, refetchInterval: 10000 });
  const logs = useInfiniteQuery({
    queryKey: ['syslog', q, src, severity, range, date],
    initialPageParam: '',
    queryFn: ({ pageParam }) => api.syslogSearch({ q, src, severity, cursor: pageParam, ...rangeBounds(range, date) }),
    getNextPageParam: (last) => last.cursor || undefined,
  });

  if (status.isLoading) return <LoadingOverlay label={t('pg_syslog.loading')} />;
  if (!status.data) return <ErrorState message={(status.error as Error)?.message} onRetry={() => status.refetch()} />;
  const { engine, settings, sources } = status.data;
  const rows = logs.data?.pages.flatMap((p) => p.rows) || [];
  const partial = logs.data?.pages.some((p) => p.partial);
  const toggle = (p: 'settings' | 'setup' | 'clear') => setPanel(panel === p ? null : p);
  const shown = panel ?? (settings.logd_enabled ? null : 'settings');

  return (
    <PageContainer className="p-4 md:p-6">
      <PageHeader
        title={t('pg_syslog.title')}
        description={t('pg_syslog.desc')}
        action={
          <>
            <Button variant="secondary" icon={<ScrollText size={14} />} onClick={() => toggle('setup')} aria-expanded={shown === 'setup'}>{t('pg_syslog.setup')}</Button>
            <Button variant="secondary" icon={<Settings2 size={14} />} onClick={() => toggle('settings')} aria-expanded={shown === 'settings'}>{t('pg_syslog.settings')}</Button>
            <Button variant="secondary" icon={<Trash2 size={14} />} onClick={() => toggle('clear')} aria-expanded={shown === 'clear'}>{t('pg_syslog.clear')}</Button>
          </>
        }
      />

      <p className="text-sm text-tx2">
        <span className={cn('font-semibold', engine.state === 'running' ? 'text-success' : engine.state === 'off' ? 'text-tx3' : 'text-warning')}>
          {t(`pg_syslog.state_${engine.state}`)}
        </span>
        {', '}{t('pg_syslog.stored', { size: fmtSize(status.data.bytes), days: status.data.days })}
      </p>
      {engine.message && <Notice tone="warn">{engine.message}</Notice>}
      {!!engine.rejected && <Notice tone="warn">{t('pg_syslog.rejected', { n: engine.rejected })}</Notice>}
      {!!engine.dropped && <Notice tone="warn">{t('pg_syslog.dropped', { n: engine.dropped })}</Notice>}

      {shown && (
        <Card>
          {shown === 'settings'
            ? <SettingsForm value={settings} onSaved={() => { setPanel('setup'); qc.invalidateQueries({ queryKey: ['syslog-status'] }); }} />
            : shown === 'setup'
              ? <Setup serverIp={status.data.server_ip} port={settings.logd_port} />
              : <ClearForm onCleared={() => { setPanel(null); qc.invalidateQueries({ queryKey: ['syslog'] }); qc.invalidateQueries({ queryKey: ['syslog-status'] }); }} />}
        </Card>
      )}

      <form className="grid gap-2 grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr_auto]" onSubmit={(e) => { e.preventDefault(); if (text === q) logs.refetch(); else setQ(text); }}>
        <Input type="search" wrapperClassName="col-span-2 lg:col-span-1" aria-label={t('pg_syslog.search')} placeholder={t('pg_syslog.search')} value={text} onChange={(e) => setText(e.target.value)} />
        <Select aria-label={t('pg_syslog.allSources')} value={src} onChange={(e) => setSrc(e.target.value)}
          options={[{ value: '', label: t('pg_syslog.allSources') }, ...sources.map((s) => ({ value: s.src, label: s.name ? `${s.name} (${s.src})` : s.src }))]} />
        <Select aria-label={t('pg_syslog.allLevels')} value={severity} onChange={(e) => setSeverity(e.target.value)}
          options={[{ value: '', label: t('pg_syslog.allLevels') }, ...['2', '3', '4', '6'].map((v) => ({ value: v, label: t(`pg_syslog.level_${v}`) }))]} />
        <Select aria-label={t('pg_syslog.date')} value={range} onChange={(e) => setRange(e.target.value)}
          options={[...Object.keys(RANGES), 'date'].map((v) => ({ value: v, label: t(`pg_syslog.range_${v}`) }))} />
        <Button type="submit" icon={<RefreshCw size={14} className={logs.isFetching ? 'animate-spin' : ''} />}>{t('pg_syslog.refresh')}</Button>
        {range === 'date' && <Input type="date" aria-label={t('pg_syslog.date')} value={date} onChange={(e) => setDate(e.target.value)} />}
      </form>

      {partial && <Notice tone="warn">{t('pg_syslog.partial')}</Notice>}

      <Card bodyClassName="p-0">
        {logs.isLoading ? (
          <LoadingOverlay label={t('pg_syslog.loading')} />
        ) : logs.error ? (
          <ErrorState message={(logs.error as Error).message} onRetry={() => logs.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState icon={ScrollText} title={t(settings.logd_enabled ? 'pg_syslog.empty' : 'pg_syslog.emptyOff')} />
        ) : (
          <ul className="divide-y divide-border/50">
            {rows.map((r) => (
              <li key={r.key} className={cn('border-l-2 px-3 py-2', severityTone(r.severity))}>
                <div className="flex flex-wrap items-baseline gap-x-2 text-xs text-tx3">
                  <time className="tabular-nums">{fmtTime(r.ts)}</time>
                  <span className="font-medium text-tx2">{r.name || r.src}</span>
                  <span className="break-all">{r.topics}</span>
                </div>
                <p className="text-sm font-mono text-tx1 break-words">{r.msg}</p>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {logs.hasNextPage && (
        <Button variant="secondary" onClick={() => logs.fetchNextPage()} disabled={logs.isFetchingNextPage}>{t('pg_syslog.more')}</Button>
      )}
    </PageContainer>
  );
}
