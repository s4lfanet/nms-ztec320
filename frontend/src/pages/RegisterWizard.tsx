import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useLocation } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { api, type TechnicianData } from '../lib/api';
import { collectOdpPortOptions } from '../lib/ftthTree';
import { OdpPortPicker } from '../components/OdpPortPicker';
import { cn } from '../lib/utils';
import { toast } from '../components/Toast';
import { PortMapEditor, type PortMapRow } from '../components/PortMapEditor';
import { Button, Input, Select, Stepper, StickyActionBar } from '../components/ui';
import { MODEM_PRESETS, pickOnuType, suggestPreset, type ModemPreset } from '../data/modemPresets';
import {
  ArrowLeft, ArrowRight, Server, Radio, Search, Check, Loader2,
  Settings, FileText, Zap, Copy, Plus, Trash2, Wrench, Eye, EyeOff
} from 'lucide-react';

interface UnconfiguredOnu {
  pon_port: string;
  sn: string;
  model?: string;
  vendor?: string;
  onu_id?: number;
  is_epon?: boolean;
}

interface WizardData {
  oltId: number;
  selectedOnus: UnconfiguredOnu[];
  onuType: string;
  namePrefix: string;
  description: string;
  tcontProfile: string;
  trafficProfile: string;
  slaProfile: string;
  vlan: number;
  configure: boolean;
  template: string;
  extra: Record<string, string>;
  technicianId: number | null;
  registerMode: 'cli' | 'snmp';
}

const STEPS = [
  // label = kunci terjemahan (diterjemahkan saat render)
  { id: 1, label: 'wiz.stepSelectOlt' },
  { id: 2, label: 'wiz.stepScanOnu' },
  { id: 3, label: 'wiz.stepConfigure' },
  { id: 4, label: 'wiz.stepReview' },
];

const SERVICE_TEMPLATES = [
  { v: 'bridge', l: 'Bridge', desc: 'Transparent bridge mode' },
  { v: 'pppoe', l: 'PPPoE', desc: 'PPPoE dial-up internet' },
  { v: 'zte_single', l: 'ZTE Single', desc: 'Single SSID + VLAN' },
  { v: 'zte_full', l: 'ZTE Dual Band', desc: 'Dual SSID, Dual VLAN, TR069' },
  { v: 'zte_multi', l: 'ZTE Multi-Service', desc: '1-4 services, IPTV, TR069' },
  { v: 'huawei_full', l: 'Huawei Full', desc: 'Multi VLAN, WAN DHCP' },
  { v: 'fiberhome_veip', l: 'Fiberhome VEIP', desc: 'TR069+Internet+VoIP' },
  { v: 'nokia', l: 'Nokia VEIP', desc: 'Named services, shared gemport, TR069' },
];

// Saran template dari awalan serial number. Hanya saran (tidak diterapkan otomatis)
// supaya perintah yang dikirim ke OLT tetap sama kecuali teknisi memilihnya.
function suggestTemplate(sns: string[]): string | null {
  if (sns.length === 0) return null;
  const pick = (sn: string) => {
    const u = sn.toUpperCase();
    if (u.startsWith('ZTEG')) return 'zte_single';
    if (u.startsWith('FHTT')) return 'fiberhome_veip';
    if (u.startsWith('HWTC')) return 'huawei_full';
    if (u.startsWith('ALCL')) return 'nokia';
    return null;
  };
  const first = pick(sns[0]);
  return first && sns.every(sn => pick(sn) === first) ? first : null;
}

