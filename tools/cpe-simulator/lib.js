// Simulator CPE TR-069 (Phase 5a) — logika murni, tanpa jaringan, supaya bisa diuji.
// HANYA untuk pengembangan/uji. Nilai vendor (path ekstensi, satuan RX) adalah TIRUAN dan
// tidak boleh dipakai sebagai bukti kecocokan modem fisik.
import { createHash } from 'node:crypto';
import { XMLParser } from 'fast-xml-parser';

export const parser = new XMLParser({
  removeNSPrefix: true,
  ignoreAttributes: false,
  attributeNamePrefix: '@_',
  textNodeName: '#text',
  parseTagValue: false,
  parseAttributeValue: false,
  trimValues: true,
  isArray: (n) => ['string', 'ParameterValueStruct', 'SetParameterAttributesStruct'].includes(n),
});

export function txt(x) {
  if (x === undefined || x === null) return '';
  if (typeof x === 'object') return String(x['#text'] ?? '');
  return String(x);
}

export function escapeXml(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&apos;');
}

// PRNG deterministik (mulberry32) — seed sama = armada sama.
export function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const hex2 = (n) => (n & 255).toString(16).padStart(2, '0').toUpperCase();

/** MAC unik untuk idx 0..16 juta: awalan 02 = locally administered (tidak bentrok vendor nyata). */
export function macFor(idx, salt = 0) {
  return ['02', '53', hex2(salt), hex2(idx >> 16), hex2(idx >> 8), hex2(idx)].join(':');
}

/** IP WAN unik di 100.64.0.0/10 (CGNAT) untuk idx 0..4 juta; tak pernah .0/.255. */
export function wanIpFor(idx) {
  const n = idx + 1; // host 1..
  const per = 254;
  const block = Math.floor(n / per);
  const host = (n % per) + 1;
  const b2 = 64 + Math.floor(block / 256);
  if (b2 > 127) throw new Error('idx terlalu besar untuk 100.64.0.0/10');
  return `100.${b2}.${block % 256}.${host}`;
}

// Format optik meniru modem nyata (survei GenieACS produksi, docs/acs/GENIEACS_PARAMETER_SURVEY.md):
//  - Huawei/ZTE GPON/FiberHome: RX/TX teks dBm, suhu °C di `TransceiverTemperature` (bukan `Temperature`).
//  - ZTE EPON (F609): node ekstensi CMCC, RX/TX bilangan bulat 0,1 µW (`uw_x10`), suhu 1/256 °C (`temp: 'celsius_x256'`).
export const VENDORS = [
  { key: 'huawei', oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'EG8145V5', model: 'EchoLife EG8145V5', prefix: 'HWTC', tr181: false, dualBand: true, ext: 'X_GponInterafceConfig', rx: 'dbm', wlan5: 5 },
  { key: 'huawei', oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'HG8245H5', model: 'EchoLife HG8245H5', prefix: 'HWTC', tr181: false, dualBand: false, ext: 'X_GponInterafceConfig', rx: 'dbm', wlan5: 5 },
  { key: 'zte', oui: 'F46D04', manufacturer: 'ZTE Corporation', productClass: 'F670L', model: 'ZXHN F670L', prefix: 'ZTEG', tr181: false, dualBand: true, ext: 'X_ZTE-COM_WANPONInterfaceConfig', rx: 'dbm', wlan5: 5 },
  { key: 'zte', oui: 'F46D04', manufacturer: 'ZTE Corporation', productClass: 'F609', model: 'ZXHN F609 V3.0', prefix: 'ZTEG', tr181: false, dualBand: false, ext: 'X_CMCC_EponInterfaceConfig', rx: 'uw_x10', temp: 'celsius_x256', wlan5: 5 },
  { key: 'fiberhome', oui: '000E5E', manufacturer: 'FiberHome Telecommunication Technologies', productClass: 'HG6243C', model: 'AN5506-04-FA', prefix: 'FHTT', tr181: false, dualBand: true, ext: 'X_FH_GponInterfaceConfig', rx: 'dbm', wlan5: 2 },
  { key: 'nokia', oui: '346987', manufacturer: 'Nokia', productClass: 'G-240W-F', model: 'Nokia G-240W-F', prefix: 'ALCL', tr181: true, dualBand: true },
];

