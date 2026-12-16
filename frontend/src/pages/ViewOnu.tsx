import { useParams, useNavigate } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, type RxAnomaly } from '../lib/api';
import { cn, formatDate } from '../lib/utils';
import { toast } from '../components/Toast';
import { confirm } from '../components/ConfirmDialog';
import {
  Wifi, Clock, RefreshCw, RotateCcw, Trash2, Ban, Eraser,
  FileText, Radio, Globe, Shield, Key, Plug, Database, Layers,
  Edit3, ArrowDown, ArrowUp, Activity, Plus, Save, Power, WifiOff, ChevronDown, Replace,
  Cable, Cpu, Server, GitMerge, Box, Split, Home, AlertTriangle, ChevronRight, MapPin, Lock, Unlock,
  Stethoscope,
} from 'lucide-react';
import { LocationPicker } from '../components/LocationPicker';
import { useState, useEffect, useRef } from 'react';
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts';
import { useHasPerm } from '../hooks/useHasPerm';
import { useGenieacsEnabled } from '../hooks/useGenieacsEnabled';
import { AcsNativePanel } from '../components/acs/AcsNativePanel';
import { fetchOmciConfig } from '../lib/onuConfig';
import { useTranslation } from 'react-i18next';
import { LossBudget } from '../components/ftth/LossBudget';
import { Breadcrumb } from '../components/layout/Breadcrumb';
import { Card, EmptyState, Modal, Button, ActionMenu, Notice, Sparkline } from '../components/ui';

interface ModalState { type: string; data?: Record<string, unknown>; }

const AUTH_TYPE_LABELS: Record<string, string> = {
  'wpa2-psk': 'WPA2-PSK',
  'wpa-psk': 'WPA-PSK',
  'wpa-wpa2-psk': 'Mixed WPA/WPA2-PSK',
  'open': 'Open',
  'open-system': 'Open',
  'no-auth': 'Open',
};
const authTypeLabel = (raw: string | undefined): string => {
  if (!raw) return '--';
  return AUTH_TYPE_LABELS[raw] || raw;
};

