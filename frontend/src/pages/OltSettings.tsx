import { useState, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { api, type OltInfo } from '../lib/api';
import { useAuth } from '../stores/auth';
import { OltDeviceArt } from '../components/OltDeviceArt';
import { OltCard } from '../components/olt/OltCard';
import { OnuBar } from '../components/olt/OnuBar';
import { useHasPerm } from '../hooks/useHasPerm';
import { cn, formatDate } from '../lib/utils';
import { toast } from '../components/Toast';
import { confirm } from '../components/ConfirmDialog';
import {
  Server, Plus, RefreshCw, Settings, Trash2, Edit3,
  Thermometer, Clock, CheckCircle, XCircle, Loader2,
  Activity, Network, Terminal, X, Save, Download, ArrowRightLeft, CheckSquare, Square, Package, Power,
  History, ToggleLeft, ToggleRight, HardDriveDownload, Globe, Minus,
} from 'lucide-react';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Button, Card, EmptyState, Modal, Input, Select, ActionMenu, type ActionItem } from '../components/ui';

export function OltSettings() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { user } = useAuth();
  const isSuperAdmin = !!user?.is_super_admin;
  const hasPerm = useHasPerm();
  const canManage = hasPerm('settings_ip_olts');
  const [modal, setModal] = useState<{ mode: 'add' | 'edit'; olt?: OltInfo } | null>(null);
  const [syncingId, setSyncingId] = useState<number | null>(null);
  const [syncProgress, setSyncProgress] = useState(0);
  const [syncMessage, setSyncMessage] = useState('');
  const [syncingAll, setSyncingAll] = useState(false);
  const [migrateOlt, setMigrateOlt] = useState<{ oltId: number; oltName: string } | null>(null);
  const [ponCtlOlt, setPonCtlOlt] = useState<{ oltId: number; oltName: string } | null>(null);
  const [crossMigrateOlt, setCrossMigrateOlt] = useState<{ oltId: number; oltName: string } | null>(null);
  const [writingId, setWritingId] = useState<number | null>(null);
  const [discoveringId, setDiscoveringId] = useState<number | null>(null);
  const [backupOlt, setBackupOlt] = useState<{ id: number; name: string } | null>(null);
  const [view, setViewState] = useState<'cards' | 'table'>(() => { try { return localStorage.getItem('olt-list-view') === 'table' ? 'table' : 'cards'; } catch { return 'cards'; } });
  const setView = (v: 'cards' | 'table') => { setViewState(v); try { localStorage.setItem('olt-list-view', v); } catch { /* abaikan */ } };

  const { data, isLoading, refetch } = useQuery({
    queryKey: ['olts'],
    queryFn: api.dashboard,
    refetchInterval: syncingId || syncingAll ? 3000 : 30000,
  });
  const olts = data?.olts || [];
  const subInfo = data?.subscription;

  // Check sync status on mount — detect already-running syncs (e.g. from auto-sync or another session)
  useEffect(() => {
    if (!olts.length) return;
    (async () => {
      for (const olt of olts) {
        try {
          const s = await api.syncStatus(olt.id);
          if (s.status === 'running') {
            setSyncingId(olt.id);
            setSyncProgress(s.progress || 0);
            setSyncMessage(s.message || t('olts.syncing'));
            break;
          }
        } catch { /* ignore */ }
      }
    })();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const deleteMutation = useMutation({
    mutationFn: async (id: number) => {
      const olt = olts.find(o => o.id === id);
      const ok = await confirm({
        title: t('olts.deleteTitle'),
        message: t('olts.deleteMsg', { name: olt?.name }),
        confirmLabel: t('common.delete'), variant: 'danger',
      });
      if (!ok) throw new Error('cancelled');
      const res = await fetch(`/api/olt/${id}`, { method: 'DELETE', credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) throw new Error(data.message || t('olts.deleteFailed', { status: res.status }));
      return data;
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['olts'] }); toast.success(t('olts.deleted')); },
    onError: (e: Error) => { if (e.message !== 'cancelled') toast.error(e.message); },
  });

  const writeConfigMutation = useMutation({
    mutationFn: async (oltId: number) => {
      const olt = olts.find(o => o.id === oltId);
      const ok = await confirm({
        title: t('olts.saveConfigTitle', { name: olt?.name || 'OLT' }),
        message: t('olts.saveConfigMsg'),
        confirmLabel: t('olts.saveConfig'), variant: 'warning',
      });
      if (!ok) throw new Error('cancelled');
      setWritingId(oltId);
      const res = await fetch(`/api/olt/${oltId}/write-config`, { method: 'POST', credentials: 'include' });
      return res.json();
    },
    onSuccess: (d: { success: boolean; message?: string }) => { toast.success(d.message || t('olts.configSaved')); },
    onError: (e: Error) => { if (e.message !== 'cancelled') toast.error(t('olts.saveConfigFailed')); },
    onSettled: () => setWritingId(null),
  });

  const discoverSlotsMutation = useMutation({
    mutationFn: async (oltId: number) => {
      setDiscoveringId(oltId);
      return api.discoverSlots(oltId);
    },
    onSuccess: (d) => {
      toast.success(d.message || t('olts.slotsDiscovered'));
      qc.invalidateQueries({ queryKey: ['olts'] });
    },
    onError: (e: Error) => { toast.error(e.message || t('olts.discoveryFailed')); },
    onSettled: () => setDiscoveringId(null),
  });

  const exportConfig = async (oltId: number) => {
    try {
      const res = await fetch(`/api/olt/${oltId}/backup-config`, { method: 'POST', credentials: 'include' });
      if (!res.ok) { const d = await res.json(); toast.error(d.message || t('olts.exportFailed')); return; }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = res.headers.get('Content-Disposition')?.split('filename=')[1] || `olt_${oltId}_backup.cfg`;
      a.click();
      URL.revokeObjectURL(url);
      toast.success(t('olts.exported'));
    } catch { toast.error(t('olts.exportFailed')); }
  };

  const syncMutation = useMutation({
    mutationFn: async (oltId: number) => {
      const olt = olts.find(o => o.id === oltId);
      const ok = await confirm({
        title: t('olts.syncTitle', { name: olt?.name || 'OLT' }),
        message: t('olts.syncMsg'),
        confirmLabel: t('olts.startSync'), variant: 'warning',
      });
      if (!ok) throw new Error('cancelled');
      return api.syncOlt(oltId);
    },
    onSuccess: (d, oltId) => {
      setSyncingId(oltId); setSyncProgress(0); setSyncMessage(d?.message || t('olts.startingSync'));
      toast.success(d?.message || t('olts.syncStarted'));
    },
    onError: (e: Error) => { if (e.message !== 'cancelled') toast.error(t('olts.syncFailed', { msg: e.message })); },
  });

  // Poll sync status
  useEffect(() => {
    if (!syncingId) return;
    const interval = setInterval(async () => {
      try {
        const s = await api.syncStatus(syncingId);
        setSyncProgress(s.progress || 0);
        setSyncMessage(s.message || '');
        if (s.status === 'completed' || s.status === 'error' || s.status === 'skipped' || s.status === 'interrupted') {
          clearInterval(interval); setSyncingId(null);
          if (s.status === 'completed') toast.success(t('olts.syncCompleted'));
          else if (s.status === 'error') toast.error(t('olts.syncFailed', { msg: s.message || '' }));
          else toast.info(s.message || t('olts.syncSkipped'));
          qc.invalidateQueries({ queryKey: ['olts'] });
        }
      } catch { /* ignore */ }
    }, 2000);
    return () => clearInterval(interval);
  }, [syncingId, qc]);

  const syncAllMutation = useMutation({
    mutationFn: async () => {
      const ok = await confirm({
        title: t('olts.syncAllTitle'),
        message: t('olts.syncAllMsg', { count: olts.length }),
        confirmLabel: t('olts.syncAll'),
        variant: 'warning',
      });
      if (!ok) throw new Error('cancelled');
      return api.syncAllOlts();
    },
    onSuccess: () => {
      setSyncingAll(true);
      toast.success(t('olts.syncAllStarted'));
    },
    onError: (e: Error) => { if (e.message !== 'cancelled') toast.error(t('olts.syncAllFailed')); },
  });

  // Poll all OLTs sync status
  useEffect(() => {
    if (!syncingAll) return;
    const interval = setInterval(async () => {
      try {
        const allDone = await Promise.all(olts.map(o => api.syncStatus(o.id)));
        const anyRunning = allDone.some(s => s.status === 'running');
        if (!anyRunning) {
          clearInterval(interval);
          setSyncingAll(false);
          const anyError = allDone.some(s => s.status === 'error');
          if (anyError) toast.error(t('olts.someFailed'));
          else toast.success(t('olts.allSynced'));
          qc.invalidateQueries({ queryKey: ['olts'] });
        }
      } catch { /* ignore */ }
    }, 3000);
    return () => clearInterval(interval);
  }, [syncingAll, olts, qc]);

  if (isLoading) return <div className="animate-pulse surface-card h-64" />;

  // Aksi per OLT (redesign Fase 2): Sync & Konfigurasi tetap sebagai ikon,
  // sisanya di menu "Lainnya" berlabel; Hapus dipisah sebagai aksi merusak.
  const oltMenu = (olt: OltInfo): ActionItem[] => [
    { key: 'edit', label: t('olts.menuEdit'), icon: <Edit3 size={16} />, onClick: () => setModal({ mode: 'edit', olt }) },
    { key: 'save', label: writingId === olt.id ? t('olts.menuSaving') : t('olts.menuSave'), icon: <Save size={16} />, disabled: writingId === olt.id, onClick: () => writeConfigMutation.mutate(olt.id) },
    { key: 'export', label: t('olts.menuExport'), icon: <Download size={16} />, onClick: () => exportConfig(olt.id) },
    { key: 'backup', label: t('olts.menuBackup'), icon: <History size={16} />, onClick: () => setBackupOlt({ id: olt.id, name: olt.name }) },
    { key: 'discover', label: discoveringId === olt.id ? t('olts.menuDiscovering') : t('olts.menuDiscover'), icon: <Server size={16} />, disabled: discoveringId === olt.id, onClick: () => discoverSlotsMutation.mutate(olt.id) },
    { key: 'pon', label: t('olts.menuPon'), icon: <Power size={16} />, onClick: () => setPonCtlOlt({ oltId: olt.id, oltName: olt.name }) },
    { key: 'migrate', label: t('olts.menuMigrate'), icon: <ArrowRightLeft size={16} />, onClick: () => setMigrateOlt({ oltId: olt.id, oltName: olt.name }) },
    { key: 'cross', label: t('olts.menuCross'), icon: <Globe size={16} />, onClick: () => setCrossMigrateOlt({ oltId: olt.id, oltName: olt.name }) },
    { key: 'delete', label: t('olts.menuDelete'), icon: <Trash2 size={16} />, danger: true, onClick: () => deleteMutation.mutate(olt.id) },
  ];

  return (
    <PageContainer className="animate-fade-in">
      <PageHeader
        title={isSuperAdmin ? t('olts.titleOverview') : t('olts.title')}
        description={isSuperAdmin ? t('olts.subtitleOverview') : t('olts.subtitle')}
        action={
          <div className="flex items-center gap-2 w-full sm:w-auto">
            {canManage && (
              <Button variant="accent" className="flex-1 sm:flex-none justify-center"
                icon={<RefreshCw size={16} className={syncingAll ? 'animate-spin' : ''} />}
                disabled={syncingAll || syncingId !== null} onClick={() => syncAllMutation.mutate()}>
                {t('olts.syncAll')}
              </Button>
            )}
            {canManage && (
              <Button variant="primary" className="flex-1 sm:flex-none justify-center"
                icon={<Plus size={16} />} onClick={() => setModal({ mode: 'add' })}>
                {t('olts.addOlt')}
              </Button>
            )}
          </div>
        }
      />

      {/* OLT Limit Info for tenant users */}
      {canManage && subInfo && (
        <Card className={subInfo.remaining_olts === 0 ? 'border-danger/30' : 'border-accent/20'} bodyClassName="p-3 md:p-4">
          <div className="flex flex-col sm:flex-row sm:flex-wrap items-start sm:items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className={cn('w-9 h-9 rounded-lg flex items-center justify-center flex-shrink-0',
                subInfo.remaining_olts === 0 ? 'bg-danger/15 text-danger' : 'bg-accent/15 text-accent')}>
                <Package size={18} />
              </div>
              <div>
                <div className="text-sm font-semibold">{t('olts.limitTitle', { pkg: subInfo.package_name })}</div>
                <div className="text-xs text-tx3">
                  {subInfo.remaining_olts > 0
                    ? t('olts.limitRemaining', { remaining: subInfo.remaining_olts, max: subInfo.max_olts })
                    : t('olts.limitReached')}
                </div>
              </div>
            </div>
            <div className="flex items-center gap-4 self-start sm:self-auto">
              <div className="text-center">
                <div className="text-[11px] text-tx3">{t('olts.used')}</div>
                <div className={cn('text-lg font-bold', subInfo.remaining_olts === 0 ? 'text-danger' : 'text-tx1')}>{subInfo.used_olts}</div>
              </div>
              <div className="text-tx3 text-xl">/</div>
              <div className="text-center">
                <div className="text-[11px] text-tx3">{t('olts.max')}</div>
                <div className="text-lg font-bold text-tx1">{subInfo.max_olts}</div>
              </div>
              <div className="text-center">
                <div className="text-[11px] text-tx3">{t('olts.remaining')}</div>
                <div className={cn('text-lg font-bold', subInfo.remaining_olts === 0 ? 'text-danger' : 'text-success')}>{subInfo.remaining_olts}</div>
              </div>
            </div>
          </div>
        </Card>
      )}

      {/* Sync Progress Banner */}
      {syncingId && (
        <Card className="border-accent/30 animate-fade-in" bodyClassName="p-3 md:p-4">
          <div className="flex items-center gap-2 md:gap-3 mb-2 md:mb-3">
            <Loader2 size={18} className="text-accent animate-spin flex-shrink-0" />
            <div className="flex-1 min-w-0">
              <div className="text-sm font-medium">{t('olts.syncingOlt')}</div>
              <div className="text-xs text-tx3 truncate">{syncMessage}</div>
            </div>
            <div className="text-base md:text-lg font-bold text-accent flex-shrink-0">{syncProgress}%</div>
          </div>
          <div className="h-2 rounded-full overflow-hidden bg-glass">
            <div className="h-full bg-accent rounded-full transition-all duration-500" style={{ width: `${syncProgress}%` }} />
          </div>
        </Card>
      )}

      {/* Ringkasan + pilihan tampilan (gaya SmartOLT) */}
      {olts.length > 0 && (() => {
        const sum = olts.reduce((a, o) => ({
          total: a.total + (o.total_onu || 0), online: a.online + (o.online_onu || 0), los: a.los + (o.los_onu || 0),
          dyinggasp: a.dyinggasp + (o.dyinggasp_onu || 0), offline: a.offline + (o.offline_onu || 0), oltOnline: a.oltOnline + (o.is_online ? 1 : 0),
        }), { total: 0, online: 0, los: 0, dyinggasp: 0, offline: 0, oltOnline: 0 });
        return (
          <div className="surface-card flex flex-wrap items-center gap-x-8 gap-y-3 p-4">
            <div><div className="text-xs text-tx3">OLT</div>
              <div className="text-2xl font-bold tabular-nums">{sum.oltOnline}<span className="text-base text-tx3">/{olts.length}</span> <span className="text-xs font-normal text-tx3">{t('oltx.oltOnline')}</span></div></div>
            <div><div className="text-xs text-tx3">{t('oltx.onuTotal')}</div><div className="text-2xl font-bold tabular-nums">{sum.total}</div></div>
            <OnuBar className="min-w-[220px] flex-1" counts={sum} />
            <div className="inline-flex overflow-hidden rounded border text-xs" role="group" aria-label={t('oltx.viewMode')} style={{ borderColor: 'var(--border-hover)' }}>
              {(['cards', 'table'] as const).map(v => (
                <button key={v} type="button" onClick={() => setView(v)} aria-pressed={view === v}
                  className={cn('px-3 py-1.5 transition-colors', view === v ? 'bg-accent/15 font-semibold text-accent' : 'text-tx2 hover:bg-glass-hover')}>
                  {v === 'cards' ? t('oltx.viewCards') : t('oltx.viewTable')}
                </button>
              ))}
            </div>
          </div>
        );
      })()}

      {view === 'cards' ? (
        olts.length === 0 ? (
          <Card bodyClassName="p-0"><EmptyState icon={Server} title={t('olts.emptyTitle')} description={canManage ? t('olts.emptyDesc') : undefined} /></Card>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">
            {olts.map(olt => (
              <OltCard key={olt.id} olt={olt} canManage={canManage} menu={oltMenu(olt)}
                syncing={syncingId === olt.id ? { progress: syncProgress, message: syncMessage } : null}
                onSync={() => syncMutation.mutate(olt.id)}
                onConfigure={() => navigate(`/dashboard/settings/olts/${olt.id}/config`)} />
            ))}
          </div>
        )
      ) : (
      <Card title={t('olts.listTitle')} icon={<Server size={16} />} bodyClassName="p-0" className="overflow-hidden">
        {/* Desktop Table */}
        <div className="hidden md:block overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-brd">
                <th className="px-4 py-3 text-left text-xs font-medium text-tx3">#</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-tx3">{t('olts.colDevice')}</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-tx3">{t('olts.colInfo')}</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-tx3">{t('olts.colSync')}</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-tx3">{t('olts.colConn')}</th>
                <th className="px-4 py-3 text-right text-xs font-medium text-tx3">{t('olts.colAction')}</th>
              </tr>
            </thead>
            <tbody>
              {olts.map((olt, i) => (
                <tr key={olt.id} className="border-b border-brd/50 hover:bg-glass/50 transition-colors">
                  <td className="px-4 py-3 text-tx3">{i + 1}</td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-3">
                      <OltDeviceArt vendor={olt.vendor} model={olt.model} cards={olt.cards} online={olt.is_online}
                        problems={(olt.offline_onu || 0) + (olt.los_onu || 0) > 0} imageUrl={olt.image_url} className="w-[72px] h-[44px]" />
                      <div>
                        <div className="flex items-center gap-1.5">
                          <span className="font-semibold text-sm">{olt.name}</span>
                          <span className="px-1.5 py-0.5 rounded bg-glass border border-brd text-[11px] font-mono text-tx2">
                            {(olt.vendor || 'zte').toUpperCase()}
                          </span>
                        </div>
                        <div className="text-xs text-tx3 font-mono">{olt.ip_address}</div>
                        <div className="text-xs text-tx3">{olt.model}{olt.firmware_version ? ` | ${olt.firmware_version}` : ''}</div>
                      </div>
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
                      <span className="flex items-center gap-1"><Thermometer size={12} className="text-warning" /> <strong>{olt.temperature ?? 'N/A'}°C</strong></span>
                      <span className="flex items-center gap-1"><Server size={12} className="text-tx3" /> <strong>{olt.total_onu}</strong> ONU</span>
                    </div>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-tx3 mt-1">
                      <span>{olt.model}</span>
                      <span className="flex items-center gap-1"><Clock size={11} /> {formatDate(olt.last_sync)}</span>
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    {syncingId === olt.id ? (
                      <div>
                        <div className="flex items-center gap-2 mb-1">
                          <Loader2 size={12} className="text-accent animate-spin" />
                          <span className="text-xs text-accent font-medium">{syncProgress}%</span>
                        </div>
                        <div className="w-28 h-1.5 rounded-full overflow-hidden bg-glass">
                          <div className="h-full bg-accent rounded-full transition-all" style={{ width: `${syncProgress}%` }} />
                        </div>
                        <div className="text-xs text-tx3 mt-1 truncate max-w-[150px]">{syncMessage}</div>
                      </div>
                    ) : olt.last_sync ? (
                      <div>
                        <div className="flex items-center gap-1 text-xs text-success mb-1">
                          <CheckCircle size={12} /> 100% Completed
                        </div>
                        <div className="text-xs text-tx3"><Clock size={11} className="inline" /> {formatDate(olt.last_sync)}</div>
                      </div>
                    ) : (
                      <span className="text-xs text-tx3">{t('olts.neverSynced')}</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-col gap-1.5">
                      <ConnectionBadge icon={<Terminal size={11} />} label={olt.ssh_enabled ? 'SSH' : 'CLI'}
                        connected={olt.telnet_status === 'connected'} />
                      <ConnectionBadge icon={<Network size={11} />} label="SNMP"
                        connected={olt.snmp_status === 'connected'} />
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap items-center justify-end gap-1">
                      {canManage && <ActionBtn icon={<RefreshCw size={14} />} title={t('olts.sync')} onClick={() => syncMutation.mutate(olt.id)} />}
                {canManage && <ActionBtn icon={<Settings size={14} />} title={t('olts.configure')} onClick={() => navigate(`/dashboard/settings/olts/${olt.id}/config`)} />}
                {canManage && <ActionMenu iconOnly title={olt.name} actions={oltMenu(olt)} />}
                      {!canManage && <span className="text-xs text-tx3 px-2">{t('olts.viewOnly')}</span>}
                    </div>
                  </td>
                </tr>
              ))}
              {olts.length === 0 && (
                <tr><td colSpan={6}>
                  <EmptyState icon={Server} title={t('olts.emptyTitle')}
                    description={canManage ? t('olts.emptyDesc') : undefined} />
                </td></tr>
              )}
            </tbody>
          </table>
        </div>
        {/* Mobile Cards */}
        <div className="md:hidden divide-y divide-brd/50">
          {olts.map((olt, i) => (
            <div key={olt.id} className="p-4 space-y-3">
              <div className="flex items-center gap-3">
                <span className="text-tx3 text-xs flex-shrink-0">{i + 1}</span>
                <OltDeviceArt vendor={olt.vendor} model={olt.model} cards={olt.cards} online={olt.is_online}
                  problems={(olt.offline_onu || 0) + (olt.los_onu || 0) > 0} imageUrl={olt.image_url} className="w-[60px] h-[36px]" />
                <div className="flex-1 min-w-0">
                  <div className="font-semibold text-sm truncate">{olt.name}</div>
                  <div className="text-xs text-tx3 truncate">{olt.ip_address} • {olt.model}</div>
                </div>
                <span className={cn('px-2 py-0.5 rounded text-[11px] font-medium flex-shrink-0', olt.is_online ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger')}>
                  {olt.is_online ? t('common.online') : t('common.offline')}
                </span>
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
                <span className="flex items-center gap-1"><Thermometer size={12} className="text-warning" /> <strong>{olt.temperature ?? 'N/A'}°C</strong></span>
                <span className="flex items-center gap-1"><Server size={12} className="text-tx3" /> <strong>{olt.total_onu}</strong> ONU</span>
                <span className="flex items-center gap-1"><Clock size={11} /> {formatDate(olt.last_sync)}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <ConnectionBadge icon={<Terminal size={11} />} label={olt.ssh_enabled ? 'SSH' : 'CLI'} connected={olt.telnet_status === 'connected'} />
                <ConnectionBadge icon={<Network size={11} />} label="SNMP" connected={olt.snmp_status === 'connected'} />
              </div>
              {syncingId === olt.id && (
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <Loader2 size={12} className="text-accent animate-spin" />
                    <span className="text-xs text-accent font-medium">{syncProgress}%</span>
                  </div>
                  <div className="h-1.5 rounded-full overflow-hidden bg-glass">
                    <div className="h-full bg-accent rounded-full transition-all" style={{ width: `${syncProgress}%` }} />
                  </div>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                {canManage && <ActionBtn icon={<RefreshCw size={16} />} title={t('olts.sync')} onClick={() => syncMutation.mutate(olt.id)} />}
                {canManage && <ActionBtn icon={<Settings size={16} />} title={t('olts.configure')} onClick={() => navigate(`/dashboard/settings/olts/${olt.id}/config`)} />}
                {canManage && <ActionMenu iconOnly title={olt.name} actions={oltMenu(olt)} />}
                {!canManage && <span className="text-xs text-tx3 px-2">{t('olts.viewOnly')}</span>}
              </div>
            </div>
          ))}
          {olts.length === 0 && (
            <EmptyState icon={Server} title={t('olts.emptyTitle')}
              description={canManage ? t('olts.emptyDesc') : undefined} />
          )}
        </div>
      </Card>

      )}

      {/* Backup History Modal */}
      {backupOlt && <BackupHistoryModal oltId={backupOlt.id} oltName={backupOlt.name} onClose={() => setBackupOlt(null)} />}

      {/* Add/Edit Modal */}
      {modal && <OltModal mode={modal.mode} olt={modal.olt} onClose={() => setModal(null)}
        onSuccess={() => { setModal(null); qc.invalidateQueries({ queryKey: ['olts'] }); refetch(); toast.success(modal.mode === 'add' ? t('olts.added') : t('olts.updated')); }} />}

      {/* Migrate ONU Modal */}
      {ponCtlOlt && <PonPortControlModal oltId={ponCtlOlt.oltId} oltName={ponCtlOlt.oltName} onClose={() => setPonCtlOlt(null)} />}
      {migrateOlt && <MigrateOnuModal oltId={migrateOlt.oltId} oltName={migrateOlt.oltName} onClose={() => setMigrateOlt(null)}
        onSuccess={() => { setMigrateOlt(null); qc.invalidateQueries({ queryKey: ['olts'] }); toast.success(t('olts.migrated')); }} />}

      {/* Cross-OLT Migrate Modal */}
      {crossMigrateOlt && <CrossOltMigrateModal sourceOltId={crossMigrateOlt.oltId} sourceOltName={crossMigrateOlt.oltName} allOlts={olts} onClose={() => setCrossMigrateOlt(null)}
        onSuccess={() => { setCrossMigrateOlt(null); qc.invalidateQueries({ queryKey: ['olts'] }); toast.success(t('olts.crossDone')); }} />}
    </PageContainer>
  );
}

/* ═══ Migrate ONU Modal ═══ */

function MigrateOnuModal({ oltId, oltName, onClose, onSuccess }: {
  oltId: number; oltName: string; onClose: () => void; onSuccess: () => void;
}) {
  const { t } = useTranslation();
  const [structure, setStructure] = useState<{ card: number; ports: number[] }[]>([]);
  const [sourceCard, setSourceCard] = useState('');
  const [sourcePon, setSourcePon] = useState('');
  const [onus, setOnus] = useState<Array<{ id: number; onu_id_str: string; serial_number: string; name: string; status: string }>>([]);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [targetCard, setTargetCard] = useState('');
  const [targetPon, setTargetPon] = useState('');
  const [onuIdMode, setOnuIdMode] = useState<'auto' | 'manual'>('auto');
  const [onuIdValue, setOnuIdValue] = useState('1');
  const [loading, setLoading] = useState(false);
  const [fetchingStruct, setFetchingStruct] = useState(true);
  const [fetchingOnus, setFetchingOnus] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number; results: Array<{ id: number; onu_id_str: string; success: boolean; message: string }> } | null>(null);

  useEffect(() => {
    fetch(`/api/olt/${oltId}/pon-structure`, { credentials: 'include' })
      .then(r => r.json())
      .then(d => { if (d.structure) setStructure(d.structure); setFetchingStruct(false); })
      .catch(() => setFetchingStruct(false));
  }, [oltId]);

  // Find port_id for selected source card/pon
  const sourcePorts = structure.find(s => s.card === Number(sourceCard))?.ports || [];
  const targetPorts = structure.find(s => s.card === Number(targetCard))?.ports || [];

  // When source card+pon selected, fetch ONUs from that PON port
  const loadOnus = async (card: string, pon: string) => {
    if (!card || !pon) { setOnus([]); return; }
    setFetchingOnus(true);
    setSelectedIds(new Set());
    setOnus([]);
    try {
      // Find OLTPort id by matching card/pon in port_name
      const portsRes = await fetch(`/api/olt/${oltId}/pon-ports`, { credentials: 'include' });
      const portsData = await portsRes.json();
      const match = (portsData.ports || []).find((p: Record<string, unknown>) => {
        const name = String(p.port_name || '');
        return name.includes(`/${card}/${pon}`);
      });
      if (match) {
        const pid = Number(match.id);
        const onuRes = await fetch(`/api/olt/${oltId}/pon-port/${pid}/onus`, { credentials: 'include' });
        const onuData = await onuRes.json();
        if (onuData.onus) setOnus(onuData.onus);
      }
    } catch { /* ignore */ }
    setFetchingOnus(false);
  };

  const toggleOnu = (id: number) => {
    setSelectedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const toggleAll = () => {
    if (selectedIds.size === onus.length) setSelectedIds(new Set());
    else setSelectedIds(new Set(onus.map(o => o.id)));
  };

  const doMigrate = async () => {
    if (selectedIds.size === 0 || !targetCard || !targetPon) { toast.error(t('migrate.selectFirst')); return; }
    const ids = Array.from(selectedIds);
    const ok = await confirm({
      title: t('migrate.confirmTitle'),
      message: t('migrate.confirmMsg', { count: ids.length, from: `${sourceCard}/${sourcePon}`, to: `${targetCard}/${targetPon}` }),
      confirmLabel: t('migrate.migrateAll'), variant: 'warning',
    });
    if (!ok) return;
    setLoading(true);
    setProgress({ done: 0, total: ids.length, results: [] });
    try {
      const res = await fetch(`/api/olt/${oltId}/migrate-batch`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ onu_ids: ids, card: Number(targetCard), pon: Number(targetPon), onu_id_mode: onuIdMode, onu_id_value: Number(onuIdValue) }),
      });
      const d = await res.json();
      if (d.details) {
        setProgress({ done: d.migrated + d.failed, total: d.total, results: d.details });
      }
      if (d.success) {
        toast.success(d.failed > 0 ? t('migrate.okPartial', { ok: d.migrated, failed: d.failed }) : t('migrate.ok', { ok: d.migrated }));
        onSuccess();
      } else {
        toast.error(d.message || t('migrate.failedCount', { failed: d.failed, total: d.total }));
      }
    } catch { toast.error(t('migrate.failed')); }
    setLoading(false);
  };

  return (
    <Modal open onClose={onClose} icon={<ArrowRightLeft size={16} />} title={t('migrate.title', { name: oltName })} size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" icon={<ArrowRightLeft size={14} />} loading={loading} disabled={selectedIds.size === 0 || !targetPon} onClick={doMigrate}>
            {loading ? t('migrate.migrating', { done: progress?.done ?? 0, total: progress?.total ?? 0 }) : (selectedIds.size > 0 ? t('migrate.migrateN', { n: selectedIds.size }) : t('migrate.migrateOnus'))}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
          {fetchingStruct ? (
            <div className="flex items-center justify-center py-8"><Loader2 size={20} className="animate-spin text-accent" /></div>
          ) : structure.length === 0 ? (
            <div className="text-center py-8 text-tx3 text-sm">{t('migrate.noPon')}</div>
          ) : (
            <>
              {/* Step 1: Select source PON */}
              <div className="grid grid-cols-2 gap-3">
                <Select
                  label={t('migrate.sourceCard')}
                  value={sourceCard}
                  onChange={e => { setSourceCard(e.target.value); setSourcePon(''); setOnus([]); setSelectedIds(new Set()); }}
                  options={[{ value: '', label: t('common.selectPlaceholder') }, ...structure.map(s => ({ value: String(s.card), label: `Card ${s.card}` }))]}
                />
                {sourceCard && (
                  <Select
                    label={t('migrate.sourcePon')}
                    value={sourcePon}
                    onChange={e => { setSourcePon(e.target.value); loadOnus(sourceCard, e.target.value); }}
                    options={[{ value: '', label: t('common.selectPlaceholder') }, ...sourcePorts.map(p => ({ value: String(p), label: `PON ${p}` }))]}
                  />
                )}
              </div>

              {/* Step 2: ONU list from source PON */}
              {sourcePon && (
                <div>
                  {fetchingOnus ? (
                    <div className="flex items-center justify-center py-4"><Loader2 size={16} className="animate-spin text-accent" /></div>
                  ) : onus.length === 0 ? (
                    <div className="text-center py-4 text-tx3 text-xs">{t('migrate.noOnus')}</div>
                  ) : (
                    <>
                      <div className="flex items-center justify-between mb-2">
                        <label className="label-sm">{t('migrate.onusOn', { pon: `${sourceCard}/${sourcePon}`, n: selectedIds.size })}</label>
                        <button onClick={toggleAll} className="text-xs text-accent hover:text-accent-hover flex items-center gap-1">
                          {selectedIds.size === onus.length ? <CheckSquare size={13} /> : <Square size={13} />}
                          {selectedIds.size === onus.length ? t('migrate.unselectAll') : t('migrate.selectAll')}
                        </button>
                      </div>
                      <div className="max-h-40 overflow-y-auto rounded-lg border border-brd">
                        {onus.map(o => (
                          <div key={o.id} onClick={() => toggleOnu(o.id)}
                            className={cn('flex items-center gap-2 px-3 py-2 cursor-pointer border-b border-brd/30 transition-colors',
                              selectedIds.has(o.id) ? 'bg-accent/10' : 'hover:bg-glass/50')}>
                            {selectedIds.has(o.id) ? <CheckSquare size={14} className="text-accent flex-shrink-0" /> : <Square size={14} className="text-tx3 flex-shrink-0" />}
                            <div className="flex-1 min-w-0 text-xs">
                              <span className="font-mono font-medium">{o.onu_id_str}</span>
                              <span className="text-tx3 ml-2">{o.name || 'unnamed'}</span>
                            </div>
                            <span className={cn('text-[11px] px-1.5 py-0.5 rounded flex-shrink-0',
                              o.status === 'online' ? 'bg-success/15 text-success' : 'bg-offline/15 text-tx3')}>{o.status}</span>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* Step 3: Select target PON */}
              {selectedIds.size > 0 && (
                <>
                  <div className="grid grid-cols-2 gap-3">
                    <Select
                      label={t('migrate.targetCard')}
                      value={targetCard}
                      onChange={e => { setTargetCard(e.target.value); setTargetPon(''); }}
                      options={[{ value: '', label: t('common.selectPlaceholder') }, ...structure.map(s => ({ value: String(s.card), label: `Card ${s.card}` }))]}
                    />
                    {targetCard && (
                      <Select
                        label={t('migrate.targetPon')}
                        value={targetPon}
                        onChange={e => setTargetPon(e.target.value)}
                        options={[{ value: '', label: t('common.selectPlaceholder') }, ...targetPorts.map(p => ({ value: String(p), label: `PON ${p}` }))]}
                      />
                    )}
                  </div>

                  {targetPon && (
                    <div>
                      <label className="label-sm mb-2">{t('migrate.onuIdNew')}</label>
                      <div className="flex gap-5">
                        <label className="flex items-center gap-2 text-sm cursor-pointer">
                          <input type="radio" name="migOnuIdMode" checked={onuIdMode === 'auto'} onChange={() => setOnuIdMode('auto')} /> {t('migrate.auto')}
                        </label>
                        <label className="flex items-center gap-2 text-sm cursor-pointer">
                          <input type="radio" name="migOnuIdMode" checked={onuIdMode === 'manual'} onChange={() => setOnuIdMode('manual')} /> {t('migrate.manual')}
                        </label>
                      </div>
                      {onuIdMode === 'manual' && (
                        <input type="number" min={1} max={128} value={onuIdValue} onChange={e => setOnuIdValue(e.target.value)} className="input-field mt-2" placeholder="ONU ID (1–128)" />
                      )}
                    </div>
                  )}

                  {targetPon && (
                    <div className="p-3 rounded-lg bg-warning/10 border border-warning/20 text-xs">
                      <div className="font-semibold text-warning mb-1">{t('migrate.summary')}</div>
                      <div>{t('migrate.from')} <strong>gpon-olt_1/{sourceCard}/{sourcePon}</strong></div>
                      <div>{t('migrate.to')} <strong>gpon-olt_1/{targetCard}/{targetPon}</strong></div>
                      <div>ONUs: <strong>{selectedIds.size}</strong></div>
                      <div className="text-tx3 mt-1">{t('migrate.summaryNote')}</div>
                    </div>
                  )}

                  {progress && progress.results.length > 0 && (
                    <div className="p-3 rounded-lg bg-glass border border-brd text-xs space-y-1 max-h-40 overflow-y-auto">
                      <div className="font-semibold mb-1">{t('migrate.results', { done: progress.done, total: progress.total })}</div>
                      {progress.results.map((r, i) => (
                        <div key={i} className={cn('flex items-start gap-2', r.success ? 'text-success' : 'text-danger')}>
                          <span className="flex-shrink-0">{r.success ? '✓' : '✗'}</span>
                          <span className="flex-1">{r.onu_id_str}: {r.message}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </>
          )}
      </div>
    </Modal>
  );
}

/* ═══ Cross-OLT Migrate Modal ═══ */

function CrossOltMigrateModal({ sourceOltId, sourceOltName, allOlts, onClose, onSuccess }: {
  sourceOltId: number; sourceOltName: string; allOlts: OltInfo[]; onClose: () => void; onSuccess: () => void;
}) {
  const { t } = useTranslation();
  const [configFailed, setConfigFailed] = useState(false);
  const [sourceStructure, setSourceStructure] = useState<{ card: number; ports: number[] }[]>([]);
  const [sourceCard, setSourceCard] = useState('');
  const [sourcePon, setSourcePon] = useState('');
  const [onus, setOnus] = useState<Array<{ id: number; onu_id_str: string; serial_number: string; name: string; status: string }>>([]);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [targetOltId, setTargetOltId] = useState('');
  const [targetStructure, setTargetStructure] = useState<{ card: number; ports: number[] }[]>([]);
  const [targetCard, setTargetCard] = useState('');
  const [targetPon, setTargetPon] = useState('');
  const [onuIdMode, setOnuIdMode] = useState<'auto' | 'manual'>('auto');
  const [onuIdValue, setOnuIdValue] = useState('1');
  const [copyConfig, setCopyConfig] = useState(true);
  const [configResult, setConfigResult] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [fetchingStruct, setFetchingStruct] = useState(true);
  const [fetchingOnus, setFetchingOnus] = useState(false);
  const [fetchingTargetStruct, setFetchingTargetStruct] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number; results: Array<{ id: number; onu_id_str: string; success: boolean; message: string }> } | null>(null);

  useEffect(() => {
    fetch(`/api/olt/${sourceOltId}/pon-structure`, { credentials: 'include' })
      .then(r => r.json())
      .then(d => { if (d.structure) setSourceStructure(d.structure); setFetchingStruct(false); })
      .catch(() => setFetchingStruct(false));
  }, [sourceOltId]);

  const sourcePorts = sourceStructure.find(s => s.card === Number(sourceCard))?.ports || [];
  const targetPorts = targetStructure.find(s => s.card === Number(targetCard))?.ports || [];
  const targetOlt = allOlts.find(o => o.id === Number(targetOltId));

  // Fetch target OLT structure when selected
  useEffect(() => {
    if (!targetOltId) { setTargetStructure([]); setTargetCard(''); setTargetPon(''); return; }
    setFetchingTargetStruct(true);
    fetch(`/api/olt/${targetOltId}/pon-structure`, { credentials: 'include' })
      .then(r => r.json())
      .then(d => { if (d.structure) setTargetStructure(d.structure); else setTargetStructure([]); setFetchingTargetStruct(false); })
      .catch(() => { setTargetStructure([]); setFetchingTargetStruct(false); });
  }, [targetOltId]);

  const loadOnus = async (card: string, pon: string) => {
    if (!card || !pon) { setOnus([]); return; }
    setFetchingOnus(true);
    setSelectedIds(new Set());
    setOnus([]);
    try {
      const portsRes = await fetch(`/api/olt/${sourceOltId}/pon-ports`, { credentials: 'include' });
      const portsData = await portsRes.json();
      const match = (portsData.ports || []).find((p: Record<string, unknown>) => {
        const name = String(p.port_name || '');
        return name.includes(`/${card}/${pon}`);
      });
      if (match) {
        const pid = Number(match.id);
        const onuRes = await fetch(`/api/olt/${sourceOltId}/pon-port/${pid}/onus`, { credentials: 'include' });
        const onuData = await onuRes.json();
        if (onuData.onus) setOnus(onuData.onus);
      }
    } catch { /* ignore */ }
    setFetchingOnus(false);
  };

  const toggleOnu = (id: number) => {
    setSelectedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const toggleAll = () => {
    if (selectedIds.size === onus.length) setSelectedIds(new Set());
    else setSelectedIds(new Set(onus.map(o => o.id)));
  };

  const doMigrate = async () => {
    if (selectedIds.size === 0 || !targetOltId || !targetCard || !targetPon) {
      toast.error(t('cross.selectFirst')); return;
    }
    const ids = Array.from(selectedIds);
    const ok = await confirm({
      title: t('cross.confirmTitle'),
      message: t('cross.confirmMsg', { count: ids.length, from: sourceOltName, to: targetOlt?.name || t('cross.targetOltFallback'), pon: `${targetCard}/${targetPon}` }),
      confirmLabel: t('migrate.migrateAll'), variant: 'warning',
    });
    if (!ok) return;
    setLoading(true);
    setProgress({ done: 0, total: ids.length, results: [] });
    setConfigResult(null);

    // Step 1: Optionally copy OLT config first
    if (copyConfig) {
      try {
        const cfgRes = await fetch('/api/olt/copy-config', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
          body: JSON.stringify({ source_olt_id: sourceOltId, target_olt_id: Number(targetOltId) }),
        });
        const cfgData = await cfgRes.json();
        if (cfgData.success) {
          const c = cfgData.copied || {};
          setConfigFailed(false);
          setConfigResult(t('cross.configCopied', { vlans: c.vlans || 0, types: c.onu_types || 0, speed: c.speed_profiles || 0, wan: c.wan_ip_profiles || 0 }) + (cfgData.errors?.length ? ' ' + t('cross.configErrors', { n: cfgData.errors.length }) + ': ' + cfgData.errors.slice(0, 3).join('; ') : ''));
        } else {
          setConfigFailed(true);
          setConfigResult(t('cross.configFailed', { msg: cfgData.message || t('cross.unknownError') }));
        }
      } catch {
        setConfigFailed(true);
        setConfigResult(t('cross.configFailed', { msg: t('cross.networkError') }));
      }
    }

    // Step 2: Migrate ONUs
    try {
      const res = await fetch('/api/olt/migrate-cross-olt', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({
          source_olt_id: sourceOltId,
          target_olt_id: Number(targetOltId),
          onu_ids: ids,
          card: Number(targetCard),
          pon: Number(targetPon),
          onu_id_mode: onuIdMode,
          onu_id_value: Number(onuIdValue),
        }),
      });
      const d = await res.json();
      if (d.details) {
        setProgress({ done: d.migrated + d.failed, total: d.total, results: d.details });
      }
      if (d.success) {
        toast.success(d.failed > 0 ? t('cross.okPartial', { ok: d.migrated, olt: targetOlt?.name, failed: d.failed }) : t('cross.ok', { ok: d.migrated, olt: targetOlt?.name }));
        onSuccess();
      } else {
        toast.error(d.message || t('migrate.failedCount', { failed: d.failed, total: d.total }));
      }
    } catch { toast.error(t('migrate.failed')); }
    setLoading(false);
  };

  return (
    <Modal open onClose={onClose} icon={<Globe size={16} />} title={t('cross.title', { name: sourceOltName })} size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" icon={<Globe size={14} />} loading={loading} disabled={selectedIds.size === 0 || !targetPon} onClick={doMigrate}>
            {loading ? t('migrate.migrating', { done: progress?.done ?? 0, total: progress?.total ?? 0 }) : (selectedIds.size > 0 ? t('migrate.migrateN', { n: selectedIds.size }) : t('migrate.migrateOnus'))}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
          {fetchingStruct ? (
            <div className="flex items-center justify-center py-8"><Loader2 size={20} className="animate-spin text-accent" /></div>
          ) : sourceStructure.length === 0 ? (
            <div className="text-center py-8 text-tx3 text-sm">{t('cross.noPonSource')}</div>
          ) : (
            <>
              {/* Step 1: Select source PON */}
              <div className="grid grid-cols-2 gap-3">
                <Select
                  label={t('migrate.sourceCard')}
                  value={sourceCard}
                  onChange={e => { setSourceCard(e.target.value); setSourcePon(''); setOnus([]); setSelectedIds(new Set()); }}
                  options={[{ value: '', label: t('common.selectPlaceholder') }, ...sourceStructure.map(s => ({ value: String(s.card), label: `Card ${s.card}` }))]}
                />
                {sourceCard && (
                  <Select
                    label={t('migrate.sourcePon')}
                    value={sourcePon}
                    onChange={e => { setSourcePon(e.target.value); loadOnus(sourceCard, e.target.value); }}
                    options={[{ value: '', label: t('common.selectPlaceholder') }, ...sourcePorts.map(p => ({ value: String(p), label: `PON ${p}` }))]}
                  />
                )}
              </div>

              {/* Step 2: ONU list from source PON */}
              {sourcePon && (
                <div>
                  {fetchingOnus ? (
                    <div className="flex items-center justify-center py-4"><Loader2 size={16} className="animate-spin text-accent" /></div>
                  ) : onus.length === 0 ? (
                    <div className="text-center py-4 text-tx3 text-xs">{t('migrate.noOnus')}</div>
                  ) : (
                    <>
                      <div className="flex items-center justify-between mb-2">
                        <label className="label-sm">{t('migrate.onusOn', { pon: `${sourceCard}/${sourcePon}`, n: selectedIds.size })}</label>
                        <button onClick={toggleAll} className="text-xs text-accent hover:text-accent-hover flex items-center gap-1">
                          {selectedIds.size === onus.length ? <CheckSquare size={13} /> : <Square size={13} />}
                          {selectedIds.size === onus.length ? t('migrate.unselectAll') : t('migrate.selectAll')}
                        </button>
                      </div>
                      <div className="max-h-40 overflow-y-auto rounded-lg border border-brd">
                        {onus.map(o => (
                          <div key={o.id} onClick={() => toggleOnu(o.id)}
                            className={cn('flex items-center gap-2 px-3 py-2 cursor-pointer border-b border-brd/30 transition-colors',
                              selectedIds.has(o.id) ? 'bg-accent/10' : 'hover:bg-glass/50')}>
                            {selectedIds.has(o.id) ? <CheckSquare size={14} className="text-accent flex-shrink-0" /> : <Square size={14} className="text-tx3 flex-shrink-0" />}
                            <div className="flex-1 min-w-0 text-xs">
                              <span className="font-mono font-medium">{o.onu_id_str}</span>
                              <span className="text-tx3 ml-2">{o.name || t('cross.unnamed')}</span>
                            </div>
                            <span className={cn('text-[11px] px-1.5 py-0.5 rounded flex-shrink-0',
                              o.status === 'online' ? 'bg-success/15 text-success' : 'bg-offline/15 text-tx3')}>{o.status}</span>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* Step 3: Select target OLT */}
              {selectedIds.size > 0 && (
                <>
                  <Select
                    label={t('cross.targetOlt')}
                    value={targetOltId}
                    onChange={e => { setTargetOltId(e.target.value); setTargetCard(''); setTargetPon(''); }}
                    options={[
                      { value: '', label: t('cross.selectTargetOlt') },
                      ...allOlts.filter(o => o.id !== sourceOltId).map(o => ({ value: String(o.id), label: `${o.name} (${o.ip_address})` })),
                    ]}
                  />

                  {/* Step 4: Select target PON on target OLT */}
                  {targetOltId && (
                    <>
                      {fetchingTargetStruct ? (
                        <div className="flex items-center justify-center py-4"><Loader2 size={16} className="animate-spin text-accent" /></div>
                      ) : targetStructure.length === 0 ? (
                        <div className="text-center py-4 text-tx3 text-xs">{t('cross.noPonTarget')}</div>
                      ) : (
                        <div className="grid grid-cols-2 gap-3">
                          <Select
                            label={t('cross.targetCard')}
                            value={targetCard}
                            onChange={e => { setTargetCard(e.target.value); setTargetPon(''); }}
                            options={[{ value: '', label: t('common.selectPlaceholder') }, ...targetStructure.map(s => ({ value: String(s.card), label: `Card ${s.card}` }))]}
                          />
                          {targetCard && (
                            <Select
                              label={t('migrate.targetPon')}
                              value={targetPon}
                              onChange={e => setTargetPon(e.target.value)}
                              options={[{ value: '', label: t('common.selectPlaceholder') }, ...targetPorts.map(p => ({ value: String(p), label: `PON ${p}` }))]}
                            />
                          )}
                        </div>
                      )}

                      {targetPon && (
                        <div>
                          <label className="label-sm mb-2">{t('cross.onuIdTarget')}</label>
                          <div className="flex gap-5">
                            <label className="flex items-center gap-2 text-sm cursor-pointer">
                              <input type="radio" name="crossMigOnuIdMode" checked={onuIdMode === 'auto'} onChange={() => setOnuIdMode('auto')} /> {t('migrate.auto')}
                            </label>
                            <label className="flex items-center gap-2 text-sm cursor-pointer">
                              <input type="radio" name="crossMigOnuIdMode" checked={onuIdMode === 'manual'} onChange={() => setOnuIdMode('manual')} /> {t('migrate.manual')}
                            </label>
                          </div>
                          {onuIdMode === 'manual' && (
                            <input type="number" min={1} max={128} value={onuIdValue} onChange={e => setOnuIdValue(e.target.value)} className="input-field mt-2" placeholder="ONU ID (1–128)" />
                          )}
                        </div>
                      )}

                      {targetPon && (
                        <label className="flex items-center gap-2 text-sm cursor-pointer p-3 rounded-lg bg-accent/10 border border-accent/20">
                          <input type="checkbox" checked={copyConfig} onChange={e => setCopyConfig(e.target.checked)} className="w-4 h-4 rounded accent-accent" />
                          <div>
                            <div className="font-medium">{t('cross.copyConfig')}</div>
                            <div className="text-xs text-tx3">{t('cross.copyConfigDesc')}</div>
                          </div>
                        </label>
                      )}

                      {configResult && (
                        <div className={cn('p-3 rounded-lg text-xs', configFailed ? 'bg-danger/10 border border-danger/20 text-danger' : 'bg-success/10 border border-success/20 text-success')}>
                          {configResult}
                        </div>
                      )}

                      {targetPon && (
                        <div className="p-3 rounded-lg bg-warning/10 border border-warning/20 text-xs">
                          <div className="font-semibold text-warning mb-1">{t('cross.summary')}</div>
                          <div>{t('migrate.from')} <strong>{sourceOltName}</strong> — gpon-olt_1/{sourceCard}/{sourcePon}</div>
                          <div>{t('migrate.to')} <strong>{targetOlt?.name}</strong> — gpon-olt_1/{targetCard}/{targetPon}</div>
                          <div>ONUs: <strong>{selectedIds.size}</strong></div>
                          <div>{t('cross.copyConfigLabel')} <strong>{copyConfig ? t('common.yes') : t('common.no')}</strong></div>
                          <div className="text-tx3 mt-1">{t('cross.summaryNote')}{copyConfig && ' ' + t('cross.summaryCopyNote')}</div>
                        </div>
                      )}

                      {progress && progress.results.length > 0 && (
                        <div className="p-3 rounded-lg bg-glass border border-brd text-xs space-y-1 max-h-40 overflow-y-auto">
                          <div className="font-semibold mb-1">{t('migrate.results', { done: progress.done, total: progress.total })}</div>
                          {progress.results.map((r, i) => (
                            <div key={i} className={cn('flex items-start gap-2', r.success ? 'text-success' : 'text-danger')}>
                              <span className="flex-shrink-0">{r.success ? '✓' : '✗'}</span>
                              <span className="flex-1">{r.onu_id_str}: {r.message}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </>
                  )}
                </>
              )}
            </>
          )}
      </div>
    </Modal>
  );
}

/* ═══ OLT Modal ═══ */

function OltModal({ mode, olt, onClose, onSuccess }: {
  mode: 'add' | 'edit'; olt?: OltInfo; onClose: () => void; onSuccess: () => void;
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState({
    name: olt?.name || '',
    ip_address: olt?.ip_address || '',
    type: olt ? `${(olt.model || 'C320').toUpperCase()}` : 'ZTE-C320',
    snmp_community: 'public',
    snmp_community_write: '',
    snmp_port: '161',
    cli_username: '',
    cli_password: '',
    telnet_port: '23',
    ssh_enabled: false,
    ssh_port: '22',
  });
  const [snmpStatus, setSnmpStatus] = useState<string>('');
  const [telnetStatus, setTelnetStatus] = useState<string>('');
  const [testResult, setTestResult] = useState<{ snmp: { ok: boolean | null; message: string }; telnet: { ok: boolean | null; message: string } } | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadingOlt, setLoadingOlt] = useState(false);

  // Fetch full OLT data when editing (to get credentials)
  useEffect(() => {
    if (mode === 'edit' && olt?.id) {
      setLoadingOlt(true);
      api.getOlt(olt.id).then(d => {
        if (d.success) {
          const vUp = String(d.vendor || 'zte').toUpperCase();
          const mRaw = String(d.model || 'C320');
          const vendorModel = mRaw.toUpperCase().startsWith(vUp + '-') ? mRaw : `${vUp}-${mRaw}`;
          setForm({
            name: d.name || '',
            ip_address: d.ip_address || '',
            type: vendorModel,
            snmp_community: d.snmp_community || 'public',
            snmp_community_write: d.snmp_community_write || '',
            snmp_port: String(d.snmp_port || 161),
            cli_username: d.cli_username || '',
            cli_password: '',
            telnet_port: String(d.telnet_port || 23),
            ssh_enabled: d.ssh_enabled || false,
            ssh_port: String(d.ssh_port || 22),
          });
          setSnmpStatus(d.snmp_status || '');
          setTelnetStatus(d.telnet_status || '');
        }
      }).catch(() => toast.error(t('oltForm.loadFailed')))
        .finally(() => setLoadingOlt(false));
    }
  }, [mode, olt?.id]);

  const update = (k: string, v: string) => setForm(prev => ({ ...prev, [k]: v }));

  const testConnection = async () => {
    if (!form.ip_address) { toast.error(t('oltForm.needIp')); return; }
    setTesting(true); setTestResult(null);
    try {
      const payload: Record<string, unknown> = {
        ip_address: form.ip_address, snmp_community: form.snmp_community,
        snmp_port: parseInt(form.snmp_port), cli_username: form.cli_username,
        telnet_port: parseInt(form.telnet_port),
        ssh_enabled: form.ssh_enabled, ssh_port: parseInt(form.ssh_port),
        ...(form.snmp_community_write ? { snmp_community_write: form.snmp_community_write } : {}),
      };
      // Only send password if user typed a new one; for existing OLT with empty field, backend uses stored password
      if (form.cli_password) payload.cli_password = form.cli_password;
      const d = await api.testConnection(olt?.id || null, payload);
      if (d.results) {
        setTestResult(d.results);
        if (d.results.snmp) setSnmpStatus(d.results.snmp.ok ? 'connected' : 'disconnected');
        if (d.results.telnet) setTelnetStatus(d.results.telnet.ok ? 'connected' : 'disconnected');
        const sOk = d.results.snmp?.ok;
        const tOk = d.results.telnet?.ok;
        toast[sOk ? 'success' : 'error'](`SNMP: ${sOk ? 'OK' : t('oltForm.failed')} | CLI: ${tOk === null ? 'N/A' : tOk ? 'OK' : t('oltForm.failed')}`);
      } else {
        toast.error(t('oltForm.testFailed'));
      }
    } catch { toast.error(t('oltForm.connTestFailed')); }
    setTesting(false);
  };

  const save = async () => {
    if (!form.name.trim()) { toast.error(t('oltForm.needName')); return; }
    if (!form.ip_address.trim()) { toast.error(t('oltForm.needIp')); return; }
    setSaving(true);
    try {
      const knownPrefixes = [
        'ZTE', 'HIOSO', 'HSGQ', 'VSOL', 'CDATA', 'C-DATA',
        'BDCOM', 'HUAWEI', 'FIBERHOME', 'RAISECOM', 'DASAN',
      ];
      let vendor = 'zte';
      let model = form.type || 'C320';
      const upperType = (form.type || '').toUpperCase();
      for (const pfx of knownPrefixes) {
        if (upperType.startsWith(pfx + '-')) {
          vendor = pfx === 'C-DATA' ? 'cdata' : pfx.toLowerCase();
          model = form.type.slice(pfx.length + 1);
          break;
        }
      }
      const url = olt ? `/api/olt/${olt.id}` : '/api/olt';
      const method = olt ? 'PUT' : 'POST';
      // If no CLI username provided, disable CLI (SNMP-only mode)
      const cliEnabled = !!form.cli_username.trim();
      const savePayload: Record<string, unknown> = {
          name: form.name, ip_address: form.ip_address, model, vendor,
          snmp_community: form.snmp_community, snmp_community_write: form.snmp_community_write,
          snmp_port: parseInt(form.snmp_port),
          telnet_enabled: cliEnabled && !form.ssh_enabled, telnet_port: parseInt(form.telnet_port),
          ssh_enabled: cliEnabled && form.ssh_enabled, ssh_port: parseInt(form.ssh_port),
          cli_username: form.cli_username,
      };
      if (form.cli_password) savePayload.cli_password = form.cli_password;
      const res = await fetch(url, {
        method, headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }, credentials: 'include',
        body: JSON.stringify(savePayload),
      });
      const d = await res.json();
      if (d.success) {
        toast.success(t('oltForm.savedTesting'));
        // Auto-test after save
        try {
          const testPayload: Record<string, unknown> = {
            ip_address: form.ip_address, snmp_community: form.snmp_community,
            snmp_port: parseInt(form.snmp_port), cli_username: form.cli_username,
            telnet_port: parseInt(form.telnet_port),
            ssh_enabled: form.ssh_enabled, ssh_port: parseInt(form.ssh_port),
            ...(form.snmp_community_write ? { snmp_community_write: form.snmp_community_write } : {}),
          };
          if (form.cli_password) testPayload.cli_password = form.cli_password;
          const testD = await api.testConnection(d.id, testPayload);
          if (testD.results) {
            const sOk = testD.results.snmp?.ok;
            const tOk = testD.results.telnet?.ok;
            toast[sOk ? 'success' : 'warning'](
              `SNMP: ${sOk ? t('oltForm.connected') : t('oltForm.failed')} | CLI: ${tOk === null ? t('oltForm.snmpOnly') : tOk ? t('oltForm.connected') : t('oltForm.failed')}`
            );
          }
        } catch { /* ignore */ }
        onSuccess();
      } else {
        toast.error(d.message || t('oltForm.saveFailed'));
      }
    } catch { toast.error(t('oltForm.networkError')); }
    setSaving(false);
  };

  const OLT_TYPE_GROUPS: { group: string; items: { value: string; label: string }[] }[] = [
    {
      group: `ZTE (${t('oltForm.grpFull')})`,
      items: [
        { value: 'ZTE-C320', label: 'ZTE C320 (GPON/EPON)' },
        { value: 'ZTE-C300', label: 'ZTE C300' },
        { value: 'ZTE-C300-M', label: 'ZTE C300 Mini' },
        { value: 'ZTE-C600', label: 'ZTE C600' },
        { value: 'ZTE-C650', label: 'ZTE C650' },
      ],
    },
    {
      group: `HiOSO (${t('oltForm.grpSnmpAlert')})`,
      items: [
        { value: 'HIOSO-HA7302CS', label: 'HiOSO HA7302CS (2-Port EPON)' },
        { value: 'HIOSO-HA7304', label: 'HiOSO HA7304 (4-Port EPON)' },
        { value: 'HIOSO-HA7304V', label: 'HiOSO HA7304V (4-Port EPON)' },
        { value: 'HIOSO-HA7304C', label: 'HiOSO HA7304C (4-Port EPON)' },
        { value: 'HIOSO-HA7308', label: 'HiOSO HA7308 (8-Port EPON)' },
        { value: 'HIOSO-HA7404', label: 'HiOSO HA7404 (4-Port GPON)' },
        { value: 'HIOSO-HA7408', label: 'HiOSO HA7408 (8-Port GPON)' },
      ],
    },
    {
      group: `HSGQ (${t('oltForm.grpSnmpAlert')})`,
      items: [
        { value: 'HSGQ-E02', label: 'HSGQ E02 (2-Port EPON)' },
        { value: 'HSGQ-E04', label: 'HSGQ E04 (4-Port EPON)' },
        { value: 'HSGQ-E08', label: 'HSGQ E08 (8-Port EPON)' },
        { value: 'HSGQ-E16', label: 'HSGQ E16 (16-Port EPON)' },
        { value: 'HSGQ-G02', label: 'HSGQ G02 (2-Port GPON)' },
        { value: 'HSGQ-G04', label: 'HSGQ G04 (4-Port GPON)' },
        { value: 'HSGQ-G08', label: 'HSGQ G08 (8-Port GPON)' },
      ],
    },
    {
      group: `VSOL / C-Data / BDCOM (${t('oltForm.grpSnmpAlert')})`,
      items: [
        { value: 'VSOL-V1600D4', label: 'VSOL V1600D4 (4-Port EPON)' },
        { value: 'VSOL-V1600D8', label: 'VSOL V1600D8 (8-Port EPON)' },
        { value: 'VSOL-V1600G1', label: 'VSOL V1600G1 (8-Port GPON)' },
        { value: 'CDATA-FD1104', label: 'C-Data FD1104 (4-Port EPON)' },
        { value: 'CDATA-FD1108', label: 'C-Data FD1108 (8-Port EPON)' },
        { value: 'CDATA-FD1608GS', label: 'C-Data FD1608GS (8-Port GPON)' },
        { value: 'BDCOM-P3310C', label: 'BDCOM P3310C (EPON)' },
        { value: 'BDCOM-P3608', label: 'BDCOM P3608 (EPON)' },
        { value: 'BDCOM-GP3600', label: 'BDCOM GP3600 (GPON)' },
      ],
    },
    {
      group: `Huawei / FiberHome / Raisecom / Dasan (${t('oltForm.grpSnmp')})`,
      items: [
        { value: 'HUAWEI-MA5608T', label: 'Huawei MA5608T' },
        { value: 'HUAWEI-MA5683T', label: 'Huawei MA5683T' },
        { value: 'FIBERHOME-AN5516-04', label: 'FiberHome AN5516-04' },
        { value: 'FIBERHOME-AN5516-06', label: 'FiberHome AN5516-06' },
        { value: 'RAISECOM-ISCOM6820', label: 'Raisecom ISCOM6820' },
        { value: 'DASAN-V5824G', label: 'Dasan V5824G' },
      ],
    },
  ];

  const statusBadge = (status: string) => {
    if (status === 'connected') return <span className="text-success text-xs flex items-center gap-1"><CheckCircle size={12} /> {t('oltForm.connected')}</span>;
    if (status === 'disconnected') return <span className="text-tx3 text-xs flex items-center gap-1"><XCircle size={12} /> {t('oltForm.disconnected')}</span>;
    if (status === 'not_configured') return <span className="text-tx3 text-xs flex items-center gap-1"><Minus size={12} /> N/A</span>;
    return null;
  };

  const testStatusBadge = (result: { ok: boolean | null; message: string } | null) => {
    if (!result) return null;
    if (result.ok === null)
      return <span className="text-tx3 text-xs flex items-center gap-1"><Minus size={12} /> {result.message}</span>;
    return result.ok
      ? <span className="text-success text-xs flex items-center gap-1"><CheckCircle size={12} /> {result.message}</span>
      : <span className="text-danger text-xs flex items-center gap-1"><XCircle size={12} /> {result.message}</span>;
  };

  if (loadingOlt) return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="modal-overlay" onClick={onClose} />
      <div className="relative surface-card p-8 text-center"><Loader2 size={32} className="text-accent animate-spin mx-auto" /><p className="text-tx3 mt-3">{t('oltForm.loading')}</p></div>
    </div>
  );

  return (
    <Modal open onClose={onClose} icon={<Settings size={16} />}
      title={mode === 'add' ? t('oltForm.titleAdd') : t('oltForm.titleEdit')} size="lg"
      footer={
        <div className="w-full flex items-center justify-between gap-2">
          <Button variant="secondary" className="text-xs md:text-sm" icon={<X size={14} />} onClick={onClose}>{t('common.close')}</Button>
          <div className="flex gap-2">
            <Button variant="warning" icon={<Activity size={14} className={testing ? 'animate-spin' : ''} />}
              loading={testing} disabled={!form.ip_address} onClick={testConnection}>
              {t('oltForm.testConn')}
            </Button>
            <Button variant="primary" loading={saving} onClick={save}>{t('common.save')}</Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Input label={t('oltForm.name')} type="text" value={form.name} onChange={e => update('name', e.target.value)}
              placeholder={t('oltForm.namePh')} />
            <Input label={t('oltForm.ip')} type="text" value={form.ip_address} onChange={e => update('ip_address', e.target.value)}
              placeholder={t('oltForm.ipPh')} />
          </div>

          <Select
            label={t('oltForm.vendorModel')}
            value={form.type}
            onChange={e => update('type', e.target.value)}
          >
            <option value="">{t('oltForm.vendorPh')}</option>
            {OLT_TYPE_GROUPS.map(grp => (
              <optgroup key={grp.group} label={grp.group}>
                {grp.items.map(it => (
                  <option key={it.value} value={it.value}>{it.label}</option>
                ))}
              </optgroup>
            ))}
          </Select>

          {/* SNMP Section */}
          <div className="p-3 md:p-4 rounded-lg bg-glass border border-brd space-y-3">
            <div className="flex items-center gap-2">
              <Network size={16} className="text-accent" />
              <span className="text-sm font-semibold">SNMP</span>
              {testing && <Loader2 size={14} className="text-accent animate-spin ml-2" />}
              {!testing && testResult && <span className="ml-2">{testStatusBadge(testResult.snmp)}</span>}
              {!testing && !testResult && snmpStatus && <span className="ml-2">{statusBadge(snmpStatus)}</span>}
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <Input label={t('oltForm.commRead')} type="text" value={form.snmp_community} onChange={e => update('snmp_community', e.target.value)} placeholder="public" />
              <Input label={t('oltForm.commWrite')} type="text" value={form.snmp_community_write} onChange={e => update('snmp_community_write', e.target.value)} placeholder={t('oltForm.commWritePh')} />
              <Input label="Port" type="number" value={form.snmp_port} onChange={e => update('snmp_port', e.target.value)} />
            </div>
          </div>

          {/* CLI Access Section (Optional) */}
          <div className="p-3 md:p-4 rounded-lg bg-glass border border-brd space-y-3">
            <div className="flex items-center gap-2">
              <Terminal size={16} className={form.cli_username.trim() ? 'text-accent' : 'text-tx3'} />
              <span className="text-sm font-semibold">{t('oltForm.cliAccess')} <span className="text-tx3 font-normal text-xs">({t('oltForm.optional')})</span></span>
              {testing && <Loader2 size={14} className="text-accent animate-spin ml-2" />}
              {!testing && testResult && <span className="ml-2">{testStatusBadge(testResult.telnet)}</span>}
              {!testing && !testResult && telnetStatus && <span className="ml-2">{statusBadge(telnetStatus)}</span>}
            </div>
            {!form.cli_username.trim() && (
              <p className="text-xs text-tx3 italic">{t('oltForm.cliHint')}</p>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <Input label={t('oltForm.username')} type="text" value={form.cli_username} onChange={e => update('cli_username', e.target.value)} placeholder={t('oltForm.optionalCap')} />
              <Input label="Password" type="password" value={form.cli_password} onChange={e => update('cli_password', e.target.value)} placeholder={olt ? t('oltForm.keepCurrentMask') : t('oltForm.optionalCap')} />
              <div>
                <label className="label-sm mb-1">{t('oltForm.connMode')}</label>
                <div className="flex gap-2 items-center">
                  <label className="flex items-center gap-1 text-xs cursor-pointer" title={t('oltForm.telnetTip')}>
                    <input type="radio" checked={!form.ssh_enabled} onChange={() => setForm(prev => ({ ...prev, ssh_enabled: false }))} />
                    Telnet <span className="text-[11px] opacity-60">({t('oltForm.faster')})</span>
                  </label>
                  <label className="flex items-center gap-1 text-xs cursor-pointer" title={t('oltForm.sshTip')}>
                    <input type="radio" checked={form.ssh_enabled} onChange={() => setForm(prev => ({ ...prev, ssh_enabled: true }))} />
                    SSH <span className="text-[11px] opacity-60">({t('oltForm.secure')})</span>
                  </label>
                </div>
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <Input label={form.ssh_enabled ? t('oltForm.sshPort') : t('oltForm.telnetPort')} type="number" value={form.ssh_enabled ? form.ssh_port : form.telnet_port}
                onChange={e => form.ssh_enabled ? update('ssh_port', e.target.value) : update('telnet_port', e.target.value)} />
            </div>
          </div>

      </div>
    </Modal>
  );
}

/* ═══ Sub-components ═══ */

function ConnectionBadge({ icon, label, connected }: { icon: React.ReactNode; label: string; connected: boolean }) {
  const { t } = useTranslation();
  return (
    <span className={cn('inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-xs font-medium border',
      connected ? 'bg-success/15 text-success border-success/20' : 'bg-offline/15 text-tx3 border-offline/20')}>
      {icon} {label} {connected ? t('oltForm.connected') : t('oltForm.disconnected')}
    </span>
  );
}

function ActionBtn({ icon, title, onClick, danger, loading }: {
  icon: React.ReactNode; title: string; onClick: () => void; danger?: boolean; loading?: boolean;
}) {
  return (
    <button onClick={onClick} title={title} disabled={loading}
      className={cn('p-1.5 rounded-lg transition-colors disabled:opacity-50',
        danger ? 'hover:bg-danger/15 text-tx3 hover:text-danger' : 'hover:bg-glass text-tx3 hover:text-tx1')}>
      {loading ? <Loader2 size={14} className="animate-spin" /> : icon}
    </button>
  );
}

/* ═══ Backup History Modal ═══ */

interface BackupEntry {
  id: number;
  backup_type: string;
  status: string;
  config_size: number;
  error_message: string;
  created_at: string;
}

function BackupHistoryModal({ oltId, oltName, onClose }: {
  oltId: number; oltName: string; onClose: () => void;
}) {
  const { t } = useTranslation();
  const [autoEnabled, setAutoEnabled] = useState(false);
  const [interval, setIntervalVal] = useState(24);
  const [unit, setUnit] = useState<'hours' | 'days'>('hours');
  const [backupTime, setBackupTime] = useState('');
  const [saving, setSaving] = useState(false);
  const [backing, setBacking] = useState(false);

  const { data, isLoading, refetch } = useQuery({
    queryKey: ['olt-backups', oltId],
    queryFn: async () => {
      const res = await fetch(`/api/olt/${oltId}/backups`, { credentials: 'include' });
      return res.json();
    },
  });

  useEffect(() => {
    if (data?.success) {
      setAutoEnabled(data.auto_backup_enabled);
      setIntervalVal(data.auto_backup_interval || 24);
      setUnit(data.auto_backup_unit || 'hours');
      setBackupTime(data.auto_backup_time || '');
    }
  }, [data]);

  const backups: BackupEntry[] = data?.backups || [];

  const toggleAuto = async () => {
    setSaving(true);
    try {
      const res = await fetch(`/api/olt/${oltId}/auto-backup`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ enabled: !autoEnabled, interval, unit, time: backupTime }),
      });
      const d = await res.json();
      if (d.success) {
        setAutoEnabled(d.auto_backup_enabled);
        toast.success(d.message);
      } else { toast.error(d.message || t('backup.toggleFailed')); }
    } catch { toast.error(t('backup.toggleFailed')); }
    setSaving(false);
  };

  const saveSettings = async () => {
    setSaving(true);
    try {
      const res = await fetch(`/api/olt/${oltId}/auto-backup`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ interval, unit, time: backupTime }),
      });
      const d = await res.json();
      if (d.success) { toast.success(t('backup.settingsSaved')); }
      else { toast.error(d.message || t('oltForm.failed')); }
    } catch { toast.error(t('oltForm.failed')); }
    setSaving(false);
  };

  const doBackup = async () => {
    setBacking(true);
    try {
      const res = await fetch(`/api/olt/${oltId}/backup-save`, { method: 'POST', credentials: 'include' });
      const d = await res.json();
      if (d.success) { toast.success(d.message); refetch(); }
      else { toast.error(d.message || t('backup.backupFailed')); }
    } catch { toast.error(t('backup.backupFailed')); }
    setBacking(false);
  };

  const downloadBackup = (backupId: number) => {
    window.location.href = `/api/olt/${oltId}/backup/${backupId}/download`;
  };

  const deleteBackup = async (backupId: number) => {
    const ok = await confirm({
      title: t('backup.deleteTitle'), message: t('backup.deleteMsg'),
      confirmLabel: t('common.delete'), variant: 'danger',
    });
    if (!ok) return;
    try {
      const res = await fetch(`/api/olt/${oltId}/backup/${backupId}`, { method: 'DELETE', credentials: 'include' });
      const d = await res.json();
      if (d.success) { toast.success(t('backup.deleted')); refetch(); }
      else { toast.error(d.message || t('backup.deleteFailed')); }
    } catch { toast.error(t('backup.deleteFailed')); }
  };

  const fmtSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  };

  return (
    <Modal open onClose={onClose} icon={<History size={16} />} title={t('backup.title', { name: oltName })} size="lg">
      <div className="space-y-4">
          {/* Auto-backup settings */}
          <Card bodyClassName="p-3 md:p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2">
                {autoEnabled ? (
                  <ToggleRight size={22} className="text-accent cursor-pointer" onClick={toggleAuto} />
                ) : (
                  <ToggleLeft size={22} className="text-tx3 cursor-pointer" onClick={toggleAuto} />
                )}
                <div>
                  <div className="text-sm font-semibold">Auto-Backup</div>
                  <div className="text-xs text-tx3">
                    {autoEnabled ? t(unit === 'days' ? 'backup.enabledDays' : 'backup.enabledHours', { n: interval }) + (backupTime ? ' ' + t('backup.atTime', { time: backupTime }) : '') : t('backup.disabled')}
                    {data?.last_backup_at && ` • ${t('backup.last', { date: formatDate(data.last_backup_at) })}`}
                  </div>
                </div>
              </div>
              <Button variant="accent" icon={<HardDriveDownload size={14} />} loading={backing} onClick={doBackup}>
                {t('backup.now')}
              </Button>
            </div>
            {autoEnabled && (
              <div className="space-y-3 mt-3 pt-3 border-t border-brd/50">
                <div className="flex flex-wrap items-center gap-2">
                  <label className="text-xs text-tx3 font-medium">{t('backup.every')}</label>
                  <input type="number" min={1} max={unit === 'days' ? 30 : 168} value={interval}
                    onChange={e => setIntervalVal(Number(e.target.value))}
                    className="w-16 px-2 py-1 rounded-lg bg-glass border border-brd text-sm text-center focus:border-accent/50 outline-none" />
                  <select value={unit} onChange={e => { setUnit(e.target.value as 'hours' | 'days'); setIntervalVal(e.target.value === 'days' ? 1 : 24); }}
                    className="px-2 py-1 rounded-lg bg-glass border border-brd text-sm focus:border-accent/50 outline-none">
                    <option value="hours">{t('backup.hours')}</option>
                    <option value="days">{t('backup.days')}</option>
                  </select>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <label className="text-xs text-tx3 font-medium">{t('backup.atTimeLabel')}</label>
                  <input type="time" value={backupTime}
                    onChange={e => setBackupTime(e.target.value)}
                    className="px-2 py-1 rounded-lg bg-glass border border-brd text-sm focus:border-accent/50 outline-none" />
                  <span className="text-xs text-tx3">{t('backup.timeHint')}</span>
                </div>
                <div className="flex items-center gap-2">
                  <Button variant="accent" icon={<Save size={12} />} loading={saving} onClick={saveSettings}>
                    {t('backup.saveSettings')}
                  </Button>
                  <span className="text-xs text-tx3">{t('backup.cronHint')}</span>
                </div>
              </div>
            )}
          </Card>

          {/* Backup list */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-sm font-semibold">{t('backup.history')}</h3>
              <button onClick={() => refetch()} className="text-xs text-accent hover:text-accent-hover flex items-center gap-1">
                <RefreshCw size={12} /> {t('common.refresh')}
              </button>
            </div>
            {isLoading ? (
              <div className="flex items-center justify-center py-8"><Loader2 size={20} className="animate-spin text-accent" /></div>
            ) : backups.length === 0 ? (
              <EmptyState icon={History} title={t('backup.empty')} description={t('backup.emptyDesc')} />
            ) : (
              <div className="space-y-1.5 max-h-[40vh] overflow-y-auto">
                {backups.map((b) => (
                  <div key={b.id} className="flex items-center gap-3 p-2.5 rounded-lg bg-glass border border-brd/50 hover:border-brd transition-colors">
                    <div className={cn('w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0',
                      b.status === 'success' ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger')}>
                      {b.status === 'success' ? <CheckCircle size={16} /> : <XCircle size={16} />}
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium">{formatDate(b.created_at)}</span>
                        <span className={cn('px-1.5 py-0.5 rounded text-[11px] font-medium',
                          b.backup_type === 'auto' ? 'bg-accent/15 text-accent' : 'bg-glass text-tx3')}>
                          {b.backup_type === 'auto' ? t('backup.auto') : t('backup.manual')}
                        </span>
                      </div>
                      <div className="text-xs text-tx3 truncate">
                        {b.status === 'success' ? fmtSize(b.config_size) : (b.error_message || t('oltForm.failed'))}
                      </div>
                    </div>
                    {b.status === 'success' && (
                      <button onClick={() => downloadBackup(b.id)} title={t('backup.download')} aria-label={t('backup.download')}
                        className="p-1.5 rounded-lg hover:bg-glass text-tx3 hover:text-accent transition-colors">
                        <Download size={14} />
                      </button>
                    )}
                    <button onClick={() => deleteBackup(b.id)} title={t('common.delete')} aria-label={t('common.delete')}
                      className="p-1.5 rounded-lg hover:bg-danger/15 text-tx3 hover:text-danger transition-colors">
                      <Trash2 size={14} />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
      </div>
    </Modal>
  );
}


/* ─── PON Port Control Modal (Fase 8) ─── */
function PonPortControlModal({ oltId, oltName, onClose }: { oltId: number; oltName: string; onClose: () => void }) {
  const { t } = useTranslation();
  const [ports, setPorts] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<number | null>(null);

  const load = () => {
    setLoading(true);
    fetch(`/api/olt/${oltId}/pon-ports`, { credentials: 'include' })
      .then(r => r.json())
      .then(d => setPorts(Array.isArray(d) ? d : (d.ports || [])))
      .catch(() => setPorts([]))
      .finally(() => setLoading(false));
  };
  useEffect(() => { load(); }, [oltId]);

  const toggle = async (port: any) => {
    const isUp = (port.admin_status || 'up') === 'up';
    const action = isUp ? 'disable' : 'enable';
    if (isUp) {
      const n = port.onu_count ?? 0;
      const ok = await confirm({
        title: t('pon.disableTitle', { port: port.port_name }),
        message: t('pon.disableMsg', { n }),
        confirmLabel: t('pon.disableConfirm', { n }), variant: 'danger',
      });
      if (!ok) return;
    }
    setBusy(port.id);
    try {
      const r = await fetch(`/api/olt/${oltId}/pon-port/${port.id}/toggle`, {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ action }),
      }).then(r => r.json());
      if (r.success) {
        toast.success(t(action === 'disable' ? 'pon.disabled' : 'pon.enabled', { port: port.port_name }));
        load();
      } else toast.error(r.message || t('oltForm.failed'));
    } finally { setBusy(null); }
  };

  return (
    <Modal open onClose={onClose} icon={<Power size={16} />} title={t('pon.title', { name: oltName })} size="lg">
      <div className="text-[11px] text-tx3 mb-3">
        {t('pon.note')}
      </div>
      {loading ? <div className="text-xs text-tx3 py-6 text-center">{t('common.loading')}</div> : (
        <div className="max-h-[60vh] overflow-y-auto space-y-1">
          {ports.length === 0 && <div className="text-xs text-tx3 py-6 text-center">{t('pon.empty')}</div>}
          {ports.map(p => {
            const up = (p.admin_status || 'up') === 'up';
            return (
              <div key={p.id} className="flex items-center gap-3 p-2 rounded bg-glass">
                <span className={`w-2 h-2 rounded-full flex-shrink-0 ${up ? 'bg-success' : 'bg-danger'}`} />
                <div className="flex-1 min-w-0">
                  <div className="text-xs font-semibold font-mono truncate">{p.port_name}</div>
                  <div className="text-[11px] text-tx3">{p.name || p.description || ''} • {p.onu_count ?? 0} ONU</div>
                </div>
                <span className={`text-[11px] px-2 py-0.5 rounded ${up ? 'bg-success/20 text-success' : 'bg-danger/20 text-danger'}`}>
                  {up ? 'UP' : 'DOWN'}
                </span>
                <button onClick={() => toggle(p)} disabled={busy === p.id}
                  className={`px-2.5 py-1 text-[11px] rounded font-medium disabled:opacity-50 ${
                    up ? 'bg-danger/15 text-danger hover:bg-danger/25' : 'bg-success/15 text-success hover:bg-success/25'}`}>
                  {busy === p.id ? '…' : up ? t('common.disable') : t('common.enable')}
                </button>
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}