/** Parameter yang boleh ditulis lewat SPV (selain itu 9008). */
const WRITABLE = [
  /\.ManagementServer\.PeriodicInform(Enable|Interval)$/,
  /\.WLANConfiguration\.\d+\.(SSID|Enable)$/,
  /\.WLANConfiguration\.\d+\.PreSharedKey\.\d+\.(PreSharedKey|KeyPassphrase)$/,
  /\.WLANConfiguration\.\d+\.KeyPassphrase$/,
  /\.WANPPPConnection\.\d+\.(Username|Password|Enable)$/,
  /^Device\.WiFi\.SSID\.\d+\.(SSID|Enable)$/,
  /^Device\.WiFi\.AccessPoint\.\d+\.Security\.KeyPassphrase$/,
  /^Device\.PPP\.Interface\.\d+\.(Username|Password|Enable)$/,
];
export const isWritable = (name) => WRITABLE.some((r) => r.test(name));
const SECRET = /(Password|Passphrase|PreSharedKey)$/;

/** Daya optik tiruan (dBm) → nilai mentah sesuai satuan tiruan vendor. */
function rxRaw(kind, dbm) {
  if (kind === 'uw_x10') return String(Math.round(10 ** (dbm / 10) * 10000)); // 0,1 µW
  if (kind === 'dbm_x1000') return String(Math.round(dbm * 1000)); // TR-181 (spesifikasi)
  return dbm.toFixed(2);
}

