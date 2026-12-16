import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Activity, Cpu, DatabaseBackup, Download, RotateCcw, Server, Trash2, TriangleAlert, Upload, Wifi } from 'lucide-react';
import { Badge, Button, Card, Modal } from './ui';
import { toast } from './Toast';
import { confirm } from './ConfirmDialog';
import { api, type SelfCheckResult, type ProcessStats, type ServerHealth, type ServerMetric } from '../lib/api';
import { cn } from '../lib/utils';

function age(sec: number | null | undefined, t: (k: string) => string) {
  if (sec == null) return '—';
  if (sec < 90) return `${sec} ${t('syshealth.sec')}`;
  if (sec < 5400) return `${Math.round(sec / 60)} ${t('syshealth.min')}`;
  if (sec < 172800) return `${Math.round(sec / 3600)} ${t('syshealth.hour')}`;
  return `${Math.round(sec / 86400)} ${t('syshealth.day')}`;
}
const mb = (b: number) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);

type Target = { kind: 'server'; name: string } | { kind: 'upload'; file: File };

/** Pemulihan database: wajib ketik RESTORE. Salinan pengaman dibuat otomatis; layanan restart setelahnya. */
function RestoreDialog({ target, onClose }: { target: Target | null; onClose: () => void }) {
  const { t } = useTranslation();
  const [word, setWord] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: () => (target!.kind === 'server' ? api.systemRestoreFromBackup(target!.name) : api.systemRestoreUpload(target!.file)),
    onSuccess: (r) => {
      setDone(r.restarting ? t('syshealth.restoreDoneRestart') : t('syshealth.restoreDoneManual'));
      if (r.restarting) setTimeout(() => window.location.reload(), 15_000);
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const close = () => { if (!run.isPending) { setWord(''); setDone(null); onClose(); } };
  const label = target ? (target.kind === 'server' ? target.name : target.file.name) : '';
  return (
    <Modal open={!!target} onClose={close} title={t('syshealth.restoreTitle')} icon={<TriangleAlert size={18} className="text-danger" />} size="sm"
      footer={done ? <Button variant="primary" onClick={() => window.location.reload()}>{t('syshealth.reload')}</Button> : (
        <div className="flex gap-2 justify-end">
          <Button variant="secondary" onClick={close} disabled={run.isPending}>{t('common.cancel')}</Button>
          <Button variant="danger" onClick={() => run.mutate()} loading={run.isPending} disabled={word !== 'RESTORE'}>{t('syshealth.restoreGo')}</Button>
        </div>)}>
      {done ? <p className="text-sm">{done}</p> : (
        <div className="space-y-3 text-sm">
          <p className="font-mono text-xs break-all">{label}</p>
          <p className="text-tx2">{t('syshealth.restoreWarn')}</p>
          <label className="block"><span className="label-sm">{t('syshealth.restoreType')}</span>
            <input className="input-field" value={word} onChange={e => setWord(e.target.value)} autoComplete="off" /></label>
        </div>)}
    </Modal>
  );
}

const LEVEL_BAR: Record<string, string> = { ok: 'bg-success', warn: 'bg-warning', crit: 'bg-danger' };
const LEVEL_TXT: Record<string, string> = { ok: 'text-success', warn: 'text-warning', crit: 'text-danger' };
const METRIC_KEYS = ['cpu', 'mem', 'disk', 'load'] as const;

function Meter({ label, m, detail }: { label: string; m: ServerMetric; detail?: string }) {
  const { t } = useTranslation();
  const isPct = m.unit === '%';
  const pct = m.value == null ? 0 : isPct ? Math.min(100, m.value) : Math.min(100, (m.value / m.crit) * 100);
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="text-tx2">{label}</span>
        <span className={`font-mono font-semibold ${m.level ? LEVEL_TXT[m.level] : 'text-tx3'}`}>
          {m.value == null ? t('syshealth.unread') : isPct ? `${m.value.toFixed(0)}%` : `${m.value.toFixed(2)}×`}
        </span>
      </div>
      <div className="h-2 mt-1 rounded-full bg-glass overflow-hidden" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
        <div className={`h-full rounded-full transition-all ${m.level ? LEVEL_BAR[m.level] : 'bg-brd'}`} style={{ width: `${Math.max(pct, 2)}%` }} />
      </div>
      <div className="text-[11px] text-tx3 mt-1 truncate">
        {detail ? `${detail} · ` : ''}{t('syshealth.warnAt')} {m.warn}{isPct ? '%' : '×'} · {t('syshealth.critAt')} {m.crit}{isPct ? '%' : '×'}
      </div>
    </div>
  );
}