export function ViewOnu() {
  const { t } = useTranslation();
  const { id, oltId, frame, slot, onuNum } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();

  // Support both URL formats:
  // 1. /onus/:id (simple DB id)
  // 2. /all-onus/view-c3-r/gpon/:oltId/:frame/:slot/:onuNum (R-Config compatible)
  const [resolvedId, setResolvedId] = useState<number>(id ? Number(id) : 0);
  const rconfigMode = !id && oltId && frame && slot && onuNum;

  // If R-Config URL, look up the ONU by address
  useEffect(() => {
    if (rconfigMode) {
      fetch(`/api/onu/lookup/${oltId}/${frame}/${slot}/${onuNum}`, { credentials: 'include' })
        .then(r => r.json())
        .then(d => { if (d.success && d.id) setResolvedId(d.id); })
        .catch(() => {});
    }
  }, [rconfigMode, oltId, frame, slot, onuNum]);

  const onuId = resolvedId;
  const [modal, setModal] = useState<ModalState | null>(null);
  const [configContent, setConfigContent] = useState('');
  const [trafficHistory, setTrafficHistory] = useState<Array<{ t: string; dl: number; ul: number }>>([]);

  const { data, isLoading, error } = useQuery({
    queryKey: ['onu-detail', onuId], queryFn: () => api.onuDetail(onuId), enabled: !!onuId, refetchInterval: 120000,
  });

  // Live detail from Telnet — lazy, no auto-refetch (manual refresh only)
  const { data: liveData, isFetching: liveFetching, refetch: refetchLive } = useQuery<{
    success: boolean; live_detail: Record<string, unknown> | null; live_detail_error: string | null;
    history: Array<{ date: string; event: string }>;
    wan_services_json: string;
  }>({
    queryKey: ['onu-live-detail', onuId], queryFn: () => api.onuLiveDetail(onuId), enabled: !!onuId, refetchInterval: false,
  });

  // The OLT's Telnet/SSH session is sometimes busy or times out — that fetch
  // then comes back with no data. Keep showing the last successful result
  // instead of blanking out the service config, and surface the failure via
  // toast so "Refresh Live" doesn't look like it silently wiped everything.
  const [lastGoodLiveDetail, setLastGoodLiveDetail] = useState<Record<string, unknown> | null>(null);

  // Invalidate DB detail when live data arrives (replaces React Query v4 onSuccess)
  // Also invalidate all-onus so All ONU page shows updated RX power after returning
  useEffect(() => {
    if (liveData) {
      if (liveData.live_detail) {
        setLastGoodLiveDetail(liveData.live_detail);
      } else if (liveData.live_detail_error) {
        toast.error(t('vo.liveFailed', { err: liveData.live_detail_error }));
      }
      qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
      qc.invalidateQueries({ queryKey: ['all-onus'] });
      qc.invalidateQueries({ queryKey: ['onu-tr069', onuId] });
      qc.invalidateQueries({ queryKey: ['onu-rx-history', onuId] });
    }
  }, [liveData, onuId, qc]);

  // Live traffic polling every 3 seconds (matches R-Config behavior)
  const { data: trafficData } = useQuery({
    queryKey: ['onu-traffic', onuId], queryFn: () => api.onuTraffic(onuId), enabled: !!onuId, refetchInterval: 3000,
  });

  // Accumulate traffic history for the live chart (keep last 30 points)
  useEffect(() => {
    if (!trafficData?.traffic) return;
    const parseKbps = (s: string) => { const n = parseFloat(s); return isNaN(n) ? 0 : n; };
    const now = new Date();
    const t = `${now.getHours().toString().padStart(2,'0')}:${now.getMinutes().toString().padStart(2,'0')}:${now.getSeconds().toString().padStart(2,'0')}`;
    const dl = parseKbps(trafficData.traffic.downstream_kbps);
    const ul = parseKbps(trafficData.traffic.upstream_kbps);
    setTrafficHistory(prev => [...prev.slice(-29), { t, dl, ul }]);
  }, [trafficData]);

  const [pendingAction, setPendingAction] = useState<string | null>(null);

  const actionMut = useMutation({
    mutationFn: async (action: string) => { setPendingAction(action); return api.onuAction(onuId, action); },
    onSuccess: (d, action) => {
      setPendingAction(null);
      if (d.success) {
        if (action === 'delete') {
          toast.success(t('vo.deletedSyncing'));
          navigate('/dashboard/onus');
          return;
        }
        const labels: Record<string, string> = {
          'reset': 'Reboot', 'clear-config': 'Clear Config', 'disable': 'Disable',
          'enable': 'Enable', 'restore-factory': t('vo.factoryReset'), 'restore-factory-keep': 'Factory Reset (Keep Config)',
          'restore-wifi': 'WiFi Reset',
        };
        const label = labels[action] || 'Action';
        const autoSync = ['clear-config', 'restore-factory', 'restore-factory-keep', 'restore-wifi'].includes(action);
        toast.success(t(autoSync ? 'vo.actionDoneSync' : 'vo.actionDone', { label }));
        qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['all-onus'] });
        qc.invalidateQueries({ queryKey: ['notifications'] });
        qc.invalidateQueries({ queryKey: ['dashboard'] });
        qc.invalidateQueries({ queryKey: ['olts'] });
        // Re-fetch after auto-sync completes (sync takes ~5-10s)
        if (autoSync) {
          setTimeout(() => {
            qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['all-onus'] });
            qc.invalidateQueries({ queryKey: ['notifications'] });
            qc.invalidateQueries({ queryKey: ['dashboard'] });
            qc.invalidateQueries({ queryKey: ['olts'] });
          }, 8000);
          setTimeout(() => {
            qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['all-onus'] });
            qc.invalidateQueries({ queryKey: ['dashboard'] });
            qc.invalidateQueries({ queryKey: ['olts'] });
          }, 12000);
        }
        // For reboot/reset/factory-reset-keep: ONU takes ~15-60s to come back online, re-fetch after delay
        if (action === 'reset' || action === 'reboot' || action === 'restore-factory-keep') {
          setTimeout(() => {
            qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['all-onus'] });
            qc.invalidateQueries({ queryKey: ['dashboard'] });
          }, 15000);
          setTimeout(() => {
            qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
            qc.invalidateQueries({ queryKey: ['all-onus'] });
            qc.invalidateQueries({ queryKey: ['dashboard'] });
          }, 30000);
        }
      } else toast.error(d.message || 'Action failed');
    },
    onError: (_e, action) => { setPendingAction(null); toast.error(t('vo.actionFailed', { action })); },
  });

  const getStatusMut = useMutation({
    mutationFn: async () => { setPendingAction('get-status'); return api.onuGetStatus(onuId); },
    onSuccess: (d) => {
      setPendingAction(null);
      const status = d.status || d.data;
      if (d.success && status) { setModal({ type: 'getStatus', data: status }); qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['all-onus'] }); } else toast.error(d.message || t('vo.getStatusFailed'));
    },
    onError: () => { setPendingAction(null); toast.error(t('vo.getStatusFailed')); },
  });

  const replaceMut = useMutation({
    mutationFn: async (newSerial: string) => { setPendingAction('replace'); return api.onuReplace(onuId, newSerial); },
    onSuccess: (d) => {
      setPendingAction(null);
      if (d.success) {
        toast.success(d.message || 'ONU replaced successfully!');
        qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['all-onus'] });
        qc.invalidateQueries({ queryKey: ['dashboard'] });
        qc.invalidateQueries({ queryKey: ['olts'] });
        // Re-fetch after auto-sync (sync takes ~5-10s)
        setTimeout(() => {
          qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
          qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
          qc.invalidateQueries({ queryKey: ['all-onus'] });
          qc.invalidateQueries({ queryKey: ['dashboard'] });
        }, 8000);
        setTimeout(() => {
          qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
          qc.invalidateQueries({ queryKey: ['all-onus'] });
        }, 15000);
      } else toast.error(d.message || 'Replace failed');
      setModal(null);
    },
    onError: () => { setPendingAction(null); toast.error(t('vo.replaceFailed')); setModal(null); },
  });

  const updateFieldMut = useMutation({
    mutationFn: ({ field, value }: { field: string; value: string }) =>
      fetch(`/api/onu/${onuId}/update-field`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ field, value }) }).then(r => r.json()),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); setModal(null); toast.success(t('vo.updated')); },
    onError: () => toast.error(t('vo.updateFailed')),
  });

  // Auto-resync config from OLT when page opens (once per ONU) — DB only, fast
  const resyncedRef = useRef<number>(0);
  useEffect(() => {
    if (!onuId || resyncedRef.current === onuId) return;
    resyncedRef.current = onuId;
    // Only refresh live data, don't trigger heavy resync on page load
    refetchLive();
  }, [onuId, refetchLive]);

  if (isLoading || (!onuId && !rconfigMode)) return <Skeleton />;
  // Halaman pengganti "gagal memuat" hanya boleh tampil bila memang belum ada data.
  // Refetch latar (tiap 120 dtk, atau setelah data live OLT tiba) yang gagal sesekali
  // tetap membuat `error` terisi walau `data` lama masih ada; tanpa syarat ini seluruh
  // halaman — termasuk modal Edit/Tambah Service yang sedang dibuka — ikut hilang.
  if (!data && (error || onuId)) return (<div className="text-center py-20"><p className="text-tx3">{t('viewOnu.loadFailed')}</p><button onClick={() => navigate('/dashboard/onus')} className="mt-4 text-accent hover:underline text-sm">{t('viewOnu.backToAll')}</button></div>);
  if (!data) return <Skeleton />;

  const { onu } = data;
  const live_detail = lastGoodLiveDetail;
  const history = liveData?.history ?? [];
  const ld = live_detail || {};

  const doAction = async (action: string, label: string) => {
    const variant = action === 'delete' ? 'danger' : 'warning';
    // Teks khusus per aksi bila ada; selain itu kalimat umum.
    const known: Record<string, string> = {
      reset: 'reboot', 'restore-wifi': 'wifi', enable: 'enable', disable: 'disable',
      'clear-config': 'clear', 'restore-factory': 'factory', delete: 'delete',
    };
    const k = known[action];
    const ok = await confirm({
      title: k ? t(`vo.act_${k}_title`) : t('vo.actionConfirmTitle', { action: label }),
      message: k ? t(`vo.act_${k}_msg`, { name: onu.name }) : t('vo.actionConfirmMsg', { action: label, name: onu.name }),
      confirmLabel: label, variant,
    });
    if (ok) actionMut.mutate(action);
  };
  const openFieldEdit = (label: string, field: string, value: string) => setModal({ type: 'editField', data: { label, field, value } });
  const openSectionEdit = (section: string, index: number, entry: Record<string, string>) => {
    const merged = { ...entry };
    if (section === 'wifi' && onu.wifi_config) {
      try {
        const wcfg = JSON.parse(onu.wifi_config);
        const dbSsids = wcfg.ssids || [];
        const wifiNum = entry.wifi_num || String(index + 1);
        const dbMatch = dbSsids.find((s: Record<string, unknown>) => String(s.ssid_num) === String(wifiNum));
        if (dbMatch) {
          if (!merged.ssid_password || merged.ssid_password === '--') {
            merged.ssid_password = dbMatch.ssid_password || '';
          }
          if (!merged.ssid_auth_type || merged.ssid_auth_type === '--') {
            merged.ssid_auth_type = dbMatch.ssid_auth_type || '';
          }
        }
      } catch { /* ignore parse error */ }
    }
    setModal({ type: 'sectionEdit', data: { section, index, entry: merged } });
  };
  const openWanEdit = (svcIdx: number) => {
    const svc = (ld.wan_services as Record<string, Record<string, string>>)?.[`service${svcIdx}`] || {};
    setModal({ type: 'wanEdit', data: { svcIdx, svc: { ...svc }, serialNumber: onu.serial_number || '' } });
  };
  const deleteWanService = async (svcIdx: number) => {
    const ok = await confirm({ title: t('vo.delSvcTitle', { n: svcIdx }), message: t('vo.delSvcMsg', { n: svcIdx }), confirmLabel: t('common.delete'), variant: 'danger' });
    if (!ok) return;
    try {
      const res = await fetchOmciConfig(`/api/onu/${onuId}/wan-service/${svcIdx}`, {
        method: 'DELETE', headers: { 'X-Requested-With': 'XMLHttpRequest' }, credentials: 'include',
      });
      const d = await res.json();
      if (d.success) {
        toast.success(t('vo.svcDeleted', { n: svcIdx }));
        qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
        qc.invalidateQueries({ queryKey: ['all-onus'] });
      } else { toast.error(d.message || t('vo.deleteFailed')); }
    } catch { toast.error(t('vo.deleteFailed')); }
  };
  const showConfig = async () => {
    setPendingAction('show-config');
    try { const res = await fetch(`/api/onu/${onuId}/running-config`, { credentials: 'include' }); const d = await res.json(); setConfigContent(d.config || d.message || t('vo.noConfig')); setModal({ type: 'showConfig' }); }
    catch { toast.error(t('vo.getConfigFailed')); }
    finally { setPendingAction(null); }
  };
  const statusColor = (s: string) => s === 'online' ? 'bg-success/15 text-success' : s === 'los' ? 'bg-danger/15 text-danger' : s === 'dyinggasp' ? 'bg-warning/15 text-warning' : 'bg-offline/15 text-tx3';
  const sigColor = (v: number | null) => v === null ? 'text-tx3' : v >= -26 ? 'text-success' : v >= -28 ? 'text-warning' : 'text-danger';

  // Guard: for non-online ONUs, optical values are stale/cached — display as N/A
  const isOnline = onu.status === 'online';
  const rxOlt = isOnline ? onu.rx_power : null;
  const rxOnu = isOnline ? onu.onu_rx_power : null;
  const txOnu = isOnline ? onu.tx_power : null;

  // Compute online duration from last_online (real-time, no Refresh Live needed)
  const onlineDuration = (() => {
    if (!isOnline || !onu.last_online) return '';
    const diff = Date.now() - new Date(onu.last_online).getTime();
    if (diff <= 0) return '';
    const totalSec = Math.floor(diff / 1000);
    const d = Math.floor(totalSec / 86400);
    const h = Math.floor((totalSec % 86400) / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    return `${d}D ${h}H ${m}M`;
  })();

  const wanServices = (ld.wan_services as Record<string, Record<string, string>>) || {};
  const tcontProfiles = (ld.tcont_profiles as string[]) || [];
  const gemports = (ld.gemports as string[]) || [];
  const services = (ld.services as string[]) || [];
  const remoteAccess = (ld.remote_access as Array<Record<string, string>>) || [];
  const veipEntries = (ld.veip_entries as Array<Record<string, string>>) || [];
  const tr069Entries = (ld.tr069_entries as Array<Record<string, string>>) || [];
  const wifiEntriesRaw = (ld.wifi_entries as Array<Record<string, string>>) || [];
  // Merge password from DB wifi_config (ZTE doesn't expose WPA keys in running-config)
  // For EPON ONUs, live_detail has no wifi_entries — show from DB wifi_config
  let wifiEntries = wifiEntriesRaw;
  if (onu.wifi_config) {
    try {
      const wcfg = JSON.parse(onu.wifi_config);
      const dbSsids = wcfg.ssids || [];
      if (wifiEntriesRaw.length > 0) {
        // Merge passwords from DB into live entries, and add DB-only SSIDs
        // (newly added SSIDs may not appear in OLT running-config immediately)
        const liveNums = new Set(wifiEntriesRaw.map(w => String(w.wifi_num || '')));
        const merged = wifiEntriesRaw.map(w => {
          const num = w.wifi_num || '';
          const dbMatch = dbSsids.find((s: Record<string, unknown>) => String(s.ssid_num) === String(num));
          if (dbMatch && (!w.ssid_password || w.ssid_password === '--')) {
            return { ...w, ssid_password: dbMatch.ssid_password || '' };
          }
          return w;
        });
        // Append DB-only SSIDs not in live read-back
        for (const s of dbSsids) {
          if (!liveNums.has(String(s.ssid_num))) {
            merged.push({
              wifi_num: String(s.ssid_num || ''),
              ssid_name: String(s.ssid_name || ''),
              ssid_auth_type: String(s.ssid_auth_type || ''),
              ssid_password: String(s.ssid_password || ''),
              status: String(s.wifi_status || 'up'),
              mode: String(s.wifi_mode || ''),
              vlan: String(s.vlan || ''),
            });
          }
        }
        wifiEntries = merged;
      } else if (dbSsids.length > 0) {
        // No live wifi entries (EPON) — show from DB
        wifiEntries = dbSsids.map((s: Record<string, unknown>) => ({
          wifi_num: String(s.ssid_num || ''),
          ssid_name: String(s.ssid_name || ''),
          ssid_auth_type: String(s.ssid_auth_type || ''),
          ssid_password: String(s.ssid_password || ''),
          status: String(s.wifi_status || 'up'),
          mode: String(s.wifi_mode || ''),
          vlan: String(s.vlan || ''),
        }));
      }
    } catch { /* ignore */ }
  }
  const ethEntries = (ld.eth_entries as Array<Record<string, string>>) || [];
  const isEpon = (onu.card || '').toLowerCase() === 'epon';

  return (
    <div className="space-y-4 md:space-y-5 animate-fade-in">
      <Breadcrumb items={[
        { label: t('nav.dashboard'), path: '/dashboard' },
        { label: t('nav.allOnus'), path: '/dashboard/onus' },
        { label: t('viewOnu.breadcrumbView') },
      ]} />

      {/* Ringkasan ONU (redesign Fase 2): nama, status, dan redaman langsung
          terlihat di layar pertama HP, aksi tepat di bawahnya. */}
      <section className="surface-card rounded-xl p-4 md:p-5 flex flex-col gap-4">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-xl md:text-2xl font-bold font-display text-tx1 truncate">{onu.name || onu.serial_number || '-'}</h1>
              <span className={cn('inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium', statusColor(onu.status))}>
                <span className={cn('w-1.5 h-1.5 rounded-full', onu.status === 'online' ? 'bg-success' : onu.status === 'los' ? 'bg-danger' : 'bg-offline')} />{onu.status}
              </span>
            </div>
            <p className="mt-1 text-xs text-tx3 font-mono truncate">{[onu.olt_name, onu.onu_id_str, onu.serial_number].filter(Boolean).join(' · ')}</p>
          </div>
          <div className="flex items-end gap-5 sm:text-right shrink-0">
            <div>
              <div className="label-sm">RX ONU</div>
              <div className={cn('text-2xl md:text-3xl font-bold num leading-tight', sigColor(rxOnu))}>
                {rxOnu !== null ? rxOnu.toFixed(2) : 'N/A'}<span className="text-sm font-medium text-tx3 ml-1">{rxOnu !== null ? 'dBm' : ''}</span>
              </div>
            </div>
            <div>
              <div className="label-sm">RX OLT</div>
              <div className={cn('text-lg font-semibold num leading-tight', sigColor(rxOlt))}>
                {rxOlt !== null ? rxOlt.toFixed(2) : 'N/A'}<span className="text-xs font-medium text-tx3 ml-1">{rxOlt !== null ? 'dBm' : ''}</span>
              </div>
            </div>
          </div>
        </div>
      {/* Aksi ONU (redesign Fase 2): 3 aksi harian tetap terlihat, sisanya di
          menu "Lainnya" — aksi merusak dipisah di bagian bawah menu. Handler,
          izin, dan dialog konfirmasi sama seperti sebelumnya. */}
        <div className="flex flex-wrap items-center gap-2">
        <ActBtn icon={<Activity size={14} />} label={t('viewOnu.getStatus')} onClick={() => getStatusMut.mutate()} loading={pendingAction === 'get-status'} />
        {hasPerm('reboot_onu') && <ActBtn icon={<RotateCcw size={14} />} label={t('viewOnu.reboot')} onClick={() => doAction('reset', t('viewOnu.reboot'))} loading={pendingAction === 'reset'} />}
        <ActBtn icon={<FileText size={14} />} label={t('viewOnu.showConfig')} onClick={showConfig} loading={pendingAction === 'show-config'} />
        <ActionMenu
          className="py-2! px-3! text-xs! rounded-xl! font-medium"
          title={onu.name || t('ui.more')}
          actions={[
            ...(hasPerm('configure_onu') ? [{
              key: 'resync', label: t('viewOnu.resyncConfig'), icon: <RefreshCw size={16} />,
              disabled: !!pendingAction,
              onClick: async () => {
                const ok = await confirm({ title: t('vo.resyncTitle'), message: t('vo.resyncMsg', { name: onu.name }), confirmLabel: t('vo.resyncConfirm'), variant: 'warning' });
                if (ok) {
                  setPendingAction('resync');
                  try {
                    const res = await fetch(`/api/onu/${onuId}/resync-config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include' });
                    const d = await res.json();
                    if (d.success) { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); toast.success(t('vo.resynced')); } else toast.error(d.message || 'Failed');
                  } catch { toast.error(t('vo.resyncFailed')); }
                  finally { setPendingAction(null); }
                }
              },
            }] : []),
            ...(hasPerm('configure_onu') ? [
              { key: 'reset-wifi', label: t('viewOnu.resetWifi'), icon: <WifiOff size={16} />, disabled: !!pendingAction, onClick: () => doAction('restore-wifi', t('viewOnu.resetWifi')) },
              { key: 'replace', label: t('viewOnu.replaceOnu'), icon: <Replace size={16} />, disabled: !!pendingAction, onClick: () => setModal({ type: 'replaceOnu' }) },
            ] : []),
            ...(hasPerm('disable_onu') && onu.status !== 'online' ? [
              { key: 'enable', label: t('viewOnu.enableOnu'), icon: <Activity size={16} />, disabled: !!pendingAction, onClick: () => doAction('enable', t('common.enable')) },
            ] : []),
            // ── aksi merusak ──
            ...(hasPerm('reset_onu') ? [{
              key: 'reset-reconfig', label: t('viewOnu.resetReconfig'), icon: <RefreshCw size={16} />, danger: true,
              disabled: !!pendingAction,
              onClick: async () => {
                const ok = await confirm({
                  title: t('vo.resetReconfigTitle'),
                  message: t('vo.resetReconfigMsg', { name: onu.name }),
                  confirmLabel: t('vo.resetReconfigConfirm'),
                  variant: 'warning',
                });
                if (ok) actionMut.mutate('restore-factory-keep');
              },
            }] : []),
            ...(hasPerm('disable_onu') && onu.status === 'online' ? [
              { key: 'disable', label: t('viewOnu.disableOnu'), icon: <Ban size={16} />, danger: true, disabled: !!pendingAction, onClick: () => doAction('disable', t('common.disable')) },
            ] : []),
            ...(hasPerm('clear_config_onu') ? [
              { key: 'clear-config', label: t('viewOnu.clearConfig'), icon: <Eraser size={16} />, danger: true, disabled: !!pendingAction, onClick: () => doAction('clear-config', t('viewOnu.clearConfig')) },
            ] : []),
            ...(hasPerm('reset_onu') ? [
              { key: 'factory', label: t('viewOnu.resetFactory'), icon: <Power size={16} />, danger: true, disabled: !!pendingAction, onClick: () => doAction('restore-factory', t('viewOnu.resetFactory')) },
            ] : []),
            ...(hasPerm('delete_onu') ? [
              { key: 'delete', label: t('common.delete'), icon: <Trash2 size={16} />, danger: true, disabled: !!pendingAction, onClick: () => doAction('delete', t('common.delete')) },
            ] : []),
          ]}
        />
        {pendingAction && !['get-status', 'reset', 'show-config'].includes(pendingAction) && (
          <span className="inline-flex items-center gap-1.5 text-xs text-tx3" role="status">
            <RefreshCw size={13} className="animate-spin" /> {t('common.loading')}
          </span>
        )}
      </div>
      </section>

      {/* ONU Details Card */}
      <Card
        title={t('viewOnu.details')}
        icon={<Radio size={16} />}
        action={
          <div className="flex items-center gap-2">
            <Button variant="secondary" icon={<RefreshCw size={13} />} loading={liveFetching} onClick={() => refetchLive()}>
              {t('viewOnu.refreshLive')}
            </Button>
            {hasPerm('configure_onu') && <SaveConfigBtn onuId={onuId} />}
          </div>
        }
      >
          <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-3 md:gap-4">
            <DetailField label={t('allOnus.colOlt')} value={onu.olt_name} />
            <DetailField label={(onu.card || '').toLowerCase() === 'epon' ? 'Epon Onu' : 'Gpon Onu'} value={onu.onu_id_str} mono onEdit={hasPerm('configure_onu') ? () => setModal({ type: 'moveOnu' }) : undefined} />
            <EditableField label={t('allOnus.actualType')} field="actual_type" value={onu.actual_type} onEdit={hasPerm('edit_onu_name') ? openFieldEdit : () => {}} />
            <DetailField label={t('viewOnu.onuType')} value={onu.onu_type || (ld.onu_type as string) || '-'} onEdit={hasPerm('configure_onu') ? () => setModal({ type: 'onuType' }) : undefined} />
            <DetailField label="SN/MAC" value={onu.serial_number} mono />
            <div>
              <div className="label-sm">{t('viewOnu.oltOnuRx')}</div>
              <div className="text-sm font-medium">
                <span className={sigColor(rxOlt)}>{rxOlt !== null ? `${rxOlt.toFixed(2)} dBm` : 'N/A'}</span>
                {' / '}
                <span className={sigColor(rxOnu)}>{rxOnu !== null ? `${rxOnu.toFixed(2)} dBm` : 'N/A'}</span>
              </div>
            </div>
            <div>
              <div className="label-sm">{t('common.status')}</div>
              <span className={cn('inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium', statusColor(onu.status))}>
                <span className={cn('w-1.5 h-1.5 rounded-full', onu.status === 'online' ? 'bg-success' : onu.status === 'los' ? 'bg-danger' : 'bg-offline')} />{onu.status}
              </span>
            </div>
            <DetailField label={t('viewOnu.onlineDuration')} value={ld.online_duration as string || (onu.status === 'online' ? 'Active' : '-')} />
            <EditableField label={t('common.name')} field="name" value={onu.name} onEdit={hasPerm('edit_onu_name') ? openFieldEdit : () => {}} />
            <EditableField label={t('common.description')} field="description" value={onu.description} onEdit={hasPerm('edit_onu_description') ? openFieldEdit : () => {}} />
            <DetailField label={t('viewOnu.location')} mono
              value={onu.latitude != null && onu.longitude != null ? `${onu.latitude}, ${onu.longitude}` : ''}
              onEdit={hasPerm('configure_onu') ? () => setModal({ type: 'location' }) : undefined} />
          </div>

          {/* Traffic: current values */}
          <div className="flex gap-2 md:gap-4 mt-4">
            <div className="flex-1 flex items-center gap-2 md:gap-3 p-2 md:p-3 rounded-lg bg-glass">
              <ArrowDown size={18} className="text-success flex-shrink-0" />
              <div className="min-w-0"><div className="text-[11px] md:text-xs text-tx3 font-semibold">{t('viewOnu.download')}</div><div className="text-sm md:text-base font-bold text-success truncate">{trafficData?.traffic?.downstream_kbps || '0 Kbps'}</div></div>
            </div>
            <div className="flex-1 flex items-center gap-2 md:gap-3 p-2 md:p-3 rounded-lg bg-glass">
              <ArrowUp size={18} className="text-accent flex-shrink-0" />
              <div className="min-w-0"><div className="text-[11px] md:text-xs text-tx3 font-semibold">{t('viewOnu.upload')}</div><div className="text-sm md:text-base font-bold text-accent truncate">{trafficData?.traffic?.upstream_kbps || '0 Kbps'}</div></div>
            </div>
          </div>
          {/* Traffic live chart */}
          {trafficHistory.length > 1 && (
            <div className="mt-3">
              <div className="flex items-center gap-4 mb-1 text-xs text-tx3">
                <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-success"></span> {t('viewOnu.download')}</span>
                <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-accent"></span> {t('viewOnu.upload')}</span>
              </div>
              <ResponsiveContainer width="100%" height={120}>
                <AreaChart data={trafficHistory} margin={{ top: 4, right: 4, left: -20, bottom: 0 }}>
                  <defs>
                    <linearGradient id="dlGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="var(--color-success)" stopOpacity={0.3}/>
                      <stop offset="95%" stopColor="var(--color-success)" stopOpacity={0}/>
                    </linearGradient>
                    <linearGradient id="ulGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="var(--color-accent)" stopOpacity={0.3}/>
                      <stop offset="95%" stopColor="var(--color-accent)" stopOpacity={0}/>
                    </linearGradient>
                  </defs>
                  <XAxis dataKey="t" tick={{ fontSize: 11, fill: 'var(--color-tx3)' }} interval="preserveStartEnd" />
                  <YAxis tick={{ fontSize: 11, fill: 'var(--color-tx3)' }} unit=" K" />
                  <Tooltip contentStyle={{ background: 'var(--bg-surface)', border: '1px solid var(--border-color)', borderRadius: 8, fontSize: 11 }} labelStyle={{ color: 'var(--text-2)' }} formatter={(v, name) => [`${v ?? 0} Kbps`, name === 'dl' ? t('viewOnu.download') : t('viewOnu.upload')]} />
                  <Area type="monotone" dataKey="dl" stroke="var(--color-success)" fill="url(#dlGrad)" strokeWidth={1.5} dot={false} />
                  <Area type="monotone" dataKey="ul" stroke="var(--color-accent)" fill="url(#ulGrad)" strokeWidth={1.5} dot={false} />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          )}

          <div className="mt-4 pt-4 border-t border-brd">
            <div className="label-sm mb-2 flex items-center gap-1.5"><Clock size={13} /> {t('viewOnu.eventsHistory')}</div>
            {history && history.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {(history as Array<Record<string, string>>).filter((h) => !(h.timestamp || '').startsWith('0000-00-00')).slice(0, 10).map((h, i) => {
                  const dateStr = h.timestamp || h.date || '';
                  const eventStr = h.status || h.event || '';
                  const isOnline = eventStr === '-' || eventStr.toLowerCase().includes('online');
                  return (
                    <div key={i} className="flex items-center gap-2 px-3 py-1.5 rounded-md bg-glass text-xs">
                      <span className="font-semibold">{dateStr}</span>
                      <span className={cn('px-1.5 py-0.5 rounded text-xs font-medium', isOnline ? 'bg-success/15 text-success' : eventStr?.includes('DyingGasp') ? 'bg-warning/15 text-warning' : eventStr?.includes('LOS') ? 'bg-danger/15 text-danger' : eventStr?.includes('Shutdown') ? 'bg-offline/15 text-tx3' : 'bg-offline/15 text-tx3')}>{isOnline ? 'Online' : eventStr || 'Unknown'}</span>
                    </div>
                  );
                })}
              </div>
            ) : (<div className="flex items-center gap-2 p-3 rounded-lg bg-glass text-xs text-tx3"><Clock size={14} /> {t('viewOnu.noEvents')} <strong>{t('viewOnu.getStatus')}</strong> {t('viewOnu.noEventsSuffix')}</div>)}
          </div>
      </Card>

      {/* Diagnosis otomatis: optik + PPPoE + riwayat putus + insiden */}
      <DiagnosisCard onuId={onuId} />

      {/* FTTH cable path — trace this customer back to the OLT */}
      <FtthPathCard onuId={onuId} />

      {/* WAN */}
      <Card title={t('viewOnu.wan')} icon={<Globe size={16} />}>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {[1,2,3,4].map(svcIdx => {
            const svc = wanServices[`service${svcIdx}`] || {};
            const hasConfig = !!svc.vlan;
            return (
              <div key={svcIdx} className="p-3 rounded-lg bg-glass">
                <div className="flex items-center gap-2">
                  <input type="checkbox" checked={hasConfig} readOnly className="cursor-pointer" />
                  <strong className="text-sm">Service {svcIdx}</strong>
                  {hasPerm('configure_onu') && (
                    <div className="ml-auto flex items-center gap-2">
                      <button onClick={() => openWanEdit(svcIdx)} className="text-accent hover:text-accent-hover" title="Edit"><Edit3 size={13} /></button>
                      {hasConfig && <button onClick={() => deleteWanService(svcIdx)} className="text-danger hover:text-danger" title="Delete"><Trash2 size={13} /></button>}
                    </div>
                  )}
                </div>
                {hasConfig ? (
                  <div className="mt-3 pl-1">
                    <div className="text-sm mb-2"><span className="text-accent font-bold">|</span> Vlan {svc.user_vlan || svc.vlan} - <strong>{svc.service_name || `service${svcIdx}`}</strong></div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-xs">
                      <span className="text-tx3">Download</span><strong>{svc.download_profile || 'DOWN-PPPOE'}</strong>
                      <span className="text-tx3">Upload</span><strong>{svc.upload_profile || 'UP-PPPOE'}</strong>
                      <span className="text-tx3">Mode</span><strong>{svc.mode || 'Bridge / ONU Webpage'}</strong>
                      <span className="text-tx3">IP</span><strong>{svc.ip && /^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(svc.ip) ? <a href={`http://${svc.ip}`} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" onClick={e => e.stopPropagation()}>{svc.ip}</a> : (svc.ip || '-')}</strong>
                      {(svc.mode || '').toLowerCase().includes('pppoe') && <>
                        <span className="text-tx3">PPPoE Username</span><strong>{svc.pppoe_username || '-'}</strong>
                        <span className="text-tx3">PPPoE Password</span><strong>{svc.pppoe_password || '-'}</strong>
                      </>}
                    </div>
                  </div>
                ) : (<div className="mt-2 pl-1 text-xs text-tx3"><span className="text-accent">|</span> <em>{t('vo.noConfig')}</em></div>)}
              </div>
            );
          })}
        </div>
      </Card>

      {/* Remote Access */}
      <Card title={t('viewOnu.remoteAccess')} icon={<Shield size={16} />}
        action={hasPerm('configure_onu') ? <button onClick={() => setModal({ type: 'aclEdit', data: { entry: {}, isNew: true, newIndex: remoteAccess.length + 1 } })} className="flex items-center gap-1 px-3 py-1.5 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent-hover"><Plus size={13} /> {t('vo.create')}</button> : undefined}>
        {remoteAccess.length > 0 ? (
          <DataTable headers={['ID','Mode',t('vo.ingressType'),t('vo.serviceList'),'Start IP','End IP','Action']}>
            {remoteAccess.map((acl, i) => (
              <tr key={i} className={hasPerm('configure_onu') ? 'cursor-pointer' : ''} onClick={hasPerm('configure_onu') ? () => setModal({ type: 'aclEdit', data: { entry: acl, index: parseInt(String(acl.acl_id)) || (i + 1), isNew: false } }) : undefined}>
                <td>{i+1}</td><td>{acl.mode||'-'}</td><td>{acl.ingress_type||'-'}</td><td>{acl.service_list||'-'}</td><td>{acl.start_ip||'-'}</td><td>{acl.end_ip||'-'}</td><td>{hasPerm('configure_onu') && <EditBtn />}</td>
              </tr>
            ))}
          </DataTable>
        ) : <EmptyState icon={Shield} title={isEpon ? t('viewOnu.eponRemoteAccess') : t('viewOnu.noRemoteAccess')} />}
      </Card>

      {/* VEIP */}
      <Card title={t('viewOnu.veip')} icon={<Key size={16} />}>
        {veipEntries.length > 0 ? (
          <DataTable headers={['ID','Status','Mode','Access VLAN','Trunk VLANs','Priority','IANA','Action']}>
            {veipEntries.map((v, i) => (
              <tr key={i} className={hasPerm('configure_onu') ? 'cursor-pointer' : ''} onClick={hasPerm('configure_onu') ? () => openSectionEdit('veip', i, v) : undefined}>
                <td>Veip {v.veip_id || i+1}</td><td><StatusPill online={v.status === 'UP'} label={v.status || 'UP'} /></td>
                <td>{v.mode||'N/A'}</td><td>{v.vlan||'--'}</td><td>--</td><td>{v.priority||'0'}</td><td>{v.iana||'N/A'}</td><td>{hasPerm('configure_onu') && <EditBtn />}</td>
              </tr>
            ))}
          </DataTable>
        ) : <EmptyState icon={Key} title={isEpon ? t('viewOnu.eponVeip') : t('viewOnu.noVeip')} />}
      </Card>

      {/* TR069 */}
      <Card title={t('viewOnu.tr069')} icon={<Shield size={16} />}>
        {tr069Entries.length > 0 ? (
          <DataTable headers={['ID','ACS','Username','Password','VLAN','Priority','Action']}>
            {tr069Entries.map((tr, i) => (
              <tr key={i} className={hasPerm('configure_onu') ? 'cursor-pointer' : ''} onClick={hasPerm('configure_onu') ? () => openSectionEdit('tr069', i, tr) : undefined}>
                <td>{i+1}</td><td className="font-mono text-xs">{tr.acs_url||'N/A'}</td>
                <td>{tr.username||'N/A'}</td><td>{tr.password||'N/A'}</td><td>{tr.vlan||'untag'}</td><td>{tr.priority||'N/A'}</td><td>{hasPerm('configure_onu') && <EditBtn />}</td>
              </tr>
            ))}
          </DataTable>
        ) : <EmptyState icon={Shield} title={isEpon ? t('viewOnu.eponTr069') : t('viewOnu.noTr069')} />}
      </Card>

      {/* WiFi */}
      <Card title={t('viewOnu.wifi')} icon={<Wifi size={16} />}
        action={hasPerm('configure_onu') ? (
          <button onClick={() => {
            const usedNums = wifiEntries.map(w => Number(w.wifi_num || 0));
            const next = [1,2,3,4,5,6,7,8].find(n => !usedNums.includes(n)) || 3;
            openSectionEdit('wifi', -1, { wifi_num: String(next), ssid_name: `Wifi ${next}`, status: 'up', mode: 'N/A', vlan: '', priority: '0' });
          }} className="flex items-center gap-1 px-3 py-1.5 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent-hover"><Plus size={13} /> {t('viewOnu.addSsid')}</button>
        ) : undefined}>
        {wifiEntries.length > 0 ? (() => {
          // Group SSIDs by band: 2.4GHz (1-4), 5GHz (5-8)
          const band24 = wifiEntries.filter(w => { const n = Number(w.wifi_num || 0); return n >= 1 && n <= 4; });
          const band5 = wifiEntries.filter(w => Number(w.wifi_num || 0) >= 5);
          const renderGroup = (label: string, entries: typeof wifiEntries) => entries.length > 0 ? (
            <div className="mb-2 last:mb-0">
              <div className="flex items-center gap-2 mb-1.5 px-1">
                <div className={cn('w-2 h-2 rounded-full', label.includes('5G') ? 'bg-info' : 'bg-accent')} />
                <span className="text-[11px] font-semibold text-tx2">{label}</span>
                <span className="text-[11px] text-tx3">({entries.length} SSID{entries.length > 1 ? 's' : ''})</span>
              </div>
              <DataTable headers={['Port','Status','Mode','Access VLAN','Trunk VLANs','SSID','Auth','Password','Action']}>
                {entries.map((w, i) => (
                  <tr key={w.wifi_num || i} className={hasPerm('configure_onu') ? 'cursor-pointer' : ''} onClick={hasPerm('configure_onu') ? () => openSectionEdit('wifi', wifiEntries.indexOf(w), w) : undefined}>
                    <td><strong>Wifi {w.wifi_num || '?'}</strong></td>
                    <td><StatusPill online={['up','UP'].includes(w.status)} label={(w.status||'up').toUpperCase()} /></td>
                    <td>{w.mode||'DHCP From Onu'}</td><td>{w.vlan||'--'}</td><td>--</td>
                    <td className="font-medium text-tx1">{w.ssid_name||'-'}</td>
                    <td className="text-tx3 text-xs">{authTypeLabel(w.ssid_auth_type)}</td>
                    <td className="text-tx3 text-xs font-mono">{w.ssid_password || '--'}</td>
                    <td>{hasPerm('configure_onu') && <EditBtn />}</td>
                  </tr>
                ))}
              </DataTable>
            </div>
          ) : null;
          return <div>{renderGroup('2.4 GHz', band24)}{renderGroup('5 GHz', band5)}</div>;
        })() : <EmptyState icon={Wifi} title={isEpon ? t('viewOnu.eponWifi') : t('viewOnu.noWifi')} />}
      </Card>

      {/* Ethernet */}
      <Card title={t('viewOnu.ethernet')} icon={<Plug size={16} />}>
        {ethEntries.length > 0 ? (
          <DataTable headers={['Port','Status','Mode','Access VLAN','Trunk VLANs','DHCP','Changes','Action']}>
            {ethEntries.map((e, i) => (
              <tr key={i} className={hasPerm('configure_onu') ? 'cursor-pointer' : ''} onClick={hasPerm('configure_onu') ? () => openSectionEdit('lan', i, e) : undefined}>
                <td><strong>LAN {e.gemport || i+1}</strong></td>
                <td><StatusPill online={e.status === 'up'} label={(e.status||'down').charAt(0).toUpperCase() + (e.status||'down').slice(1)} /></td>
                <td>{e.mode ? e.mode.charAt(0).toUpperCase() + e.mode.slice(1) : 'N/A'}</td><td>{e.access_vlan||'--'}</td><td>--</td>
                <td>{e.dhcp_mode||'Auto'}</td><td>{e.changes||'0'}</td><td>{hasPerm('configure_onu') && <EditBtn />}</td>
              </tr>
            ))}
          </DataTable>
        ) : <EmptyState icon={Plug} title={isEpon ? t('viewOnu.eponEth') : t('viewOnu.noEth')} />}
      </Card>

      {/* Optical Signal */}
      <Card title={t('viewOnu.opticalSignal')} icon={<Activity size={16} />}>
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
          <SignalBox label="RX Power (OLT)" value={rxOlt} />
          <SignalBox label="RX Power (ONU)" value={rxOnu} />
          <SignalBox label="TX Power (ONU)" value={txOnu} />
          <div className="p-3 rounded-lg bg-glass text-center"><div className="text-xs text-tx3 mb-1">{t('vo.distance')}</div><div className="text-lg font-bold font-mono">{String(ld.distance_m || onu.distance || '-')}</div><div className="text-xs text-tx3">m</div></div>
          <div className="p-3 rounded-lg bg-glass text-center"><div className="text-xs text-tx3 mb-1">{t('vo.onlineDuration')}</div><div className="text-lg font-bold">{onlineDuration || String(ld.online_duration || '-')}</div></div>
        </div>
        {isOnline && onu.rx_anomaly && <RxAnomalyNotice onuId={onuId} a={onu.rx_anomaly} />}
        <RxHistoryChart onuId={onuId} />
      </Card>

      {/* TCONT & GEM */}
      <Card title={t('viewOnu.tcontGem')} icon={<Database size={16} />}>
        {tcontProfiles.length > 0 && (<>
          <h6 className="text-xs text-tx3 mb-2 font-semibold">TCONT Profiles</h6>
          <DataTable headers={['#','TCONT ID','Profile']}>{tcontProfiles.map((t, i) => (<tr key={i}><td>{i+1}</td><td><strong>{t.split(" ")[1] || '-'}</strong></td><td>{t.includes("profile ") ? t.split("profile ")[1] : '-'}</td></tr>))}</DataTable>
        </>)}
        {gemports.length > 0 && (<>
          <h6 className="text-xs text-tx3 mb-2 mt-4 font-semibold">GEM Ports</h6>
          <DataTable headers={['#','GEM Port','TCONT']}>{gemports.map((g, i) => (<tr key={i}><td>{i+1}</td><td><strong>{g.split(" ")[1] || '-'}</strong></td><td>{g.includes("tcont ") ? g.split("tcont ")[1].split(" ")[0] : '-'}</td></tr>))}</DataTable>
        </>)}
        {tcontProfiles.length === 0 && gemports.length === 0 && <EmptyState icon={Database} title={isEpon ? t('viewOnu.eponTcont') : t('viewOnu.noTcont')} />}
      </Card>

      {/* TR-069 via GenieACS (Fase 3) */}
      <Tr069Panel onuId={onuId} />
      <AcsNativePanel onuId={onuId} />

      {/* VLAN Services */}
      <Card title={t('viewOnu.vlanServices')} icon={<Layers size={16} />}>
        {services.length > 0 ? (
          <DataTable headers={['#','Service Port','Vport','User VLAN','VLAN']}>
            {services.map((s, i) => { const parts = s.split(" "); const getVal = (kw: string) => { const idx = parts.indexOf(kw); return idx >= 0 && parts[idx+1] ? parts[idx+1] : '-'; }; return (<tr key={i}><td>{i+1}</td><td>{parts[1]||'-'}</td><td>{getVal('vport')}</td><td>{getVal('user-vlan')}</td><td>{getVal('vlan')}</td></tr>); })}
          </DataTable>
        ) : <EmptyState icon={Layers} title={isEpon ? t('viewOnu.eponServices') : t('viewOnu.noServices')} />}
      </Card>

      {/* MODALS */}
      {modal?.type === 'editField' && <EditFieldModal data={modal.data!} onSave={(value) => updateFieldMut.mutate({ field: modal.data!.field as string, value })} onClose={() => setModal(null)} loading={updateFieldMut.isPending} />}
      {modal?.type === 'location' && (
        <LocationEditModal
          latitude={onu.latitude} longitude={onu.longitude}
          loading={updateFieldMut.isPending}
          mapLocked={onu.map_locked}
          onToggleLock={async () => { const r = await api.onuMapLock(onuId, !onu.map_locked); if (r.success) { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); toast.success(r.map_locked ? t('vo.pinLocked') : t('vo.pinUnlocked')); } }}
          onSave={(lat, lng) => updateFieldMut.mutate({ field: 'location', value: `${lat},${lng}` })}
          onClose={() => setModal(null)}
        />
      )}
      {modal?.type === 'onuType' && <OnuTypeModal onuId={onuId} oltId={onu.olt_id} currentType={onu.onu_type || (ld.onu_type as string) || ''} onClose={() => setModal(null)} onSuccess={() => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); setModal(null); }} />}
      {modal?.type === 'moveOnu' && <MoveOnuModal onuId={onuId} onu={onu} onClose={() => setModal(null)} onSuccess={() => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); setModal(null); toast.success(t('vo.moved')); }} />}
      {modal?.type === 'sectionEdit' && <SectionEditModal data={modal.data!} onuId={onuId} oltId={onu.olt_id} onClose={() => setModal(null)} onSuccess={() => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); qc.invalidateQueries({ queryKey: ['all-onus'] }); qc.invalidateQueries({ queryKey: ['dashboard'] }); setModal(null); }} />}
      {modal?.type === 'aclEdit' && <AclEditModal data={modal.data!} onuId={onuId} onClose={() => setModal(null)} onSuccess={() => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); setModal(null); }} />}
      {modal?.type === 'showConfig' && (
        <Modal open onClose={() => setModal(null)} icon={<FileText size={16} />} title={t('viewOnu.runningConfig')} size="xl">
          <pre className="code-block !p-4 text-sm whitespace-pre-wrap break-all leading-relaxed">{configContent}</pre>
        </Modal>
      )}
      {modal?.type === 'getStatus' && <GetStatusModal status={modal.data as Record<string, unknown>} onClose={() => setModal(null)} />}
      {modal?.type === 'wanEdit' && <WanEditModal data={modal.data!} onuId={onuId} oltId={onu.olt_id} serialNumber={(modal.data!.serialNumber as string) || ''} onClose={() => setModal(null)} onSuccess={() => { qc.invalidateQueries({ queryKey: ['onu-detail', onuId] }); qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] }); setModal(null); }} />}
      {modal?.type === 'replaceOnu' && <ReplaceOnuModal onu={onu} onClose={() => setModal(null)} onConfirm={(newSerial) => replaceMut.mutate(newSerial)} loading={replaceMut.isPending} />}
    </div>
  );
}