/** Parameter bawaan pabrik untuk satu CPE (dipakai saat buat & saat FactoryReset). */
export function defaults(idx, seed, opts = {}) {
  const r = rng(seed * 7919 + idx);
  const tpl = VENDORS[idx % VENDORS.length];
  const serial = `${tpl.prefix}${(Math.floor(r() * 0xffffffff) >>> 0).toString(16).toUpperCase().padStart(8, '0')}`;
  const interval = opts.interval ?? 300;
  const crUrl = `http://${opts.crHost ?? '127.0.0.1'}:${opts.crPort ?? 7548}/${serial}`;
  const mac = macFor(idx);
  const wanIp = wanIpFor(idx);
  const rx = -(14 + r() * 13); // −14..−27 dBm
  const tx = 1.5 + r() * 2;
  const temp = 38 + r() * 12;
  const clients = 1 + Math.floor(r() * 9);
  const p = {};
  const set = (name, value, type = 'string') => { p[name] = { value: String(value), type }; };
  const root = tpl.tr181 ? 'Device' : 'InternetGatewayDevice';
  set(`${root}.DeviceInfo.Manufacturer`, tpl.manufacturer);
  set(`${root}.DeviceInfo.ManufacturerOUI`, tpl.oui);
  set(`${root}.DeviceInfo.ProductClass`, tpl.productClass);
  set(`${root}.DeviceInfo.ModelName`, tpl.model);
  set(`${root}.DeviceInfo.SerialNumber`, serial);
  set(`${root}.DeviceInfo.SoftwareVersion`, tpl.tr181 ? '3FE49312AOCK18' : 'V5R019C10S125');
  set(`${root}.DeviceInfo.HardwareVersion`, tpl.tr181 ? '3FE49012AA' : '19A2.A');
  set(`${root}.DeviceInfo.ProvisioningCode`, '');
  set(`${root}.DeviceInfo.UpTime`, '0', 'unsignedInt');
  set(`${root}.ManagementServer.ConnectionRequestURL`, crUrl);
  set(`${root}.ManagementServer.ParameterKey`, '');
  set(`${root}.ManagementServer.PeriodicInformEnable`, 'true', 'boolean');
  set(`${root}.ManagementServer.PeriodicInformInterval`, interval, 'unsignedInt');
  const ssid = `SIM-${serial.slice(-4)}`;
  const psk = `sim-${serial.slice(-6).toLowerCase()}`;
  if (tpl.tr181) {
    set('Device.RootDataModelVersion', '2.11');
    set('Device.Optical.Interface.1.OpticalSignalLevel', rxRaw('dbm_x1000', rx), 'int');
    set('Device.Optical.Interface.1.TransmitOpticalLevel', rxRaw('dbm_x1000', tx), 'int');
    set('Device.PPP.Interface.1.Enable', 'true', 'boolean');
    set('Device.PPP.Interface.1.Username', `sim-${idx + 1}@isp.test`);
    set('Device.PPP.Interface.1.Password', psk);
    set('Device.PPP.Interface.1.ConnectionStatus', 'Connected');
    set('Device.PPP.Interface.1.IPCP.LocalIPAddress', wanIp);
    set('Device.IP.Interface.1.Enable', 'true', 'boolean');
    set('Device.IP.Interface.1.LowerLayers', 'Device.PPP.Interface.1');
    set('Device.IP.Interface.1.IPv4Address.1.IPAddress', wanIp);
    set('Device.Ethernet.Interface.1.MACAddress', mac);
    const bands = tpl.dualBand ? ['2.4GHz', '5GHz'] : ['2.4GHz'];
    bands.forEach((band, i) => {
      const n = i + 1;
      set(`Device.WiFi.Radio.${n}.OperatingFrequencyBand`, band);
      set(`Device.WiFi.SSID.${n}.Enable`, 'true', 'boolean');
      set(`Device.WiFi.SSID.${n}.SSID`, n === 1 ? ssid : `${ssid}-5G`);
      set(`Device.WiFi.SSID.${n}.LowerLayers`, `Device.WiFi.Radio.${n}`);
      set(`Device.WiFi.AccessPoint.${n}.Security.KeyPassphrase`, psk);
      set(`Device.WiFi.AccessPoint.${n}.AssociatedDeviceNumberOfEntries`, n === 1 ? Math.ceil(clients / 2) : Math.floor(clients / 2), 'unsignedInt');
    });
    set('Device.Hosts.HostNumberOfEntries', clients, 'unsignedInt');
  } else {
    const ext = `InternetGatewayDevice.WANDevice.1.${tpl.ext}`;
    const rawType = tpl.rx === 'uw_x10' ? 'int' : 'string'; // EPON CMCC mengirim bilangan bulat mentah
    set(`${ext}.RXPower`, rxRaw(tpl.rx, rx), rawType);
    set(`${ext}.TXPower`, rxRaw(tpl.rx === 'uw_x10' ? 'uw_x10' : 'dbm', tx), rawType);
    set(`${ext}.TransceiverTemperature`, tpl.temp === 'celsius_x256' ? Math.round(temp * 256) : temp.toFixed(1), rawType);
    const ppp = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1';
    set(`${ppp}.Enable`, '1', 'boolean');
    set(`${ppp}.Username`, `sim-${idx + 1}@isp.test`);
    set(`${ppp}.Password`, psk);
    set(`${ppp}.ConnectionStatus`, 'Connected');
    set(`${ppp}.ExternalIPAddress`, wanIp);
    set(`${ppp}.MACAddress`, mac);
    const bands = tpl.dualBand ? [1, tpl.wlan5] : [1];
    for (const n of bands) {
      const w = `InternetGatewayDevice.LANDevice.1.WLANConfiguration.${n}`;
      set(`${w}.Enable`, '1', 'boolean');
      set(`${w}.SSID`, n === 1 ? ssid : `${ssid}-5G`);
      set(`${w}.TotalAssociations`, n === 1 ? Math.ceil(clients / 2) : Math.floor(clients / 2), 'unsignedInt');
      set(`${w}.PreSharedKey.1.KeyPassphrase`, psk);
    }
    set('InternetGatewayDevice.LANDevice.1.Hosts.HostNumberOfEntries', clients, 'unsignedInt');
  }
  // Beban realistis: modem nyata melapor ratusan–ribuan parameter (HG6045F3 ±850–2700).
  const filler = Number(opts.extraParams) || 0;
  for (let i = 1; i <= filler; i++) {
    set(`${root}.${tpl.tr181 ? 'X_SIM' : 'LANDevice.1.X_SIM'}.Filler.${i}.Value`, `v${i}-${serial.slice(-4)}-abcdefghij`);
  }
  return { serial, tpl, params: p };
}

export function makeCpe(idx, seed = 1, opts = {}) {
  const d = defaults(idx, seed, opts);
  return {
    idx, seed, opts, serial: d.serial, oui: d.tpl.oui, manufacturer: d.tpl.manufacturer,
    productClass: d.tpl.productClass, tr181: d.tpl.tr181, root: d.tpl.tr181 ? 'Device' : 'InternetGatewayDevice',
    params: d.params, bootAt: Date.now(), pending: [], busy: false,
  };
}