/** Kesehatan server NMS (CPU/RAM/disk/load) + ambang peringatan yang bisa diatur. */
function ServerCard({ server }: { server: ServerHealth }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [edit, setEdit] = useState(false);
  const [form, setForm] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => api.systemServerThresholds(Object.fromEntries(Object.entries(form).map(([k, v]) => [k, Number(v)]))),
    onSuccess: () => { toast.success(t('syshealth.thSaved')); setEdit(false); qc.invalidateQueries({ queryKey: ['system-health'] }); },
    onError: (e) => toast.error((e as Error).message),
  });
  if (server.error || !server.metrics || !server.snapshot) {
    return <Card title={t('syshealth.server')} icon={<Server size={16} />}><p className="text-sm text-danger">{server.error || t('syshealth.unread')}</p></Card>;
  }
  const { metrics: mt, snapshot: sn, thresholds: th = {} } = server;
  const gb = (b: number) => `${(b / 1073741824).toFixed(1)} GB`;
  const open = () => { setForm(Object.fromEntries(Object.entries(th).map(([k, v]) => [k, String(v)]))); setEdit(true); };
  const worst = METRIC_KEYS.map(k => mt[k].level).includes('crit') ? 'crit' : METRIC_KEYS.map(k => mt[k].level).includes('warn') ? 'warn' : 'ok';
  const field = (k: string, label: string, step = 1) => (
    <label key={k} className="block min-w-0">
      <span className="label-sm">{label}</span>
      <input className="input-field" type="number" inputMode="decimal" step={step} value={form[k] ?? ''} onChange={e => setForm(f => ({ ...f, [k]: e.target.value }))} />
    </label>
  );
  return (
    <Card title={t('syshealth.server')} icon={<Server size={16} />}
      action={<Badge variant={worst === 'ok' ? 'success' : worst === 'warn' ? 'warning' : 'danger'}>{t(`syshealth.lv_${worst}`)}</Badge>}>
      <p className="text-xs text-tx3 mb-3">{t('syshealth.serverHint')}</p>
      {!sn.psutil && <p className="text-xs text-warning mb-3">{t('syshealth.noPsutil')}</p>}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
        <Meter label="CPU" m={mt.cpu} detail={`${sn.cpus} ${t('syshealth.cores')}`} />
        <Meter label="RAM" m={mt.mem} detail={sn.mem ? `${gb(sn.mem.used)} / ${gb(sn.mem.total)}` : undefined} />
        <Meter label={t('syshealth.disk')} m={mt.disk} detail={mt.disk.path ?? undefined} />
        <Meter label={t('syshealth.load')} m={mt.load} detail={sn.load ? `${sn.load.l1} / ${sn.load.l5} / ${sn.load.l15}` : undefined} />
      </div>
      {sn.disks.length > 1 && (
        <div className="mt-3 text-xs text-tx3 flex flex-wrap gap-x-4 gap-y-1">
          {sn.disks.map(d => <span key={d.path} className="font-mono">{d.path}: {d.pct ?? '—'}% ({gb(d.free)} {t('syshealth.free')})</span>)}
        </div>
      )}
      {!edit ? (
        <div className="mt-3"><Button variant="secondary" onClick={open}>{t('syshealth.thEdit')}</Button></div>
      ) : (
        <div className="mt-4 pt-4 border-t border-brd space-y-3">
          <p className="text-xs text-tx3">{t('syshealth.thHint')}</p>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {field('srv_cpu_warn', `CPU ${t('syshealth.warnShort')} %`)}{field('srv_cpu_crit', `CPU ${t('syshealth.critShort')} %`)}
            {field('srv_mem_warn', `RAM ${t('syshealth.warnShort')} %`)}{field('srv_mem_crit', `RAM ${t('syshealth.critShort')} %`)}
            {field('srv_disk_warn', `${t('syshealth.disk')} ${t('syshealth.warnShort')} %`)}{field('srv_disk_crit', `${t('syshealth.disk')} ${t('syshealth.critShort')} %`)}
            {field('srv_load_warn', `${t('syshealth.load')} ${t('syshealth.warnShort')} ×`, 0.1)}{field('srv_load_crit', `${t('syshealth.load')} ${t('syshealth.critShort')} ×`, 0.1)}
            {field('srv_cycles', t('syshealth.cycles'))}
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={form.srv_alert_enabled === '1'} onChange={e => setForm(f => ({ ...f, srv_alert_enabled: e.target.checked ? '1' : '0' }))} />
            {t('syshealth.alertOn')}
          </label>
          <div className="flex gap-2 justify-end">
            <Button variant="secondary" onClick={() => setEdit(false)} disabled={save.isPending}>{t('common.cancel')}</Button>
            <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending}>{t('syshealth.thSave')}</Button>
          </div>
        </div>
      )}
    </Card>
  );
}