/* ═══ MODAL COMPONENTS ═══ */

// ═══ Helper: fetch VLANs from OLT ═══
function useOltVlans(oltId: number) {
  const [vlans, setVlans] = useState<Array<{vlan_id: number; name: string}>>([]);
  useEffect(() => {
    fetch(`/api/olt/${oltId}/vlans`, { credentials: 'include' })
      .then(r => r.json()).then(d => { if (d.success && d.vlans) setVlans(d.vlans); }).catch(() => {});
  }, [oltId]);
  return vlans;
}

// ═══ SearchableSelect — custom dropdown that stays open during scroll ═══
function SearchableSelect({ label, value, onChange, options, placeholder }: {
  label: string; value: string; onChange: (v: string) => void;
  options: Array<{ value: string; label: string }>; placeholder?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const ref = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // Close on outside click
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const filtered = options.filter(o =>
    o.label.toLowerCase().includes(search.toLowerCase()) ||
    o.value.toLowerCase().includes(search.toLowerCase())
  );

  const selectedLabel = options.find(o => o.value === value)?.label || value || '';

  return (
    <div className="relative" ref={ref}>
      {label && <label className="label-sm mb-1">{label}</label>}
      <button
        type="button"
        onClick={() => { setOpen(!open); setSearch(''); setTimeout(() => inputRef.current?.focus(), 50); }}
        className="input-field w-full text-left flex items-center justify-between gap-2 cursor-pointer"
      >
        <span className={cn('truncate text-sm', !value && 'text-tx3')}>
          {value ? selectedLabel : (placeholder || 'Select...')}
        </span>
        <ChevronDown size={14} className={cn('text-tx3 flex-shrink-0 transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div
          className="absolute z-[9999] mt-1 w-full rounded-xl border border-brd shadow-lg overflow-hidden"
          style={{ background: 'var(--bg-surface)' }}
          onMouseDown={e => e.stopPropagation()} // Prevent modal scroll from closing this
        >
          {/* Search input */}
          <div className="p-2 border-b border-brd">
            <input
              ref={inputRef}
              type="text"
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder={t('vo.search')}
              className="w-full h-8 px-3 rounded-lg text-sm bg-glass border border-brd outline-none focus:border-accent/50"
              onKeyDown={e => { if (e.key === 'Escape') setOpen(false); }}
            />
          </div>
          {/* Options list */}
          <div className="max-h-48 overflow-y-auto overscroll-contain">
            {filtered.length === 0 ? (
              <div className="px-3 py-2 text-xs text-tx3">{t('vo.noResults')}</div>
            ) : (
              filtered.map(o => (
                <button
                  key={o.value}
                  type="button"
                  onClick={() => { onChange(o.value); setOpen(false); setSearch(''); }}
                  className={cn(
                    'w-full text-left px-3 py-2 text-sm hover:bg-accent/10 transition-colors',
                    o.value === value ? 'bg-accent/15 text-accent font-medium' : 'text-tx1'
                  )}
                >
                  {o.label}
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}

// ═══ Helper: fetch speed profiles from OLT ═══
function useOltProfiles(oltId: number) {
  const [profiles, setProfiles] = useState<{tcont: string[]; traffic: string[]; wan_ip_profiles: Array<{name: string; cvlan?: string}>}>({tcont: [], traffic: [], wan_ip_profiles: []});
  useEffect(() => {
    fetch(`/api/olt/${oltId}/speed-profiles`, { credentials: 'include' })
      .then(r => r.json()).then(d => { if (d.success) setProfiles({ tcont: d.tcont || [], traffic: d.traffic || [], wan_ip_profiles: d.wan_ip_profiles || [] }); }).catch(() => {});
  }, [oltId]);
  return profiles;
}

function EditFieldModal({ data, onSave, onClose, loading }: { data: Record<string, unknown>; onSave: (v: string) => void; onClose: () => void; loading: boolean; }) {
  const { t } = useTranslation();
  const [val, setVal] = useState((data.value as string) || '');
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return (
    <Modal open onClose={onClose} title={t('vo.editFieldTitle', { label: data.label as string })}
      footer={<><Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={loading} onClick={() => onSave(val)}>{t('vo.saveChanges')}</Button></>}
    >
      <input ref={ref} type="text" value={val} onChange={e => setVal(e.target.value)} className="input-field" onKeyDown={e => { if (e.key === 'Enter') onSave(val); }} />
    </Modal>
  );
}

function MoveOnuModal({ onuId, onu, onClose, onSuccess }: { onuId: number; onu: { olt_id: number; slot: number; port: number; onu_id: number }; onClose: () => void; onSuccess: () => void; }) {
  const { t } = useTranslation();
  const [card, setCard] = useState(String(onu.slot));
  const [pon, setPon] = useState(String(onu.port));
  const [onuIdMode, setOnuIdMode] = useState<'auto' | 'manual'>('auto');
  const [onuIdValue, setOnuIdValue] = useState(String(onu.onu_id));
  const [structure, setStructure] = useState<{ card: number; ports: number[] }[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    fetch(`/api/olt/${onu.olt_id}/pon-structure`, { credentials: 'include' })
      .then(r => r.json())
      .then(d => { if (d.success && d.structure.length) setStructure(d.structure); });
  }, [onu.olt_id]);

  const availablePorts = structure.find(s => s.card === Number(card))?.ports || [];

  const save = async () => {
    setLoading(true);
    try {
      const res = await fetch(`/api/onu/${onuId}/move`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ card: Number(card), pon: Number(pon), onu_id_mode: onuIdMode, onu_id_value: Number(onuIdValue) }),
      });
      const d = await res.json();
      if (d.success) { onSuccess(); }
      else { toast.error(d.message || t('vo.moveFailed')); }
    } catch { toast.error(t('vo.moveFailed')); }
    setLoading(false);
  };

  return (
    <Modal open onClose={onClose} title={t('vo.moveOnu')}
      footer={<><Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={loading} onClick={save}>{t('vo.saveChanges')}</Button></>}
    >
      <div className="space-y-4 md:space-y-5">
        <div>
          <label className="label-sm mb-2">Card</label>
          <select value={card} onChange={e => { setCard(e.target.value); setPon(''); }} className="input-field">
            {structure.length === 0
              ? <option value={String(onu.slot)}>{String(onu.slot)}</option>
              : structure.map(s => <option key={s.card} value={s.card}>{s.card}</option>)}
          </select>
        </div>
        <div>
          <label className="label-sm mb-2">PON</label>
          <select value={pon} onChange={e => setPon(e.target.value)} className="input-field">
            {availablePorts.length === 0
              ? <option value={String(onu.port)}>{String(onu.port)}</option>
              : availablePorts.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
        </div>
        <div>
          <label className="label-sm mb-2">ONU ID</label>
          <div className="flex gap-5">
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input type="radio" name="onuIdMode" checked={onuIdMode === 'auto'} onChange={() => setOnuIdMode('auto')} /> Automatic
            </label>
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input type="radio" name="onuIdMode" checked={onuIdMode === 'manual'} onChange={() => setOnuIdMode('manual')} /> Manually
            </label>
          </div>
          {onuIdMode === 'manual' && (
            <input type="number" min={1} max={128} value={onuIdValue} onChange={e => setOnuIdValue(e.target.value)}
              className="input-field mt-2" placeholder="ONU ID (1–128)" />
          )}
        </div>
      </div>
    </Modal>
  );
}

function ReplaceOnuModal({ onu, onClose, onConfirm, loading }: {
  onu: { serial_number: string; name: string; actual_type: string; card: string };
  onClose: () => void; onConfirm: (newSerial: string) => void; loading: boolean;
}) {
  const { t } = useTranslation();
  const [newSerial, setNewSerial] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const oldSn = onu.serial_number || '';
  const isEpon = (onu.card || '').toLowerCase() === 'epon';

  const handleConfirm = () => {
    if (!newSerial.trim()) return;
    onConfirm(newSerial.trim().toUpperCase());
  };

  const steps = [
    { label: t('vo.replStep1'), icon: Database },
    { label: t('vo.replStep2'), icon: Trash2 },
    { label: t('vo.replStep3'), icon: Plus },
    { label: t('vo.replStep4'), icon: Replace },
  ];

  return (
    <Modal open onClose={onClose} icon={<Replace size={16} />} title={t('vo.replaceTitle')}
      footer={
        <>
          <Button variant="secondary" disabled={loading} onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="warning" loading={loading} disabled={!newSerial.trim() || !confirmed} onClick={handleConfirm}>
            {t('vo.replaceOnu')}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {/* Current SN */}
        <div className="p-3 rounded-lg bg-glass">
          <div className="text-xs text-tx3 mb-1">{t('vo.currentSn')}</div>
          <div className="text-sm font-mono font-bold">{oldSn || '--'}</div>
          <div className="text-xs text-tx3 mt-1">Name: {onu.name || '--'} | Type: {onu.actual_type || '--'} | {isEpon ? 'EPON' : 'GPON'}</div>
        </div>

        {/* New SN input */}
        <div>
          <label className="label-sm mb-2">{t('vo.newSn')}</label>
          <input
            type="text"
            value={newSerial}
            onChange={e => setNewSerial(e.target.value)}
            placeholder={isEpon ? 'e.g. 7488.2a70.7346 or 74882A707346' : 'e.g. ZTEGC1A2B3C4 or FHTTC18705B0'}
            className="input-field font-mono"
            disabled={loading}
            autoFocus
          />
        </div>

        {/* Warning */}
        <div className="p-3 rounded-lg border border-warning/30 bg-warning/10">
          <div className="flex items-start gap-2">
            <Shield size={16} className="text-warning shrink-0 mt-0.5" />
            <div className="text-xs text-warning leading-relaxed">
              <strong>{t('vo.warning')}</strong> Pergantian ONU akan menghapus ONU lama dan mengganti dengan perangkat baru menggunakan konfigurasi yang sama.
              {t('vo.replaceNote')}
            </div>
          </div>
        </div>

        {/* Confirm checkbox */}
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} disabled={loading} />
          {t('vo.understand')}
        </label>

        {/* Progress steps (shown during loading) */}
        {loading && (
          <div className="space-y-2 pt-2">
            {steps.map((step, i) => (
              <div key={i} className="flex items-center gap-2 text-xs text-tx3">
                <RefreshCw size={12} className="animate-spin text-accent" />
                <step.icon size={12} />
                <span>{step.label}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </Modal>
  );
}

function OnuTypeModal({ onuId, oltId, currentType, onClose, onSuccess }: { onuId: number; oltId: number; currentType: string; onClose: () => void; onSuccess: () => void; }) {
  const { t } = useTranslation();
  const [types, setTypes] = useState<string[]>([]);
  const [selected, setSelected] = useState(currentType);
  const [loading, setLoading] = useState(false);
  const [status, setStatus] = useState('Loading types from OLT...');
  useEffect(() => {
    fetch(`/api/olt/${oltId}/onu-types`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.types && d.types.length > 0) {
          const names = d.types.map((t: unknown) => typeof t === 'string' ? t : (t as Record<string, string>).type_name).filter(Boolean);
          setTypes(names); setStatus(`${names.length} types found on OLT`);
        }
        else setStatus('No types found.');
      }).catch(e => setStatus('Error: ' + e.message));
  }, [oltId]);
  const save = async () => { if (!selected) { toast.error(t('vo.selectTypeFirst')); return; } setLoading(true); try { const res = await fetch(`/api/onu/${onuId}/update-field`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ field: 'onu_type', value: selected }) }); const d = await res.json(); if (d.success) { onSuccess(); toast.success(t('vo.typeUpdated')); } else { toast.error(d.message || 'Failed to update ONU type'); } } catch { toast.error('Failed'); } setLoading(false); };
  return (
    <Modal open onClose={onClose} title={t('vo.onuTypeTitle')}
      footer={<><Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={loading} onClick={save}>{t('vo.saveChanges')}</Button></>}
    >
      <p className="text-xs text-tx3 mb-3">{status}</p>
      <select value={selected} onChange={e => setSelected(e.target.value)} className="input-field">
        <option value="" disabled>{t('vo.selectType')}</option>
        {types.map(t => <option key={t} value={t}>{t}</option>)}
      </select>
    </Modal>
  );
}

// ═══ WAN EDIT MODAL (matches original HTML exactly) ═══
function WanEditModal({ data, onuId, oltId, serialNumber, onClose, onSuccess }: { data: Record<string, unknown>; onuId: number; oltId: number; serialNumber: string; onClose: () => void; onSuccess: () => void; }) {
  const { t } = useTranslation();
  const svcIdx = data.svcIdx as number;
  const svc = data.svc as Record<string, string>;
  const vlans = useOltVlans(oltId);
  const profiles = useOltProfiles(oltId);

  // Detect non-ZTE (VEIP) ONU — uses host 1, no iphost
  const sn = (serialNumber || '').toUpperCase();
  const useVeip = sn && !sn.startsWith('ZTEG') && !sn.startsWith('ZTE');

  const isWanIp = (svc.mode || '').includes('Wan-IP');
  const isPppoe = (svc.mode || '').toLowerCase().includes('pppoe');

  const [enabled, setEnabled] = useState(!!svc.vlan);
  const [vlan, setVlan] = useState(svc.vlan || svc.user_vlan || '');
  const [cosEnabled, setCosEnabled] = useState(false);
  const [cos, setCos] = useState('');
  const [dlProfile, setDlProfile] = useState(svc.download_profile || 'default');
  const [ulProfile, setUlProfile] = useState(svc.upload_profile || 'default');
  const [mode, setMode] = useState(isPppoe ? 'PPPoE NAT' : isWanIp ? 'Wan-IP' : 'Bridge / ONU Webpage');
  const existingWanIpMode = isWanIp ? ((svc.mode || '').toLowerCase().includes('pppoe') ? 'pppoe' : (svc.mode || '').toLowerCase().includes('static') ? 'static' : 'dhcp') : 'dhcp';
  const [wanIpMode, setWanIpMode] = useState(existingWanIpMode);
  const [vlanProfile, setVlanProfile] = useState(svc.wan_ip_profile || '');
  const [staticIp, setStaticIp] = useState({ ip: '', netmask: '', gateway: '', dns1: '' });
  const [pppoe, setPppoe] = useState({ username: '', password: '' });
  const [ping, setPing] = useState(true);
  const [traceroute, setTraceroute] = useState(false);
  const [loading, setLoading] = useState(false);

  const save = async () => {
    setLoading(true);
    try {
      const res = await fetchOmciConfig(`/api/onu/${onuId}/wan-service/${svcIdx}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({
          vlan, service_name: svc.service_name || `service${svcIdx}`,
          download_profile: dlProfile, upload_profile: ulProfile, mode,
          status: enabled ? 'enable' : 'disable',
          wan_ip_mode: wanIpMode, vlan_profile: vlanProfile,
          wan_ip: staticIp.ip, wan_netmask: staticIp.netmask,
          wan_gateway: staticIp.gateway, wan_dns1: staticIp.dns1,
          pppoe_username: pppoe.username, pppoe_password: pppoe.password,
          ping_response: ping, traceroute_response: traceroute,
        }),
      });
      const d = await res.json();
      if (d.success) { onSuccess(); toast.success(t('vo.wanUpdated')); } else { toast.error(d.message || 'Failed'); }
    } catch { toast.error('Failed'); }
    setLoading(false);
  };

  return (
    <Modal open onClose={onClose} icon={<Globe size={16} />} title={t('vo.serviceTitle', { n: svcIdx })} size="md"
      footer={<><Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={loading} onClick={save}>{t('vo.saveChanges')}</Button></>}
    >
      <div className="space-y-3 md:space-y-4">
        {/* Status */}
        <div><label className="label-sm mb-1">Status</label>
          <div className="flex gap-4"><label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="wanStatus" checked={enabled} onChange={() => setEnabled(true)} /> Enable</label><label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="wanStatus" checked={!enabled} onChange={() => setEnabled(false)} /> Disable</label></div>
        </div>

        {/* VLAN */}
        <div className="flex items-center gap-2"><input type="checkbox" checked={!!vlan} onChange={e => { if (!e.target.checked) setVlan(''); }} className="cursor-pointer" /><label className="label-sm cursor-pointer" onClick={() => { if (!vlan) setVlan(' '); }}>Vlan</label></div>
        {!!vlan && <div className="flex gap-2 md:gap-3 flex-wrap">
          <div className="flex-1 min-w-[140px]"><SearchableSelect label="" value={vlan} onChange={setVlan} options={vlans.map(v => ({ value: String(v.vlan_id), label: `${v.vlan_id} - ${v.name}` }))} placeholder={t('vo.selectVlan')} /></div>
          <div className="flex items-center gap-2"><input type="checkbox" checked={cosEnabled} onChange={e => setCosEnabled(e.target.checked)} className="cursor-pointer" /><span className="text-xs">CoS</span>
            {cosEnabled && <select value={cos} onChange={e => setCos(e.target.value)} className="input-field w-20"><option value="">CoS</option>{[0,1,2,3,4,5,6,7,8].map(c => <option key={c} value={c}>{c}</option>)}</select>}
          </div>
        </div>}

        {/* Service Limit Profile */}
        <div><label className="label-sm mb-1">Service Limit Profile</label>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <SearchableSelect label="Download (Traffic)" value={dlProfile} onChange={setDlProfile}
              options={[...new Set([...profiles.traffic, dlProfile].filter(Boolean))].map(p => ({ value: p, label: p }))} placeholder={t('vo.selectTraffic')} />
            <SearchableSelect label="Upload (TCONT)" value={ulProfile} onChange={setUlProfile}
              options={[...new Set([...profiles.tcont, ulProfile].filter(Boolean))].map(p => ({ value: p, label: p }))} placeholder={t('vo.selectTcont')} />
          </div>
        </div>

        {/* Mode */}
        <div><label className="label-sm mb-1">Mode {useVeip && <span className="text-[11px] text-info bg-info/10 px-1.5 py-0.5 rounded">VEIP (host 1)</span>}</label>
          <div className="flex flex-col gap-2">
            {[{v:'PPPoE NAT',l:'PPPoE NAT',disabled:!!useVeip},{v:'Wan-IP',l:'Wan-IP'},{v:'Bridge / ONU Webpage',l:'Bridge / ONU Webpage'}].map(m => (
              <label key={m.v} className={`flex items-center gap-2 text-sm ${m.disabled ? 'opacity-40 cursor-not-allowed' : 'cursor-pointer'}`}><input type="radio" name="wanMode" checked={mode === m.v} onChange={() => setMode(m.v)} disabled={m.disabled} /> {m.l} {m.disabled && <span className="text-[11px] text-danger">{t('vo.notSupported')}</span>}</label>
            ))}
          </div>
        </div>

        {/* Wan-IP sub-options */}
        {mode === 'Wan-IP' && <div className="space-y-3 pl-1 border-l-2 border-accent/30">
          <SearchableSelect label="Mode WAN-IP" value={wanIpMode} onChange={setWanIpMode} options={useVeip ? [{value:'dhcp',label:'DHCP'},{value:'static',label:'Static'}] : [{value:'dhcp',label:'DHCP'},{value:'pppoe',label:'PPPoE'},{value:'static',label:'Static'}]} />
          <SearchableSelect label="Vlan Profile" value={vlanProfile} onChange={setVlanProfile}
            options={profiles.wan_ip_profiles.map(wp => ({ value: wp.name, label: wp.cvlan ? `${wp.cvlan} - ${wp.name}` : wp.name }))}
            placeholder={t('vo.selectVlanProfile')} />
          {wanIpMode === 'pppoe' && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div><label className="label-sm mb-1">PPPoE Username</label><input type="text" value={pppoe.username} onChange={e => setPppoe(p => ({...p, username: e.target.value}))} placeholder="PPPoE Username" className="input-field" /></div>
            <div><label className="label-sm mb-1">PPPoE Password</label><input type="password" value={pppoe.password} onChange={e => setPppoe(p => ({...p, password: e.target.value}))} placeholder="PPPoE Password" className="input-field" /></div>
          </div>}
          {wanIpMode === 'static' && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div><label className="label-sm mb-1">IP Address</label><input type="text" value={staticIp.ip} onChange={e => setStaticIp(p => ({...p, ip: e.target.value}))} placeholder="e.g. 192.168.1.100" className="input-field" /></div>
            <div><label className="label-sm mb-1">Netmask</label><input type="text" value={staticIp.netmask} onChange={e => setStaticIp(p => ({...p, netmask: e.target.value}))} placeholder="e.g. 255.255.255.0" className="input-field" /></div>
            <div><label className="label-sm mb-1">Gateway</label><input type="text" value={staticIp.gateway} onChange={e => setStaticIp(p => ({...p, gateway: e.target.value}))} placeholder="e.g. 192.168.1.1" className="input-field" /></div>
            <div><label className="label-sm mb-1">DNS1</label><input type="text" value={staticIp.dns1} onChange={e => setStaticIp(p => ({...p, dns1: e.target.value}))} placeholder="e.g. 8.8.8.8" className="input-field" /></div>
          </div>}
          <div className="flex gap-4"><label className="flex items-center gap-2 text-xs cursor-pointer"><input type="checkbox" checked={ping} onChange={e => setPing(e.target.checked)} /> {t('vo.pingResp')}</label><label className="flex items-center gap-2 text-xs cursor-pointer"><input type="checkbox" checked={traceroute} onChange={e => setTraceroute(e.target.checked)} /> {t('vo.traceResp')}</label></div>
        </div>}

        {/* PPPoE NAT sub-options */}
        {mode === 'PPPoE NAT' && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pl-1 border-l-2 border-accent/30">
          <div><label className="label-sm mb-1">Username</label><input type="text" value={pppoe.username} onChange={e => setPppoe(p => ({...p, username: e.target.value}))} placeholder="PPPoE Username" className="input-field" /></div>
          <div><label className="label-sm mb-1">Password</label><input type="password" value={pppoe.password} onChange={e => setPppoe(p => ({...p, password: e.target.value}))} placeholder="PPPoE Password" className="input-field" /></div>
        </div>}
      </div>
    </Modal>
  );
}

// ═══ SECTION EDIT MODAL (WiFi/LAN/VEIP/TR069) ═══
function SectionEditModal({ data, onuId, oltId, onClose, onSuccess }: { data: Record<string, unknown>; onuId: number; oltId: number; onClose: () => void; onSuccess: () => void; }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const section = data.section as string;
  const entry = data.entry as Record<string, string>;
  const vlans = useOltVlans(oltId);
  const [loading, setLoading] = useState(false);

  // Build form state based on section type
  const [ssidNum, setSsidNum] = useState(entry.wifi_num || String((data.index as number ?? 0) + 1));
  const [status, setStatus] = useState((entry.status || 'up').toLowerCase() !== 'down' ? 'enable' : 'disable');
  const [mode, setMode] = useState(entry.mode || (section === 'wifi' ? 'N/A' : section === 'veip' ? 'Hybrid' : 'Access'));
  const [vlan, setVlan] = useState(entry.vlan || entry.access_vlan || '');
  const [priority, setPriority] = useState(entry.priority || '0');
  const [ssidNameEnabled, setSsidNameEnabled] = useState(true);
  const [ssidBroadcastName, setSsidBroadcastName] = useState(entry.ssid_name || '');
  const [ssidAuthEnabled, setSsidAuthEnabled] = useState(true);
  const [ssidAuthType, setSsidAuthType] = useState(entry.ssid_auth_type || 'open');
  const [ssidPassword, setSsidPassword] = useState(entry.ssid_password || '');
  const [ssidPwFromDb] = useState(!!entry.ssid_password && entry.ssid_password !== '--');
  const [iana, setIana] = useState(entry.iana || '');
  const [dhcpMode, setDhcpMode] = useState(entry.dhcp_mode || 'Auto');
  const [acsUrl, setAcsUrl] = useState(entry.acs_url || '');
  const [username, setUsername] = useState(entry.username || '');
  const [password, setPassword] = useState(entry.password || '');
  const [tr069Vlan, setTr069Vlan] = useState(entry.vlan || '');
  const [tr069VlanMode, setTr069VlanMode] = useState(entry.vlan && entry.vlan !== 'untag' ? 'tag' : 'untag');

  const save = async () => {
    setLoading(true);
    try {
      const payload: Record<string, unknown> = { section, index: data.index };
      if (section === 'wifi') {
        payload.data = {
          ssid_num: Number(ssidNum),
          wifiMode: mode, wifiStatus: status, vlan, priority,
          ssid_name: ssidNameEnabled ? ssidBroadcastName.trim() : '',
          ssid_auth_type: ssidAuthEnabled ? ssidAuthType : '',
          ssid_password: ssidAuthEnabled && ssidAuthType !== 'open' ? ssidPassword : '',
        };
      } else if (section === 'lan') {
        payload.data = { lanMode: mode, lanStatus: status, access_vlan: vlan, dhcp_mode: dhcpMode };
      } else if (section === 'veip') {
        payload.data = { mode, vlan, priority, iana };
      } else if (section === 'tr069') {
        payload.data = { tr069Status: 'enable', acs_url: acsUrl, username, password, vlan: tr069VlanMode === 'tag' ? tr069Vlan : 'untag', priority };
      }
      const res = await fetchOmciConfig(`/api/onu/${onuId}/section-config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify(payload) });
      const d = await res.json();
      if (d.success) {
        // Delay refetch to let OLT apply changes (especially for interface eth state)
        await new Promise(r => setTimeout(r, 1500));
        onSuccess();
        toast.success(t('vo.updatedSyncing'));
        // Re-invalidate after auto-sync completes (~8s)
        setTimeout(() => {
          qc.invalidateQueries({ queryKey: ['onu-detail', onuId] });
          qc.invalidateQueries({ queryKey: ['onu-live-detail', onuId] });
          qc.invalidateQueries({ queryKey: ['all-onus'] });
          qc.invalidateQueries({ queryKey: ['dashboard'] });
        }, 8000);
      } else { toast.error(d.message || 'Failed'); }
    } catch { toast.error('Failed'); }
    setLoading(false);
  };

  const deleteEntry = async () => {
    const ok = await confirm({ title: t('vo.delSectionTitle', { section }), message: t('vo.delSectionMsg', { section }), confirmLabel: t('common.delete'), variant: 'danger' });
    if (ok) {
      try {
        const deleteData = section === 'wifi' ? { ssid_num: Number(ssidNum) } : {};
        const res = await fetchOmciConfig(`/api/onu/${onuId}/section-config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ section, action: 'delete', index: data.index, data: deleteData }) });
        const d = await res.json();
        if (d.success) { onSuccess(); toast.success(t('vo.deleted')); } else { toast.error(d.message || 'Failed'); }
      } catch { toast.error('Failed'); }
    }
  };

  const sectionTitle: Record<string, string> = { wifi: `Configure Wifi ${ssidNum}`, lan: 'Configure LAN', veip: 'Configure VEIP', tr069: 'Configure TR069' };
  const modeOptions: Record<string, Array<{v: string; l: string}>> = {
    wifi: [{v:'N/A',l:'N/A (DHCP From ONU)'},{v:'Access',l:'Access (Tag)'},{v:'Hybrid',l:'Hybrid'},{v:'Trunk',l:'Trunk'}],
    lan: [{v:'Access',l:'Access'},{v:'Hybrid',l:'Hybrid'},{v:'Trunk',l:'Trunk'}],
    veip: [{v:'Hybrid',l:'Hybrid'},{v:'Access',l:'Access'},{v:'Trunk',l:'Trunk'}],
  };

  // Fungsi render biasa, BUKAN komponen: komponen yang didefinisikan di dalam komponen lain
  // berganti identitas tiap render (halaman render ulang tiap 3 dtk karena polling traffic),
  // sehingga <select> ikut di-remount dan daftar pilihannya menutup sendiri.
  const renderVlanSelect = (value: string, onChange: (v: string) => void) => (
    <select value={value} onChange={e => onChange(e.target.value)} className="input-field">
      <option value="">{t('vo.selectVlanDash')}</option>
      {vlans.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} - {v.name}</option>)}
    </select>
  );

  return (
    <Modal open onClose={onClose} title={sectionTitle[section] || `Edit ${section}`} size="md"
      footer={
        <div className="w-full flex items-center justify-between gap-2">
          {section !== 'tr069' ? <Button variant="danger" icon={<Trash2 size={14} />} onClick={deleteEntry}>Delete</Button> : <span />}
          <div className="flex gap-3">
            <Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button>
            <Button variant="primary" loading={loading} onClick={save}>{t('vo.saveChanges')}</Button>
          </div>
        </div>
      }
    >
      <div className="space-y-3 md:space-y-4">
        {/* TR069 fields */}
        {section === 'tr069' && <>
          <div><label className="label-sm mb-1">ACS URL</label><input type="text" value={acsUrl} onChange={e => setAcsUrl(e.target.value)} placeholder="http://192.168.54.254:7547" className="input-field" /></div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div><label className="label-sm mb-1">Username</label><input type="text" value={username} onChange={e => setUsername(e.target.value)} placeholder="acs" className="input-field" /></div>
            <div><label className="label-sm mb-1">Password</label><input type="password" value={password} onChange={e => setPassword(e.target.value)} placeholder="acs" className="input-field" /></div>
          </div>
          <div><label className="label-sm mb-1">VLAN Mode</label>
            <div className="flex gap-4 mb-2">
              <label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="tr069VlanMode" checked={tr069VlanMode === 'untag'} onChange={() => setTr069VlanMode('untag')} /> Untag</label>
              <label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="tr069VlanMode" checked={tr069VlanMode === 'tag'} onChange={() => setTr069VlanMode('tag')} /> Tag</label>
            </div>
            {tr069VlanMode === 'tag' && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="label-sm mb-1">VLAN</label>
                  <select value={tr069Vlan} onChange={e => setTr069Vlan(e.target.value)} className="input-field">
                    <option value="">{t('vo.selectVlanDash')}</option>
                    {vlans.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} - {v.name}</option>)}
                  </select>
                </div>
                <div>
                  <label className="label-sm mb-1">Priority</label>
                  <select value={priority} onChange={e => setPriority(e.target.value)} className="input-field">
                    {[0,1,2,3,4,5,6,7].map(c => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
              </div>
            )}
          </div>
        </>}

        {/* WiFi/LAN/VEIP common fields */}
        {section !== 'tr069' && <>
          {/* Status */}
          <div><label className="label-sm mb-1">Status</label>
            <div className="flex gap-4"><label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="secStatus" checked={status === 'enable'} onChange={() => setStatus('enable')} /> Enable</label><label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="secStatus" checked={status === 'disable'} onChange={() => setStatus('disable')} /> Disable</label></div>
          </div>

          {/* Mode */}
          {modeOptions[section] && <div><label className="label-sm mb-1">Mode</label>
            <div className="flex flex-wrap gap-3">{modeOptions[section].map(m => (
              <label key={m.v} className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="secMode" checked={mode === m.v} onChange={() => setMode(m.v)} /> {m.l}</label>
            ))}</div>
          </div>}

          {/* VLAN */}
          {section !== 'veip' && <div><label className="label-sm mb-1">Access Vlan</label>{renderVlanSelect(vlan, setVlan)}</div>}
          {section === 'veip' && <div><label className="label-sm mb-1">Access Vlan</label><input type="text" value={vlan} onChange={e => setVlan(e.target.value)} className="input-field" /></div>}

          {/* WiFi SSID Number selector */}
          {section === 'wifi' && (
            <div><label className="label-sm mb-1">SSID Number</label>
              <select value={ssidNum} onChange={e => setSsidNum(e.target.value)} className="input-field">
                {[1,2,3,4,5,6,7,8].map(n => <option key={n} value={n}>SSID {n}</option>)}
              </select>
            </div>
          )}

          {/* WiFi SSID Name (broadcast) */}
          {section === 'wifi' && (
            <div>
              <label className="label-sm mb-2">SSID</label>
              <div className="space-y-2 pl-1">
                <label className="flex items-center gap-2 text-sm cursor-pointer">
                  <input type="checkbox" checked={ssidNameEnabled} onChange={e => setSsidNameEnabled(e.target.checked)} />
                  <span className="text-tx2">Name</span>
                </label>
                {ssidNameEnabled && (
                  <input type="text" value={ssidBroadcastName} onChange={e => setSsidBroadcastName(e.target.value)}
                    placeholder={t('vo.ssidPh')} className="input-field" />
                )}
                <label className="flex items-center gap-2 text-sm cursor-pointer">
                  <input type="checkbox" checked={ssidAuthEnabled} onChange={e => setSsidAuthEnabled(e.target.checked)} />
                  <span className="text-tx2">{t('vo.authType')}</span>
                </label>
                {ssidAuthEnabled && (
                  <div className="space-y-2">
                    <select value={ssidAuthType} onChange={e => setSsidAuthType(e.target.value)} className="input-field">
                      <option value="wpa2-psk">WPA2-PSK</option>
                      <option value="wpa-psk">WPA-PSK</option>
                      <option value="wpa-wpa2-psk">Mixed WPA/WPA2-PSK</option>
                      <option value="open">{t('wiz.openAuth')}</option>
                    </select>
                    {ssidAuthType !== 'open' && (
                      <div className="space-y-1">
                        <input type="password" value={ssidPassword} onChange={e => setSsidPassword(e.target.value)}
                          placeholder={t('wiz.wifiKeyLabel')} className="input-field" />
                        {ssidPwFromDb && ssidPassword && (
                          <p className="text-xs text-tx3 italic">{t('vo.fromDb')}</p>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* LAN DHCP */}
          {section === 'lan' && <div><label className="label-sm mb-1">DHCP</label>
            <select value={dhcpMode} onChange={e => setDhcpMode(e.target.value)} className="input-field">
              <option value="Auto">Auto</option><option value="Manual">Manual</option><option value="None">None</option>
            </select>
          </div>}

          {/* VEIP IANA */}
          {section === 'veip' && <div><label className="label-sm mb-1">IANA</label><input type="text" value={iana} onChange={e => setIana(e.target.value)} className="input-field" /></div>}

          {/* Priority — not shown for WiFi (ZTE C320 doesn't support vlan port wifi priority) */}
          {section !== 'wifi' && <div><label className="label-sm mb-1">Priority</label><input type="text" value={priority} onChange={e => setPriority(e.target.value)} className="input-field" /></div>}
        </>}
      </div>
    </Modal>
  );
}

// ═══ ACL EDIT MODAL ═══
function AclEditModal({ data, onuId, onClose, onSuccess }: { data: Record<string, unknown>; onuId: number; onClose: () => void; onSuccess: () => void; }) {
  const { t } = useTranslation();
  const entry = (data.entry as Record<string, string>) || {};
  const isNew = data.isNew as boolean;
  const slWords = (entry.service_list || '').toLowerCase().split(/[\s,]+/).filter(Boolean);
  const [mode, setMode] = useState(() => {
    const m = (entry.mode || 'forward').toLowerCase();
    return (m === 'allow' || m === 'permit') ? 'forward' : (m === 'block' || m === 'deny') ? 'block' : m;
  });
  const [ingressType, setIngressType] = useState(entry.ingress_type || 'WAN');
  const [services, setServices] = useState<string[]>(() => {
    const all = ['HTTP','HTTPS','SNMP','SSH','TELNET','FTP','TR069'];
    return all.filter(s => slWords.includes(s.toLowerCase()) || (s === 'HTTP' && slWords.includes('web')));
  });
  const [startIp, setStartIp] = useState(entry.start_ip || '0.0.0.0');
  const [endIp, setEndIp] = useState(entry.end_ip || '0.0.0.0');
  const [loading, setLoading] = useState(false);

  const toggleService = (s: string) => setServices(prev => prev.includes(s) ? prev.filter(x => x !== s) : [...prev, s]);

  const save = async () => {
    setLoading(true);
    try {
      // For edit: data.index is the 1-based acl_id from OLT. For new: use newIndex (also 1-based).
      const aclIndex = typeof data.index === 'number' ? data.index : (typeof data.newIndex === 'number' ? data.newIndex : 1);
      const res = await fetchOmciConfig(`/api/onu/${onuId}/section-config`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({
          section: 'acl', action: isNew ? 'create' : 'edit',
          index: aclIndex,
          data: { index: aclIndex, mode, ingress_type: ingressType, service_list: services.join(','), start_ip: startIp, end_ip: endIp },
        }),
      });
      const d = await res.json();
      if (d.success) { onSuccess(); toast.success(isNew ? 'ACL created!' : 'ACL updated!'); } else { toast.error(d.message || 'Failed'); }
    } catch { toast.error('Failed'); }
    setLoading(false);
  };

  const deleteAcl = async () => {
    const ok = await confirm({ title: t('vo.deleteAcl'), message: t('vo.deleteAclMsg'), confirmLabel: t('common.delete'), variant: 'danger' });
    if (ok) {
      try {
        const res = await fetchOmciConfig(`/api/onu/${onuId}/section-config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ section: 'acl', action: 'delete', index: data.index, data: {} }) });
        const d = await res.json();
        if (d.success) { onSuccess(); toast.success(t('vo.aclDeleted')); } else { toast.error(d.message || 'Failed'); }
      } catch { toast.error('Failed'); }
    }
  };

  return (
    <Modal open onClose={onClose} icon={<Shield size={16} />} title={t('vo.remoteAccessTitle')} size="md"
      footer={
        <div className="w-full flex items-center justify-between gap-2">
          {!isNew ? <Button variant="danger" icon={<Trash2 size={14} />} onClick={deleteAcl}>Delete</Button> : <span />}
          <div className="flex gap-3">
            <Button variant="secondary" onClick={onClose}>{t('common.cancel')}</Button>
            <Button variant="primary" loading={loading} onClick={save}>{t('vo.saveChanges')}</Button>
          </div>
        </div>
      }
    >
      <div className="space-y-3 md:space-y-4">
        <div><label className="label-sm mb-1">Mode</label>
          <select value={mode} onChange={e => setMode(e.target.value)} className="input-field"><option value="forward">{t('vo.allow')}</option><option value="block">{t('vo.block')}</option></select>
        </div>
        <div><label className="label-sm mb-1">{t('vo.ingressType')}</label>
          <select value={ingressType} onChange={e => setIngressType(e.target.value)} className="input-field"><option value="WAN">WAN</option><option value="LAN">LAN</option></select>
        </div>
        <div><label className="label-sm mb-2">{t('vo.serviceList')}</label>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">{[{v:'HTTP',l:'WEB (HTTP)'},{v:'HTTPS',l:'HTTPS'},{v:'SNMP',l:'SNMP'},{v:'SSH',l:'SSH'},{v:'TELNET',l:'TELNET'},{v:'FTP',l:'FTP'},{v:'TR069',l:'TR069'}].map(s => (
            <label key={s.v} className="flex items-center gap-2 text-xs cursor-pointer"><input type="checkbox" checked={services.includes(s.v)} onChange={() => toggleService(s.v)} /> {s.l}</label>
          ))}</div>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div><label className="label-sm mb-1">{t('vo.startIp')}</label><input type="text" value={startIp} onChange={e => setStartIp(e.target.value)} placeholder="0.0.0.0" className="input-field" /></div>
          <div><label className="label-sm mb-1">{t('vo.endIp')}</label><input type="text" value={endIp} onChange={e => setEndIp(e.target.value)} placeholder="0.0.0.0" className="input-field" /></div>
        </div>
      </div>
    </Modal>
  );
}