export function snapshot(cpe) {
  return { serial: cpe.serial, params: cpe.params, pending: cpe.pending, bootAt: cpe.bootAt };
}

export function restore(cpe, snap) {
  if (snap && snap.serial === cpe.serial && snap.params) {
    cpe.params = snap.params;
    cpe.pending = Array.isArray(snap.pending) ? snap.pending : [];
    cpe.bootAt = Number(snap.bootAt) || cpe.bootAt;
  }
  return cpe;
}

/** Nilai dinamis diperbarui sebelum dikirim: uptime dan sedikit drift optik. */
export function refreshDynamic(cpe, now = Date.now()) {
  const up = `${cpe.root}.DeviceInfo.UpTime`;
  cpe.params[up].value = String(Math.max(0, Math.floor((now - cpe.bootAt) / 1000)));
}

const ENV_OPEN = '<?xml version="1.0" encoding="UTF-8"?><soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:soap-enc="http://schemas.xmlsoap.org/soap/encoding/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:cwmp="urn:dslforum-org:cwmp-1-0">';

export function wrapSoap(id, bodyXml) {
  return `${ENV_OPEN}<soap-env:Header><cwmp:ID soap-env:mustUnderstand="1">${escapeXml(id)}</cwmp:ID></soap-env:Header><soap-env:Body>${bodyXml}</soap-env:Body></soap-env:Envelope>`;
}

const pvs = (cpe, names) => names.map((n) => {
  const p = cpe.params[n];
  return `<ParameterValueStruct><Name>${escapeXml(n)}</Name><Value xsi:type="xsd:${escapeXml(p.type)}">${escapeXml(p.value)}</Value></ParameterValueStruct>`;
}).join('');

/** Parameter wajib di Inform (TR-069 Amd.5 §A.3.3.1 / forced inform). */
export function informNames(cpe) {
  const r = cpe.root;
  const names = [
    r === 'Device' ? 'Device.RootDataModelVersion' : null,
    `${r}.DeviceInfo.HardwareVersion`, `${r}.DeviceInfo.SoftwareVersion`, `${r}.DeviceInfo.ProvisioningCode`,
    `${r}.ManagementServer.ConnectionRequestURL`, `${r}.ManagementServer.ParameterKey`,
    `${r}.ManagementServer.PeriodicInformInterval`,
    r === 'Device' ? 'Device.PPP.Interface.1.IPCP.LocalIPAddress'
      : 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.ExternalIPAddress',
  ];
  return names.filter((n) => n && cpe.params[n]);
}

export function buildInform(cpe, events, retry = 0) {
  refreshDynamic(cpe);
  const names = informNames(cpe);
  const ev = events.map(([code, key = '']) => `<EventStruct><EventCode>${escapeXml(code)}</EventCode><CommandKey>${escapeXml(key)}</CommandKey></EventStruct>`).join('');
  return wrapSoap(`inf-${Date.now()}`,
    `<cwmp:Inform><DeviceId><Manufacturer>${escapeXml(cpe.manufacturer)}</Manufacturer><OUI>${cpe.oui}</OUI>` +
    `<ProductClass>${escapeXml(cpe.productClass)}</ProductClass><SerialNumber>${cpe.serial}</SerialNumber></DeviceId>` +
    `<Event soap-enc:arrayType="cwmp:EventStruct[${events.length}]">${ev}</Event><MaxEnvelopes>1</MaxEnvelopes>` +
    `<CurrentTime>${new Date().toISOString()}</CurrentTime><RetryCount>${retry}</RetryCount>` +
    `<ParameterList soap-enc:arrayType="cwmp:ParameterValueStruct[${names.length}]">${pvs(cpe, names)}</ParameterList></cwmp:Inform>`);
}

export function buildTransferComplete(t) {
  const fault = t.fault ? `<FaultStruct><FaultCode>${t.fault[0]}</FaultCode><FaultString>${escapeXml(t.fault[1])}</FaultString></FaultStruct>`
    : '<FaultStruct><FaultCode>0</FaultCode><FaultString></FaultString></FaultStruct>';
  return wrapSoap(`tc-${Date.now()}`, `<cwmp:TransferComplete><CommandKey>${escapeXml(t.commandKey)}</CommandKey>${fault}` +
    `<StartTime>${t.start}</StartTime><CompleteTime>${t.complete}</CompleteTime></cwmp:TransferComplete>`);
}