function generateRegisterScript(d: WizardData): string {
  const lines: string[] = [];
  const onu = d.selectedOnus[0];
  if (!onu) return '';
  const match = onu.pon_port.match(/(\d+)\/(\d+)\/(\d+)/);
  const frame = match ? match[1] : '1';
  const slot = match ? match[2] : '1';
  const port = match ? match[3] : '1';
  const onuId = onu.onu_id || 1;
  const isEpon = onu.pon_port.includes('epon-olt') || onu.pon_port.includes('epon_olt') || onu.is_epon === true;
  const onuPfx = isEpon ? 'epon-onu' : 'gpon-onu';
  const oltPfx = isEpon ? 'epon-olt' : 'gpon-olt';
  const onuIf = `${onuPfx}_${frame}/${slot}/${port}:${onuId}`;
  const oltIf = `${oltPfx}_${frame}/${slot}/${port}`;
  const vlan = d.vlan;
  const svcName = `VLAN${String(vlan).padStart(4, '0')}`;
  const e = d.extra;

  // Auto-detect VEIP from SN: ZTE (ZTEG) = iphost, non-ZTE = VEIP
  const allZte = d.selectedOnus.length > 0 && d.selectedOnus.every(o => o.sn.toUpperCase().startsWith('ZTEG'));
  const allNonZte = d.selectedOnus.length > 0 && d.selectedOnus.every(o => !o.sn.toUpperCase().startsWith('ZTEG'));
  const autoVeip = allNonZte ? true : allZte ? false : e.use_veip === 'true';
  const eWithVeip = { ...e, use_veip: autoVeip ? 'true' : '' };

  lines.push('!');
  lines.push(`interface ${oltIf}`);
  const regKw = isEpon ? (onu.sn.startsWith('EPON-') ? '' : 'mac') : 'sn';
  const regPart = regKw ? `${regKw} ${onu.sn}` : '';
  lines.push(`  onu ${onuId} type ${d.onuType} ${regPart}`.trim());
  lines.push('!');
  lines.push(`interface ${onuIf}`);
  if (d.namePrefix) lines.push(`  name ${d.namePrefix}`);
  if (d.description) lines.push(`  description ${d.description}`);

  if (d.template === 'bridge') {
    lines.push(`  tcont 1 name ${svcName} profile ${d.tcontProfile}`);
    lines.push('  gemport 1 tcont 1');
    lines.push(`  service-port 1 vport 1 user-vlan ${vlan} vlan ${vlan}`);
  } else if (d.template === 'pppoe') {
    lines.push(`  tcont 1 name ${svcName} profile ${d.tcontProfile}`);
    lines.push('  gemport 1 tcont 1');
    lines.push(`  service-port 1 vport 1 user-vlan ${vlan} vlan ${vlan}`);
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    lines.push(`  service INTERNET gemport 1 vlan ${vlan}`);
    lines.push(`  vlan port eth_0/1 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/2 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/3 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/4 mode hybrid def-vlan ${vlan}`);
    lines.push(`  wan-ip 1 mode pppoe username ${e.pppoe_user || ''} password ${e.pppoe_pass || ''} vlan-profile ${e.vlan_profile || 'pppoe'} host 1`);
  } else if (d.template === 'zte_single') {
    const useVeip = eWithVeip.use_veip === 'true';
    const enableTr069 = e.enable_tr069 === 'true';
    const t69sep = false; // TR-069 dedicated WAN dinonaktifkan — gabung PPPoE (revert)
    if (t69sep) {
      lines.push(`  tcont 1 name TR069 profile ${d.tcontProfile}`);
      lines.push('  gemport 1 tcont 1');
      if (d.trafficProfile) lines.push(`  gemport 1 traffic-limit downstream ${d.trafficProfile}`);
      lines.push(`  service-port 1 vport 1 user-vlan ${e.tr069_vlan} vlan ${e.tr069_vlan}`);
      lines.push(`  tcont 2 name ${svcName} profile ${d.tcontProfile}`);
      lines.push('  gemport 2 tcont 2');
      if (d.trafficProfile) lines.push(`  gemport 2 traffic-limit downstream ${d.trafficProfile}`);
      lines.push(`  service-port 2 vport 2 user-vlan ${vlan} vlan ${vlan}`);
    } else {
      lines.push(`  tcont 1 name ${svcName} profile ${d.tcontProfile}`);
      lines.push('  gemport 1 tcont 1');
      if (d.trafficProfile) lines.push(`  gemport 1 traffic-limit downstream ${d.trafficProfile}`);
      lines.push(`  service-port 1 vport 1 user-vlan ${vlan} vlan ${vlan}`);
    }
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    if (t69sep) {
      lines.push(`  service TR069 gemport 1 iphost 1 vlan ${e.tr069_vlan}`);
      lines.push(`  service INTERNET gemport 2 iphost 2 vlan ${vlan}`);
    } else if (useVeip) {
      lines.push(`  service INTERNET gemport 1 vlan ${vlan}`);
      lines.push('  vlan port veip_1 mode hybrid');
      lines.push('  vlan port veip_1 vlan 1');
    } else {
      lines.push(`  service INTERNET gemport 1 iphost 1 vlan ${vlan}`);
    }
    if (e.enable_pppoe === 'true' && e.pppoe_user) lines.push(`  pppoe ${t69sep ? 2 : 1} nat enable user ${e.pppoe_user} password ${e.pppoe_pass}`);
    if (t69sep) {
      lines.push('  ip-host 1 dhcp-enable enable ping-response disable traceroute-response disable');
      lines.push('  wan 1 service tr069');
      lines.push('  wan 2 service internet host 2');
    } else if (enableTr069) lines.push('  wan 1 service tr069 internet host 1');
    else lines.push('  wan 1 service internet host 1');
    lines.push(`  vlan port eth_0/1 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/2 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/3 mode hybrid def-vlan ${vlan}`);
    lines.push(`  vlan port eth_0/4 mode hybrid def-vlan ${vlan}`);
    if (e.ssid_name) lines.push(`  vlan port wifi_0/1 mode tag vlan ${vlan}`);
    if (e.enable_firewall === 'true') lines.push(`  firewall enable level ${e.firewall_level || 'low'} anti-hack disable`);
    if (enableTr069) {
      const tm = 1;
      lines.push(`  tr069-mgmt ${tm} state unlock`);
      lines.push(`  tr069-mgmt ${tm} acs ${e.acs_url || 'http://192.168.54.254:7547'} validate basic username ${e.acs_user || 'acs'} password ${e.acs_pass || 'acs'}`);
      if ((t69sep || e.tr069_vlan_mode === 'tag') && e.tr069_vlan) lines.push(`  tr069-mgmt ${tm} tag pri 0 vlan ${e.tr069_vlan}`);
    }
    lines.push('  security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069');
  } else if (d.template === 'zte_full') {
    const vlans = Array.isArray(e.vlans) && e.vlans.length > 0 ? e.vlans : [
      { vlan: e.primary_vlan || '30', label: 'Internet' },
      { vlan: e.secondary_vlan || '151', label: 'Voucher' },
    ];
    const useVeipF = eWithVeip.use_veip === 'true';
    const enableTr069 = e.enable_tr069 === 'true';
    const t69sep = false; // TR-069 dedicated WAN dinonaktifkan — gabung PPPoE (revert)
    const svcName = (vid: string, i: number) => i === 0 ? `VLAN${vid.padStart(4, '0')}` : `VLAN${vid}`;
    // Saat TR-069 terpisah: TR069 di index 1 (tr069-mgmt 1 ↔ wan 1)
    const svcItems: { name: string; vlan: string; kind: string }[] = [];
    if (t69sep) svcItems.push({ name: 'TR069', vlan: String(e.tr069_vlan), kind: 'tr069' });
    vlans.forEach((v, i) => svcItems.push({ name: svcName(String(v.vlan || ''), i), vlan: String(v.vlan || ''), kind: i === 0 ? 'internet' : 'bridge' }));
    const inetIdx = t69sep ? 2 : 1;
    svcItems.forEach((it, i) => {
      const n = i + 1;
      lines.push(`  tcont ${n} name ${it.name} profile ${d.tcontProfile}`);
      lines.push(`  gemport ${n} tcont ${n}`);
      if (d.trafficProfile) lines.push(`  gemport ${n} traffic-limit downstream ${d.trafficProfile}`);
      lines.push(`  service-port ${n} vport ${n} user-vlan ${it.vlan} vlan ${it.vlan}`);
    });
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    svcItems.forEach((it, i) => {
      const n = i + 1;
      if (it.kind !== 'bridge' && !useVeipF) {
        lines.push(`  service ${it.name} gemport ${n} iphost ${n} vlan ${it.vlan}`);
      } else {
        lines.push(`  service ${it.name} gemport ${n} vlan ${it.vlan}`);
      }
    });
    if (useVeipF) {
      lines.push('  vlan port veip_1 mode hybrid');
      lines.push('  vlan port veip_1 vlan 1');
    }
    const pv = String(vlans[0]?.vlan || '30');
    if (e.enable_pppoe === 'true' && e.pppoe_user) lines.push(`  pppoe ${inetIdx} nat enable user ${e.pppoe_user} password ${e.pppoe_pass}`);
    if (t69sep) {
      lines.push('  ip-host 1 dhcp-enable enable ping-response disable traceroute-response disable');
      lines.push('  wan 1 service tr069');
      lines.push(`  wan ${inetIdx} service internet host ${inetIdx}`);
    } else if (enableTr069) lines.push('  wan 1 service tr069 internet host 1');
    else lines.push('  wan 1 service internet host 1');
    // LAN port VLAN tagging
    const lanVlansF = Array.isArray(e.lan_vlans) ? e.lan_vlans : [];
    for (let lp = 1; lp <= 4; lp++) {
      const portVlan = lanVlansF[lp - 1] || pv;
      lines.push(`  vlan port eth_0/${lp} mode tag vlan ${portVlan}`);
    }
    // WiFi VLAN tagging — per-SSID VLAN from ssids array
    const ssidsF = Array.isArray(e.ssids) ? e.ssids : [];
    const hasSsidVlan = ssidsF.some((s: Record<string, string>) => s.name && s.vlan);
    if (hasSsidVlan) {
      ssidsF.forEach((s: Record<string, string>) => {
        if (s.name && s.vlan) lines.push(`  vlan port ${s.port || 'wifi_0/1'} mode tag vlan ${s.vlan}`);
      });
    } else {
      lines.push(`  vlan port wifi_0/1 mode tag vlan ${pv}`);
      lines.push(`  vlan port wifi_0/5 mode tag vlan ${pv}`);
    }
    if (e.enable_firewall === 'true') lines.push(`  firewall enable level ${e.firewall_level || 'low'} anti-hack disable`);
    if (enableTr069) {
      const tm = 1;
      lines.push(`  tr069-mgmt ${tm} state unlock`);
      lines.push(`  tr069-mgmt ${tm} acs ${e.acs_url || 'http://192.168.54.254:7547'} validate basic username ${e.acs_user || 'acs'} password ${e.acs_pass || 'acs'}`);
      if ((t69sep || e.tr069_vlan_mode === 'tag') && e.tr069_vlan) lines.push(`  tr069-mgmt ${tm} tag pri 0 vlan ${e.tr069_vlan}`);
    }
    lines.push('  security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069');
  } else if (d.template === 'zte_multi') {
    const svcs = JSON.parse(e.services || '[]');
    const enabledSvcs = svcs.filter((s: Record<string, unknown>) => s.enabled);
    // TR069 di index 1 (tr069-mgmt 1 ↔ wan 1)
    enabledSvcs.sort((a: Record<string, unknown>, b: Record<string, unknown>) =>
      (a.service_type === 'tr069' ? 0 : 1) - (b.service_type === 'tr069' ? 0 : 1));
    // Phase 1: Interface config
    enabledSvcs.forEach((svc: Record<string, unknown>, idx: number) => {
      const n = idx + 1;
      const svcVlans = (svc.vlans as string[]) || [];
      const pv = svcVlans[0] || String(d.vlan);
      const svcType = String(svc.service_type || 'internet');
      const svcName = `service${n}`;
      lines.push(`  tcont ${n} name ${svcName} profile ${d.tcontProfile}`);
      lines.push(`  gemport ${n} tcont ${n}`);
      if (d.trafficProfile) lines.push(`  gemport ${n} traffic-limit downstream ${d.trafficProfile}`);
      if (svcType === 'iptv') {
        const mvlan = String(svc.mvlan || '');
        if (mvlan) lines.push(`  service-port ${n} vport ${n} user-vlan ${mvlan} vlan ${mvlan}`);
        else lines.push(`  service-port ${n} vport ${n} user-vlan ${pv} vlan ${pv}`);
      } else {
        lines.push(`  service-port ${n} vport ${n} user-vlan ${pv} vlan ${pv}`);
      }
    });
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    // Phase 2: pon-onu-mng config
    const useVeipM = eWithVeip.use_veip === 'true';
    enabledSvcs.forEach((svc: Record<string, unknown>, idx: number) => {
      const n = idx + 1;
      const svcVlans = (svc.vlans as string[]) || [];
      const pv = svcVlans[0] || String(d.vlan);
      const svcType = String(svc.service_type || 'internet');
      const wanMode = String(svc.wan_mode || 'webpage');
      const wanIpMode = String(svc.wan_ip_mode || 'PPPoE');
      const vlanProfile = String(svc.vlan_profile || '');
      const username = String(svc.username || '');
      const password = String(svc.password || '');
      const svcName = `service${n}`;
      let svcVlan = pv;
      if (svcType === 'iptv') { const mv = String(svc.mvlan || ''); svcVlan = mv || pv; }
      const needsIphost = !useVeipM && (svcType === 'tr069' || (svcType === 'internet' && (wanMode === 'nat' || wanMode === 'wan')));
      if (needsIphost) {
        lines.push(`  service ${svcName} gemport ${n} iphost ${n} vlan ${svcVlan}`);
      } else if (!useVeipM && n === 1) {
        lines.push(`  service ${svcName} gemport ${n} iphost 1 vlan ${svcVlan}`);
      } else {
        lines.push(`  service ${svcName} gemport ${n} vlan ${svcVlan}`);
      }
      if (svcType === 'bridge') { /* no wan-ip */ }
      else if (svcType === 'tr069') {
        if (!useVeipM) {
          lines.push(`  ip-host ${n} dhcp-enable enable`);
          lines.push(`  wan ${n} service tr069`);
        } else if (vlanProfile) {
          lines.push(`  wan-ip ${n} mode dhcp vlan-profile ${vlanProfile} host ${n}`);
          lines.push(`  wan-ip ${n} ping-response enable traceroute-response enable`);
        }
      } else if (svcType === 'internet' && wanMode === 'nat' && username) {
        lines.push(`  pppoe ${n} nat enable user ${username} password ${password}`);
        lines.push(`  wan ${n} service internet host ${n}`);
      } else if (svcType === 'internet' && wanMode === 'wan') {
        if (wanIpMode === 'PPPoE' && username) {
          lines.push(`  wan-ip ${n} mode pppoe username ${username} password ${password} vlan-profile ${vlanProfile} host ${n}`);
          lines.push(`  wan-ip ${n} ping-response enable traceroute-response enable`);
        } else if (wanIpMode === 'DHCP') {
          lines.push(`  wan-ip ${n} mode dhcp vlan-profile ${vlanProfile} host ${n}`);
          lines.push(`  wan-ip ${n} ping-response enable traceroute-response enable`);
        }
      }
    });
    if (useVeipM) {
      lines.push('  vlan port veip_1 mode hybrid');
      lines.push('  vlan port veip_1 vlan 1');
    }
    // LAN port VLAN tagging
    const lanVlansM = Array.isArray(e.lan_vlans) ? e.lan_vlans : [];
    if (lanVlansM.length > 0) {
      for (let lp = 1; lp <= 4; lp++) {
        const portVlan = lanVlansM[lp - 1];
        if (portVlan) lines.push(`  vlan port eth_0/${lp} mode tag vlan ${portVlan}`);
      }
    } else {
      // Auto-tag: ETH port N → service N VLAN
      enabledSvcs.forEach((svc: Record<string, unknown>, idx: number) => {
        const n = idx + 1;
        if (n <= 4) {
          const svcVlans = (svc.vlans as string[]) || [];
          const pv = svcVlans[0] || String(d.vlan);
          if (svc.service_type !== 'bridge') lines.push(`  vlan port eth_0/${n} mode tag vlan ${pv}`);
        }
      });
    }
    // WiFi VLAN tagging — per-SSID VLAN
    const ssidsM = Array.isArray(e.ssids) ? e.ssids : [];
    ssidsM.forEach((s: Record<string, string>) => {
      if (s.name && s.vlan) lines.push(`  vlan port ${s.port || 'wifi_0/1'} mode tag vlan ${s.vlan}`);
    });
    const hasNonBridge = enabledSvcs.some((s: Record<string, unknown>) => s.service_type !== 'bridge');
    if (hasNonBridge) {
      lines.push('  firewall enable level low');
      lines.push('  security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069');
    }
    if (e.enable_tr069 === 'true') {
      const tmIdx = 1;
      lines.push(`  tr069-mgmt ${tmIdx} state unlock`);
      lines.push(`  tr069-mgmt ${tmIdx} acs ${e.acs_url || 'http://192.168.54.254:7547'} validate basic username ${e.acs_user || 'acs'} password ${e.acs_pass || 'acs'}`);
      if (e.tr069_vlan_mode === 'tag' && e.tr069_vlan) lines.push(`  tr069-mgmt ${tmIdx} tag pri 0 vlan ${e.tr069_vlan}`);
      else lines.push(`  tr069-mgmt ${tmIdx} untag`);
    }
  } else if (d.template === 'huawei_full') {
    const vlanProfile = e.vlan_profile || 'genieacs';
    const vlans = Array.isArray(e.vlans) && e.vlans.length > 0 ? e.vlans : [
      { vlan: e.mgmt_vlan || '1010', label: 'Mgmt' },
      { vlan: e.internet_vlan || '30', label: 'Internet' },
      { vlan: e.voip_vlan || '151', label: 'VoIP' },
    ];
    lines.push('  sn-bind enable sn');
    lines.push(`  tcont 1 profile ${d.tcontProfile}`);
    lines.push('  gemport 1 tcont 1');
    vlans.forEach((v, i) => {
      const vid = v.vlan || v;
      lines.push(`  service-port ${i + 1} vport 1 user-vlan ${vid} vlan ${vid}`);
    });
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    lines.push('  service ServiceONU1 gemport 1');
    lines.push(`  wan-ip 1 mode dhcp vlan-profile ${vlanProfile} host 1`);
  } else if (d.template === 'fiberhome_veip') {
    const vlans = Array.isArray(e.vlans) && e.vlans.length > 0 ? e.vlans : [
      { vlan: e.tr069_vlan || '1010', label: 'TR069' },
      { vlan: e.internet_vlan || '30', label: 'Internet' },
      { vlan: e.voip_vlan || '151', label: 'VoIP' },
    ];
    lines.push('  sn-bind enable sn');
    lines.push(`  tcont 1 profile ${d.tcontProfile}`);
    lines.push('  gemport 1 tcont 1');
    if (d.trafficProfile) lines.push(`  gemport 1 traffic-limit downstream ${d.trafficProfile}`);
    vlans.forEach((_, i) => {
      if (i > 0) {
        lines.push(`  tcont ${i + 1} profile ${d.tcontProfile}`);
        lines.push(`  gemport ${i + 1} tcont ${i + 1}`);
      }
    });
    vlans.forEach((v, i) => {
      const vid = String(v.vlan || '');
      lines.push(`  service-port ${i + 1} vport ${i + 1} user-vlan ${vid} vlan ${vid}`);
    });
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    vlans.forEach((v, i) => {
      const vid = String(v.vlan || '');
      const svcName = i === 0 ? 'service1' : `${i + 1}`;
      lines.push(`  service ${svcName} gemport ${i + 1} vlan ${vid}`);
    });
    lines.push('  vlan port veip_1 mode hybrid');
    const internetVlan = String(vlans.find(v => (v.label || '').toLowerCase().includes('internet'))?.vlan || vlans[1]?.vlan || '30');
    lines.push(`  vlan port eth_0/1 mode tag vlan ${internetVlan}`);
    lines.push(`  vlan port eth_0/2 mode tag vlan ${internetVlan}`);
    lines.push(`  vlan port eth_0/3 mode tag vlan ${internetVlan}`);
    lines.push(`  vlan port eth_0/4 mode tag vlan ${internetVlan}`);
    lines.push(`  vlan port wifi_0/1 mode tag vlan ${internetVlan}`);
    // WAN config for internet service (VEIP mode — always host 1)
    const wanMode = e.wan_mode || 'bridge';
    const vlanProfile = e.vlan_profile || '';
    if (wanMode === 'pppoe' && e.pppoe_user) {
      if (vlanProfile) {
        lines.push(`  wan-ip 2 mode pppoe username ${e.pppoe_user} password ${e.pppoe_pass || ''} vlan-profile ${vlanProfile} host 1`);
        lines.push('  wan-ip 2 ping-response enable traceroute-response enable');
      } else {
        lines.push(`  pppoe 2 nat enable user ${e.pppoe_user} password ${e.pppoe_pass || ''}`);
        lines.push('  wan 2 service internet host 1');
      }
    } else if (wanMode === 'dhcp' && vlanProfile) {
      lines.push(`  wan-ip 2 mode dhcp vlan-profile ${vlanProfile} host 1`);
      lines.push('  wan-ip 2 ping-response enable traceroute-response enable');
    }
    // TR069 uses tr069-mgmt VLAN tagging — no separate wan-ip (would conflict on VEIP host 1)
    lines.push('  tr069-mgmt 1 state unlock');
    lines.push(`  tr069-mgmt 1 acs ${e.acs_url || 'http://192.168.54.254:7547'} validate basic username ${e.acs_user || 'acs'} password ${e.acs_pass || 'acs'}`);
    const tr069Vlan = String(vlans.find(v => (v.label || '').toLowerCase().includes('tr069'))?.vlan || vlans[0]?.vlan || '1010');
    lines.push(`  tr069-mgmt 1 tag pri 0 vlan ${tr069Vlan}`);
  } else if (d.template === 'nokia') {
    // Nokia ONT — named services all on gemport 1 with cos, VEIP hybrid,
    // per-port VLAN map (skip-by-default), tr069-mgmt, security-mgmt web.
    const vlans = (Array.isArray(e.vlans) && e.vlans.length > 0 ? e.vlans : [
      { vlan: e.tr069_vlan || '1010', label: 'ACS', cos: '0' },
      { vlan: e.internet_vlan || '30', label: 'Internet', cos: '0' },
      { vlan: e.voip_vlan || '151', label: 'VoIP', cos: '0' },
    ]).filter((v: { vlan?: string }) => String(v.vlan || '').trim() !== '');
    lines.push('  sn-bind enable sn');
    // Nokia binds each VLAN to the gemport named in its OMCI service line —
    // create only the referenced gemports and map each service-port's vport
    // to its row's gemport (shared gemport 1 by default).
    const gemIds = [...new Set(vlans.map((v: { gemport?: string }) => parseInt(String(v.gemport || '1'), 10) || 1))];
    gemIds.forEach((g: number) => {
      lines.push(`  tcont ${g} name  profile ${d.tcontProfile}`);
      lines.push(`  gemport ${g} tcont ${g}`);
      if (d.trafficProfile) lines.push(`  gemport ${g} traffic-limit downstream ${d.trafficProfile}`);
    });
    vlans.forEach((v: { vlan?: string; gemport?: string }, i: number) => {
      const vid = String(v.vlan || '');
      const g = parseInt(String(v.gemport || '1'), 10) || 1;
      lines.push(`  service-port ${i + 1} vport ${g} user-vlan ${vid} vlan ${vid}`);
    });
    lines.push('!');
    lines.push(`pon-onu-mng ${onuIf}`);
    vlans.forEach((v: { vlan?: string; label?: string; cos?: string; gemport?: string }) => {
      const name = String(v.label || '').trim() || String(v.vlan || '');
      lines.push(`  service ${name} gemport ${v.gemport || '1'} cos ${v.cos || '0'} vlan ${v.vlan}`);
    });
    lines.push('  vlan port veip_1 mode hybrid');
    // Per-port VLAN map (empty = nothing emitted)
    let pmRows: PortMapRow[] = [];
    if (Array.isArray(e.port_map)) pmRows = e.port_map as unknown as PortMapRow[];
    else if (typeof e.port_map === 'string' && e.port_map) { try { pmRows = JSON.parse(e.port_map); } catch { pmRows = []; } }
    pmRows.forEach(r => {
      if (!r || !r.port) return;
      if (r.mode === 'tag' && r.vlan) lines.push(`  vlan port ${r.port} mode tag vlan ${r.vlan}`);
      else if (r.mode === 'untag') lines.push(`  vlan port ${r.port} mode untag`);
      else if (r.mode === 'trunk') lines.push(`  vlan port ${r.port} mode trunk`);
      else if (r.mode === 'hybrid' && r.vlan) lines.push(`  vlan port ${r.port} mode hybrid def-vlan ${r.vlan}`);
    });
    // WAN config for the internet service (VEIP — always host 1); index =
    // position of the row whose VLAN matches the internet-VLAN pick.
    const inetVlan = String(vlans.find((v: { label?: string }) => (v.label || '').toLowerCase().includes('internet'))?.vlan || vlans[1]?.vlan || vlans[0]?.vlan || '');
    const inetIdx = Math.max(1, vlans.findIndex((v: { vlan?: string }) => String(v.vlan || '') === inetVlan) + 1);
    const wanMode = e.wan_mode || 'bridge';
    const vlanProfile = e.vlan_profile || '';
    if (wanMode === 'pppoe' && e.pppoe_user) {
      if (vlanProfile) {
        lines.push(`  wan-ip ${inetIdx} mode pppoe username ${e.pppoe_user} password ${e.pppoe_pass || ''} vlan-profile ${vlanProfile} host 1`);
        lines.push(`  wan-ip ${inetIdx} ping-response enable traceroute-response enable`);
      } else {
        lines.push(`  pppoe ${inetIdx} nat enable user ${e.pppoe_user} password ${e.pppoe_pass || ''}`);
        lines.push(`  wan ${inetIdx} service internet host 1`);
      }
    } else if (wanMode === 'dhcp' && vlanProfile) {
      lines.push(`  wan-ip ${inetIdx} mode dhcp vlan-profile ${vlanProfile} host 1`);
      lines.push(`  wan-ip ${inetIdx} ping-response enable traceroute-response enable`);
    }
    // TR069 — VLAN from the row labelled 'acs'/'tr069' (else first row)
    lines.push('  tr069-mgmt 1 state unlock');
    lines.push(`  tr069-mgmt 1 acs ${e.acs_url || 'http://192.168.54.254:7547'} validate basic username ${e.acs_user || 'acs'} password ${e.acs_pass || 'acs'}`);
    const tr069VlanN = String(vlans.find((v: { label?: string }) => {
      const l = (v.label || '').toLowerCase();
      return l.includes('acs') || l.includes('tr069');
    })?.vlan || vlans[0]?.vlan || '');
    if (e.tr069_vlan_mode === 'untag') lines.push('  tr069-mgmt 1 untag');
    else lines.push(`  tr069-mgmt 1 tag pri 0 vlan ${tr069VlanN}`);
    // Web management — Nokia uses security-mgmt port 212, 'web' only
    if (e.enable_web !== '') {
      lines.push(`  security-mgmt ${e.security_web_port || '212'} state enable mode forward protocol web`);
    }
  }

  // SSID config (dynamic from ssids array, all templates)
  {
    const ssidsPreview: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }[] = Array.isArray(e.ssids) ? e.ssids as any : [];
    // Backward compat: build from old fields if no ssids array
    if (ssidsPreview.length === 0) {
      if (d.template === 'zte_single' && e.ssid_name) ssidsPreview.push({ port: 'wifi_0/1', name: e.ssid_name, pass: e.ssid_pass || '', auth: e.ssid_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
      if (d.template === 'zte_full' || d.template === 'zte_multi') {
        if (e.ssid1_name) ssidsPreview.push({ port: 'wifi_0/1', name: e.ssid1_name, pass: e.ssid1_pass || '', auth: e.ssid1_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
        if (e.ssid2_name) ssidsPreview.push({ port: 'wifi_0/5', name: e.ssid2_name, pass: e.ssid2_pass || '', auth: e.ssid2_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
      }
    }
    const namedSsids = ssidsPreview.filter((s: Record<string, unknown>) => s.name);
    if (namedSsids.length > 0) {
      lines.push('!');
      lines.push(`pon-onu-mng ${onuIf}`);
      namedSsids.forEach((s: Record<string, unknown>) => {
        const wp = String(s.port || 'wifi_0/1');
        const auth = String(s.auth || 'wpa2');
        const enabled = s.enabled !== false;
        if (!enabled) {
          lines.push(`  interface wifi ${wp} state lock`);
          return;
        }
        lines.push(`  interface wifi ${wp} state unlock`);
        const hideStr = s.hidden === true ? 'enable' : 'disable';
        lines.push(`  ssid ctrl ${wp} name ${String(s.name).replace(/ /g, '_')} hide ${hideStr}`);
        if (auth !== 'open') {
          const authMode = auth === 'mixed' ? 'wpa-wpa2-psk' : auth === 'wpa' ? 'wpa-psk' : 'wpa2-psk';
          lines.push(`  ssid auth wpa ${wp} ${authMode}`);
          lines.push(`  ssid auth wpa ${wp} encrypt aes`);
          if (s.pass) lines.push(`  ssid auth wpa ${wp} key ${s.pass}`);
        } else {
          lines.push(`  ssid auth wpa ${wp} no-auth`);
          lines.push(`  ssid auth wpa ${wp} encrypt none`);
          lines.push(`  ssid auth wpa ${wp} no-key`);
          lines.push(`  ssid auth wep ${wp} open-system`);
        }
      });
    }
  }

  lines.push('!');
  return lines.join('\n');
}

export function RegisterWizard() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const [step, setStep] = useState(1);
  const [data, setData] = useState<WizardData>(() => {
    const state = location.state as { prefillRegisterMode?: 'cli' | 'snmp'; prefillPreset?: string } | null;
    return {
      oltId: 0, selectedOnus: [], onuType: 'All', namePrefix: '',
      description: '', tcontProfile: '', trafficProfile: '', slaProfile: '', vlan: 100, configure: true,
      template: MODEM_PRESETS.find(p => p.id === state?.prefillPreset)?.template || 'bridge', extra: {}, technicianId: null,
      registerMode: state?.prefillRegisterMode || 'cli',
    };
  });
  const [scanning, setScanning] = useState(false);
  const [unconfiguredOnus, setUnconfiguredOnus] = useState<UnconfiguredOnu[]>([]);
  const [onuTypes, setOnuTypes] = useState<Array<{ type_name: string; pon_type: string }>>([]);
  const [tcontProfiles, setTcontProfiles] = useState<string[]>([]);
  const [trafficProfiles, setTrafficProfiles] = useState<string[]>([]);
  const [slaProfiles, setSlaProfiles] = useState<string[]>([]);
  const [vlanList, setVlanList] = useState<Array<{ vlan_id: number; name: string }>>([]);
  const [wanIpProfiles, setWanIpProfiles] = useState<Array<{ name: string; vlan: number; ip_mode: string }>>([]);
  const [tr069Profiles, setTr069Profiles] = useState<Array<{ id: number; name: string; acs_url: string; acs_username: string; acs_password: string; vlan: number; vlan_mode: string; default_olt_id: number | null }>>([]);
  const [registering, setRegistering] = useState(false);
  const [results, setResults] = useState<Array<{ sn: string; success: boolean; message: string }>>([]);
  const [dbTemplates, setDbTemplates] = useState<Array<{ id: number; name: string; vendor: string; onu_type: string; tcont_profile: string; traffic_profile: string; vlan: number; config: string }>>([]);

  const { data: dashData } = useQuery({ queryKey: ['dashboard'], queryFn: api.dashboard });
  const olts = dashData?.olts || [];
  const { data: techData } = useQuery({ queryKey: ['technicians'], queryFn: api.technicians });
  const technicians: TechnicianData[] = techData?.technicians || [];

  // Optional: assign each ONU straight to an ODP port at registration time
  // (per-ONU, since each modem usually goes to a different customer's port).
  const [showTplPicker, setShowTplPicker] = useState(false);
  const [odpAssignments, setOdpAssignments] = useState<Record<string, number | null>>({});
  const { data: odpTreeData } = useQuery({
    queryKey: ['ftth-tree'],
    queryFn: async () => { const r = await fetch('/api/ftth/tree', { credentials: 'include' }); return r.json(); },
  });
  const treeArr = Array.isArray(odpTreeData) ? odpTreeData : (odpTreeData?.tree || []);
  const odpPorts = collectOdpPortOptions(treeArr);

  // Fetch DB templates
  useEffect(() => {
    fetch('/api/template', { credentials: 'include', headers: { 'X-Requested-With': 'fetch' } })
      .then(r => r.ok ? r.json() : [])
      .then(d => { if (Array.isArray(d)) setDbTemplates(d); })
      .catch(() => {});
  }, []);

  const loadDbTemplate = (tid: number) => {
    const t = dbTemplates.find(x => x.id === tid);
    if (!t) return;
    // Parse config JSON (new format) or fall back to legacy string
    let cfg: { template?: string; onu_type?: string; tcont_profile?: string; traffic_profile?: string; vlan?: number; extra?: Record<string, string> } = {};
    if (t.config) {
      try { cfg = JSON.parse(t.config); } catch { cfg = { template: t.config }; }
    }
    setData(prev => ({
      ...prev,
      onuType: cfg.onu_type || t.onu_type || prev.onuType,
      tcontProfile: cfg.tcont_profile || t.tcont_profile || prev.tcontProfile,
      trafficProfile: cfg.traffic_profile || t.traffic_profile || prev.trafficProfile,
      vlan: cfg.vlan || t.vlan || prev.vlan,
      template: cfg.template || prev.template,
      extra: cfg.extra ? { ...prev.extra, ...cfg.extra } : prev.extra,
    }));
  };

  const applyPreset = (pid: string) => {
    const p = MODEM_PRESETS.find(x => x.id === pid);
    if (!p) return;
    const typ = pickOnuType(p, onuTypes.map(x => x.type_name));
    setData(prev => {
      const extra: Record<string, unknown> = { ...prev.extra };
      if (p.wifi.length > 0 && !Array.isArray(extra.ssids)) {
        extra.ssids = p.wifi.map(w => ({ port: w.port, name: '', pass: '', auth: 'wpa2', vlan: '', enabled: true, hidden: false }));
      }
      return { ...prev, template: p.template, onuType: typ || prev.onuType, extra: extra as Record<string, string> };
    });
    if (!typ) toast.info(t('wiz.presetNoType', { model: p.label }));
  };

  // Fetch ONU types and profiles when OLT is selected
  useEffect(() => {
    if (!data.oltId) return;
    const olt = olts.find(o => o.id === data.oltId);
    if (!olt) return;

    // Fetch ONU types
    fetch(`/api/olt/${data.oltId}/onu-types`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.types) {
          // Handle both new format (objects with pon_type) and old format (strings)
          const types = d.types.map((t: any) =>
            typeof t === 'string' ? { type_name: t, pon_type: 'gpon' } : t
          );
          setOnuTypes(types);
        }
      }).catch(() => {});

    // Fetch speed profiles
    fetch(`/api/olt/${data.oltId}/speed-profiles`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.tcont) setTcontProfiles(d.tcont);
        if (d.success && d.traffic) setTrafficProfiles(d.traffic);
      }).catch(() => {});

    fetch(`/api/olt/${data.oltId}/speed-profiles-full`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.speed_profiles) {
          setSlaProfiles(d.speed_profiles.filter((p: any) => p.profile_type === 'sla').map((p: any) => p.name));
        }
      }).catch(() => {});

    // Fetch VLAN list
    fetch(`/api/olt/${data.oltId}/vlans`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.vlans) setVlanList(d.vlans);
        else if (d.vlans) setVlanList(d.vlans);
      }).catch(() => {});

    // Fetch TR069 profiles
    fetch('/api/tr069', { credentials: 'include' })
      .then(r => r.json()).then(setTr069Profiles).catch(() => {});

    // Fetch WAN-IP profiles (for VLAN Profile dropdown)
    fetch(`/api/olt/${data.oltId}/wan-ip-profiles`, { credentials: 'include' })
      .then(r => r.json()).then(d => {
        if (d.success && d.wan_ip_profiles) setWanIpProfiles(d.wan_ip_profiles);
      }).catch(() => {});
  }, [data.oltId, olts]);

  // Seed extra.vlans when the Nokia template is selected so the row editor,
  // script preview, and backend all consume the SAME list (backend falls back
  // to ACS/Internet/VoIP defaults when vlans is absent — identical rows below).
  useEffect(() => {
    if (data.template !== 'nokia') return;
    if (Array.isArray(data.extra.vlans)) return;
    setData(prev => ({
      ...prev,
      extra: {
        ...prev.extra,
        vlans: [
          { vlan: String(prev.extra.tr069_vlan || '1010'), label: 'ACS', cos: '0' },
          { vlan: String(prev.extra.internet_vlan || '30'), label: 'Internet', cos: '0' },
          { vlan: String(prev.extra.voip_vlan || '151'), label: 'VoIP', cos: '0' },
        ] as unknown as string,
      },
    }));
  }, [data.template, data.extra.vlans]);

  const update = (k: keyof WizardData, v: unknown) => setData(prev => ({ ...prev, [k]: v }));

  // Helper: select TR069 profile → auto-fill ACS fields
  const selectTr069Profile = (profileId: string) => {
    const p = tr069Profiles.find(p => p.id === parseInt(profileId));
    if (p) {
      const isUntag = (p.vlan_mode || 'tag') === 'untag';
      update('extra', { ...data.extra, tr069_profile_id: profileId, acs_url: p.acs_url, acs_user: p.acs_username, acs_pass: p.acs_password, tr069_vlan: isUntag ? '' : String(p.vlan), tr069_vlan_mode: p.vlan_mode || 'tag' });
    } else {
      update('extra', { ...data.extra, tr069_profile_id: '', acs_url: '', acs_user: '', acs_pass: '', tr069_vlan: '', tr069_vlan_mode: 'tag' });
    }
  };

  const scanOnus = async () => {
    setScanning(true);
    try {
      const res = await fetch('/api/scan-unconfigured', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ olt_id: data.oltId, register_mode: data.registerMode }),
      });
      const d = await res.json();
      if (d.success && d.onus) {
        setUnconfiguredOnus(d.onus);
        if (d.onus.length === 0) toast.warning(t('wiz.noUnconfigured'));
        else toast.success(t('wiz.foundN', { count: d.onus.length }));
      } else {
        toast.error(d.message || t('wiz.scanFailed'));
      }
    } catch { toast.error(t('wiz.scanFailed')); }
    setScanning(false);
  };

  const toggleOnu = (onu: UnconfiguredOnu) => {
    setData(prev => {
      const exists = prev.selectedOnus.some(o => o.sn === onu.sn);
      return {
        ...prev,
        selectedOnus: exists ? prev.selectedOnus.filter(o => o.sn !== onu.sn) : [...prev.selectedOnus, onu],
      };
    });
  };

  const selectAll = () => {
    setData(prev => ({ ...prev, selectedOnus: [...unconfiguredOnus] }));
  };

  const registerOnus = async () => {
    setRegistering(true);
    const res: Array<{ sn: string; success: boolean; message: string }> = [];

    for (let i = 0; i < data.selectedOnus.length; i++) {
      const onu = data.selectedOnus[i];
      const ponPort = onu.pon_port || '';
      // Parse pon_port: "1/1/1" or "gpon-olt_1/1/1"
      const match = ponPort.match(/(\d+)\/(\d+)\/(\d+)/);
      const frame = match ? parseInt(match[1]) : 1;
      const slot = match ? parseInt(match[2]) : 1;
      const port = match ? parseInt(match[3]) : 1;
      const isEpon = ponPort.includes('epon-olt') || ponPort.includes('epon_olt') || onu.is_epon === true;
      // Universal onu-type name differs per PON type ('All' for GPON, 'ALL-EPON' for EPON)
      const onuTypeToSend = isEpon && data.onuType === 'All' ? 'ALL-EPON' : data.onuType;

      try {
        const extraToSend = data.extra;
        const r = await fetch('/api/pre-register', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
          body: JSON.stringify({
            olt_id: data.oltId, frame, slot, port,
            onu_id: onu.onu_id || (i + 1), onu_type: onuTypeToSend, serial: onu.sn,
            vlan: data.vlan, tcont_profile: data.tcontProfile,
            traffic_profile: data.trafficProfile,
            sla_profile: data.slaProfile,
            name: data.namePrefix || '',
            description: data.description, configure: data.configure,
            template: data.template, extra: extraToSend,
            technician_id: data.technicianId,
            odp_port_id: odpAssignments[onu.sn] || undefined,
            pon_port: onu.pon_port,
            is_epon: isEpon,
            register_mode: data.registerMode,
          }),
        });
        const d = await r.json();
        res.push({ sn: onu.sn, success: d.success, message: d.message || '' });
        if (d.success) toast.success(t('wiz.onuRegistered', { sn: onu.sn }));
        else toast.error(`ONU ${onu.sn}: ${d.message}`);
      } catch (e: unknown) {
        res.push({ sn: onu.sn, success: false, message: e instanceof Error ? e.message : t('wiz.failed') });
        toast.error(t('wiz.onuFailed', { sn: onu.sn }));
      }
      // Small delay between registrations
      if (i < data.selectedOnus.length - 1) await new Promise(r => setTimeout(r, 1000));
    }

    setResults(res);
    setRegistering(false);
    setStep(5); // Results step

    // Auto-sync OLT if any registration succeeded
    const anySuccess = res.some(r => r.success);
    if (anySuccess && data.oltId) {
      toast.info(t('wiz.autoSyncing'));
      try {
        await fetch(`/api/olt/${data.oltId}/sync`, { method: 'POST', credentials: 'include' });
      } catch { /* sync runs in background, ignore errors */ }
    }
  };

  const canNext = () => {
    if (step === 1) return !!data.oltId;
    if (step === 2) return data.selectedOnus.length > 0;
    if (step === 3) return !!data.onuType;
    return true;
  };


  return (
    <div className="max-w-4xl mx-auto space-y-4 md:space-y-6 animate-fade-in">
      {/* Header */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 md:gap-3 min-w-0">
          <Button variant="icon" onClick={() => step > 1 && step <= 4 ? setStep(step - 1) : navigate('/dashboard/onus/unconfigured')}
            className="flex-shrink-0">
            <ArrowLeft size={18} />
          </Button>
          <div className="min-w-0">
            <h1 className="text-xl md:text-2xl font-bold truncate">{t('wiz.regTitle')}</h1>
            <p className="text-tx2 text-xs md:text-sm mt-0.5 hidden sm:block">{t('wiz.regSubtitle')}</p>
          </div>
        </div>
      </div>

      {/* Penanda langkah (redesign Fase 3): bernomor + berjudul di desktop,
          "Langkah n dari 4" + progress bar di HP. */}
      {step <= 4 && (
        <Stepper
          steps={STEPS.map(s => ({ label: t(s.label) }))}
          current={step - 1}
          onStepClick={i => setStep(i + 1)}
        />
      )}

      {step === 1 && (
        <div className="surface-card p-4 md:p-6 space-y-4">
          <h2 className="text-base md:text-lg font-semibold flex items-center gap-2"><Server size={18} /> {t('wiz.selectOltDevice')}</h2>
          <p className="text-tx2 text-xs md:text-sm">{t('wiz.chooseOlt')}</p>
          <div className="grid gap-2 md:gap-3">
            {olts.length === 0 && (
              <div className="text-center py-8 text-tx3">
                <Server size={36} className="mx-auto mb-2 opacity-30" />
                <p className="text-sm">{t('wiz.noOlts')}</p>
                <p className="text-xs mt-1">{t('wiz.addOltFirst')}</p>
              </div>
            )}
            {olts.map(olt => (
              <button key={olt.id} onClick={() => update('oltId', olt.id)}
                className={cn(
                  'flex items-center gap-3 md:gap-4 p-3 md:p-4 rounded-xl border transition-all text-left',
                  data.oltId === olt.id ? 'border-accent bg-accent/10' : 'border-brd hover:border-accent/30 bg-glass',
                )}>
                <div className={cn('w-9 h-9 md:w-10 md:h-10 rounded-xl flex items-center justify-center flex-shrink-0',
                  olt.is_online ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger')}>
                  <Server size={18} />
                </div>
                <div className="flex-1 min-w-0">
                  <div className="font-semibold text-sm truncate">{olt.name}</div>
                  <div className="text-xs text-tx3 truncate">{olt.model} &bull; {olt.ip_address} &bull; {olt.is_online ? 'Online' : 'Offline'}</div>
                </div>
                {data.oltId === olt.id && <Check size={20} className="text-accent flex-shrink-0" />}
              </button>
            ))}
          </div>

          {/* Registration Mode */}
          {data.oltId > 0 && (
            <div className="pt-2">
              <label className="label-sm mb-2">{t('wiz.regMode')}</label>
              <div className="grid grid-cols-2 gap-2">
                <button type="button" onClick={() => update('registerMode', 'cli')}
                  className={cn('flex items-center gap-2 p-2.5 rounded-lg border text-left transition',
                    data.registerMode === 'cli' ? 'border-accent bg-accent/10' : 'border-brd hover:border-tx3')}>
                  <Wrench size={16} className={data.registerMode === 'cli' ? 'text-accent' : 'text-tx3'} />
                  <div>
                    <div className="text-sm font-medium">CLI (SSH/Telnet)</div>
                    <div className="text-xs text-tx3">{t('wiz.fullProvisioning')}</div>
                  </div>
                </button>
                <button type="button" onClick={() => update('registerMode', 'snmp')}
                  className={cn('flex items-center gap-2 p-2.5 rounded-lg border text-left transition',
                    data.registerMode === 'snmp' ? 'border-accent bg-accent/10' : 'border-brd hover:border-tx3')}>
                  <Radio size={16} className={data.registerMode === 'snmp' ? 'text-accent' : 'text-tx3'} />
                  <div>
                    <div className="text-sm font-medium">SNMP</div>
                    <div className="text-xs text-tx3">SNMP SET (write community)</div>
                  </div>
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Step 2: Scan & Select ONUs */}
      {step === 2 && (
        <div className="surface-card p-4 md:p-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-base md:text-lg font-semibold flex items-center gap-2"><Search size={18} /> {t('wiz.unconfiguredOnus')}</h2>
            <div className="flex gap-2 flex-shrink-0">
              <Button onClick={scanOnus} loading={scanning} icon={<Search size={14} />} className="text-xs md:text-sm">
                <span className="hidden sm:inline">{scanning ? t('wiz.scanning') : t('wiz.scanOlt')}</span>
                <span className="sm:hidden">{scanning ? '...' : 'Scan'}</span>
              </Button>
              {unconfiguredOnus.length > 0 && (
                <Button variant="secondary" onClick={selectAll} className="text-xs md:text-sm">
                  All ({unconfiguredOnus.length})
                </Button>
              )}
            </div>
          </div>

          {unconfiguredOnus.length === 0 && !scanning && (
            <div className="text-center py-12">
              <Radio size={48} className="mx-auto text-tx3 mb-4" />
              <p className="text-tx3">{t('wiz.click')} <strong>{t('wiz.scanOlt')}</strong> {t('wiz.toDiscover')}</p>
            </div>
          )}

          {scanning && (
            <div className="text-center py-12">
              <Loader2 size={48} className="mx-auto text-accent mb-4 animate-spin" />
              <p className="text-tx3">{t('wiz.scanningOlt')}</p>
            </div>
          )}

          {unconfiguredOnus.length > 0 && (
            <div className="space-y-2 max-h-96 overflow-y-auto">
              {unconfiguredOnus.map((onu, i) => {
                const selected = data.selectedOnus.some(o => o.sn === onu.sn);
                return (
                  <button key={i} onClick={() => toggleOnu(onu)}
                    className={cn(
                      'flex items-center gap-3 md:gap-4 w-full p-3 rounded-xl border transition-all text-left',
                      selected ? 'border-accent bg-accent/10' : 'border-brd hover:border-accent/30 bg-glass',
                    )}>
                    <div className={cn('w-5 h-5 rounded-md border-2 flex items-center justify-center transition-all flex-shrink-0',
                      selected ? 'border-accent bg-accent' : 'border-brd')}>
                      {selected && <Check size={12} className="text-white" />}
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="font-mono text-xs md:text-sm font-medium truncate">{onu.sn}</div>
                      <div className="text-[11px] md:text-xs text-tx3 truncate">Port: {onu.pon_port} {onu.vendor ? `• ${onu.vendor}` : ''} {onu.model ? `• ${onu.model}` : ''}</div>
                    </div>
                  </button>
                );
              })}
            </div>
          )}

          {data.selectedOnus.length > 0 && (
            <div className="p-3 rounded-lg bg-accent/10 border border-accent/20 text-sm text-accent">
              {data.selectedOnus.length} ONU(s) selected for registration
            </div>
          )}
        </div>
      )}

      {/* Step 3: Configure */}
      {step === 3 && (
        <div className="surface-card p-4 md:p-6 space-y-4 md:space-y-5">
          <h2 className="text-base md:text-lg font-semibold flex items-center gap-2"><Settings size={18} /> {t('wiz.configuration')}</h2>
          <p className="text-tx2 text-xs md:text-sm">Configure registration parameters for {data.selectedOnus.length} ONU(s).</p>

          {/* Load Custom Template */}
          {dbTemplates.length > 0 && (
            <Select
              label={t('wiz.loadTemplate')}
              onChange={e => { if (e.target.value) loadDbTemplate(Number(e.target.value)); }}
              defaultValue=""
            >
              <option value="">{t('wiz.selectTemplate')}</option>
              {dbTemplates.map(t => (
                <option key={t.id} value={t.id}>{t.name}{t.config ? ` (${t.config})` : ''}</option>
              ))}
            </Select>
          )}

          {/* Preset per model modem — tambahan, tidak menggantikan template umum */}
          <div>
            <label className="label-sm mb-2">{t('wiz.modelPreset')}</label>
            <Select onChange={e => { if (e.target.value) applyPreset(e.target.value); }} value="">
              <option value="">{t('wiz.modelPresetPick')}</option>
              {(['ZTE', 'Huawei', 'Fiberhome', 'Nokia'] as const).map(v => {
                const list = MODEM_PRESETS.filter(p => p.vendor === v);
                return list.length ? (
                  <optgroup key={v} label={v}>
                    {list.map(p => <option key={p.id} value={p.id}>{p.label} — {p.note}</option>)}
                  </optgroup>
                ) : null;
              })}
            </Select>
            {(() => {
              const sg = suggestPreset(data.selectedOnus.map(o => o.sn));
              return sg.length > 0 ? <div className="text-[11px] text-tx3 mt-1">{t('wiz.presetSuggest', { list: sg.map((p: ModemPreset) => p.label).join(', ') })}</div> : null;
            })()}
          </div>

          {/* Service Template — ringkas; daftar lengkap ada di "Ubah" */}
          <div>
            <label className="label-sm mb-2">{t('wiz.serviceTemplate')}</label>
            {(() => {
              const cur = SERVICE_TEMPLATES.find(x => x.v === data.template);
              const sug = suggestTemplate(data.selectedOnus.map(o => o.sn));
              const sugTpl = sug && sug !== data.template ? SERVICE_TEMPLATES.find(x => x.v === sug) : null;
              return (
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-2 p-2.5 md:p-3 rounded-xl border border-accent bg-accent/10">
                    <div className="min-w-0">
                      <div className="text-xs md:text-sm font-medium">{cur?.l || data.template}</div>
                      <div className="text-[11px] md:text-xs text-tx3">{cur?.desc}</div>
                    </div>
                    <Button variant="secondary" onClick={() => setShowTplPicker(v => !v)}>
                      {showTplPicker ? t('wiz.tplHide') : t('wiz.tplChange')}
                    </Button>
                  </div>
                  {sugTpl && (
                    <button onClick={() => update('template', sugTpl.v)}
                      className="text-xs text-accent underline text-left">
                      {t('wiz.tplSuggest', { name: sugTpl.l })}
                    </button>
                  )}
                  {showTplPicker && (
                    <div className="grid grid-cols-2 md:grid-cols-3 gap-2 md:gap-3">
                      {SERVICE_TEMPLATES.map(x => (
                        <button key={x.v} onClick={() => update('template', x.v)}
                          className={cn(
                            'p-2.5 md:p-3 rounded-xl border text-left transition-all',
                            data.template === x.v ? 'border-accent bg-accent/10' : 'border-brd hover:border-accent/30 bg-glass',
                          )}>
                          <div className="text-xs md:text-sm font-medium">{x.l}</div>
                          <div className="text-[11px] md:text-xs text-tx3">{x.desc}</div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()}
          </div>

          <hr className="border-brd" />

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 md:gap-4">
            {/* ONU Type */}
            <Select
              label="ONU Type"
              value={data.onuType} onChange={e => update('onuType', e.target.value)}
              helperText={onuTypes.length > 0 ? `${onuTypes.length} types available${data.selectedOnus.length > 0 ? ` (${(data.selectedOnus[0].pon_port.includes('epon') || data.selectedOnus[0].is_epon) ? 'EPON' : 'GPON'})` : ''}` : undefined}
            >
              <option value="All">{t('wiz.allAutoDetect')}</option>
              {(() => {
                const isEpon = data.selectedOnus.length > 0 &&
                  (data.selectedOnus[0].pon_port.includes('epon') || data.selectedOnus[0].is_epon === true);
                const filtered = isEpon
                  ? onuTypes.filter(t => t.pon_type === 'epon')
                  : onuTypes.filter(t => t.pon_type === 'gpon');
                return filtered.map(t => <option key={t.type_name} value={t.type_name}>{t.type_name}</option>);
              })()}
            </Select>

            {/* TCONT/Traffic or SLA Profile */}
            {(() => {
              const isEponUI = data.selectedOnus.length > 0 && (data.selectedOnus[0].pon_port.includes('epon') || data.selectedOnus[0].is_epon === true);
              return isEponUI ? (
                <div className="grid grid-cols-1 gap-2 md:gap-3">
                  <Select
                    label={<>EPON SLA Profile <span className="text-tx3">{t('wiz.speedLimit')}</span></>}
                    value={data.slaProfile} onChange={e => update('slaProfile', e.target.value)}
                    helperText={slaProfiles.length > 0 ? `${slaProfiles.length} SLA profiles` : undefined}
                  >
                    <option value="">{t('wiz.noSla')}</option>
                    {slaProfiles.map(p => <option key={p} value={p}>{p}</option>)}
                  </Select>
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-2 md:gap-3">
                  <Select
                    label={<>TCONT Profile <span className="text-tx3">(Upload)</span></>}
                    value={data.tcontProfile} onChange={e => update('tcontProfile', e.target.value)}
                    helperText={tcontProfiles.length > 0 ? `${tcontProfiles.length} TCONT profiles` : undefined}
                  >
                    <option value="">{t('wiz.selectProfileLower')}</option>
                    {tcontProfiles.map(p => <option key={p} value={p}>{p}</option>)}
                  </Select>
                  <Select
                    label={<>Traffic Profile <span className="text-tx3">(Download)</span></>}
                    value={data.trafficProfile} onChange={e => update('trafficProfile', e.target.value)}
                    helperText={trafficProfiles.length > 0 ? `${trafficProfiles.length} traffic profiles` : undefined}
                  >
                    <option value="">{t('wiz.noDlLimit')}</option>
                    {trafficProfiles.map(p => <option key={p} value={p}>{p}</option>)}
                  </Select>
                </div>
              );
            })()}

            {/* VLAN */}
            <div>
              {vlanList.length > 0 ? (
                <Select
                  label="VLAN ID"
                  value={data.vlan} onChange={e => update('vlan', parseInt(e.target.value) || 100)}
                  helperText={`${vlanList.length} VLANs available from OLT`}
                >
                  <option value={100}>100 (default)</option>
                  {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                </Select>
              ) : (
                <Input
                  label="VLAN ID"
                  type="number" value={data.vlan} onChange={e => update('vlan', parseInt(e.target.value) || 100)}
                  min={1} max={4094} />
              )}
            </div>

            {/* Configure toggle */}
            <div>
              <label className="label-sm mb-1.5">Auto-Configure</label>
              <div className="flex items-center gap-3 h-9">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.configure} onChange={e => update('configure', e.target.checked)} />
                  <span className="text-sm">{t('wiz.autoConfigDesc')}</span>
                </label>
              </div>
            </div>
          </div>

          {/* Template-specific fields */}
          {data.template === 'pppoe' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-3">
              <h4 className="text-sm font-semibold text-accent">{t('wiz.pppoeSettings')}</h4>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Input label="Username" type="text" value={String(data.extra.pppoe_user || '')} onChange={e => update('extra', { ...data.extra, pppoe_user: e.target.value })} placeholder="PPPoE Username" />
                <Input label="Password"
                  type={data.extra._show_pppoe_pass === 'true' ? 'text' : 'password'} value={String(data.extra.pppoe_pass || '')} onChange={e => update('extra', { ...data.extra, pppoe_pass: e.target.value })} placeholder="PPPoE Password"
                  suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_pppoe_pass: data.extra._show_pppoe_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_pppoe_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
              </div>
            </div>
          )}

          {data.template === 'zte_single' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-4">
              <h4 className="text-sm font-semibold text-accent">ZTE Single Band Config</h4>

              {/* VEIP Mode — auto-detected from SN */}
              {(() => {
                const allZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => o.sn.toUpperCase().startsWith('ZTEG'));
                const allNonZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => !o.sn.toUpperCase().startsWith('ZTEG'));
                if (allZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-accent/10 text-accent font-medium">{t('wiz.veipOff')}</span> {t('wiz.usingIphost')}</div>;
                } else if (allNonZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-success/10 text-success font-medium">{t('wiz.veipOn')}</span> {t('wiz.usingVeip')}</div>;
                } else if (data.selectedOnus.length > 0) {
                  return <div>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input type="checkbox" checked={data.extra.use_veip === 'true'} onChange={e => update('extra', { ...data.extra, use_veip: e.target.checked ? 'true' : '' })} />
                      <span className="text-sm font-medium">{t('wiz.useVeipMixed')}</span>
                    </label>
                    <p className="text-xs text-tx3 pl-6">{t('wiz.mixedVendors')}</p>
                  </div>;
                }
                return null;
              })()}

              {/* PPPoE */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_pppoe === 'true'} onChange={e => update('extra', { ...data.extra, enable_pppoe: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enablePppoe')}</span>
                </label>
                {data.extra.enable_pppoe === 'true' && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pl-6">
                    <Input label="PPPoE Username" type="text" value={String(data.extra.pppoe_user || '')} onChange={e => update('extra', { ...data.extra, pppoe_user: e.target.value })} placeholder="PPPoE Username" />
                    <Input label="PPPoE Password"
                      type={data.extra._show_pppoe_pass === 'true' ? 'text' : 'password'} value={String(data.extra.pppoe_pass || '')} onChange={e => update('extra', { ...data.extra, pppoe_pass: e.target.value })} placeholder="PPPoE Password"
                      suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_pppoe_pass: data.extra._show_pppoe_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_pppoe_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                  </div>
                )}
              </div>

              {/* SSID 2.4GHz (wifi_0/1) */}
              <div className="space-y-2 pl-4 border-l-2 border-accent/20">
                <div className="text-xs font-semibold text-tx2">{t('wiz.ssid24Optional')}</div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <Input wrapperClassName="sm:col-span-2" label={t('wiz.ssidName')} type="text" value={String(data.extra.ssid_name || '')} onChange={e => update('extra', { ...data.extra, ssid_name: e.target.value })} placeholder={t('wiz.ssid24Ph')} />
                  <Select label="Auth" value={data.extra.ssid_auth || 'wpa2'} onChange={e => update('extra', { ...data.extra, ssid_auth: e.target.value })}>
                    <option value="wpa2">WPA2-PSK</option>
                    <option value="mixed">WPA/WPA2 Mixed</option>
                    <option value="wpa">WPA-PSK</option>
                    <option value="open">{t('wiz.openAuth')}</option>
                  </Select>
                </div>
                {data.extra.ssid_name && data.extra.ssid_auth !== 'open' && (
                  <Input label={t('wiz.wifiKeyLabel')}
                    type={data.extra._show_ssid_pass === 'true' ? 'text' : 'password'} value={String(data.extra.ssid_pass || '')} onChange={e => update('extra', { ...data.extra, ssid_pass: e.target.value })} placeholder={t('wiz.min8')}
                    suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_ssid_pass: data.extra._show_ssid_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_ssid_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                )}
              </div>

              {/* Firewall */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_firewall === 'true'} onChange={e => update('extra', { ...data.extra, enable_firewall: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableFirewall')}</span>
                </label>
                {data.extra.enable_firewall === 'true' && (
                  <div className="pl-6">
                    <Select label={t('wiz.firewallLevel')} value={data.extra.firewall_level || 'low'} onChange={e => update('extra', { ...data.extra, firewall_level: e.target.value })}>
                      <option value="low">{t('wiz.low')}</option>
                      <option value="medium">{t('wiz.medium')}</option>
                      <option value="high">{t('wiz.high')}</option>
                    </Select>
                  </div>
                )}
              </div>

              {/* TR069 */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_tr069 === 'true'} onChange={e => update('extra', { ...data.extra, enable_tr069: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableTr069')}</span>
                </label>
                {data.extra.enable_tr069 === 'true' && (
                  <div className="pl-6 space-y-3">
                    <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                      <option value="">{t('wiz.selectProfile')}</option>
                      {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                    </Select>
                    {data.extra.tr069_profile_id && (
                      <div className="grid grid-cols-2 gap-3 text-xs text-tx3">
                        <div>ACS URL: <span className="text-tx1 font-mono">{data.extra.acs_url}</span></div>
                        <div>Username: <span className="text-tx1">{data.extra.acs_user}</span></div>
                        <div>Password: <span className="text-tx1 font-mono">{data.extra._show_acs_pass === 'true' ? data.extra.acs_pass : '••••••••'}</span> <button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="text-tx3 hover:text-accent ml-1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button></div>
                        <div>VLAN: <span className="text-tx1 font-mono">{data.extra.tr069_vlan}</span> <span className="text-tx3">({data.extra.tr069_vlan_mode || 'tag'})</span></div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {data.template === 'zte_full' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-4">
              <h4 className="text-sm font-semibold text-accent">ZTE Dual Band Config</h4>

              {/* VEIP Mode — auto-detected from SN */}
              {(() => {
                const allZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => o.sn.toUpperCase().startsWith('ZTEG'));
                const allNonZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => !o.sn.toUpperCase().startsWith('ZTEG'));
                if (allZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-accent/10 text-accent font-medium">{t('wiz.veipOff')}</span> {t('wiz.usingIphost')}</div>;
                } else if (allNonZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-success/10 text-success font-medium">{t('wiz.veipOn')}</span> {t('wiz.usingVeip')}</div>;
                } else if (data.selectedOnus.length > 0) {
                  return <div>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input type="checkbox" checked={data.extra.use_veip === 'true'} onChange={e => update('extra', { ...data.extra, use_veip: e.target.checked ? 'true' : '' })} />
                      <span className="text-sm font-medium">{t('wiz.useVeipMixed')}</span>
                    </label>
                    <p className="text-xs text-tx3 pl-6">{t('wiz.mixedVendors')}</p>
                  </div>;
                }
                return null;
              })()}

              {/* VLANs — Dynamic List */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="label-sm">{t('wiz.vlanList')}</label>
                  <button type="button" onClick={() => {
                    const cur = Array.isArray(data.extra.vlans) ? data.extra.vlans : [];
                    update('extra', { ...data.extra, vlans: [...cur, { vlan: '', label: '' }] });
                  }} className="px-2 py-1 text-xs rounded bg-accent/15 text-accent hover:bg-accent/25 transition-colors flex items-center gap-1">
                    <Plus size={12} /> {t('wiz.addVlan')}
                  </button>
                </div>
                <div className="space-y-2">
                  {(Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                    { vlan: data.extra.primary_vlan || '30', label: 'Internet' },
                    { vlan: data.extra.secondary_vlan || '151', label: 'Voucher' },
                  ]).map((v, i) => (
                    <div key={i} className="flex gap-2 items-center">
                      <span className="text-[11px] text-tx3 w-6 flex-shrink-0">#{i + 1}</span>
                      {vlanList.length > 0 ? (
                        <select value={v.vlan || ''} onChange={e => {
                          const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                            { vlan: data.extra.primary_vlan || '30', label: 'Internet' },
                            { vlan: data.extra.secondary_vlan || '151', label: 'Voucher' },
                          ];
                          cur[i] = { ...cur[i], vlan: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }} className="input-field flex-1">
                          <option value="">{t('wiz.selectVlan')}</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={v.vlan || ''} placeholder="VLAN ID"
                          onChange={e => {
                            const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                              { vlan: data.extra.primary_vlan || '30', label: 'Internet' },
                              { vlan: data.extra.secondary_vlan || '151', label: 'Voucher' },
                            ];
                            cur[i] = { ...cur[i], vlan: e.target.value };
                            update('extra', { ...data.extra, vlans: cur });
                          }}
                          className="input-field flex-1" min={1} max={4094} />
                      )}
                      <input type="text" value={v.label || ''} placeholder={t('wiz.labelOpt')}
                        onChange={e => {
                          const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                            { vlan: data.extra.primary_vlan || '30', label: 'Internet' },
                            { vlan: data.extra.secondary_vlan || '151', label: 'Voucher' },
                          ];
                          cur[i] = { ...cur[i], label: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }}
                        className="input-field flex-1" />
                      <button type="button" onClick={() => {
                        const cur = Array.isArray(data.extra.vlans) ? data.extra.vlans.filter((_, idx) => idx !== i) : [];
                        update('extra', { ...data.extra, vlans: cur });
                      }} className="p-1.5 rounded text-danger hover:bg-danger/10 flex-shrink-0">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
                <p className="text-[11px] text-tx3 mt-1">{t('wiz.vlanOrderHint')}</p>
              </div>

              {/* PPPoE */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_pppoe === 'true'} onChange={e => update('extra', { ...data.extra, enable_pppoe: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enablePppoe')}</span>
                </label>
                {data.extra.enable_pppoe === 'true' && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pl-6">
                    <Input label="PPPoE Username" type="text" value={String(data.extra.pppoe_user || '')} onChange={e => update('extra', { ...data.extra, pppoe_user: e.target.value })} placeholder="PPPoE Username" />
                    <Input label="PPPoE Password"
                      type={data.extra._show_pppoe_pass === 'true' ? 'text' : 'password'} value={String(data.extra.pppoe_pass || '')} onChange={e => update('extra', { ...data.extra, pppoe_pass: e.target.value })} placeholder="PPPoE Password"
                      suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_pppoe_pass: data.extra._show_pppoe_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_pppoe_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                  </div>
                )}
              </div>

              {/* Dynamic SSID List (up to 8) */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium">{t('wiz.ssidList')}</span>
                  <button type="button" onClick={() => {
                    const cur: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }[] = Array.isArray(data.extra.ssids) ? data.extra.ssids as any : [];
                    if (cur.length < 8) {
                      const defaultPorts = ['wifi_0/1', 'wifi_0/5', 'wifi_0/2', 'wifi_0/6', 'wifi_0/3', 'wifi_0/7', 'wifi_0/4', 'wifi_0/8'];
                      cur.push({ port: defaultPorts[cur.length] || `wifi_0/${cur.length + 1}`, name: '', pass: '', auth: 'wpa2', vlan: '', enabled: true, hidden: false });
                      update('extra', { ...data.extra, ssids: cur });
                    }
                  }} className="px-2 py-1 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent-hover">{t('wiz.addSsid')}</button>
                </div>
                {(() => {
                  const ssids = Array.isArray(data.extra.ssids) ? data.extra.ssids : [];
                  if (ssids.length === 0) {
                    // Backward compat: show from old fields
                    const oldSsids: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }[] = [];
                    if (data.extra.ssid1_name) oldSsids.push({ port: 'wifi_0/1', name: data.extra.ssid1_name, pass: data.extra.ssid1_pass || '', auth: data.extra.ssid1_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
                    if (data.extra.ssid2_name) oldSsids.push({ port: 'wifi_0/5', name: data.extra.ssid2_name, pass: data.extra.ssid2_pass || '', auth: data.extra.ssid2_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
                    if (oldSsids.length > 0) { update('extra', { ...data.extra, ssids: oldSsids }); return null; }
                    return <p className="text-xs text-tx3">{t('wiz.noSsid')}</p>;
                  }
                  return ssids.map((s: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }, i: number) => (
                    <div key={i} className={cn("p-3 rounded-lg border border-brd bg-glass space-y-2", s.enabled === false && "opacity-60")}>
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-semibold text-tx2">SSID {i + 1}</span>
                          <label className="flex items-center gap-1 cursor-pointer">
                            <input type="checkbox" checked={s.enabled !== false} onChange={e => { const next = [...ssids]; next[i] = { ...s, enabled: e.target.checked }; update('extra', { ...data.extra, ssids: next }); }} className="w-3 h-3 rounded accent-accent" />
                            <span className="text-[11px] text-tx3">{s.enabled !== false ? 'ON' : 'OFF'}</span>
                          </label>
                          {s.enabled !== false && (
                            <label className="flex items-center gap-1 cursor-pointer ml-2">
                              <input type="checkbox" checked={s.hidden === true} onChange={e => { const next = [...ssids]; next[i] = { ...s, hidden: e.target.checked }; update('extra', { ...data.extra, ssids: next }); }} className="w-3 h-3 rounded accent-accent" />
                              <span className="text-[11px] text-tx3">{t('wiz.hidden')}</span>
                            </label>
                          )}
                        </div>
                        <button type="button" onClick={() => update('extra', { ...data.extra, ssids: ssids.filter((_: unknown, idx: number) => idx !== i) })} className="text-danger hover:text-danger/70 text-xs">{t('wiz.remove')}</button>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2">
                        <div><label className="label-sm mb-1">WiFi Port</label>
                          <select value={s.port || 'wifi_0/1'} onChange={e => { const next = [...ssids]; next[i] = { ...s, port: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field">
                            {['wifi_0/1', 'wifi_0/2', 'wifi_0/3', 'wifi_0/4', 'wifi_0/5', 'wifi_0/6', 'wifi_0/7', 'wifi_0/8'].map(p => <option key={p} value={p}>{p}</option>)}
                          </select></div>
                        <div className="sm:col-span-1"><label className="label-sm mb-1">{t('wiz.ssidName')}</label>
                          <input type="text" value={s.name || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, name: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder={t('wiz.wifiName')} disabled={s.enabled === false} /></div>
                        <div><label className="label-sm mb-1">Auth</label>
                          <select value={s.auth || 'wpa2'} onChange={e => { const next = [...ssids]; next[i] = { ...s, auth: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" disabled={s.enabled === false}>
                            <option value="wpa2">WPA2-PSK</option>
                            <option value="mixed">WPA/WPA2 Mixed</option>
                            <option value="wpa">WPA-PSK</option>
                            <option value="open">Open</option>
                          </select></div>
                        <div><label className="label-sm mb-1">VLAN Tag</label>
                          {vlanList.length > 0 ? (
                            <select value={s.vlan || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, vlan: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" disabled={s.enabled === false}>
                              <option value="">{t('wiz.noVlanTag')}</option>
                              {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                            </select>
                          ) : (
                            <input type="number" value={s.vlan || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, vlan: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder="VLAN ID" min={1} max={4094} disabled={s.enabled === false} />
                          )}</div>
                      </div>
                      {s.enabled !== false && s.name && s.auth !== 'open' && (
                        <div><label className="label-sm mb-1">Password</label>
                          <input type="text" value={s.pass || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, pass: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder={t('wiz.min8')} /></div>
                      )}
                    </div>
                  ));
                })()}
              </div>

              {/* LAN Port VLAN Config */}
              <div className="space-y-2">
                <span className="text-sm font-medium">{t('wiz.lanTagsPrimary')}</span>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                {(() => {
                  const lanVlans = Array.isArray(data.extra.lan_vlans) ? data.extra.lan_vlans : ['', '', '', ''];
                  return [1, 2, 3, 4].map(ethPort => (
                    <div key={ethPort}><label className="label-sm mb-1">ETH 0/{ethPort}</label>
                      {vlanList.length > 0 ? (
                        <select value={lanVlans[ethPort - 1] || ''} onChange={e => { const next = [...lanVlans]; next[ethPort - 1] = e.target.value; update('extra', { ...data.extra, lan_vlans: next }); }} className="input-field">
                          <option value="">Primary VLAN</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={lanVlans[ethPort - 1] || ''} onChange={e => { const next = [...lanVlans]; next[ethPort - 1] = e.target.value; update('extra', { ...data.extra, lan_vlans: next }); }} className="input-field" placeholder="VLAN ID" min={1} max={4094} />
                      )}</div>
                  ));
                })()}
                </div>
              </div>

              {/* Firewall */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_firewall === 'true'} onChange={e => update('extra', { ...data.extra, enable_firewall: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableFirewall')}</span>
                </label>
                {data.extra.enable_firewall === 'true' && (
                  <div className="pl-6">
                    <Select label={t('wiz.firewallLevel')} value={data.extra.firewall_level || 'low'} onChange={e => update('extra', { ...data.extra, firewall_level: e.target.value })}>
                      <option value="low">{t('wiz.low')}</option>
                      <option value="medium">{t('wiz.medium')}</option>
                      <option value="high">{t('wiz.high')}</option>
                    </Select>
                  </div>
                )}
              </div>

              {/* TR069 */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_tr069 === 'true'} onChange={e => update('extra', { ...data.extra, enable_tr069: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableTr069')}</span>
                </label>
                {data.extra.enable_tr069 === 'true' && (
                  <div className="pl-6 space-y-3">
                    <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                      <option value="">{t('wiz.selectProfile')}</option>
                      {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                    </Select>
                    {data.extra.tr069_profile_id && (
                      <div className="grid grid-cols-2 gap-3 text-xs text-tx3">
                        <div>ACS URL: <span className="text-tx1 font-mono">{data.extra.acs_url}</span></div>
                        <div>Username: <span className="text-tx1">{data.extra.acs_user}</span></div>
                        <div>Password: <span className="text-tx1 font-mono">{data.extra._show_acs_pass === 'true' ? data.extra.acs_pass : '••••••••'}</span> <button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="text-tx3 hover:text-accent ml-1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button></div>
                        <div>VLAN: <span className="text-tx1 font-mono">{data.extra.tr069_vlan}</span> <span className="text-tx3">({data.extra.tr069_vlan_mode || 'tag'})</span></div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {data.template === 'zte_multi' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-4">
              <h4 className="text-sm font-semibold text-accent">ZTE Multi-Service Config</h4>

              {/* VEIP Mode — auto-detected from SN */}
              {(() => {
                const allZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => o.sn.toUpperCase().startsWith('ZTEG'));
                const allNonZte = data.selectedOnus.length > 0 && data.selectedOnus.every(o => !o.sn.toUpperCase().startsWith('ZTEG'));
                if (allZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-accent/10 text-accent font-medium">{t('wiz.veipOff')}</span> {t('wiz.usingIphost')}</div>;
                } else if (allNonZte) {
                  return <div className="text-xs text-tx3"><span className="inline-block px-2 py-1 rounded bg-success/10 text-success font-medium">{t('wiz.veipOn')}</span> {t('wiz.usingVeip')}</div>;
                } else if (data.selectedOnus.length > 0) {
                  return <div>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input type="checkbox" checked={data.extra.use_veip === 'true'} onChange={e => update('extra', { ...data.extra, use_veip: e.target.checked ? 'true' : '' })} />
                      <span className="text-sm font-medium">{t('wiz.useVeipMixed')}</span>
                    </label>
                    <p className="text-xs text-tx3 pl-6">{t('wiz.mixedVendors')}</p>
                  </div>;
                }
                return null;
              })()}

              {/* Dynamic Services */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium">{t('wiz.servicesMax')}</span>
                  <button type="button" onClick={() => {
                    const svcs = JSON.parse(data.extra.services || '[]');
                    if (svcs.length < 4) {
                      svcs.push({ enabled: true, service_type: 'internet', vlans: [], vlan_names: [], wan_mode: 'webpage', wan_ip_mode: 'PPPoE', vlan_profile: '', username: '', password: '', mvlan: 0, profile_upload: '', profile_download: '' });
                      update('extra', { ...data.extra, services: JSON.stringify(svcs) });
                    }
                  }} className="px-2 py-1 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent-hover">{t('wiz.addService')}</button>
                </div>
                {(() => {
                  const svcs = JSON.parse(data.extra.services || '[]');
                  if (svcs.length === 0) return <p className="text-xs text-tx3">{t('wiz.noServices')}</p>;
                  return svcs.map((svc: Record<string, unknown>, idx: number) => (
                    <div key={idx} className="p-3 rounded-lg border border-brd bg-glass space-y-3">
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-semibold text-tx2">Service {idx + 1}</span>
                        <div className="flex items-center gap-2">
                          <label className="flex items-center gap-1 text-xs cursor-pointer">
                            <input type="checkbox" checked={svc.enabled as boolean} onChange={e => {
                              const next = [...svcs]; next[idx] = { ...svc, enabled: e.target.checked };
                              update('extra', { ...data.extra, services: JSON.stringify(next) });
                            }} /> {t('wiz.enabled')}
                          </label>
                          <button type="button" onClick={() => {
                            const next = svcs.filter((_: unknown, i: number) => i !== idx);
                            update('extra', { ...data.extra, services: JSON.stringify(next) });
                          }} className="text-danger hover:text-danger/70 text-xs">{t('wiz.remove')}</button>
                        </div>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                        <div><label className="label-sm mb-1">{t('wiz.serviceType')}</label>
                          <select value={String(svc.service_type || 'internet')} onChange={e => {
                            const next = [...svcs]; next[idx] = { ...svc, service_type: e.target.value };
                            update('extra', { ...data.extra, services: JSON.stringify(next) });
                          }} className="input-field">
                            <option value="internet">Internet</option>
                            <option value="tr069">TR069</option>
                            <option value="iptv">IPTV</option>
                            <option value="bridge">Bridge</option>
                          </select></div>
                        <div><label className="label-sm mb-1">VLAN</label>
                          {vlanList.length > 0 ? (
                            <select value={Array.isArray(svc.vlans) ? String(svc.vlans[0] || '') : ''} onChange={e => {
                              const next = [...svcs]; next[idx] = { ...svc, vlans: [e.target.value], vlan_names: [vlanList.find(v => String(v.vlan_id) === e.target.value)?.name || ''] };
                              update('extra', { ...data.extra, services: JSON.stringify(next) });
                            }} className="input-field">
                              <option value="">{t('wiz.selectVlan')}</option>
                              {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                            </select>
                          ) : (
                            <input type="number" value={Array.isArray(svc.vlans) ? String(svc.vlans[0] || '') : ''} onChange={e => {
                              const next = [...svcs]; next[idx] = { ...svc, vlans: [e.target.value] };
                              update('extra', { ...data.extra, services: JSON.stringify(next) });
                            }} className="input-field" placeholder="VLAN ID" />
                          )}</div>
                        <div><label className="label-sm mb-1">WAN Mode</label>
                          <select value={String(svc.wan_mode || 'webpage')} onChange={e => {
                            const next = [...svcs]; next[idx] = { ...svc, wan_mode: e.target.value };
                            update('extra', { ...data.extra, services: JSON.stringify(next) });
                          }} className="input-field">
                            <option value="webpage">{t('wiz.setupViaOnt')}</option>
                            <option value="nat">PPPoE NAT</option>
                            <option value="wan">WAN-IP</option>
                          </select></div>
                        {svc.service_type === 'iptv' && (
                          <div><label className="label-sm mb-1">MVLAN (IPTV)</label>
                            <input type="number" value={String(svc.mvlan || '')} onChange={e => {
                              const next = [...svcs]; next[idx] = { ...svc, mvlan: e.target.value };
                              update('extra', { ...data.extra, services: JSON.stringify(next) });
                            }} className="input-field" placeholder="MVLAN" /></div>
                        )}
                        {svc.service_type === 'tr069' && (
                          <>
                            <div><label className="label-sm mb-1">WAN Mode</label>
                              <select value={String(svc.wan_mode || 'wan')} onChange={e => {
                                const next = [...svcs]; next[idx] = { ...svc, wan_mode: e.target.value, wan_ip_mode: 'DHCP' };
                                update('extra', { ...data.extra, services: JSON.stringify(next) });
                              }} className="input-field">
                                <option value="wan">WAN-IP DHCP</option>
                                <option value="webpage">{t('wiz.setupViaOnt')}</option>
                              </select></div>
                            {svc.wan_mode === 'wan' && (
                              <div><label className="label-sm mb-1">VLAN Profile</label>
                                <select value={String(svc.vlan_profile || '')} onChange={e => {
                                  const next = [...svcs]; next[idx] = { ...svc, vlan_profile: e.target.value };
                                  update('extra', { ...data.extra, services: JSON.stringify(next) });
                                }} className="input-field">
                                  <option value="">{t('wiz.selectVlanProfile')}</option>
                                  {wanIpProfiles.map(p => <option key={p.name} value={p.name}>{p.vlan || '—'} — {p.name}</option>)}
                                </select></div>
                            )}
                          </>
                        )}
                        {svc.wan_mode === 'wan' && svc.service_type === 'internet' && (
                          <>
                            <div><label className="label-sm mb-1">WAN IP Mode</label>
                              <select value={String(svc.wan_ip_mode || 'PPPoE')} onChange={e => {
                                const next = [...svcs]; next[idx] = { ...svc, wan_ip_mode: e.target.value };
                                update('extra', { ...data.extra, services: JSON.stringify(next) });
                              }} className="input-field">
                                <option value="PPPoE">PPPoE</option>
                                <option value="DHCP">DHCP</option>
                                <option value="STATIC">Static</option>
                              </select></div>
                            <div><label className="label-sm mb-1">VLAN Profile</label>
                              <select value={String(svc.vlan_profile || '')} onChange={e => {
                                const next = [...svcs]; next[idx] = { ...svc, vlan_profile: e.target.value };
                                update('extra', { ...data.extra, services: JSON.stringify(next) });
                              }} className="input-field">
                                <option value="">{t('wiz.selectVlanProfile')}</option>
                                {wanIpProfiles.map(p => <option key={p.name} value={p.name}>{p.vlan || '—'} — {p.name}</option>)}
                              </select></div>
                          </>
                        )}
                        {((svc.wan_mode === 'nat' && svc.service_type === 'internet') || (svc.wan_mode === 'wan' && svc.wan_ip_mode === 'PPPoE' && svc.service_type === 'internet')) && (
                          <>
                            <div><label className="label-sm mb-1">PPPoE Username</label>
                              <input type="text" value={String(svc.username || '')} onChange={e => {
                                const next = [...svcs]; next[idx] = { ...svc, username: e.target.value };
                                update('extra', { ...data.extra, services: JSON.stringify(next) });
                              }} className="input-field" placeholder="Username" /></div>
                            <div><label className="label-sm mb-1">PPPoE Password</label>
                              <input type="text" value={String(svc.password || '')} onChange={e => {
                                const next = [...svcs]; next[idx] = { ...svc, password: e.target.value };
                                update('extra', { ...data.extra, services: JSON.stringify(next) });
                              }} className="input-field" placeholder="Password" /></div>
                          </>
                        )}
                        <div><label className="label-sm mb-1">Upload Profile</label>
                          <select value={String(svc.profile_upload || '')} onChange={e => {
                            const next = [...svcs]; next[idx] = { ...svc, profile_upload: e.target.value };
                            update('extra', { ...data.extra, services: JSON.stringify(next) });
                          }} className="input-field">
                            <option value="">{t('wiz.useGlobal')}</option>
                            {tcontProfiles.map(p => <option key={p} value={p}>{p}</option>)}
                          </select></div>
                        <div><label className="label-sm mb-1">Download Profile</label>
                          <select value={String(svc.profile_download || '')} onChange={e => {
                            const next = [...svcs]; next[idx] = { ...svc, profile_download: e.target.value };
                            update('extra', { ...data.extra, services: JSON.stringify(next) });
                          }} className="input-field">
                            <option value="">{t('wiz.useGlobal')}</option>
                            {trafficProfiles.map(p => <option key={p} value={p}>{p}</option>)}
                          </select></div>
                      </div>
                    </div>
                  ));
                })()}
              </div>

              {/* Dynamic SSID List (up to 8) */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium">{t('wiz.ssidList')}</span>
                  <button type="button" onClick={() => {
                    const cur: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }[] = Array.isArray(data.extra.ssids) ? data.extra.ssids as any : [];
                    if (cur.length < 8) {
                      const defaultPorts = ['wifi_0/1', 'wifi_0/5', 'wifi_0/2', 'wifi_0/6', 'wifi_0/3', 'wifi_0/7', 'wifi_0/4', 'wifi_0/8'];
                      cur.push({ port: defaultPorts[cur.length] || `wifi_0/${cur.length + 1}`, name: '', pass: '', auth: 'wpa2', vlan: '', enabled: true, hidden: false });
                      update('extra', { ...data.extra, ssids: cur });
                    }
                  }} className="px-2 py-1 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent-hover">{t('wiz.addSsid')}</button>
                </div>
                {(() => {
                  const ssids = Array.isArray(data.extra.ssids) ? data.extra.ssids : [];
                  if (ssids.length === 0) {
                    // Backward compat: show from old fields
                    const oldSsids: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }[] = [];
                    if (data.extra.ssid1_name) oldSsids.push({ port: 'wifi_0/1', name: data.extra.ssid1_name, pass: data.extra.ssid1_pass || '', auth: data.extra.ssid1_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
                    if (data.extra.ssid2_name) oldSsids.push({ port: 'wifi_0/5', name: data.extra.ssid2_name, pass: data.extra.ssid2_pass || '', auth: data.extra.ssid2_auth || 'wpa2', vlan: '', enabled: true, hidden: false });
                    if (oldSsids.length > 0) { update('extra', { ...data.extra, ssids: oldSsids }); return null; }
                    return <p className="text-xs text-tx3">{t('wiz.noSsid')}</p>;
                  }
                  return ssids.map((s: { port: string; name: string; pass: string; auth: string; vlan: string; enabled: boolean; hidden: boolean }, i: number) => (
                    <div key={i} className={cn("p-3 rounded-lg border border-brd bg-glass space-y-2", s.enabled === false && "opacity-60")}>
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-semibold text-tx2">SSID {i + 1}</span>
                          <label className="flex items-center gap-1 cursor-pointer">
                            <input type="checkbox" checked={s.enabled !== false} onChange={e => { const next = [...ssids]; next[i] = { ...s, enabled: e.target.checked }; update('extra', { ...data.extra, ssids: next }); }} className="w-3 h-3 rounded accent-accent" />
                            <span className="text-[11px] text-tx3">{s.enabled !== false ? 'ON' : 'OFF'}</span>
                          </label>
                          {s.enabled !== false && (
                            <label className="flex items-center gap-1 cursor-pointer ml-2">
                              <input type="checkbox" checked={s.hidden === true} onChange={e => { const next = [...ssids]; next[i] = { ...s, hidden: e.target.checked }; update('extra', { ...data.extra, ssids: next }); }} className="w-3 h-3 rounded accent-accent" />
                              <span className="text-[11px] text-tx3">{t('wiz.hidden')}</span>
                            </label>
                          )}
                        </div>
                        <button type="button" onClick={() => update('extra', { ...data.extra, ssids: ssids.filter((_: unknown, idx: number) => idx !== i) })} className="text-danger hover:text-danger/70 text-xs">{t('wiz.remove')}</button>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2">
                        <div><label className="label-sm mb-1">WiFi Port</label>
                          <select value={s.port || 'wifi_0/1'} onChange={e => { const next = [...ssids]; next[i] = { ...s, port: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field">
                            {['wifi_0/1', 'wifi_0/2', 'wifi_0/3', 'wifi_0/4', 'wifi_0/5', 'wifi_0/6', 'wifi_0/7', 'wifi_0/8'].map(p => <option key={p} value={p}>{p}</option>)}
                          </select></div>
                        <div className="sm:col-span-1"><label className="label-sm mb-1">{t('wiz.ssidName')}</label>
                          <input type="text" value={s.name || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, name: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder={t('wiz.wifiName')} disabled={s.enabled === false} /></div>
                        <div><label className="label-sm mb-1">Auth</label>
                          <select value={s.auth || 'wpa2'} onChange={e => { const next = [...ssids]; next[i] = { ...s, auth: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" disabled={s.enabled === false}>
                            <option value="wpa2">WPA2-PSK</option>
                            <option value="mixed">WPA/WPA2 Mixed</option>
                            <option value="wpa">WPA-PSK</option>
                            <option value="open">Open</option>
                          </select></div>
                        <div><label className="label-sm mb-1">VLAN Tag</label>
                          {vlanList.length > 0 ? (
                            <select value={s.vlan || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, vlan: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" disabled={s.enabled === false}>
                              <option value="">{t('wiz.noVlanTag')}</option>
                              {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                            </select>
                          ) : (
                            <input type="number" value={s.vlan || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, vlan: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder="VLAN ID" min={1} max={4094} disabled={s.enabled === false} />
                          )}</div>
                      </div>
                      {s.enabled !== false && s.name && s.auth !== 'open' && (
                        <div><label className="label-sm mb-1">Password</label>
                          <input type="text" value={s.pass || ''} onChange={e => { const next = [...ssids]; next[i] = { ...s, pass: e.target.value }; update('extra', { ...data.extra, ssids: next }); }} className="input-field" placeholder={t('wiz.min8')} /></div>
                      )}
                    </div>
                  ));
                })()}
              </div>

              {/* LAN Port VLAN Config */}
              <div className="space-y-2">
                <span className="text-sm font-medium">{t('wiz.lanTagsAuto')}</span>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                {(() => {
                  const lanVlans = Array.isArray(data.extra.lan_vlans) ? data.extra.lan_vlans : ['', '', '', ''];
                  return [1, 2, 3, 4].map(ethPort => (
                    <div key={ethPort}><label className="label-sm mb-1">ETH 0/{ethPort}</label>
                      {vlanList.length > 0 ? (
                        <select value={lanVlans[ethPort - 1] || ''} onChange={e => { const next = [...lanVlans]; next[ethPort - 1] = e.target.value; update('extra', { ...data.extra, lan_vlans: next }); }} className="input-field">
                          <option value="">{t('wiz.autoFromService')}</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={lanVlans[ethPort - 1] || ''} onChange={e => { const next = [...lanVlans]; next[ethPort - 1] = e.target.value; update('extra', { ...data.extra, lan_vlans: next }); }} className="input-field" placeholder="VLAN ID" min={1} max={4094} />
                      )}</div>
                  ));
                })()}
                </div>
              </div>

              {/* TR069 */}
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_tr069 === 'true'} onChange={e => update('extra', { ...data.extra, enable_tr069: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableTr069')}</span>
                </label>
                {data.extra.enable_tr069 === 'true' && (
                  <div className="pl-6 space-y-3">
                    <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                      <option value="">{t('wiz.selectProfile')}</option>
                      {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                    </Select>
                    {data.extra.tr069_profile_id && (
                      <div className="grid grid-cols-2 gap-3 text-xs text-tx3">
                        <div>ACS URL: <span className="text-tx1 font-mono">{data.extra.acs_url}</span></div>
                        <div>Username: <span className="text-tx1">{data.extra.acs_user}</span></div>
                        <div>Password: <span className="text-tx1 font-mono">{data.extra._show_acs_pass === 'true' ? data.extra.acs_pass : '••••••••'}</span> <button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="text-tx3 hover:text-accent ml-1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button></div>
                        <div>VLAN: <span className="text-tx1 font-mono">{data.extra.tr069_vlan}</span> <span className="text-tx3">({data.extra.tr069_vlan_mode || 'tag'})</span></div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {data.template === 'huawei_full' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-4">
              <h4 className="text-sm font-semibold text-accent">Huawei Full Config</h4>
              <p className="text-xs text-tx3">{t('wiz.huaweiWifiNote')}</p>

              {/* Dynamic VLAN list */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="label-sm">{t('wiz.vlanListSp')}</label>
                  <button type="button" onClick={() => {
                    const cur = Array.isArray(data.extra.vlans) ? data.extra.vlans : [];
                    update('extra', { ...data.extra, vlans: [...cur, { vlan: '', label: '' }] });
                  }} className="px-2 py-1 text-xs rounded bg-accent/15 text-accent hover:bg-accent/25 transition-colors flex items-center gap-1">
                    <Plus size={12} /> {t('wiz.addVlan')}
                  </button>
                </div>
                <div className="space-y-2">
                  {(Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                    { vlan: data.extra.mgmt_vlan || '1010', label: 'Mgmt' },
                    { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                    { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                  ]).map((v, i) => (
                    <div key={i} className="flex gap-2 items-center">
                      <span className="text-[11px] text-tx3 w-6 flex-shrink-0">#{i + 1}</span>
                      {vlanList.length > 0 ? (
                        <select value={v.vlan || ''} onChange={e => {
                          const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                            { vlan: data.extra.mgmt_vlan || '1010', label: 'Mgmt' },
                            { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                            { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                          ];
                          cur[i] = { ...cur[i], vlan: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }} className="input-field flex-1">
                          <option value="">{t('wiz.selectVlan')}</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={v.vlan || ''} placeholder="VLAN ID"
                          onChange={e => {
                            const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                              { vlan: data.extra.mgmt_vlan || '1010', label: 'Mgmt' },
                              { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                              { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                            ];
                            cur[i] = { ...cur[i], vlan: e.target.value };
                            update('extra', { ...data.extra, vlans: cur });
                          }}
                          className="input-field flex-1" min={1} max={4094} />
                      )}
                      <input type="text" value={v.label || ''} placeholder={t('wiz.labelOpt')}
                        onChange={e => {
                          const cur = Array.isArray(data.extra.vlans) ? [...data.extra.vlans] : [
                            { vlan: data.extra.mgmt_vlan || '1010', label: 'Mgmt' },
                            { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                            { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                          ];
                          cur[i] = { ...cur[i], label: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }}
                        className="input-field flex-1" />
                      <button type="button" onClick={() => {
                        const cur = Array.isArray(data.extra.vlans) ? data.extra.vlans.filter((_, idx) => idx !== i) : [];
                        update('extra', { ...data.extra, vlans: cur });
                      }} className="p-1.5 rounded text-danger hover:bg-danger/10 flex-shrink-0">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
                <p className="text-[11px] text-tx3 mt-1">{t('wiz.vlanServicePortHint')}</p>
              </div>

              <Input label={t('wiz.vlanProfileName')} type="text" value={String(data.extra.vlan_profile || 'genieacs')} onChange={e => update('extra', { ...data.extra, vlan_profile: e.target.value })} />
              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_tr069 === 'true'} onChange={e => update('extra', { ...data.extra, enable_tr069: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableTr069Short')}</span>
                </label>
                {data.extra.enable_tr069 === 'true' && (
                  <div className="pl-6 space-y-3">
                    <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                      <option value="">{t('wiz.selectProfile')}</option>
                      {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                    </Select>
                    {data.extra.tr069_profile_id && (
                      <div className="grid grid-cols-2 gap-3 text-xs text-tx3">
                        <div>ACS URL: <span className="text-tx1 font-mono">{data.extra.acs_url}</span></div>
                        <div>Username: <span className="text-tx1">{data.extra.acs_user}</span></div>
                        <div>Password: <span className="text-tx1 font-mono">{data.extra._show_acs_pass === 'true' ? data.extra.acs_pass : '••••••••'}</span> <button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="text-tx3 hover:text-accent ml-1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button></div>
                        <div>VLAN: <span className="text-tx1 font-mono">{data.extra.tr069_vlan}</span> <span className="text-tx3">({data.extra.tr069_vlan_mode || 'tag'})</span></div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {data.template === 'fiberhome_veip' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-3">
              <h4 className="text-sm font-semibold text-accent">Fiberhome VEIP (HG6145D2)</h4>

              {/* WAN Mode */}
              <Select label={t('wiz.wanModeInternet')} value={data.extra.wan_mode || 'bridge'} onChange={e => update('extra', { ...data.extra, wan_mode: e.target.value })}>
                <option value="bridge">{t('wiz.wanBridge')}</option>
                <option value="pppoe">{t('wiz.wanPppoe')}</option>
                <option value="dhcp">{t('wiz.wanDhcp')}</option>
              </Select>

              {/* PPPoE fields */}
              {data.extra.wan_mode === 'pppoe' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pl-4 border-l-2 border-accent/20">
                  <Input label="PPPoE Username" type="text" value={String(data.extra.pppoe_user || '')} onChange={e => update('extra', { ...data.extra, pppoe_user: e.target.value })} placeholder="PPPoE Username" />
                  <Input label="PPPoE Password"
                    type={data.extra._show_pppoe_pass === 'true' ? 'text' : 'password'} value={String(data.extra.pppoe_pass || '')} onChange={e => update('extra', { ...data.extra, pppoe_pass: e.target.value })} placeholder="PPPoE Password"
                    suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_pppoe_pass: data.extra._show_pppoe_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_pppoe_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                </div>
              )}

              {/* VLAN Profile (required for PPPoE/DHCP wan-ip) */}
              {(data.extra.wan_mode === 'pppoe' || data.extra.wan_mode === 'dhcp') && (
                <div className="pl-4 border-l-2 border-accent/20">
                  <Select
                    label={<>WAN-IP VLAN Profile <span className="text-tx3">{t('wiz.fromOltConfig')}</span></>}
                    value={data.extra.vlan_profile || ''} onChange={e => update('extra', { ...data.extra, vlan_profile: e.target.value })}
                    helperText={wanIpProfiles.length === 0 ? 'No WAN-IP profiles found. Create one in OLT Config → WAN-IP tab.' : undefined}
                  >
                    <option value="">{t('wiz.selectProfileDash')}</option>
                    {wanIpProfiles.map(p => <option key={p.name} value={p.name}>{p.name}</option>)}
                  </Select>
                </div>
              )}

              {/* Dynamic VLAN list */}
              {(() => {
                const fhDefaultVlans = (e: Record<string, unknown>) => [
                  { vlan: String(e.tr069_vlan || '1010'), label: 'TR069' },
                  { vlan: String(e.internet_vlan || '30'), label: 'Internet' },
                  { vlan: String(e.voip_vlan || '151'), label: 'VoIP' },
                ];
                const fhVlans = Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0
                  ? data.extra.vlans as { vlan: string; label: string }[]
                  : fhDefaultVlans(data.extra);
                return (
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="label-sm">{t('wiz.vlanListSp')}</label>
                  <button type="button" onClick={() => {
                    update('extra', { ...data.extra, vlans: [...fhVlans, { vlan: '', label: '' }] });
                  }} className="px-2 py-1 text-xs rounded bg-accent/15 text-accent hover:bg-accent/25 transition-colors flex items-center gap-1">
                    <Plus size={12} /> {t('wiz.addVlan')}
                  </button>
                </div>
                <div className="space-y-2">
                  {fhVlans.map((v, i) => (
                    <div key={i} className="flex gap-2 items-center">
                      <span className="text-[11px] text-tx3 w-6 flex-shrink-0">#{i + 1}</span>
                      {vlanList.length > 0 ? (
                        <select value={v.vlan || ''} onChange={e => {
                          const cur = [...fhVlans];
                          cur[i] = { ...cur[i], vlan: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }} className="input-field flex-1">
                          <option value="">{t('wiz.selectVlan')}</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={v.vlan || ''} placeholder="VLAN ID"
                          onChange={e => {
                            const cur = [...fhVlans];
                            cur[i] = { ...cur[i], vlan: e.target.value };
                            update('extra', { ...data.extra, vlans: cur });
                          }}
                          className="input-field flex-1" min={1} max={4094} />
                      )}
                      <input type="text" value={v.label || ''} placeholder={t('wiz.labelOpt')}
                        onChange={e => {
                          const cur = [...fhVlans];
                          cur[i] = { ...cur[i], label: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }}
                        className="input-field flex-1" />
                      <button type="button" onClick={() => {
                        update('extra', { ...data.extra, vlans: fhVlans.filter((_, idx) => idx !== i) });
                      }} className="p-1.5 rounded text-danger hover:bg-danger/10 flex-shrink-0">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
                <p className="text-[11px] text-tx3 mt-1">{t('wiz.defaultServicesHint')}</p>
              </div>
                );
              })()}

              <div className="space-y-2">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_tr069 === 'true'} onChange={e => update('extra', { ...data.extra, enable_tr069: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableTr069')}</span>
                </label>
                {data.extra.enable_tr069 === 'true' && (
                  <div className="pl-6 space-y-3">
                    <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                      <option value="">{t('wiz.selectProfile')}</option>
                      {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                    </Select>
                    {data.extra.tr069_profile_id && (
                      <div className="grid grid-cols-2 gap-3 text-xs text-tx3">
                        <div>ACS URL: <span className="text-tx1 font-mono">{data.extra.acs_url}</span></div>
                        <div>Username: <span className="text-tx1">{data.extra.acs_user}</span></div>
                        <div>Password: <span className="text-tx1 font-mono">{data.extra._show_acs_pass === 'true' ? data.extra.acs_pass : '••••••••'}</span> <button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="text-tx3 hover:text-accent ml-1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button></div>
                        <div>VLAN: <span className="text-tx1 font-mono">{data.extra.tr069_vlan}</span> <span className="text-tx3">({data.extra.tr069_vlan_mode || 'tag'})</span></div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {data.template === 'nokia' && (
            <div className="p-3 md:p-4 rounded-lg bg-glass border border-accent/20 space-y-3">
              <h4 className="text-sm font-semibold text-accent">Nokia VEIP (G-010/G-240)</h4>
              <p className="text-xs text-tx3">{t('wiz.nokiaNote')}</p>

              {/* WAN Mode */}
              <Select label={t('wiz.wanModeInternet')} value={data.extra.wan_mode || 'bridge'} onChange={e => update('extra', { ...data.extra, wan_mode: e.target.value })}>
                <option value="bridge">{t('wiz.wanBridge')}</option>
                <option value="pppoe">{t('wiz.wanPppoe')}</option>
                <option value="dhcp">{t('wiz.wanDhcp')}</option>
              </Select>

              {/* PPPoE fields */}
              {data.extra.wan_mode === 'pppoe' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pl-4 border-l-2 border-accent/20">
                  <Input label="PPPoE Username" type="text" value={String(data.extra.pppoe_user || '')} onChange={e => update('extra', { ...data.extra, pppoe_user: e.target.value })} placeholder="PPPoE Username" />
                  <Input label="PPPoE Password"
                    type={data.extra._show_pppoe_pass === 'true' ? 'text' : 'password'} value={String(data.extra.pppoe_pass || '')} onChange={e => update('extra', { ...data.extra, pppoe_pass: e.target.value })} placeholder="PPPoE Password"
                    suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_pppoe_pass: data.extra._show_pppoe_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_pppoe_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                </div>
              )}

              {/* VLAN Profile (required for PPPoE/DHCP wan-ip) */}
              {(data.extra.wan_mode === 'pppoe' || data.extra.wan_mode === 'dhcp') && (
                <div className="pl-4 border-l-2 border-accent/20">
                  <Select
                    label={<>WAN-IP VLAN Profile <span className="text-tx3">{t('wiz.fromOltConfig')}</span></>}
                    value={data.extra.vlan_profile || ''} onChange={e => update('extra', { ...data.extra, vlan_profile: e.target.value })}
                    helperText={wanIpProfiles.length === 0 ? 'No WAN-IP profiles found. Create one in OLT Config → WAN-IP tab.' : undefined}
                  >
                    <option value="">{t('wiz.selectProfileDash')}</option>
                    {wanIpProfiles.map(p => <option key={p.name} value={p.name}>{p.name}</option>)}
                  </Select>
                </div>
              )}

              {/* Dynamic VLAN list (vlan + label = service name + cos) */}
              {(() => {
                const nokiaDefaultVlans = (e: Record<string, unknown>) => [
                  { vlan: String(e.tr069_vlan || '1010'), label: 'ACS', cos: '0' },
                  { vlan: String(e.internet_vlan || '30'), label: 'Internet', cos: '0' },
                  { vlan: String(e.voip_vlan || '151'), label: 'VoIP', cos: '0' },
                ];
                const nkVlans: Array<{ vlan: string; label: string; cos?: string; gemport?: string }> =
                  Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0
                    ? data.extra.vlans as unknown as Array<{ vlan: string; label: string; cos?: string; gemport?: string }>
                    : nokiaDefaultVlans(data.extra);
                return (
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="label-sm">{t('wiz.serviceVlans')}</label>
                  <button type="button" onClick={() => {
                    update('extra', { ...data.extra, vlans: [...nkVlans, { vlan: '', label: '', cos: '0' }] });
                  }} className="px-2 py-1 text-xs rounded bg-accent/15 text-accent hover:bg-accent/25 transition-colors flex items-center gap-1">
                    <Plus size={12} /> {t('wiz.addVlan')}
                  </button>
                </div>
                <div className="space-y-2">
                  {nkVlans.map((v, i) => (
                    <div key={i} className="flex gap-2 items-center">
                      <span className="text-[11px] text-tx3 w-6 flex-shrink-0">#{i + 1}</span>
                      {vlanList.length > 0 ? (
                        <select value={v.vlan || ''} onChange={e => {
                          const cur = [...nkVlans];
                          cur[i] = { ...cur[i], vlan: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }} className="input-field flex-1">
                          <option value="">{t('wiz.selectVlan')}</option>
                          {vlanList.map(v => <option key={v.vlan_id} value={v.vlan_id}>{v.vlan_id} — {v.name || '(unnamed)'}</option>)}
                        </select>
                      ) : (
                        <input type="number" value={v.vlan || ''} placeholder="VLAN ID"
                          onChange={e => {
                            const cur = [...nkVlans];
                            cur[i] = { ...cur[i], vlan: e.target.value };
                            update('extra', { ...data.extra, vlans: cur });
                          }}
                          className="input-field flex-1" min={1} max={4094} />
                      )}
                      <input type="text" value={v.label || ''} placeholder={t('wiz.nameOpt')}
                        onChange={e => {
                          const cur = [...nkVlans];
                          cur[i] = { ...cur[i], label: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }}
                        className="input-field flex-1" />
                      <input type="number" value={v.cos ?? '0'} placeholder="cos"
                        title={t('wiz.cosPriority')}
                        onChange={e => {
                          const cur = [...nkVlans];
                          cur[i] = { ...cur[i], cos: e.target.value };
                          update('extra', { ...data.extra, vlans: cur });
                        }}
                        className="input-field w-14 flex-shrink-0" min={0} max={7} />
                      <button type="button" onClick={() => {
                        update('extra', { ...data.extra, vlans: nkVlans.filter((_, idx) => idx !== i) });
                      }} className="p-1.5 rounded text-danger hover:bg-danger/10 flex-shrink-0">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
                <p className="text-[11px] text-tx3 mt-1">{t('wiz.acsLabelHint')}</p>
              </div>
                );
              })()}

              {/* TR069/ACS — Nokia ONTs are ACS-managed */}
              <div className="space-y-2">
                <Select label="TR069 Profile" value={data.extra.tr069_profile_id || ''} onChange={e => selectTr069Profile(e.target.value)}>
                  <option value="">{t('wiz.manualDefault')}</option>
                  {tr069Profiles.map(p => <option key={p.id} value={p.id}>{p.name} — {p.acs_url}</option>)}
                </Select>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  <Input label="ACS URL" type="text" value={String(data.extra.acs_url || '')} onChange={e => update('extra', { ...data.extra, acs_url: e.target.value })} placeholder="http://192.168.54.254:7547" />
                  <Input label="ACS Username" type="text" value={String(data.extra.acs_user || '')} onChange={e => update('extra', { ...data.extra, acs_user: e.target.value })} placeholder="acs" />
                  <Input label="ACS Password"
                    type={data.extra._show_acs_pass === 'true' ? 'text' : 'password'} value={String(data.extra.acs_pass || '')} onChange={e => update('extra', { ...data.extra, acs_pass: e.target.value })} placeholder="acs"
                    suffix={<button type="button" onClick={() => update('extra', { ...data.extra, _show_acs_pass: data.extra._show_acs_pass === 'true' ? '' : 'true' })} aria-label={t('a11y.togglePassword')} className="hover:text-tx1">{data.extra._show_acs_pass === 'true' ? <EyeOff size={14} /> : <Eye size={14} />}</button>} />
                </div>
                <Select label="TR069 VLAN Mode" value={data.extra.tr069_vlan_mode || 'tag'} onChange={e => update('extra', { ...data.extra, tr069_vlan_mode: e.target.value })}>
                  <option value="tag">Tag (tr069-mgmt tag pri 0 vlan)</option>
                  <option value="untag">Untag (tr069-mgmt untag)</option>
                </Select>
              </div>

              {/* Web management — Nokia security-mgmt <port> protocol web */}
              <div className="flex items-center gap-3">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={data.extra.enable_web !== ''} onChange={e => update('extra', { ...data.extra, enable_web: e.target.checked ? 'true' : '' })} />
                  <span className="text-sm font-medium">{t('wiz.enableWebGui')}</span>
                </label>
                {data.extra.enable_web !== '' && (
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] text-tx3">security-mgmt port:</span>
                    <input type="text" value={String(data.extra.security_web_port || '212')}
                      onChange={e => update('extra', { ...data.extra, security_web_port: e.target.value })}
                      className="input-field !h-8 !text-xs w-20" placeholder="212" />
                  </div>
                )}
              </div>

              {/* Per-port VLAN map (skip-by-default for Nokia) */}
              <PortMapEditor
                value={(data.extra.port_map as unknown as PortMapRow[]) || []}
                onChange={rows => update('extra', { ...data.extra, port_map: rows as unknown as string })}
                includeWifi={true}
                vlanList={vlanList}
              />
            </div>
          )}

          <hr className="border-brd" />

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 md:gap-4">
            {/* Name prefix */}
            <Input
              label={t('wiz.onuNameOpt')}
              type="text" value={data.namePrefix} onChange={e => update('namePrefix', e.target.value)}
              placeholder={t('wiz.onuNamePh')}
              helperText="Name will be saved exactly as input, without auto suffix." />

            {/* Description */}
            <Input
              label={t('wiz.descOpt')}
              type="text" value={data.description} onChange={e => update('description', e.target.value)}
              placeholder={t('wiz.descPh')} />
          </div>

          <Select
            label={<span className="flex items-center gap-1.5"><Wrench size={12} /> {t('wiz.fieldTech')}</span>}
            value={data.technicianId ?? ''} onChange={e => update('technicianId', e.target.value ? Number(e.target.value) : null)}
            helperText={technicians.length === 0 ? 'Belum ada user dengan role Technician. Tambahkan di User Management.' : undefined}
          >
            <option value="">{t('wiz.noTech')}</option>
            {technicians.map(t => (
              <option key={t.id} value={t.id}>{t.full_name}{t.phone ? ` (${t.phone})` : ''}</option>
            ))}
          </Select>
        </div>
      )}

      {/* Step 4: Review & Register */}
      {step === 4 && (
        <div className="surface-card p-4 md:p-6 space-y-4 md:space-y-5">
          <h2 className="text-base md:text-lg font-semibold flex items-center gap-2"><FileText size={18} /> {t('wiz.reviewRegister')}</h2>

          {/* General Settings */}
          <div>
            <h3 className="text-sm font-semibold mb-2 text-accent">{t('wiz.general')}</h3>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2 md:gap-3">
              <InfoBox label="OLT" value={olts.find(o => o.id === data.oltId)?.name || '-'} />
              <InfoBox label={t('wiz.onusToRegister')} value={String(data.selectedOnus.length)} />
              <InfoBox label="ONU Type" value={data.onuType} />
              <InfoBox label="Template" value={data.template === 'zte_full' ? 'ZTE Dual Band' : data.template === 'zte_multi' ? 'ZTE Multi-Service' : data.template === 'nokia' ? 'Nokia VEIP' : data.template === 'fiberhome_veip' ? 'Fiberhome VEIP' : data.template === 'huawei_full' ? 'Huawei Full' : data.template.replace('_', ' ')} />
              <InfoBox label="VLAN ID" value={String(data.vlan)} />
              <InfoBox label="TCONT Profile" value={data.tcontProfile || '-'} />
              <InfoBox label="Traffic Profile" value={data.trafficProfile || 'None'} />
              <InfoBox label="Auto-Configure" value={data.configure ? 'Yes' : 'No'} />
              <InfoBox label={t('wiz.onuName')} value={data.namePrefix || '-'} />
              <InfoBox label={t('wiz.description')} value={data.description || '-'} />
            </div>
          </div>

          {/* Template-specific config summary */}
          <div>
            <h3 className="text-sm font-semibold mb-2 text-accent">{t('wiz.configDetails')}</h3>
            <div className="rounded-lg border border-brd bg-glass p-3 md:p-4 space-y-2 text-xs md:text-sm">
              {data.template === 'bridge' && (
                <div className="text-tx3">{t('wiz.bridgeNote')}</div>
              )}

              {data.template === 'pppoe' && (
                <div className="space-y-1">
                  <ConfigRow label="PPPoE Username" value={String(data.extra.pppoe_user || '-')} />
                  <ConfigRow label="PPPoE Password" value={String(data.extra.pppoe_pass || '-')} />
                </div>
              )}

              {data.template === 'zte_single' && (
                <div className="space-y-1">
                  <ConfigRow label="VEIP Mode" value={data.extra.use_veip === 'true' ? 'Enabled (non-ZTE ONU)' : 'Disabled (ZTE ONU)'} />
                  <ConfigRow label="PPPoE" value={data.extra.enable_pppoe === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_pppoe === 'true' && (
                    <>
                      <ConfigRow label="PPPoE Username" value={String(data.extra.pppoe_user || '-')} />
                      <ConfigRow label="PPPoE Password" value={String(data.extra.pppoe_pass || '-')} />
                    </>
                  )}
                  {data.extra.ssid_name && <ConfigRow label="SSID 2.4GHz" value={String(data.extra.ssid_name)} />}
                  {data.extra.ssid_name && <ConfigRow label="SSID Auth" value={{wpa2:'WPA2-PSK',mixed:'WPA/WPA2 Mixed',wpa:'WPA-PSK',open:t('wiz.openAuth')}[data.extra.ssid_auth as string] || 'WPA2-PSK'} />}
                  {data.extra.ssid_name && data.extra.ssid_auth !== 'open' && data.extra.ssid_pass && <ConfigRow label="SSID Password" value={String(data.extra.ssid_pass)} />}
                  <ConfigRow label="Firewall" value={data.extra.enable_firewall === 'true' ? `Enabled (${data.extra.firewall_level || 'low'})` : t('wiz.disabled')} />
                  <ConfigRow label="TR069/ACS" value={data.extra.enable_tr069 === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_tr069 === 'true' && (
                    <>
                      <ConfigRow label="ACS URL" value={String(data.extra.acs_url || '-')} />
                      <ConfigRow label="ACS User" value={String(data.extra.acs_user || '-')} />
                      <ConfigRow label="TR069 VLAN Mode" value={data.extra.tr069_vlan_mode || 'untag'} />
                      {data.extra.tr069_vlan_mode === 'tag' && <ConfigRow label="TR069 VLAN" value={String(data.extra.tr069_vlan || '-')} />}
                    </>
                  )}
                </div>
              )}

              {data.template === 'zte_full' && (
                <div className="space-y-1">
                  <ConfigRow label="VEIP Mode" value={data.extra.use_veip === 'true' ? 'Enabled (non-ZTE ONU)' : 'Disabled (ZTE ONU)'} />
                  {(() => {
                    const vlans = Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                      { vlan: data.extra.primary_vlan || '30', label: 'Internet' },
                      { vlan: data.extra.secondary_vlan || '151', label: 'Voucher' },
                    ];
                    return vlans.map((v, i) => (
                      <ConfigRow key={i} label={`VLAN #${i + 1}${v.label ? ` (${v.label})` : ''}`} value={String(v.vlan || '-')} />
                    ));
                  })()}
                  <ConfigRow label="PPPoE" value={data.extra.enable_pppoe === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_pppoe === 'true' && (
                    <>
                      <ConfigRow label="PPPoE Username" value={String(data.extra.pppoe_user || '-')} />
                      <ConfigRow label="PPPoE Password" value={String(data.extra.pppoe_pass || '-')} />
                    </>
                  )}
                  {(() => {
                    const ssids = Array.isArray(data.extra.ssids) ? data.extra.ssids : [];
                    const namedSsids = ssids.filter((s: Record<string, unknown>) => s.name);
                    return namedSsids.map((s: Record<string, unknown>, i: number) => (
                      <div key={i}>
                        <ConfigRow label={`SSID ${i + 1} (${s.port || 'wifi_0/1'})`} value={`${String(s.name)}${s.enabled === false ? ' [OFF]' : ''}${s.hidden === true ? ' [Hidden]' : ''}`} />
                        {s.vlan ? <ConfigRow label={`SSID ${i + 1} VLAN`} value={String(s.vlan)} /> : null}
                      </div>
                    ));
                  })()}
                  {(() => {
                    const lanVlans = Array.isArray(data.extra.lan_vlans) ? data.extra.lan_vlans : [];
                    return [1, 2, 3, 4].map(lp => {
                      const v = lanVlans[lp - 1];
                      return v ? <ConfigRow key={lp} label={`ETH 0/${lp} VLAN`} value={String(v)} /> : null;
                    });
                  })()}
                  <ConfigRow label="Firewall" value={data.extra.enable_firewall === 'true' ? `Enabled (${data.extra.firewall_level || 'low'})` : t('wiz.disabled')} />
                  <ConfigRow label="TR069/ACS" value={data.extra.enable_tr069 === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_tr069 === 'true' && (
                    <>
                      <ConfigRow label="ACS URL" value={String(data.extra.acs_url || '-')} />
                      <ConfigRow label="ACS User" value={String(data.extra.acs_user || '-')} />
                      <ConfigRow label="TR069 VLAN Mode" value={data.extra.tr069_vlan_mode || 'untag'} />
                      {data.extra.tr069_vlan_mode === 'tag' && <ConfigRow label="TR069 VLAN" value={String(data.extra.tr069_vlan || '-')} />}
                    </>
                  )}
                </div>
              )}

              {data.template === 'zte_multi' && (
                <div className="space-y-1">
                  <ConfigRow label="VEIP Mode" value={data.extra.use_veip === 'true' ? 'Enabled (non-ZTE ONU)' : 'Disabled (ZTE ONU)'} />
                  {(() => {
                    const svcs = JSON.parse(data.extra.services || '[]');
                    if (svcs.length === 0) return <div className="text-tx3">{t('wiz.noServicesConfigured')}</div>;
                    return svcs.map((svc: Record<string, unknown>, idx: number) => (
                      <div key={idx} className="space-y-1 pl-2 border-l-2 border-brd">
                        <ConfigRow label={`Service ${idx + 1} Type`} value={String(svc.service_type || 'internet')} />
                        <ConfigRow label={`Service ${idx + 1} VLAN`} value={Array.isArray(svc.vlans) ? String(svc.vlans[0] || '-') : '-'} />
                        <ConfigRow label={`Service ${idx + 1} WAN Mode`} value={String(svc.wan_mode || 'webpage')} />
                        {svc.service_type === 'iptv' && <ConfigRow label={`Service ${idx + 1} MVLAN`} value={String(svc.mvlan || '-')} />}
                        {svc.wan_mode === 'nat' && <ConfigRow label={`Service ${idx + 1} PPPoE`} value={svc.username ? String(svc.username) : '-'} />}
                      </div>
                    ));
                  })()}
                  {(() => {
                    const ssids = Array.isArray(data.extra.ssids) ? data.extra.ssids : [];
                    const namedSsids = ssids.filter((s: Record<string, unknown>) => s.name);
                    return namedSsids.map((s: Record<string, unknown>, i: number) => (
                      <div key={i}>
                        <ConfigRow label={`SSID ${i + 1} (${s.port || 'wifi_0/1'})`} value={`${String(s.name)}${s.enabled === false ? ' [OFF]' : ''}${s.hidden === true ? ' [Hidden]' : ''}`} />
                        {s.vlan ? <ConfigRow label={`SSID ${i + 1} VLAN`} value={String(s.vlan)} /> : null}
                      </div>
                    ));
                  })()}
                  {(() => {
                    const lanVlans = Array.isArray(data.extra.lan_vlans) ? data.extra.lan_vlans : [];
                    return [1, 2, 3, 4].map(lp => {
                      const v = lanVlans[lp - 1];
                      return v ? <ConfigRow key={lp} label={`ETH 0/${lp} VLAN`} value={String(v)} /> : null;
                    });
                  })()}
                  <ConfigRow label="TR069/ACS" value={data.extra.enable_tr069 === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_tr069 === 'true' && (
                    <>
                      <ConfigRow label="ACS URL" value={String(data.extra.acs_url || '-')} />
                      <ConfigRow label="ACS User" value={String(data.extra.acs_user || '-')} />
                      <ConfigRow label="TR069 VLAN Mode" value={data.extra.tr069_vlan_mode || 'untag'} />
                      {data.extra.tr069_vlan_mode === 'tag' && <ConfigRow label="TR069 VLAN" value={String(data.extra.tr069_vlan || '-')} />}
                    </>
                  )}
                </div>
              )}

              {data.template === 'huawei_full' && (
                <div className="space-y-1">
                  {(() => {
                    const vlans = Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                      { vlan: data.extra.mgmt_vlan || '1010', label: 'Mgmt' },
                      { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                      { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                    ];
                    return vlans.map((v, i) => (
                      <ConfigRow key={i} label={`VLAN #${i + 1}${v.label ? ` (${v.label})` : ''}`} value={String(v.vlan || '-')} />
                    ));
                  })()}
                  <ConfigRow label="VLAN Profile" value={String(data.extra.vlan_profile || 'genieacs')} />
                  <ConfigRow label="TR069/ACS" value={data.extra.enable_tr069 === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_tr069 === 'true' && (
                    <>
                      <ConfigRow label="ACS URL" value={String(data.extra.acs_url || '-')} />
                      <ConfigRow label="ACS User" value={String(data.extra.acs_user || '-')} />
                      <ConfigRow label="ACS Password" value={data.extra.acs_pass ? '••••••••' : '-'} />
                    </>
                  )}
                </div>
              )}

              {data.template === 'fiberhome_veip' && (
                <div className="space-y-1">
                  {(() => {
                    const vlans = Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                      { vlan: data.extra.tr069_vlan || '1010', label: 'TR069' },
                      { vlan: data.extra.internet_vlan || '30', label: 'Internet' },
                      { vlan: data.extra.voip_vlan || '151', label: 'VoIP' },
                    ];
                    return vlans.map((v, i) => (
                      <ConfigRow key={i} label={`VLAN #${i + 1}${v.label ? ` (${v.label})` : ''}`} value={String(v.vlan || '-')} />
                    ));
                  })()}
                  <ConfigRow label="TR069/ACS" value={data.extra.enable_tr069 === 'true' ? t('wiz.enabled') : t('wiz.disabled')} />
                  {data.extra.enable_tr069 === 'true' && (
                    <>
                      <ConfigRow label="ACS URL" value={String(data.extra.acs_url || '-')} />
                      <ConfigRow label="ACS User" value={String(data.extra.acs_user || '-')} />
                      <ConfigRow label="TR069 VLAN Mode" value={data.extra.tr069_vlan_mode || 'untag'} />
                      {data.extra.tr069_vlan_mode === 'tag' && <ConfigRow label="TR069 VLAN" value={String(data.extra.tr069_vlan || '-')} />}
                    </>
                  )}
                </div>
              )}

              {data.template === 'nokia' && (
                <div className="space-y-1">
                  {(() => {
                    const vlans = Array.isArray(data.extra.vlans) && data.extra.vlans.length > 0 ? data.extra.vlans : [
                      { vlan: data.extra.tr069_vlan || '100', label: 'ACS', cos: '0' },
                      { vlan: data.extra.internet_vlan || '30', label: 'Internet', cos: '0' },
                      { vlan: data.extra.voip_vlan || '151', label: 'VoIP', cos: '0' },
                    ];
                    return vlans.map((v, i) => (
                      <ConfigRow key={i} label={`Service #${i + 1}${v.label ? ` (${v.label})` : ''}`} value={`VLAN ${String(v.vlan || '-')} · gemport ${v.gemport || '1'} · cos ${v.cos || '0'}`} />
                    ));
                  })()}
                  <ConfigRow label="WAN Mode" value={String(data.extra.wan_mode || 'bridge')} />
                  <ConfigRow label="ACS URL" value={String(data.extra.acs_url || 'http://192.168.54.254:7547')} />
                  <ConfigRow label="ACS User" value={String(data.extra.acs_user || 'acs')} />
                  <ConfigRow label="Web GUI" value={data.extra.enable_web !== '' ? `Enabled (security-mgmt ${data.extra.security_web_port || '212'})` : t('wiz.disabled')} />
                  {(() => {
                    const pm = Array.isArray(data.extra.port_map) ? data.extra.port_map as unknown as PortMapRow[] : [];
                    return pm.map((p, i) => (
                      <ConfigRow key={`pm${i}`} label={`Port ${p.port}`} value={`${p.mode}${(p.mode === 'tag' || p.mode === 'hybrid') && p.vlan ? ` vlan ${p.vlan}` : ''}`} />
                    ));
                  })()}
                </div>
              )}
            </div>
          </div>

          {/* Register Script Preview */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-sm font-semibold text-accent">{t('wiz.scriptPreview')}</h3>
              <Button
                variant="secondary"
                onClick={() => {
                  const script = generateRegisterScript(data);
                  navigator.clipboard.writeText(script).then(() => toast.success(t('wiz.scriptCopied'))).catch(() => toast.error(t('wiz.copyFailed')));
                }}
                icon={<Copy size={14} />}
                className="text-xs"
              >
                {t('wiz.copyScript')}
              </Button>
            </div>
            <pre className="code-block text-[11px] md:text-xs overflow-x-auto max-h-72 overflow-y-auto whitespace-pre">
{generateRegisterScript(data)}
            </pre>
            <p className="text-xs text-tx3 mt-1">Script preview untuk ONU pertama ({data.selectedOnus[0]?.sn || '-'}). ONU lainnya akan menggunakan format yang sama dengan SN & port berbeda.</p>
          </div>

          <div>
            <h3 className="text-sm font-semibold mb-2">{t('wiz.onusToRegister')}</h3>
            <div className="space-y-1 max-h-48 overflow-y-auto">
              {data.selectedOnus.map((onu, i) => (
                <div key={i} className="flex items-center gap-2 md:gap-3 p-2 rounded-lg bg-glass text-xs md:text-sm">
                  <span className="text-tx3 w-5 md:w-6 flex-shrink-0">{i + 1}.</span>
                  <span className="font-mono truncate">{onu.sn}</span>
                  <span className="text-tx3 text-[11px] md:text-xs flex-shrink-0">{onu.pon_port}</span>
                  <span className="ml-auto flex items-center gap-2 flex-shrink-0">
                    {data.namePrefix && <span className="text-accent text-[11px] md:text-xs">{data.namePrefix}</span>}
                    {odpPorts.length > 0 && (
                      <OdpPortPicker
                      compact
                      tree={treeArr}
                      value={odpAssignments[onu.sn] ?? null}
                      takenIds={Object.values(odpAssignments).filter((v): v is number => typeof v === 'number')}
                      onChange={id => setOdpAssignments(prev => ({ ...prev, [onu.sn]: id }))}
                    />
                    )}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {registering && (
            <div className="p-4 rounded-lg bg-accent/10 border border-accent/20">
              <div className="flex items-center gap-3">
                <Loader2 size={20} className="text-accent animate-spin" />
                <div>
                  <div className="text-sm font-medium">{t('wiz.registering')}</div>
                  <div className="text-xs text-tx3">{t('wiz.pleaseWait')}</div>
                </div>
              </div>
            </div>
          )}

          <StickyActionBar>
            <Button variant="secondary" onClick={() => setStep(3)} disabled={registering}>{t('common.back')}</Button>
            <Button onClick={registerOnus} disabled={registering || !data.tcontProfile} loading={registering} icon={<Zap size={14} />}>
              {registering ? t('wiz.registering') : t('wiz.registerN', { n: data.selectedOnus.length })}
            </Button>
          </StickyActionBar>
        </div>
      )}

      {/* Step 5: Results */}
      {step === 5 && (
        <div className="surface-card p-4 md:p-6 space-y-4 md:space-y-5">
          <h2 className="text-base md:text-lg font-semibold flex items-center gap-2">
            <Check size={18} className="text-success" /> {t('wiz.results')}
          </h2>

          <div className="grid grid-cols-3 gap-2 md:gap-4">
            <div className="p-3 md:p-4 rounded-xl bg-success/10 border border-success/20 text-center">
              <div className="text-xl md:text-2xl font-bold text-success">{results.filter(r => r.success).length}</div>
              <div className="text-[11px] md:text-xs text-tx3">{t('wiz.successful')}</div>
            </div>
            <div className="p-3 md:p-4 rounded-xl bg-danger/10 border border-danger/20 text-center">
              <div className="text-xl md:text-2xl font-bold text-danger">{results.filter(r => !r.success).length}</div>
              <div className="text-[11px] md:text-xs text-tx3">{t('wiz.failed')}</div>
            </div>
            <div className="p-3 md:p-4 rounded-xl bg-glass border border-brd text-center">
              <div className="text-xl md:text-2xl font-bold">{results.length}</div>
              <div className="text-[11px] md:text-xs text-tx3">Total</div>
            </div>
          </div>

          <div className="space-y-2 max-h-64 overflow-y-auto">
            {results.map((r, i) => (
              <div key={i} className={cn('flex items-center gap-2 md:gap-3 p-2.5 md:p-3 rounded-lg border text-xs md:text-sm',
                r.success ? 'bg-success/5 border-success/20' : 'bg-danger/5 border-danger/20')}>
                {r.success ? <Check size={16} className="text-success flex-shrink-0" /> : <span className="text-danger flex-shrink-0">!</span>}
                <span className="font-mono flex-shrink-0">{r.sn}</span>
                <span className="text-tx3 text-[11px] md:text-xs flex-1 truncate">{r.message}</span>
              </div>
            ))}
          </div>

          <div className="flex justify-end gap-2 md:gap-3">
            <Button variant="secondary" onClick={() => { setStep(1); setResults([]); setData(prev => ({ ...prev, selectedOnus: [] })); }}>
              {t('wiz.registerMore')}
            </Button>
            <Button onClick={() => navigate('/dashboard/onus')}>{t('wiz.viewAllOnus')}</Button>
          </div>
        </div>
      )}

      {/* Navigation */}
      {step >= 1 && step <= 3 && (
        <StickyActionBar>
          {step > 1 && <Button variant="secondary" onClick={() => setStep(step - 1)}>{t('common.back')}</Button>}
          <Button onClick={() => setStep(step + 1)} disabled={!canNext()}>
            {t('wiz.next')} <ArrowRight size={14} />
          </Button>
        </StickyActionBar>
      )}
    </div>
  );
}

function InfoBox({ label, value }: { label: string; value: string }) {
  return (
    <div className="p-2 md:p-3 rounded-lg bg-glass">
      <div className="text-[11px] md:text-xs text-tx3 mb-0.5 truncate">{label}</div>
      <div className="text-xs md:text-sm font-medium truncate">{value}</div>
    </div>
  );
}

function ConfigRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-2 md:gap-4 py-1 border-b border-brd/50 last:border-0">
      <span className="text-tx3 text-xs flex-shrink-0">{label}</span>
      <span className="text-xs md:text-sm font-medium text-right truncate">{value}</span>
    </div>
  );
}