/** Tes koneksi: database, WebSocket, pekerjaan latar, dan (opsional) port CLI tiap OLT. Hanya baca. */
function ConnectionTestCard() {
  const { t } = useTranslation();
  const [res, setRes] = useState<SelfCheckResult | null>(null);
  const run = useMutation({
    mutationFn: () => api.systemSelfCheck(true),
    onSuccess: setRes,
    onError: (e) => toast.error((e as Error).message),
  });
  const row = (label: string, ok: boolean, detail?: string) => (
    <div className="flex items-center justify-between gap-3 py-2 text-sm">
      <span className="min-w-0 truncate">{label}</span>
      <span className="flex items-center gap-2 shrink-0 text-xs text-tx3">
        {detail && <span className="max-w-[160px] truncate">{detail}</span>}
        <Badge variant={ok ? 'success' : 'danger'}>{ok ? t('syshealth.connOk') : t('syshealth.connFail')}</Badge>
      </span>
    </div>
  );
  const c = res?.checks;
  return (
    <Card title={t('syshealth.connTest')} icon={<Wifi size={16} />}>
      <div className="flex flex-wrap items-center justify-between gap-3 mb-2">
        <p className="text-xs text-tx3 flex-1 min-w-[200px]">{t('syshealth.connHint')}</p>
        <Button variant="primary" onClick={() => run.mutate()} loading={run.isPending}>{t('syshealth.connRun')}</Button>
      </div>
      {c && (
        <div className="divide-y divide-brd">
          {row(t('syshealth.connDb'), c.database.ok, `${c.database.ms} ms`)}
          {row(t('syshealth.connWs'), c.websocket.ok, c.websocket.ok ? `${c.websocket.ms} ms` : c.websocket.error)}
          {row(t('syshealth.connJobs'), c.jobs.ok, c.jobs.ok ? undefined : c.jobs.late?.join(', '))}
          {c.olts && (
            <>
              <div className="pt-2 pb-1 text-xs font-semibold text-tx2">
                {t('syshealth.connOlts')} · {c.olts.total - c.olts.down}/{c.olts.total} {t('syshealth.connReachable')}
              </div>
              {c.olts.items.map(o => o.skipped
                ? <div key={o.id} className="flex items-center justify-between py-1.5 text-xs text-tx3"><span className="truncate">{o.name}</span><span>{t('syshealth.connSkipped')}</span></div>
                : <div key={o.id}>{row(`${o.name} (${o.ip}:${o.port})`, !!o.ok, o.ok ? `${o.ms} ms` : o.error)}</div>)}
            </>
          )}
        </div>
      )}
    </Card>
  );
}