// ═══ GET STATUS MODAL (matches R-Config Get Status output) ═══
function GetStatusModal({ status, onClose }: { status: Record<string, unknown> | undefined | null; onClose: () => void }) {
  const { t } = useTranslation();
  const safeStatus = status || {};
  const info = (safeStatus.interface || {}) as Record<string, string>;
  const opt = (safeStatus.optical || {}) as Record<string, Record<string, string>>;
  const upOpt = opt.up || {};
  const downOpt = opt.down || {};
  const onuModule = opt.onu_module || {};
  const hist = (safeStatus.history || []) as Array<{ authpass_time: string; offline_time: string; cause: string }>;
  const macs = (safeStatus.macs || []) as Array<{ mac: string; vlan: string; type: string; port: string; vport: string }>;
  const infoFields = [
    ['ONU Interface', info['ONU interface'] || ''],
    ['Name', info['Name'] || ''],
    ['Type', info['Type'] || ''],
    ['State', info['State'] || ''],
    ['Configured channel', info['Configured channel'] || ''],
    ['Current channel', info['Current channel'] || ''],
    ['Admin state', info['Admin state'] || ''],
    ['Phase state', info['Phase state'] || ''],
    ['Config state', info['Config state'] || ''],
    ['Authentication mode', info['Authentication mode'] || ''],
    ['SN Bind', info['SN Bind'] || ''],
    ['Serial number', info['Serial number'] || ''],
    ['Password', info['Password'] || ''],
    ['Description', info['Description'] || ''],
    ['Vport mode', info['Vport mode'] || ''],
    ['DBA Mode', info['DBA Mode'] || ''],
    ['ONU Status', info['ONU Status'] || ''],
    ['OMCI BW Profile', info['OMCI BW Profile'] || ''],
    ['Line Profile', info['Line Profile'] || ''],
    ['Service Profile', info['Service Profile'] || ''],
    ['ONU Distance', info['ONU Distance'] || ''],
    [t('vo.onlineDuration'), info[t('vo.onlineDuration')] || ''],
  ];
  const hasOpticalData = Object.keys(upOpt).length > 0 || Object.keys(downOpt).length > 0;
  const hasOnuModule = Object.keys(onuModule).length > 0;
  return (
    <Modal open onClose={onClose} icon={<Activity size={16} />} title={t('vo.getStatusTitle')} size="xl"
      footer={<Button variant="secondary" onClick={onClose}>{t('common.close')}</Button>}
    >
      <div className="space-y-4 md:space-y-5">
        {/* Interface Info */}
        <div>
          <h6 className="text-xs text-tx3 font-semibold mb-2">{t('vo.ifaceInfo')}</h6>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
            {infoFields.map(([label, val]) => (
              val ? <div key={label} className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{label}:</span> <span className="font-medium">{val}</span></div> : null
            ))}
          </div>
        </div>

        {/* Optical Status - Up/Down Power Table */}
        {hasOpticalData && (
        <div>
          <h6 className="text-xs text-tx3 font-semibold mb-2">{t('vo.opticalStatus')}</h6>
          <DataTable headers={['Direction', 'OLT Side', 'ONU Side', 'Attenuation']}>
            <tr>
              <td className="font-medium text-success">Up (ONU→OLT)</td>
              <td>
                <div className="flex flex-col gap-0.5">
                  <span><span className="text-tx3">Rx:</span> <strong>{upOpt.olt_rx || upOpt.rx || '-'}</strong></span>
                </div>
              </td>
              <td>
                <div className="flex flex-col gap-0.5">
                  <span><span className="text-tx3">Tx:</span> <strong>{upOpt.onu_tx || upOpt.tx || '-'}</strong></span>
                </div>
              </td>
              <td><strong>{upOpt.attenuation || '-'}</strong></td>
            </tr>
            <tr>
              <td className="font-medium text-warning">Down (OLT→ONU)</td>
              <td>
                <div className="flex flex-col gap-0.5">
                  <span><span className="text-tx3">Tx:</span> <strong>{downOpt.olt_tx || downOpt.tx || '-'}</strong></span>
                </div>
              </td>
              <td>
                <div className="flex flex-col gap-0.5">
                  <span><span className="text-tx3">Rx:</span> <strong>{downOpt.onu_rx || downOpt.rx || '-'}</strong></span>
                </div>
              </td>
              <td><strong>{downOpt.attenuation || '-'}</strong></td>
            </tr>
          </DataTable>
        </div>
        )}

        {/* ONU Optical Module Info */}
        {hasOnuModule && (
        <div>
          <h6 className="text-xs text-tx3 font-semibold mb-2">{t('vo.moduleInfo')}</h6>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
            {onuModule.temperature && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{t('vo.temperature')}</span> <span className="font-medium">{onuModule.temperature}</span></div>}
            {onuModule.voltage && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{t('vo.voltage')}</span> <span className="font-medium">{onuModule.voltage}</span></div>}
            {onuModule.bias_current && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{t('vo.bias')}</span> <span className="font-medium">{onuModule.bias_current}</span></div>}
            {onuModule.tx_power && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">TX Power:</span> <span className="font-medium">{onuModule.tx_power}</span></div>}
            {onuModule.rx_power && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">ONU RX Power:</span> <span className="font-medium">{onuModule.rx_power}</span></div>}
            {onuModule.wavelength && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{t('vo.wavelength')}</span> <span className="font-medium">{onuModule.wavelength}</span></div>}
            {onuModule.vendor && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">Vendor:</span> <span className="font-medium">{onuModule.vendor}</span></div>}
            {onuModule.module_type && <div className="p-2 rounded bg-glass text-xs"><span className="text-tx3">{t('vo.moduleType')}</span> <span className="font-medium">{onuModule.module_type}</span></div>}
          </div>
        </div>
        )}

        {/* History */}
        <div>
          <h6 className="text-xs text-tx3 font-semibold mb-2">{t('vo.history')}</h6>
          {hist.length > 0 ? (
            <DataTable headers={['#', 'Authpass Time', 'Offline Time', 'Cause']}>
              {hist.map((h, i) => (
                <tr key={i}>
                  <td>{i + 1}</td>
                  <td className="font-mono text-xs">{h.authpass_time || '-'}</td>
                  <td className="font-mono text-xs">{h.offline_time || '-'}</td>
                  <td><span className={cn('px-1.5 py-0.5 rounded text-xs font-medium',
                    h.cause.includes('DyingGasp') ? 'bg-warning/15 text-warning' :
                    h.cause.includes('LOS') ? 'bg-danger/15 text-danger' :
                    h.cause.includes('Shutdown') ? 'bg-danger/15 text-danger' :
                    !h.cause ? 'bg-success/15 text-success' : 'bg-offline/15 text-tx3'
                  )}>{h.cause || 'Online'}</span></td>
                </tr>
              ))}
            </DataTable>
          ) : <div className="text-xs text-tx3">{t('vo.noHistory')}</div>}
        </div>

        {/* MAC Table */}
        {macs.length > 0 && (
          <div>
            <h6 className="text-xs text-tx3 font-semibold mb-2">{t('vo.macs')}</h6>
            <DataTable headers={['MAC Address', 'VLAN', 'Type', 'Port', 'Vport']}>
              {macs.map((m, i) => (
                <tr key={i}>
                  <td className="font-mono text-xs">{m.mac}</td>
                  <td>{m.vlan}</td>
                  <td>{m.type}</td>
                  <td>{m.port}</td>
                  <td>{m.vport}</td>
                </tr>
              ))}
            </DataTable>
          </div>
        )}
      </div>
    </Modal>
  );
}

/* ═══ REUSABLE COMPONENTS ═══ */

const FTTH_HOP_ICON: Record<string, React.ReactNode> = {
  olt: <Cpu size={16} />, otb: <Server size={16} />, jc: <GitMerge size={16} />,
  odc: <Box size={16} />, odp: <Split size={16} />, onu: <Home size={16} />,
};
const FTTH_HOP_COLOR: Record<string, string> = {
  olt: 'text-tx1 bg-glass', otb: 'text-accent bg-accent/10', jc: 'text-violet bg-violet/10',
  odc: 'text-warning bg-warning/10', odp: 'text-success bg-success/10', onu: 'text-accent bg-accent/10',
};

const DIAG_STYLE: Record<string, string> = {
  critical: 'bg-danger/10 border-danger/30 text-danger',
  warning: 'bg-warning/10 border-warning/30 text-warning',
  info: 'bg-accent/10 border-accent/30 text-accent',
  ok: 'bg-success/10 border-success/30 text-success',
};

function DiagnosisCard({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const { data, isLoading, refetch } = useQuery({
    queryKey: ['onu-diagnosis', onuId], queryFn: () => api.onuDiagnosis(onuId), enabled: !!onuId,
    refetchInterval: 60_000,
  });
  const [pinging, setPinging] = useState(false);
  const d = data?.diagnosis;
  if (isLoading || !d) return null;
  const [top, ...rest] = d.findings;
  const p = d.pppoe;
  const ping = () => {
    setPinging(true);
    api.onuPingClient(onuId)
      .then(r => {
        if (!r.success) { toast.error((r as { message?: string }).message || t('vo.diagPingFail')); return; }
        toast.success(t('vo.diagPingResult', { loss: r.ping.loss_pct, rtt: r.ping.avg_rtt_ms ?? '-', src: r.source }));
        refetch();
      })
      .catch(e => toast.error((e as Error).message))
      .finally(() => setPinging(false));
  };
  return (
    <Card title={t('vo.diagTitle')} icon={<Stethoscope size={16} />}>
      <div className={cn('p-3 rounded-lg border text-sm', DIAG_STYLE[top.level])}>
        <div className="font-medium text-tx1">{top.text}</div>
        {d.action && <div className="text-xs text-tx2 mt-1">{t('vo.diagAction')}: {d.action}</div>}
      </div>
      {rest.length > 0 && (
        <ul className="mt-2 space-y-1">
          {rest.map(f => (
            <li key={f.code} className="flex items-start gap-2 text-xs text-tx2">
              <span className={cn('mt-1 w-2 h-2 rounded-full shrink-0', f.level === 'critical' ? 'bg-danger' : f.level === 'warning' ? 'bg-warning' : 'bg-accent')} />
              {f.text}
            </li>
          ))}
        </ul>
      )}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-3 text-xs">
        <div className="p-2 rounded-lg bg-glass">
          <div className="text-tx3">PPPoE</div>
          <div className="font-medium text-tx1">{!p ? '-' : p.session_up ? t('vo.diagConnected') : t('vo.diagNotLoggedIn')}</div>
        </div>
        <div className="p-2 rounded-lg bg-glass">
          <div className="text-tx3">IP / uptime</div>
          <div className="font-mono text-tx1 truncate">{p?.ip || '-'}{p?.uptime ? ` · ${p.uptime}` : ''}</div>
        </div>
        <div className="p-2 rounded-lg bg-glass">
          <div className="text-tx3">Ping</div>
          <div className="font-medium text-tx1">{p?.rtt_ms != null ? `${p.rtt_ms} ms` : '-'}{p?.loss_pct ? ` · loss ${p.loss_pct}%` : ''}</div>
        </div>
        <div className="p-2 rounded-lg bg-glass">
          <div className="text-tx3">{t('vo.diag24h')}</div>
          <div className="font-medium text-tx1">{t('vo.diagDrops', { p: d.events_24h.pppoe_drops, o: d.events_24h.onu_drops })}</div>
        </div>
      </div>
      {d.recent_events.length > 0 && (
        <div className="mt-3">
          <div className="text-xs text-tx3 mb-1">{t('vo.diagHistory')}</div>
          <div className="space-y-0.5">
            {d.recent_events.map((e, i) => (
              <div key={i} className="flex justify-between gap-2 text-xs">
                <span className={e.event === 'up' ? 'text-success' : 'text-warning'}>{t(`vo.diagEv_${e.event}`)}{e.prev_uptime ? ` (${t('vo.diagAfter', { u: e.prev_uptime })})` : ''}</span>
                <span className="text-tx3">{formatDate(e.at)}</span>
              </div>
            ))}
          </div>
        </div>
      )}
      {p?.ip && (
        <div className="mt-3">
          <Button variant="ghost" onClick={ping} disabled={pinging}>
            <Activity size={14} /> {pinging ? t('vo.diagPinging') : t('vo.diagPingNow')}
          </Button>
        </div>
      )}
    </Card>
  );
}

function FtthPathCard({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const { data, isLoading } = useQuery({
    queryKey: ['ftth-trace-onu', onuId], queryFn: () => api.ftthTraceOnu(onuId), enabled: !!onuId,
  });

  if (isLoading) return null;
  if (!data?.success) return null;

  if (data.hops.length === 0) {
    return (
      <Card title={t('viewOnu.ftthPath')} icon={<Cable size={16} />}>
        <p className="text-xs text-tx3">{data.message || 'ONU ini belum di-assign ke port ODP manapun.'} Assign lewat halaman <strong className="text-tx2">{t('vo.ftthInfra')}</strong>.</p>
      </Card>
    );
  }

  return (
    <Card title={t('viewOnu.ftthPath')} icon={<Cable size={16} />}>
      {!data.complete && (
        <div className="mb-3 flex items-start gap-2 p-2.5 rounded-lg bg-warning/10 border border-warning/20 text-xs text-warning">
          <AlertTriangle size={14} className="flex-shrink-0 mt-0.5" />
          <span>{t('vo.pathIncomplete')}</span>
        </div>
      )}
      <div className="flex items-stretch gap-1 overflow-x-auto scrollbar-thin pb-1">
        {data.hops.map((h, i) => (
          <div key={i} className="flex items-center flex-shrink-0">
            {h.type === 'gap' ? (
              <div className="flex flex-col items-center gap-1 px-3 py-2 rounded-lg bg-danger/10 border border-danger/30 text-danger min-w-[110px]">
                <AlertTriangle size={16} />
                <span className="text-[11px] text-center leading-tight">{h.message}</span>
              </div>
            ) : (
              <div className={cn('flex flex-col items-center gap-1 px-3 py-2 rounded-lg min-w-[110px]', FTTH_HOP_COLOR[h.type])}>
                {FTTH_HOP_ICON[h.type]}
                <span className="text-xs font-medium text-center leading-tight truncate max-w-[110px]" title={h.name}>{h.name || '-'}</span>
                <span className="text-[11px] text-tx3 text-center leading-tight">
                  {h.type === 'olt' && h.detail}
                  {h.type === 'otb' && `Core ${h.core}`}
                  {h.type === 'jc' && `${h.core_in ?? '?'} → ${h.core_out}`}
                  {h.type === 'odc' && `Core ${h.core}`}
                  {h.type === 'odp' && `Port ${h.port}`}
                  {h.type === 'onu' && h.serial}
                </span>
              </div>
            )}
            {i < data.hops.length - 1 && <ChevronRight size={16} className="text-tx3 flex-shrink-0 mx-0.5" />}
          </div>
        ))}
      </div>
      {data.budget ? (
        <LossBudget budget={data.budget} />
      ) : data.complete && (
        data.total_attenuation_db !== null ? (
          <p className="text-xs text-tx3 mt-3">{t('vo.totalLoss')} <span className="font-medium text-tx1">{data.total_attenuation_db.toFixed(2)} dB</span></p>
        ) : (
          <p className="text-xs text-tx3 mt-3">{t('vo.lossUnknown')}</p>
        )
      )}
    </Card>
  );
}
function DetailField({ label, value, mono, onEdit }: { label: string; value: string; mono?: boolean; onEdit?: () => void }) {
  return (<div><div className="label-sm flex items-center gap-1">{label}{onEdit && <button onClick={onEdit} className="text-tx3 hover:text-accent"><Edit3 size={10} /></button>}</div><div className={cn('text-sm font-medium', mono && 'font-mono')}>{value || '-'}</div></div>);
}
function EditableField({ label, field, value, onEdit }: { label: string; field: string; value: string; onEdit: (l: string, f: string, v: string) => void }) {
  const canEdit = onEdit.name !== 'noop' && onEdit.name !== '';
  if (!canEdit) return <DetailField label={label} value={value} />;
  return (<div className="group cursor-pointer" onClick={() => onEdit(label, field, value)}><div className="label-sm flex items-center gap-1">{label} <Edit3 size={10} className="opacity-0 group-hover:opacity-50 transition-opacity" /></div><div className="text-sm font-medium">{value || '-'}</div></div>);
}
function StatusPill({ online, label }: { online: boolean; label: string }) {
  return (<span className={cn('inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-xs font-medium', online ? 'bg-success/15 text-success' : 'bg-offline/15 text-tx3')}><span className={cn('w-1.5 h-1.5 rounded', online ? 'bg-success' : 'bg-offline')} />{label}</span>);
}
function SignalBox({ label, value }: { label: string; value: number | null }) {
  const c = value === null ? 'text-tx3' : value >= -26 ? 'text-success' : value >= -28 ? 'text-warning' : 'text-danger';
  return (<div className="p-3 rounded-lg bg-glass text-center"><div className="text-xs text-tx3 mb-1">{label}</div><div className={cn('text-lg font-bold font-mono', c)}>{value !== null ? `${value.toFixed(2)} dBm` : '-'}</div></div>);
}
function ActBtn({ icon, label, onClick, variant, loading, disabled }: { icon: React.ReactNode; label: string; onClick: () => void; variant?: string; loading?: boolean; disabled?: boolean }) {
  const v: Record<string, string> = { warning: 'border-warning/30 text-warning hover:bg-warning/10', danger: 'border-danger/30 text-danger hover:bg-danger/10', success: 'border-success/30 text-success hover:bg-success/10' };
  return (<button onClick={onClick} disabled={disabled || loading} className={cn('flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border transition-all disabled:opacity-50 disabled:cursor-not-allowed', v[variant || ''] || 'border-brd text-tx2 hover:bg-glass hover:text-tx1')}>{loading ? <RefreshCw size={14} className="animate-spin" /> : icon} {loading ? `${label}...` : label}</button>);
}
function EditBtn() { return <button className="text-accent hover:text-accent-hover"><Edit3 size={13} /></button>; }
function SaveConfigBtn({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const save = async () => {
    setSaving(true);
    try {
      const res = await fetch(`/api/onu/${onuId}/save-config`, { method: 'POST', credentials: 'include' });
      const d = await res.json();
      if (d.success) toast.success(t('vo.configSaved'));
      else toast.error(d.message || t('vo.saveFailed'));
    } catch { toast.error(t('vo.saveFailed')); }
    setSaving(false);
  };
  return (
    <Button variant="primary" onClick={save} loading={saving} icon={<Save size={13} />}>
      {saving ? t('vo.saving') : t('vo.saveConfig')}
    </Button>
  );
}
function DataTable({ headers, children }: { headers: string[]; children: React.ReactNode }) {
  return (<div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="border-b border-brd">{headers.map(h => <th key={h} className="px-3 py-2.5 text-left text-xs font-medium text-tx3">{h}</th>)}</tr></thead><tbody className="[&>tr]:border-b [&>tr]:border-brd/50 [&>tr:hover]:bg-glass/50 [&>tr]:transition-colors">{children}</tbody></table></div>);
}
function Skeleton() {
  return (<div className="space-y-5 animate-pulse"><div className="h-5 w-48 bg-glass rounded-lg" /><div className="surface-card h-64" /><div className="flex gap-2">{[...Array(5)].map((_, i) => <div key={i} className="h-9 w-24 bg-glass rounded-xl" />)}</div><div className="surface-card h-48" /><div className="surface-card h-48" /></div>);
}

function LocationEditModal({ latitude, longitude, onSave, onClose, loading, mapLocked, onToggleLock }: {
  latitude: number | null; longitude: number | null;
  onSave: (lat: string, lng: string) => void; onClose: () => void; loading: boolean;
  mapLocked?: boolean; onToggleLock?: () => void;
}) {
  const { t } = useTranslation();
  const [coords, setCoords] = useState({
    lat: latitude != null ? String(latitude) : '',
    lng: longitude != null ? String(longitude) : '',
  });
  const [pasteText, setPasteText] = useState('');
  const [parseError, setParseError] = useState('');
  const valid = coords.lat !== '' && coords.lng !== ''
    && !isNaN(parseFloat(coords.lat)) && !isNaN(parseFloat(coords.lng));
  const handleParseLink = async () => {
    if (!pasteText.trim()) return;
    setParseError('');
    try {
      const r = await api.parseMapsLink(pasteText);
      if (r.success && r.lat != null && r.lng != null) {
        setCoords({ lat: r.lat.toFixed(6), lng: r.lng.toFixed(6) });
        setPasteText('');
      } else {
        setParseError(r.message || 'Gagal parse');
      }
    } catch { setParseError('Gagal parse'); }
  };
  return (
    <Modal open onClose={onClose} icon={<MapPin size={16} />} title={t('viewOnu.onuLocation')} size="md">
      <LocationPicker
        latitude={coords.lat}
        longitude={coords.lng}
        onChange={(lat, lng) => setCoords({ lat, lng })}
      />
      {/* Google Maps link paste (Fase 4) */}
      <div className="mt-3 pt-3 border-t border-brd">
        <div className="label-sm mb-1.5">{t('vo.pasteMaps')}</div>
        <div className="flex gap-2">
          <input
            type="text"
            value={pasteText}
            onChange={e => setPasteText(e.target.value)}
            placeholder={t('vo.mapsPh')}
            className="flex-1 px-2 py-1.5 text-xs rounded bg-surface border border-brd focus:border-accent outline-none"
          />
          <Button variant="ghost" onClick={handleParseLink} disabled={!pasteText.trim()}>Parse</Button>
        </div>
        {parseError && <div className="text-xs text-danger mt-1">{parseError}</div>}
      </div>
      {/* Lock toggle (Fase 4) */}
      {onToggleLock && (
        <div className="mt-3 flex items-center gap-2">
          <button
            onClick={onToggleLock}
            className={cn('px-3 py-1.5 text-xs rounded font-medium transition-colors flex items-center gap-1.5',
              mapLocked ? 'bg-warning/20 text-warning' : 'bg-glass text-tx3 hover:text-tx1')}
          >
            {mapLocked ? <Lock size={12} /> : <Unlock size={12} />}
            {mapLocked ? t('vo.pinLockedLabel') : t('vo.pinOpenLabel')}
          </button>
          <span className="text-[11px] text-tx3">
            {mapLocked ? t('vo.pinLockedHint') : t('vo.pinOpenHint')}
          </span>
        </div>
      )}
      <p className="text-xs text-tx3 mt-3">{t('vo.coordHint')}</p>
      <div className="flex justify-end gap-2 mt-4">
        <Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button>
        <Button onClick={() => onSave(parseFloat(coords.lat).toFixed(6), parseFloat(coords.lng).toFixed(6))} disabled={!valid || loading}>
          {loading ? t('vo.saving') : t('common.save')}
        </Button>
      </div>
    </Modal>
  );
}

/* ─── Anomali RX: turun dari kebiasaan ONU ini + sparkline 7 hari ─── */
function RxAnomalyNotice({ onuId, a }: { onuId: number; a: RxAnomaly }) {
  const { t } = useTranslation();
  const { data } = useQuery({
    queryKey: ['onu-rx-history', onuId, '7d'],
    queryFn: () => api.onuRxHistory(onuId, '7d'),
    enabled: !!onuId,
    staleTime: 60_000,
  });
  const values = (data?.points || [])
    .map(p => (a.metric === 'onu_rx' ? p.onu_rx_avg ?? p.onu_rx : p.rx_avg ?? p.rx))
    .filter((v): v is number => typeof v === 'number');
  return (
    <Notice tone="warn" className="mt-4" title={t('viewOnu.rxAnomalyTitle', { delta: a.delta.toFixed(1) })}>
      <p>{t('viewOnu.rxAnomalyBody', { now: a.current.toFixed(1), base: a.baseline.toFixed(1) })}</p>
      {values.length > 1 && (
        <Sparkline values={values} height={36} tone="warning" className="mt-2 w-full max-w-sm" label={t('viewOnu.rxAnomalySpark')} />
      )}
    </Notice>
  );
}

/* ─── RX Power History Chart (Fase 1) ─── */
function RxHistoryChart({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const [range, setRange] = useState<'24h' | '7d' | '30d' | '90d'>('24h');
  const { data, isLoading } = useQuery({
    queryKey: ['onu-rx-history', onuId, range],
    queryFn: () => api.onuRxHistory(onuId, range),
    enabled: !!onuId,
    staleTime: 60_000,
  });
  const points = data?.points || [];
  if (!points.length && !isLoading) return null;

  // Normalize: 24h uses rx; ranges use rx_avg with min/max band
  const chartData = points.map(p => ({
    t: new Date(p.t).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit', day: range === '24h' ? undefined : '2-digit' }),
    rx: range === '24h' ? p.rx : p.rx_avg,
    rx_min: range === '24h' ? undefined : p.rx_min,
    rx_max: range === '24h' ? undefined : p.rx_max,
    onu_rx: range === '24h' ? p.onu_rx : p.onu_rx_avg,
  }));

  return (
    <div className="mt-4 pt-4 border-t border-brd">
      <div className="flex items-center justify-between mb-2">
        <div className="label-sm flex items-center gap-1.5"><Activity size={13} /> {t('viewOnu.rxHistory')}</div>
        <div className="flex gap-1">
          {(['24h', '7d', '30d', '90d'] as const).map(r => (
            <button key={r} onClick={() => setRange(r)}
              className={cn('px-2 py-0.5 text-[11px] rounded font-medium transition-colors',
                range === r ? 'bg-accent text-white' : 'bg-glass text-tx3 hover:text-tx1')}>
              {r}
            </button>
          ))}
        </div>
      </div>
      {isLoading ? (
        <div className="h-[180px] flex items-center justify-center text-xs text-tx3">{t('common.loading')}</div>
      ) : (
        <ResponsiveContainer width="100%" height={180}>
          <AreaChart data={chartData} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
            <defs>
              <linearGradient id="rxGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="5%" stopColor="var(--color-accent)" stopOpacity={0.3} />
                <stop offset="95%" stopColor="var(--color-accent)" stopOpacity={0} />
              </linearGradient>
            </defs>
            <XAxis dataKey="t" tick={{ fontSize: 11, fill: 'var(--color-tx3)' }} interval="preserveStartEnd" minTickGap={20} />
            <YAxis tick={{ fontSize: 11, fill: 'var(--color-tx3)' }} unit=" dBm" domain={['dataMin - 2', 'dataMax + 2']} />
            <Tooltip contentStyle={{ background: 'var(--bg-surface)', border: '1px solid var(--border-color)', borderRadius: 8, fontSize: 11 }} labelStyle={{ color: 'var(--text-2)' }}
              formatter={((v: unknown, name: string) => v == null ? ['—', name] : [`${Number(v).toFixed(2)} dBm`, name === 'rx' ? 'RX (OLT)' : name === 'rx_min' ? 'Min' : name === 'rx_max' ? 'Max' : 'RX (ONU)']) as never} />
            {range !== '24h' && (
              <Area type="monotone" dataKey="rx_max" stroke="none" fill="var(--color-accent)" fillOpacity={0.08} />
            )}
            {range !== '24h' && (
              <Area type="monotone" dataKey="rx_min" stroke="none" fill="var(--bg-surface)" fillOpacity={1} />
            )}
            <Area type="monotone" dataKey="rx" stroke="var(--color-accent)" fill="url(#rxGrad)" strokeWidth={1.5} dot={false} />
            {range === '24h' && (
              <Area type="monotone" dataKey="onu_rx" stroke="var(--color-success)" fill="none" strokeWidth={1.5} dot={false} />
            )}
          </AreaChart>
        </ResponsiveContainer>
      )}
      <div className="flex items-center gap-4 mt-1 text-[11px] text-tx3">
        <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-accent"></span> RX Power (OLT)</span>
        {range === '24h' && <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-success"></span> RX Power (ONU)</span>}
        {range !== '24h' && <span className="flex items-center gap-1"><span className="inline-block w-3 h-2 bg-accent opacity-20"></span> Min–Max band</span>}
      </div>
    </div>
  );
}

/* ─── TR-069 via GenieACS (Fase 3) ─── */
function Tr069Panel({ onuId }: { onuId: number }) {
  const { t } = useTranslation();
  const gx = useGenieacsEnabled();   // GenieACS eksternal opsional; tanpa konfigurasi panel ini tidak tampil (Native ACS di panel lain)
  const { data, isLoading, refetch } = useQuery({
    queryKey: ['onu-tr069', onuId],
    queryFn: () => api.onuTr069(onuId),
    enabled: !!onuId && gx === true,
    staleTime: 30_000,
  });
  const hasPerm = useHasPerm();
  const canManage = hasPerm('genieacs_manage');
  const p = data?.params;
  const [showCfg, setShowCfg] = useState(false);
  const [wifiEdit, setWifiEdit] = useState<Record<number, { ssid: string; pass: string }>>({});
  const { data: taskData } = useQuery({
    queryKey: ['onu-tr069-tasks', onuId],
    queryFn: () => api.onuTr069Tasks(onuId),
    enabled: !!onuId && gx === true && !!data?.connected,
    refetchInterval: 15_000,
  });
  const tasks = taskData?.tasks || [];
  const tr181 = p?.data_model === 'tr181';
  // queued = GenieACS menerima perintah tapi modem belum merespons (jalan saat inform berikutnya)
  const acsDone = (r: { success: boolean; message: string; queued?: boolean }, okMsg: string) => {
    if (!r.success) { toast.error(r.message); return false; }
    if (r.queued) toast.info(t('vo.acsQueued')); else toast.success(okMsg);
    return true;
  };
  if (gx !== true || isLoading) return null;
  if (!data?.connected && !data?.params) {
    return (
      <Card title={t('viewOnu.tr069Acs')} icon={<Shield size={16} />}>
        <div className="text-xs text-tx3 py-2">
          ONU ini tidak terhubung ke GenieACS. Pastikan GenieACS NBI aktif dan jalankan Sync di Settings → GenieACS.
        </div>
      </Card>
    );
  }
  const upSec = parseInt(p?.uptime || '0');
  const upStr = upSec > 0 ? `${Math.floor(upSec / 86400)}d ${Math.floor((upSec % 86400) / 3600)}h` : '-';
  const groups: { label: string; rows: [string, string][] }[] = [
    {
      label: 'Device',
      rows: [
        ['Model', p?.model || '-'],
        ['Vendor', p?.vendor || '-'],
        ['Software', p?.software_version || '-'],
        ['Hardware', p?.hardware_version || '-'],
        ['Uptime', upStr],
      ],
    },
    {
      label: 'WAN',
      rows: [
        ['WAN IP', p?.wan_ip || '-'],
        ['PPPoE', p?.pppoe_username || '-'],
        ['WiFi Clients', p?.wifi_clients != null ? String(p.wifi_clients) : '-'],
        [t('vo.acsRxModem'), p?.optical_rx_dbm != null ? `${p.optical_rx_dbm} dBm` : '-'],
      ],
    },
    {
      label: 'Status',
      rows: [
        ['Last Inform', p?.last_inform ? new Date(p.last_inform).toLocaleString('id-ID', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '-'],
        ['Match', data?.match_method || '-'],
        [t('vo.acsDataModel'), p?.data_model === 'tr181' ? 'TR-181' : 'TR-098'],
      ],
    },
  ];
  return (
    <Card title={t('viewOnu.tr069Acs')} icon={<Shield size={16} />}>
      {/* SSID aktif */}
      {p?.ssids && p.ssids.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mb-3">
          {p.ssids.map(s => (
            <span key={s.index} className={cn(
              'inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-mono border',
              s.active
                ? 'bg-success/10 text-success border-success/30'
                : 'bg-glass text-tx3 border-brd line-through opacity-60'
            )}>
              <Wifi size={11} />
              {s.ssid}
              <span className="text-[11px] opacity-70">{s.band}{s.channel ? ` · ch ${s.channel}` : ''}</span>
            </span>
          ))}
        </div>
      )}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {groups.map(g => (
          <div key={g.label} className="space-y-1.5">
            <div className="text-[11px] font-bold text-tx3">{g.label}</div>
            {g.rows.map(([k, v]) => (
              <div key={k} className="flex items-baseline justify-between gap-2 text-xs px-2 py-1 rounded bg-glass">
                <span className="text-tx3 shrink-0">{k}</span>
                <span className="font-medium truncate text-right">{v}</span>
              </div>
            ))}
          </div>
        ))}
      </div>
      {(data?.faults?.length ?? 0) > 0 && (
        <div className="mt-3 p-2 rounded-lg bg-danger/10 border border-danger/30 text-xs space-y-1">
          <div className="font-medium text-danger">{t('vo.acsFaults', { n: data!.faults!.length })}</div>
          {data!.faults!.map(f => (
            <div key={f._id} className="text-tx2 break-words">[{f.code}] {f.message || f.channel}</div>
          ))}
        </div>
      )}
      {(p?.hosts?.length ?? 0) > 0 && (
        <details className="mt-3">
          <summary className="text-xs text-tx3 cursor-pointer">{t('vo.acsHosts', { n: p!.hosts!.filter(h => h.active !== false).length })}</summary>
          <div className="mt-1.5 space-y-0.5">
            {p!.hosts!.filter(h => h.active !== false).map((h, i) => (
              <div key={i} className="flex justify-between gap-2 text-xs px-2 py-1 rounded bg-glass">
                <span className="truncate">{h.name || h.mac || '-'}</span>
                <span className="text-tx3 font-mono shrink-0">{h.ip || ''}{h.via ? ` · ${h.via}` : ''}</span>
              </div>
            ))}
          </div>
        </details>
      )}
      {canManage && (
        <div className="mt-3 pt-3 border-t border-brd space-y-3">
          <div className="flex flex-wrap gap-2">
            <Button variant="ghost" onClick={() => api.onuTr069Refresh(onuId).then(r => { if (acsDone(r, t('vo.refreshSent'))) refetch(); })}>
              Refresh
            </Button>
            <Button variant="ghost" onClick={async () => { if (await confirm({ title: t('vo.rebootAcsTitle'), message: t('vo.rebootAcsMsg'), confirmLabel: 'Reboot', variant: 'warning' })) api.onuTr069Reboot(onuId).then(r => acsDone(r, t('vo.rebootSent'))); }}>
              Reboot
            </Button>
            <Button variant="ghost" onClick={async () => { if (await confirm({ title: t('vo.factoryAcsTitle'), message: t('vo.factoryAcsMsg'), confirmLabel: t('vo.factoryReset'), variant: 'danger' })) api.onuTr069FactoryReset(onuId).then(r => acsDone(r, t('vo.factorySent'))); }}>
              {t('vo.factoryReset')}
            </Button>
            <Button variant="ghost" onClick={() => setShowCfg(v => !v)}>
              {showCfg ? t('vo.hideConfig') : t('vo.showConfig')}
            </Button>
          </div>
          {showCfg && (
            <div className="space-y-3">
              {/* WiFi — edit per instance, prefilled existing */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] font-bold text-tx3">WiFi SSID</span>
                  {!tr181 && <button className="text-[11px] text-accent hover:underline" onClick={() =>
                    api.onuTr069AddObject(onuId, 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.')
                      .then(r => { if (r.success) { toast.success(t('vo.wifiCreated', { n: r.instance || '' })); refetch(); } else toast.error(r.message); })
                  }>{t('wiz.addSsid')}</button>}
                </div>
                {(p?.ssids || []).map(s => {
                  const ed = wifiEdit[s.index] || { ssid: s.ssid, pass: '' };
                  return (
                    <div key={s.index} className="flex flex-col sm:flex-row sm:items-center gap-1.5 p-1.5 rounded bg-glass">
                      <span className="text-[11px] font-mono text-tx3 sm:w-14 shrink-0">#{s.index} {s.band}</span>
                      <input className="w-full sm:flex-1 sm:min-w-0 bg-bg2 border border-brd rounded px-2 py-1 text-xs"
                        value={ed.ssid} onChange={e => setWifiEdit({ ...wifiEdit, [s.index]: { ...ed, ssid: e.target.value } })} />
                      <input className="w-full sm:w-28 bg-bg2 border border-brd rounded px-2 py-1 text-xs" type="password"
                        placeholder="password" value={ed.pass}
                        onChange={e => setWifiEdit({ ...wifiEdit, [s.index]: { ...ed, pass: e.target.value } })} />
                      <Button variant="primary" className="w-full sm:w-auto" onClick={() => {
                        if (!ed.ssid.trim()) { toast.error(t('vo.ssidRequired')); return; }
                        api.onuTr069SetWifi(onuId, { ssid: ed.ssid.trim(), password: ed.pass || undefined, index: s.index })
                          .then(r => acsDone(r, t('vo.wifiSent', { n: s.index })));
                      }}>Set</Button>
                      {s.index > 2 && !tr181 && (
                        <Button variant="ghost" className="w-full sm:w-auto" onClick={async () => {
                          if (await confirm({ title: t('vo.delSsidTitle', { n: s.index }), message: t('vo.delSsidMsg', { ssid: s.ssid }), variant: 'warning' }))
                            api.onuTr069DelObject(onuId, `InternetGatewayDevice.LANDevice.1.WLANConfiguration.${s.index}.`)
                              .then(r => { if (acsDone(r, t('vo.deleteObjSent'))) refetch(); });
                        }}>Hapus</Button>
                      )}
                    </div>
                  );
                })}
                {(!p?.ssids || p.ssids.length === 0) && (
                  <div className="text-xs text-tx3">{t('vo.noWlan')}</div>
                )}
              </div>
            </div>
          )}
          {/* Task history */}
          {tasks.length > 0 && (
            <div className="text-[11px] text-tx3 space-y-0.5">
              <span className="font-bold">{t('vo.acsTasks')}</span>
              {tasks.map(t => (
                <div key={t._id} className="flex justify-between font-mono">
                  <span>{t.name}</span><span>{t.timestamp.slice(0, 16).replace('T', ' ')}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