const FAULT_TEXT = {
  9000: 'Method not supported', 9002: 'Internal error', 9003: 'Invalid arguments',
  9005: 'Invalid parameter name', 9006: 'Invalid parameter type', 9007: 'Invalid parameter value',
  9008: 'Attempt to set a non-writable parameter',
};

export function fault(id, code, spvFaults = []) {
  const detail = spvFaults.map(([n, c]) => `<SetParameterValuesFault><ParameterName>${escapeXml(n)}</ParameterName><FaultCode>${c}</FaultCode><FaultString>${FAULT_TEXT[c]}</FaultString></SetParameterValuesFault>`).join('');
  return wrapSoap(id, `<soap-env:Fault><faultcode>Client</faultcode><faultstring>CWMP fault</faultstring><detail><cwmp:Fault><FaultCode>${code}</FaultCode><FaultString>${FAULT_TEXT[code]}</FaultString>${detail}</cwmp:Fault></detail></soap-env:Fault>`);
}

function typeOk(type, value) {
  switch (type) {
    case 'unsignedInt': return /^\d+$/.test(value) && Number(value) <= 4294967295;
    case 'int': return /^-?\d+$/.test(value);
    case 'boolean': return /^(0|1|true|false)$/i.test(value);
    default: return true;
  }
}

function valueOk(name, value) {
  if (/\.SSID$/.test(name)) return value.length >= 1 && value.length <= 32;
  if (/(KeyPassphrase|PreSharedKey)$/.test(name)) return value.length >= 8 && value.length <= 63;
  if (/PeriodicInformInterval$/.test(name)) return Number(value) >= 1;
  return true;
}

/** Nama objek/parameter di bawah path (untuk GPN). */
function namesUnder(cpe, path, nextLevel) {
  const all = Object.keys(cpe.params);
  if (path && !path.endsWith('.')) return all.includes(path) ? [[path, isWritable(path)]] : null;
  const under = all.filter((n) => n.startsWith(path));
  if (path && under.length === 0) return null;
  const out = new Map();
  for (const n of under) {
    if (!nextLevel) {
      out.set(n, isWritable(n));
      // Objek perantara juga dilaporkan (dengan titik di akhir).
      const segs = n.slice(path.length).split('.');
      for (let i = 1; i < segs.length; i++) out.set(path + segs.slice(0, i).join('.') + '.', false);
    } else {
      const rest = n.slice(path.length);
      const dot = rest.indexOf('.');
      out.set(dot < 0 ? n : path + rest.slice(0, dot + 1), dot < 0 ? isWritable(n) : false);
    }
  }
  return [...out.entries()].sort((a, b) => a[0].localeCompare(b[0]));
}

const RPC_METHODS = ['GetRPCMethods', 'GetParameterNames', 'GetParameterValues', 'SetParameterValues',
  'GetParameterAttributes', 'SetParameterAttributes', 'AddObject', 'DeleteObject', 'Reboot', 'FactoryReset',
  'Download', 'ScheduleInform'];

/**
 * Tangani satu permintaan RPC dari ACS. Hasil: { xml, after? } — `after` = tindakan setelah
 * sesi selesai (reboot, factory reset, transfer, schedule).
 */