const rate = (bps: number) => bps >= 1048576 ? `${(bps / 1048576).toFixed(1)} MB/s` : `${Math.round(bps / 1024)} KB/s`;

/** Pemakaian CPU/memori proses NMS per job latar (dasar keputusan migrasi bertahap ke Rust). */
function ProcessCard({ proc }: { proc: ProcessStats }) {
  const { t } = useTranslation();
  if (!proc.available) {
    return <Card title={t('syshealth.proc')} icon={<Cpu size={16} />}><p className="text-sm text-tx3">{proc.error || t('syshealth.noPsutil')}</p></Card>;
  }
  const rows = (proc.threads ?? []).filter(r => (r.cpu_pct ?? 0) > 0 || r.cpu_seconds >= 1).slice(0, 12);
  const top = Math.max(1, ...rows.map(r => r.cpu_pct ?? 0));
  return (
    <Card title={t('syshealth.proc')} icon={<Cpu size={16} />}
      action={<span className="text-xs text-tx3 tabular-nums">{t('syshealth.procWindow', { s: Math.round(proc.window_seconds ?? 0) })}</span>}>
      <p className="text-xs text-tx3 mb-3">{t('syshealth.procHint')}</p>
      <div className="mb-3 flex flex-wrap gap-x-6 gap-y-1 text-sm">
        <span>{t('syshealth.procCpu')} <strong className="tabular-nums">{proc.cpu_pct_total ?? 0}%</strong> <span className="text-xs text-tx3">/ {(proc.cpus ?? 1) * 100}%</span></span>
        <span>RAM <strong className="tabular-nums">{mb(proc.rss ?? 0)}</strong></span>
        <span>{t('syshealth.procUptime')} <strong>{age(proc.uptime_seconds, t)}</strong></span>
      </div>
      <div className="divide-y divide-line">
        {rows.length === 0 && <p className="py-2 text-sm text-tx3">{t('syshealth.procIdle')}</p>}
        {rows.map(r => (
          <div key={r.name} className="grid grid-cols-[minmax(0,1fr)_64px] items-center gap-3 py-1.5 text-sm">
            <div className="min-w-0">
              <div className="flex items-baseline justify-between gap-2">
                <span className="truncate font-mono text-xs">{r.name}{r.threads > 1 ? ` ×${r.threads}` : ''}</span>
                <span className="flex-shrink-0 text-[11px] text-tx3 tabular-nums">{t('syshealth.procTotal', { s: Math.round(r.cpu_seconds) })}</span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-glass">
                <div className="h-full rounded-full bg-accent" style={{ width: `${Math.min(100, ((r.cpu_pct ?? 0) / top) * 100)}%` }} />
              </div>
            </div>
            <strong className="text-right tabular-nums">{r.cpu_pct ?? '—'}%</strong>
          </div>
        ))}
      </div>
      {(proc.top ?? []).length > 0 && (
        <div className="mt-3 border-t border-line pt-2">
          <div className="mb-1 flex items-baseline justify-between gap-2">
            <span className="text-xs font-medium text-tx2">{t('syshealth.procTop')}</span>
            {proc.iowait_pct != null && <span className={cn('text-xs tabular-nums', proc.iowait_pct >= 10 ? 'text-warning' : 'text-tx3')}>{t('syshealth.procIowait', { p: proc.iowait_pct })}</span>}
          </div>
          <p className="mb-2 text-xs text-tx3">{t('syshealth.procTopHint')}</p>
          {proc.cpu_breakdown && (
            <div className="mb-2 flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums">
              {(['user', 'system', 'irq', 'steal', 'iowait'] as const).filter(k => proc.cpu_breakdown![k] != null).map(k => {
                const v = proc.cpu_breakdown![k] as number;
                const warn = (k === 'steal' && v >= 5) || (k === 'iowait' && v >= 10) || (k === 'irq' && v >= 15);
                return <span key={k} className={warn ? 'text-warning font-medium' : 'text-tx2'}>{t(`syshealth.cpu_${k}`)} {v}%</span>;
              })}
            </div>
          )}
          {proc.disk && (
            <p className={cn('mb-2 text-xs tabular-nums', (proc.disk.util_pct ?? 0) >= 70 ? 'text-warning font-medium' : 'text-tx2')}>
              {t('syshealth.diskLine', { r: rate(proc.disk.read_bps), w: rate(proc.disk.write_bps) })}{proc.disk.util_pct != null ? ` · ${t('syshealth.diskBusy', { p: proc.disk.util_pct })}` : ''}
            </p>
          )}
          <div className="divide-y divide-line text-sm">
            {proc.top!.map(r => (
              <div key={r.name} className="flex items-center justify-between gap-3 py-1">
                <span className="min-w-0 truncate font-mono text-xs">{r.name}{r.procs > 1 ? ` ×${r.procs}` : ''}</span>
                {r.write_bps != null && r.write_bps >= 1024 && <span className="flex-shrink-0 text-xs tabular-nums text-warning">{t('syshealth.procWrite', { w: rate(r.write_bps) })}</span>}
                <span className="flex-shrink-0 text-xs tabular-nums text-tx3">{mb(r.rss)}</span>
                <strong className="w-14 flex-shrink-0 text-right tabular-nums">{r.cpu_pct}%</strong>
              </div>
            ))}
          </div>
        </div>
      )}
      {(proc.children ?? []).length > 0 && (
        <div className="mt-3 border-t border-line pt-2 text-xs text-tx2">
          {proc.children!.map(c => <div key={c.pid} className="flex justify-between gap-2"><span className="font-mono">{c.name}</span><span className="tabular-nums">{c.cpu_pct}% · {mb(c.rss)}</span></div>)}
        </div>
      )}
    </Card>
  );
}