export function handleRpc(cpe, body, id) {
  const name = Object.keys(body).find((k) => k !== '#text' && !k.startsWith('@_')) || '';
  const req = body[name] || {};
  switch (name) {
    case 'GetRPCMethods':
      return { xml: wrapSoap(id, `<cwmp:GetRPCMethodsResponse><MethodList soap-enc:arrayType="xsd:string[${RPC_METHODS.length}]">${RPC_METHODS.map((m) => `<string>${m}</string>`).join('')}</MethodList></cwmp:GetRPCMethodsResponse>`) };
    case 'GetParameterValues': {
      refreshDynamic(cpe);
      const names = (req.ParameterNames?.string || []).map(txt);
      const out = [];
      for (const n of names) {
        if (n === '' || n.endsWith('.')) {
          const m = Object.keys(cpe.params).filter((k) => k.startsWith(n));
          if (!m.length) return { xml: fault(id, 9005) };
          out.push(...m);
        } else if (cpe.params[n]) out.push(n);
        else return { xml: fault(id, 9005) };
      }
      const uniq = [...new Set(out)];
      return { xml: wrapSoap(id, `<cwmp:GetParameterValuesResponse><ParameterList soap-enc:arrayType="cwmp:ParameterValueStruct[${uniq.length}]">${pvs(cpe, uniq)}</ParameterList></cwmp:GetParameterValuesResponse>`) };
    }
    case 'SetParameterValues': {
      const list = (req.ParameterList?.ParameterValueStruct || []).map((s) => [txt(s.Name), txt(s.Value)]);
      const faults = [];
      for (const [n, v] of list) {
        const p = cpe.params[n];
        if (!p) faults.push([n, 9005]);
        else if (!isWritable(n)) faults.push([n, 9008]);
        else if (!typeOk(p.type, v)) faults.push([n, 9006]);
        else if (!valueOk(n, v)) faults.push([n, 9007]);
      }
      if (!list.length) return { xml: fault(id, 9003) };
      // Atomik: satu gagal = tidak ada yang diubah.
      if (faults.length) return { xml: fault(id, 9003, faults) };
      for (const [n, v] of list) {
        const t = cpe.params[n].type;
        cpe.params[n].value = t === 'boolean' ? (/^(1|true)$/i.test(v) ? (cpe.root === 'Device' ? 'true' : '1') : (cpe.root === 'Device' ? 'false' : '0')) : v;
      }
      cpe.params[`${cpe.root}.ManagementServer.ParameterKey`].value = txt(req.ParameterKey);
      return { xml: wrapSoap(id, '<cwmp:SetParameterValuesResponse><Status>0</Status></cwmp:SetParameterValuesResponse>') };
    }
    case 'GetParameterNames': {
      const r = namesUnder(cpe, txt(req.ParameterPath), /^(1|true)$/i.test(txt(req.NextLevel)));
      if (!r) return { xml: fault(id, 9005) };
      const items = r.map(([n, w]) => `<ParameterInfoStruct><Name>${escapeXml(n)}</Name><Writable>${w ? 1 : 0}</Writable></ParameterInfoStruct>`).join('');
      return { xml: wrapSoap(id, `<cwmp:GetParameterNamesResponse><ParameterList soap-enc:arrayType="cwmp:ParameterInfoStruct[${r.length}]">${items}</ParameterList></cwmp:GetParameterNamesResponse>`) };
    }
    case 'GetParameterAttributes': {
      const names = (req.ParameterNames?.string || []).map(txt);
      if (names.some((n) => !n.endsWith('.') && !cpe.params[n])) return { xml: fault(id, 9005) };
      const items = names.map((n) => `<ParameterAttributeStruct><Name>${escapeXml(n)}</Name><Notification>0</Notification><AccessList soap-enc:arrayType="xsd:string[0]"></AccessList></ParameterAttributeStruct>`).join('');
      return { xml: wrapSoap(id, `<cwmp:GetParameterAttributesResponse><ParameterList>${items}</ParameterList></cwmp:GetParameterAttributesResponse>`) };
    }
    case 'SetParameterAttributes':
      return { xml: wrapSoap(id, '<cwmp:SetParameterAttributesResponse/>') };
    case 'AddObject': {
      const obj = txt(req.ObjectName);
      const re = new RegExp(`^${obj.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(\\d+)\\.(.+)$`);
      const inst = Object.keys(cpe.params).map((k) => k.match(re)).filter(Boolean);
      if (!obj.endsWith('.') || !inst.length) return { xml: fault(id, 9005) };
      const next = Math.max(...inst.map((m) => Number(m[1]))) + 1;
      for (const m of inst.filter((x) => x[1] === inst[0][1])) {
        const src = cpe.params[m[0]];
        cpe.params[`${obj}${next}.${m[2]}`] = { value: src.type === 'string' ? '' : (src.type === 'boolean' ? '0' : '0'), type: src.type };
      }
      return { xml: wrapSoap(id, `<cwmp:AddObjectResponse><InstanceNumber>${next}</InstanceNumber><Status>0</Status></cwmp:AddObjectResponse>`) };
    }
    case 'DeleteObject': {
      const obj = txt(req.ObjectName);
      if (!/\.\d+\.$/.test(obj)) return { xml: fault(id, 9005) };
      const keys = Object.keys(cpe.params).filter((k) => k.startsWith(obj));
      if (!keys.length) return { xml: fault(id, 9005) };
      keys.forEach((k) => delete cpe.params[k]);
      return { xml: wrapSoap(id, '<cwmp:DeleteObjectResponse><Status>0</Status></cwmp:DeleteObjectResponse>') };
    }
    case 'Reboot':
      return { xml: wrapSoap(id, '<cwmp:RebootResponse/>'), after: { type: 'reboot', commandKey: txt(req.CommandKey) } };
    case 'FactoryReset':
      return { xml: wrapSoap(id, '<cwmp:FactoryResetResponse/>'), after: { type: 'factory' } };
    case 'Download': {
      const start = new Date().toISOString();
      return {
        xml: wrapSoap(id, `<cwmp:DownloadResponse><Status>1</Status><StartTime>0001-01-01T00:00:00Z</StartTime><CompleteTime>0001-01-01T00:00:00Z</CompleteTime></cwmp:DownloadResponse>`),
        after: { type: 'transfer', commandKey: txt(req.CommandKey), url: txt(req.URL), start },
      };
    }
    case 'ScheduleInform':
      return { xml: wrapSoap(id, '<cwmp:ScheduleInformResponse/>'), after: { type: 'schedule', delay: Number(txt(req.DelaySeconds)) || 0, commandKey: txt(req.CommandKey) } };
    default:
      return { xml: fault(id, 9000) };
  }
}

/** Terapkan tindakan setelah sesi. Mengembalikan event untuk Inform berikutnya (atau null). */
export function applyAfter(cpe, after) {
  if (after.type === 'reboot') {
    cpe.bootAt = Date.now();
    return [['1 BOOT'], ['M Reboot', after.commandKey]];
  }
  if (after.type === 'factory') {
    const d = defaults(cpe.idx, cpe.seed, cpe.opts);
    cpe.params = d.params;
    cpe.bootAt = Date.now();
    cpe.pending = [];
    return [['0 BOOTSTRAP'], ['1 BOOT']];
  }
  if (after.type === 'transfer') {
    // URL harus http(s); selain itu transfer gagal 9010 (tetap dilaporkan lewat TransferComplete).
    const ok = /^https?:\/\//i.test(after.url);
    cpe.pending.push({ commandKey: after.commandKey, start: after.start, complete: new Date().toISOString(), fault: ok ? null : [9010, 'Download failure'] });
    cpe.bootAt = ok ? Date.now() : cpe.bootAt;
    return ok ? [['1 BOOT'], ['7 TRANSFER COMPLETE'], ['M Download', after.commandKey]] : [['7 TRANSFER COMPLETE'], ['M Download', after.commandKey]];
  }
  return null;
}

export const secretName = (n) => SECRET.test(n);

// ---------------------------------------------------------------- Connection Request (Digest)

const md5 = (s) => createHash('md5').update(s).digest('hex');

/** Parameter header `Authorization: Digest ...` → objek. */
export function digestParams(header) {
  const out = {};
  const re = /(\w+)=(?:"([^"]*)"|([^,\s]*))/g;
  let m;
  while ((m = re.exec(String(header || '').replace(/^Digest\s+/i, '')))) out[m[1].toLowerCase()] = m[2] ?? m[3];
  return out;
}

/** Periksa jawaban Digest (RFC 2617, qop=auth atau tanpa qop) seperti modem nyata. */
export function digestOk(header, { user, pass, realm, nonce, method = 'GET' }) {
  if (!/^Digest\s/i.test(String(header || ''))) return false;
  const p = digestParams(header);
  if (p.username !== user || p.realm !== realm || p.nonce !== nonce || !p.uri || !p.response) return false;
  const ha1 = md5(`${user}:${realm}:${pass}`);
  const ha2 = md5(`${method}:${p.uri}`);
  const want = p.qop === 'auth' ? md5(`${ha1}:${nonce}:${p.nc}:${p.cnonce}:auth:${ha2}`) : md5(`${ha1}:${nonce}:${ha2}`);
  return want === p.response;
}