/** Status job latar belakang + backup (DB, salinan luar server, konfigurasi OLT). Hanya super admin. */
export function SystemHealth() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [target, setTarget] = useState<Target | null>(null);
  const [keep, setKeep] = useState(7);
  const fileRef = useRef<HTMLInputElement>(null);
  const { data } = useQuery({ queryKey: ['system-health'], queryFn: api.systemHealth, refetchInterval: 60_000 });
  const backup = useMutation({
    mutationFn: api.systemBackupDb,
    onSuccess: (r) => {
      toast.success(r.remote_uploaded ? t('syshealth.backupOkRemote') : t('syshealth.backupOk'));
      qc.invalidateQueries({ queryKey: ['system-health'] });
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const auto = useMutation({
    mutationFn: (enabled: boolean) => api.systemBackupAuto(enabled),
    onSuccess: (r) => {
      toast.success(r.auto_enabled ? t('syshealth.autoOn') : t('syshealth.autoOff'));
      qc.invalidateQueries({ queryKey: ['system-health'] });
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const del = useMutation({
    mutationFn: (name: string) => api.systemDeleteBackup(name),
    onSuccess: (r) => { toast.success(t('syshealth.deleted', { size: mb(r.freed_bytes) })); qc.invalidateQueries({ queryKey: ['system-health'] }); },
    onError: (e) => toast.error((e as Error).message),
  });
  const cleanup = useMutation({
    mutationFn: (n: number) => api.systemCleanupBackups(n),
    onSuccess: (r) => { toast.success(t('syshealth.cleanupDone', { n: r.deleted, size: mb(r.freed_bytes) })); qc.invalidateQueries({ queryKey: ['system-health'] }); },
    onError: (e) => toast.error((e as Error).message),
  });
  const askDelete = async (name: string, size: number, isLast: boolean) => {
    const ok = await confirm({ title: t('syshealth.deleteTitle'), message: t(isLast ? 'syshealth.deleteLastMsg' : 'syshealth.deleteMsg', { name, size: mb(size) }), variant: 'danger', confirmLabel: t('syshealth.delete') });
    if (ok) del.mutate(name);
  };
  const askCleanup = async () => {
    const ok = await confirm({ title: t('syshealth.cleanupTitle'), message: t('syshealth.cleanupMsg', { keep }), variant: 'danger', confirmLabel: t('syshealth.cleanupBtn') });
    if (ok) cleanup.mutate(keep);
  };
  if (!data?.success) return null;
  const { jobs, backup: b } = data;
  const remote = b.remote;
  return (
    <>
      {data.server && <ServerCard server={data.server} />}
      {data.process && <ProcessCard proc={data.process} />}
      <ConnectionTestCard />
      <Card title={t('syshealth.jobs')} icon={<Activity size={16} />}>
        <p className="text-xs text-tx3 mb-3">{t('syshealth.jobsHint')}</p>
        <div className="divide-y divide-brd">
          {jobs.map(j => (
            <div key={j.name} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span className="min-w-0 truncate">{j.title}</span>
              <span className="flex items-center gap-2 shrink-0 text-xs text-tx3">
                {j.age_seconds == null ? <Badge>{t('syshealth.noBeat')}</Badge>
                  : <><span>{age(j.age_seconds, t)}</span><Badge variant={j.ok ? 'success' : 'danger'}>{j.ok ? t('syshealth.running') : t('syshealth.stale')}</Badge></>}
              </span>
            </div>
          ))}
        </div>
      </Card>

      <Card title={t('syshealth.backup')} icon={<DatabaseBackup size={16} />}>
        <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
          <div className="text-sm">
            {b.db.latest
              ? <>{t('syshealth.latest')}: <strong>{age(b.db.latest.age_seconds, t)}</strong> {t('syshealth.ago')} ({mb(b.db.latest.size)}) · {b.db.count} {t('syshealth.files')}{b.db.total_bytes ? ` · ${t('syshealth.totalSize')} ${mb(b.db.total_bytes)}` : ''}</>
              : <span className="text-danger">{t('syshealth.noBackup')}</span>}
            {b.disk && <span className="text-xs text-tx3 ml-2">{t('syshealth.diskFree')} {b.disk.free_pct}%</span>}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" onClick={() => backup.mutate()} loading={backup.isPending}>{t('syshealth.backupNow')}</Button>
            <Button variant="secondary" icon={<Upload size={14} />} onClick={() => fileRef.current?.click()}>{t('syshealth.restoreUpload')}</Button>
            <input ref={fileRef} type="file" accept=".db" className="hidden"
              onChange={e => { const f = e.target.files?.[0]; if (f) setTarget({ kind: 'upload', file: f }); e.target.value = ''; }} />
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 text-sm mb-3">
          <div className="min-w-0">
            <div className="text-tx2">{t('syshealth.autoBackup')}</div>
            <p className="text-xs text-tx3">{b.auto_enabled ? t('syshealth.autoOnHint') : t('syshealth.autoOffHint')}</p>
          </div>
          <button type="button" role="switch" aria-checked={b.auto_enabled} aria-label={t('syshealth.autoBackup')}
            disabled={auto.isPending} onClick={() => auto.mutate(!b.auto_enabled)}
            className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${b.auto_enabled ? 'bg-accent' : 'bg-brd'}`}>
            <span className={`inline-block h-5 w-5 rounded-full bg-white shadow transition-transform ${b.auto_enabled ? 'translate-x-5' : 'translate-x-0.5'}`} />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-sm mb-3">
          <span className="text-tx2">{t('syshealth.offsite')}:</span>
          {!remote.configured ? <Badge variant="warning">{t('syshealth.offsiteOff')}</Badge>
            : remote.status === 'failed' ? <Badge variant="danger">{t('syshealth.offsiteFail')}</Badge>
            : <Badge variant="success">{remote.last_ok ? `${t('syshealth.offsiteOk')} ${remote.last_ok}` : t('syshealth.offsiteWait')}</Badge>}
          {remote.configured && <span className="text-xs text-tx3">{remote.target}</span>}
        </div>
        {!remote.configured && <p className="text-xs text-tx3 mb-3">{t('syshealth.offsiteHint')}</p>}
        {remote.status === 'failed' && remote.error && <p className="text-xs text-danger mb-3 break-all">{remote.error}</p>}

        {b.db.files.length > 0 && (
          <div className="mb-3">
            <div className="divide-y divide-brd max-h-72 overflow-y-auto">
              {b.db.files.map((f, i) => (
                <div key={f.name} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-1.5 text-xs">
                  <span className="min-w-0 truncate font-mono">{f.name}</span>
                  <span className="flex items-center gap-3 shrink-0 text-tx3">
                    {mb(f.size)}
                    <a className="text-accent inline-flex items-center gap-1" href={`/api/system/backups/${encodeURIComponent(f.name)}`} download><Download size={12} />{t('syshealth.download')}</a>
                    {f.name.endsWith('.db') && <button type="button" className="text-danger inline-flex items-center gap-1" onClick={() => setTarget({ kind: 'server', name: f.name })}><RotateCcw size={12} />{t('syshealth.restore')}</button>}
                    <button type="button" className="text-danger inline-flex items-center gap-1 disabled:opacity-50" disabled={del.isPending}
                      aria-label={`${t('syshealth.delete')} ${f.name}`} onClick={() => askDelete(f.name, f.size, b.db.count === 1 && i === 0)}><Trash2 size={12} />{t('syshealth.delete')}</button>
                  </span>
                </div>
              ))}
            </div>
            {b.db.count > b.db.files.length && <p className="text-xs text-tx3 mt-1">{t('syshealth.moreFiles', { n: b.db.count - b.db.files.length })}</p>}
            {b.db.count > 1 && (
              <div className="flex flex-wrap items-center gap-2 mt-2 text-xs">
                <span className="text-tx2">{t('syshealth.cleanupKeep')}</span>
                <select aria-label={t('syshealth.cleanupKeep')} value={keep} onChange={e => setKeep(Number(e.target.value))} className="input-field !h-8 !py-0 w-20">
                  {[1, 3, 7, 14, 24, 48].map(n => <option key={n} value={n}>{n}</option>)}
                </select>
                <span className="text-tx2">{t('syshealth.cleanupNewest')}</span>
                <Button variant="danger" icon={<Trash2 size={12} />} onClick={askCleanup} loading={cleanup.isPending}>{t('syshealth.cleanupBtn')}</Button>
              </div>
            )}
            <p className="text-xs text-tx3 mt-1">{t('syshealth.deleteLocalNote')}</p>
          </div>
        )}

        {b.olt.length > 0 && (
          <>
            <h4 className="text-xs font-semibold text-tx2 mb-1">{t('syshealth.oltBackup')}</h4>
            <div className="divide-y divide-brd">
              {b.olt.map(o => (
                <div key={o.olt_id} className="flex items-center justify-between gap-3 py-1.5 text-xs">
                  <span className="min-w-0 truncate">{o.name}</span>
                  <span className="flex items-center gap-2 shrink-0 text-tx3">
                    {o.age_hours == null ? t('syshealth.never') : `${age(Math.round(o.age_hours * 3600), t)} ${t('syshealth.ago')}`}
                    <Badge variant={o.stale ? 'danger' : 'success'}>{o.stale ? t('syshealth.stale') : t('syshealth.running')}</Badge>
                  </span>
                </div>
              ))}
            </div>
          </>
        )}
      </Card>
      <RestoreDialog target={target} onClose={() => setTarget(null)} />
    </>
  );
}
