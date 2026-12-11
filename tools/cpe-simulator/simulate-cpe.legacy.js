import http from 'node:http';
import { XMLParser } from 'fast-xml-parser';

const args = parseArgs(process.argv.slice(2));
const ACS_URL = args.acs || 'http://127.0.0.1:7547/';
const COUNT = Number.parseInt(args.count || '16', 10);
const INTERVAL_SEC = Number.parseInt(args.interval || '60', 10);
const CR_PORT = Number.parseInt(args.crport || '7548', 10);

const parser = new XMLParser({
  removeNSPrefix: true,
  ignoreAttributes: false,
  attributeNamePrefix: '@_',
  textNodeName: '#text',
  parseTagValue: false,
  parseAttributeValue: false,
  trimValues: true,
  isArray: (n) => ['string', 'ParameterValueStruct'].includes(n)
});

function txt(x) {
  if (x === undefined || x === null) return '';
  if (typeof x === 'object') return String(x['#text'] ?? '');
  return String(x);
}

function escapeXml(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith('--')) {
      const k = argv[i].slice(2);
      out[k] = argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : 'true';
    }
  }
  return out;
}

const VENDOR_TEMPLATES = [
  { oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'EG8145V5', model: 'EchoLife EG8145V5', prefix: 'HWTC', tr181: false, dualBand: true, rxKind: 'huawei' },
  { oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'HG8245H5', model: 'EchoLife HG8245H5', prefix: 'HWTC', tr181: false, dualBand: false, rxKind: 'huawei' },
  { oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'EG8145V5', model: 'EchoLife EG8145V5', prefix: 'HWTC', tr181: false, dualBand: true, rxKind: 'huawei' },
  { oui: '00259E', manufacturer: 'Huawei Technologies Co., Ltd', productClass: 'HG8245Q2', model: 'EchoLife HG8245Q2', prefix: 'HWTC', tr181: false, dualBand: true, rxKind: 'huawei' },
  { oui: 'F46D04', manufacturer: 'ZTE Corporation', productClass: 'F670L', model: 'ZXHN F670L', prefix: 'ZTEG', tr181: false, dualBand: true, rxKind: 'zte_uw' },
  { oui: 'F46D04', manufacturer: 'ZTE Corporation', productClass: 'F609', model: 'ZXHN F609 V3.0', prefix: 'ZTEG', tr181: false, dualBand: false, rxKind: 'zte_uw' },
  { oui: 'F46D04', manufacturer: 'ZTE Corporation', productClass: 'F670L', model: 'ZXHN F670L', prefix: 'ZTEG', tr181: false, dualBand: true, rxKind: 'zte_uw' },
  { oui: '000E5E', manufacturer: 'FiberHome Telecommunication Technologies', productClass: 'HG6243C', model: 'AN5506-04-FA', prefix: 'FHTT', tr181: false, dualBand: true, rxKind: 'fh' },
  { oui: '000E5E', manufacturer: 'FiberHome Telecommunication Technologies', productClass: 'HG6145F', model: 'HG6145F', prefix: 'FHTT', tr181: false, dualBand: true, rxKind: 'fh' },
  { oui: '346987', manufacturer: 'Nokia', productClass: 'G-240W-F', model: 'Nokia G-240W-F', prefix: 'ALCL', tr181: true, dualBand: true, rxKind: 'tr181' },
  { oui: '4C5E0C', manufacturer: 'MikroTik', productClass: 'hAP ac2', model: 'MikroTik RBD52G', prefix: 'MTIK', tr181: false, dualBand: true, rxKind: 'generic' },
  { oui: '001122', manufacturer: 'CIOT / CMCC', productClass: 'H2-2', model: 'CMCC H2-2', prefix: 'CMCC', tr181: false, dualBand: false, rxKind: 'cmcc' },
  { oui: '58696C', manufacturer: 'Ruijie Networks', productClass: 'RG-EW1200G', model: 'Ruijie RG-EW1200G', prefix: 'RUIJ', tr181: false, dualBand: true, rxKind: 'generic' },
  { oui: 'A4933F', manufacturer: 'C-Data', productClass: 'FD514GW', model: 'C-Data FD514GW', prefix: 'CDAT', tr181: false, dualBand: true, rxKind: 'generic' },
  { oui: '50C7BF', manufacturer: 'TP-Link', productClass: 'XC220-G3v', model: 'TP-Link XC220-G3v', prefix: 'TPLK', tr181: false, dualBand: false, rxKind: 'generic' },
  { oui: '1C40E8', manufacturer: 'V-SOL', productClass: 'V2804AC', model: 'V-SOL V2804AC', prefix: 'VSOL', tr181: false, dualBand: false, rxKind: 'generic' }
];

// Realistic RX dBm spread across 16 devices (12 good, 2 warning, 2 critical)
const RX_POOL = [
  -19.4, -20.1, -21.3, -22.0, -22.8, -23.4, -21.7, -18.9, -24.1, -23.6, -20.8, -24.5,
  -25.8, -26.5, -28.9, -31.1
];

function makeCpe(idx) {
  const tpl = VENDOR_TEMPLATES[idx % VENDOR_TEMPLATES.length];
  const serial = `${tpl.prefix}${String(48570000 + idx * 1371).slice(0, 8)}`;
  const rxDbm = RX_POOL[idx % RX_POOL.length];
  const txDbm = +(2.1 + (idx % 10) * 0.12).toFixed(2);
  const temp = +(41.5 + (idx % 9) * 1.1).toFixed(1);
  const clientsCount = 3 + (idx % 8);
  const pppoe = `user-onu-${String(idx + 1).padStart(2, '0')}@isp.net`;
  const wanIp = `10.120.${Math.floor(idx / 250) + 1}.${10 + idx}`;
  const crUrl = `http://127.0.0.1:${CR_PORT}/${serial}`;
  const macBase = `AA:BB:CC:11:22:${String(10 + idx).padStart(2, '0')}`;

  const params = new Map();
  const setP = (name, value, type = 'xsd:string') => params.set(name, { value: String(value), type });

  if (tpl.tr181) {
    setP('Device.DeviceInfo.Manufacturer', tpl.manufacturer);
    setP('Device.DeviceInfo.ModelName', tpl.model);
    setP('Device.DeviceInfo.SerialNumber', serial);
    setP('Device.DeviceInfo.SoftwareVersion', '3FE49312AOCK18');
    setP('Device.DeviceInfo.HardwareVersion', '3FE49012AA');
    setP('Device.DeviceInfo.UpTime', String(12000 + idx * 450), 'xsd:unsignedInt');
    setP('Device.ManagementServer.ConnectionRequestURL', crUrl);
    setP('Device.ManagementServer.PeriodicInformEnable', 'true', 'xsd:boolean');
    setP('Device.ManagementServer.PeriodicInformInterval', String(INTERVAL_SEC), 'xsd:unsignedInt');
    setP('Device.Optical.Interface.1.OpticalSignalLevel', String(rxDbm));
    setP('Device.Optical.Interface.1.TransmitOpticalLevel', String(txDbm));
    setP('Device.Optical.Interface.1.Temperature', String(temp));
    setP('Device.PPP.Interface.1.Username', pppoe);
    setP('Device.PPP.Interface.1.MACAddress', macBase);
    setP('Device.IP.Interface.1.IPv4Address.1.IPAddress', wanIp);
    setP('Device.Ethernet.Interface.1.MACAddress', macBase);
    setP('Device.WiFi.Radio.1.OperatingFrequencyBand', '2.4GHz');
    setP('Device.WiFi.SSID.1.SSID', `Warnet-${serial.slice(-4)}`);
    setP('Device.WiFi.SSID.1.Enable', 'true', 'xsd:boolean');
    setP('Device.WiFi.SSID.1.LowerLayers', 'Device.WiFi.Radio.1');
    setP('Device.WiFi.AccessPoint.1.Security.KeyPassphrase', 'password123');
    setP('Device.WiFi.AccessPoint.1.AssociatedDeviceNumberOfEntries', String(Math.ceil(clientsCount / 2)), 'xsd:unsignedInt');
    if (tpl.dualBand) {
      setP('Device.WiFi.Radio.2.OperatingFrequencyBand', '5GHz');
      setP('Device.WiFi.SSID.2.SSID', `Warnet-${serial.slice(-4)}-5G`);
      setP('Device.WiFi.SSID.2.Enable', 'true', 'xsd:boolean');
      setP('Device.WiFi.SSID.2.LowerLayers', 'Device.WiFi.Radio.2');
      setP('Device.WiFi.AccessPoint.2.Security.KeyPassphrase', 'password123');
      setP('Device.WiFi.AccessPoint.2.AssociatedDeviceNumberOfEntries', String(Math.floor(clientsCount / 2)), 'xsd:unsignedInt');
    }
    setP('Device.Hosts.HostNumberOfEntries', String(clientsCount), 'xsd:unsignedInt');
    for (let h = 1; h <= Math.min(clientsCount, 3); h++) {
      setP(`Device.Hosts.Host.${h}.HostName`, `Client-${idx + 1}-${h}`);
      setP(`Device.Hosts.Host.${h}.IPAddress`, `192.168.1.${100 + h}`);
      setP(`Device.Hosts.Host.${h}.MACAddress`, `00:1A:2B:3C:4${idx % 9}:0${h}`);
    }
  } else {
    setP('InternetGatewayDevice.DeviceInfo.Manufacturer', tpl.manufacturer);
    setP('InternetGatewayDevice.DeviceInfo.ModelName', tpl.model);
    setP('InternetGatewayDevice.DeviceInfo.SerialNumber', serial);
    setP('InternetGatewayDevice.DeviceInfo.SoftwareVersion', 'V5R019C10S125');
    setP('InternetGatewayDevice.DeviceInfo.HardwareVersion', '19A2.A');
    setP('InternetGatewayDevice.DeviceInfo.UpTime', String(24000 + idx * 600), 'xsd:unsignedInt');
    setP('InternetGatewayDevice.ManagementServer.ConnectionRequestURL', crUrl);
    setP('InternetGatewayDevice.ManagementServer.PeriodicInformEnable', 'true', 'xsd:boolean');
    setP('InternetGatewayDevice.ManagementServer.PeriodicInformInterval', String(INTERVAL_SEC), 'xsd:unsignedInt');

    let rxRaw = String(rxDbm);
    let rxPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterfaceConfig.RXPower';
    let txPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterfaceConfig.TXPower';
    let tempPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterfaceConfig.Temperature';

    if (tpl.rxKind === 'huawei') {
      rxPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterafceConfig.RXPower';
      txPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterafceConfig.TXPower';
      tempPath = 'InternetGatewayDevice.WANDevice.1.X_GponInterafceConfig.Temperature';
    } else if (tpl.rxKind === 'zte_uw') {
      rxRaw = String(Math.round(Math.pow(10, rxDbm / 10) * 10000));
      rxPath = 'InternetGatewayDevice.WANDevice.1.X_ZTE-COM_WANPONInterfaceConfig.RXPower';
      txPath = 'InternetGatewayDevice.WANDevice.1.X_ZTE-COM_WANPONInterfaceConfig.TXPower';
      tempPath = 'InternetGatewayDevice.WANDevice.1.X_ZTE-COM_WANPONInterfaceConfig.Temperature';
    } else if (tpl.rxKind === 'fh') {
      rxPath = 'InternetGatewayDevice.WANDevice.1.X_FH_GponInterfaceConfig.RXPower';
      txPath = 'InternetGatewayDevice.WANDevice.1.X_FH_GponInterfaceConfig.TXPower';
      tempPath = 'InternetGatewayDevice.WANDevice.1.X_FH_GponInterfaceConfig.Temperature';
    } else if (tpl.rxKind === 'cmcc') {
      rxPath = 'InternetGatewayDevice.WANDevice.1.X_CMCC_GponInterfaceConfig.RXPower';
      txPath = 'InternetGatewayDevice.WANDevice.1.X_CMCC_GponInterfaceConfig.TXPower';
      tempPath = 'InternetGatewayDevice.WANDevice.1.X_CMCC_GponInterfaceConfig.Temperature';
    }

    setP(rxPath, rxRaw);
    setP(txPath, String(txDbm));
    setP(tempPath, String(temp));
    setP('InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Username', pppoe);
    setP('InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.ExternalIPAddress', wanIp);
    setP('InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.MACAddress', macBase);
    setP('InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig.1.MACAddress', macBase);

    setP('InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID', `Fiber-${serial.slice(-4)}`);
    setP('InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.Enable', '1', 'xsd:boolean');
    setP('InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.TotalAssociations', String(Math.ceil(clientsCount / 2)), 'xsd:unsignedInt');
    setP('InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.Standard', 'n');
    const pwKey1 = tpl.rxKind === 'huawei'
      ? 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.PreSharedKey'
      : 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase';
    setP(pwKey1, 'wifi12345');

    if (tpl.dualBand) {
      const idx5 = tpl.rxKind === 'huawei' ? 5 : 2;
      setP(`InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.SSID`, `Fiber-${serial.slice(-4)}-5G`);
      setP(`InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.Enable`, '1', 'xsd:boolean');
      setP(`InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.TotalAssociations`, String(Math.floor(clientsCount / 2)), 'xsd:unsignedInt');
      setP(`InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.Standard`, 'ac');
      setP(`InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.X_FrequencyBand`, '5GHz');
      const pwKey5 = tpl.rxKind === 'huawei'
        ? `InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.PreSharedKey.1.PreSharedKey`
        : `InternetGatewayDevice.LANDevice.1.WLANConfiguration.${idx5}.PreSharedKey.1.KeyPassphrase`;
      setP(pwKey5, 'wifi12345');
    }

    setP('InternetGatewayDevice.LANDevice.1.Hosts.HostNumberOfEntries', String(clientsCount), 'xsd:unsignedInt');
    for (let h = 1; h <= Math.min(clientsCount, 3); h++) {
      setP(`InternetGatewayDevice.LANDevice.1.Hosts.Host.${h}.HostName`, `HP-Pelanggan-${h}`);
      setP(`InternetGatewayDevice.LANDevice.1.Hosts.Host.${h}.IPAddress`, `192.168.1.${20 + h}`);
      setP(`InternetGatewayDevice.LANDevice.1.Hosts.Host.${h}.MACAddress`, `12:34:56:78:${String(idx + 10).padStart(2, '0')}:0${h}`);
    }
  }

  return {
    serial,
    oui: tpl.oui,
    manufacturer: tpl.manufacturer,
    productClass: tpl.productClass,
    tr181: tpl.tr181,
    params,
    busy: false
  };
}

function buildInformXml(cpe, events) {
  const root = cpe.tr181 ? 'Device' : 'InternetGatewayDevice';
  const informNames = [
    `${root}.DeviceInfo.SoftwareVersion`,
    `${root}.DeviceInfo.HardwareVersion`,
    `${root}.ManagementServer.ConnectionRequestURL`
  ];
  const paramStructs = informNames
    .filter((n) => cpe.params.has(n))
    .map((n) => {
      const p = cpe.params.get(n);
      return `<ParameterValueStruct><Name>${escapeXml(n)}</Name><Value xsi:type="${escapeXml(p.type)}">${escapeXml(p.value)}</Value></ParameterValueStruct>`;
    })
    .join('');

  const eventStructs = events
    .map((code) => `<EventStruct><EventCode>${escapeXml(code)}</EventCode><CommandKey></CommandKey></EventStruct>`)
    .join('');

  return (
    `<?xml version="1.0" encoding="UTF-8"?>` +
    `<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:soap-enc="http://schemas.xmlsoap.org/soap/encoding/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:cwmp="urn:dslforum-org:cwmp-1-0">` +
    `<soap-env:Header><cwmp:ID soap-env:mustUnderstand="1">cpe-${Date.now()}</cwmp:ID></soap-env:Header>` +
    `<soap-env:Body><cwmp:Inform>` +
    `<DeviceId>` +
    `<Manufacturer>${escapeXml(cpe.manufacturer)}</Manufacturer>` +
    `<OUI>${escapeXml(cpe.oui)}</OUI>` +
    `<ProductClass>${escapeXml(cpe.productClass)}</ProductClass>` +
    `<SerialNumber>${escapeXml(cpe.serial)}</SerialNumber>` +
    `</DeviceId>` +
    `<Event soap-enc:arrayType="cwmp:EventStruct[${events.length}]">${eventStructs}</Event>` +
    `<MaxEnvelopes>1</MaxEnvelopes>` +
    `<CurrentTime>${new Date().toISOString()}</CurrentTime>` +
    `<RetryCount>0</RetryCount>` +
    `<ParameterList soap-enc:arrayType="cwmp:ParameterValueStruct[${informNames.length}]">${paramStructs}</ParameterList>` +
    `</cwmp:Inform></soap-env:Body></soap-env:Envelope>`
  );
}

function wrapSoap(id, bodyXml) {
  return (
    `<?xml version="1.0" encoding="UTF-8"?>` +
    `<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:soap-enc="http://schemas.xmlsoap.org/soap/encoding/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:cwmp="urn:dslforum-org:cwmp-1-0">` +
    `<soap-env:Header><cwmp:ID soap-env:mustUnderstand="1">${escapeXml(id)}</cwmp:ID></soap-env:Header>` +
    `<soap-env:Body>${bodyXml}</soap-env:Body></soap-env:Envelope>`
  );
}

async function runSession(cpe, events = ['2 PERIODIC']) {
  if (cpe.busy) return;
  cpe.busy = true;
  let cookie = '';

  try {
    let res = await fetch(ACS_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'text/xml; charset="utf-8"' },
      body: buildInformXml(cpe, events)
    });

    const setCookie = res.headers.get('set-cookie');
    if (setCookie) {
      cookie = setCookie.split(';')[0];
    }

    await res.text();

    // Send empty POST to start ACS -> CPE RPCs
    let nextBody = '';
    while (true) {
      const headers = {};
      if (cookie) headers['Cookie'] = cookie;
      if (nextBody) headers['Content-Type'] = 'text/xml; charset="utf-8"';

      res = await fetch(ACS_URL, {
        method: 'POST',
        headers,
        body: nextBody
      });

      if (res.status === 204) break;
      const xml = await res.text();
      if (!xml.trim()) break;

      const parsed = parser.parse(xml);
      const env = parsed?.Envelope;
      const id = txt(env?.Header?.ID) || '1';
      const body = env?.Body || {};

      if (body.GetParameterValues) {
        const names = body.GetParameterValues.ParameterNames?.string || [];
        const matched = [];
        let missingExact = false;

        for (const reqName of names) {
          if (reqName.endsWith('.')) {
            for (const [k, p] of cpe.params.entries()) {
              if (k.startsWith(reqName)) {
                matched.push({ name: k, ...p });
              }
            }
          } else if (cpe.params.has(reqName)) {
            matched.push({ name: reqName, ...cpe.params.get(reqName) });
          } else {
            missingExact = true;
          }
        }

        if (missingExact && matched.length === 0) {
          nextBody = wrapSoap(
            id,
            `<soap-env:Fault><faultcode>Client</faultcode><faultstring>CWMP fault</faultstring>` +
              `<detail><cwmp:Fault><FaultCode>9005</FaultCode><FaultString>Invalid parameter name</FaultString></cwmp:Fault></detail></soap-env:Fault>`
          );
        } else {
          const items = matched
            .map((m) => `<ParameterValueStruct><Name>${escapeXml(m.name)}</Name><Value xsi:type="${escapeXml(m.type)}">${escapeXml(m.value)}</Value></ParameterValueStruct>`)
            .join('');
          nextBody = wrapSoap(
            id,
            `<cwmp:GetParameterValuesResponse><ParameterList soap-enc:arrayType="cwmp:ParameterValueStruct[${matched.length}]">${items}</ParameterList></cwmp:GetParameterValuesResponse>`
          );
        }
      } else if (body.SetParameterValues) {
        const list = body.SetParameterValues.ParameterList?.ParameterValueStruct || [];
        for (const item of list) {
          const name = txt(item.Name);
          const value = txt(item.Value);
          const type = item.Value?.['@_xsi:type'] || item.Value?.['@_type'] || 'xsd:string';
          if (name) cpe.params.set(name, { value, type });
        }
        nextBody = wrapSoap(id, `<cwmp:SetParameterValuesResponse><Status>0</Status></cwmp:SetParameterValuesResponse>`);
      } else if (body.AddObject) {
        const objName = txt(body.AddObject.ObjectName);
        let maxIdx = 0;
        for (const k of cpe.params.keys()) {
          if (k.startsWith(objName)) {
            const rest = k.slice(objName.length);
            const seg = Number.parseInt(rest.split('.')[0], 10);
            if (Number.isFinite(seg) && seg > maxIdx) maxIdx = seg;
          }
        }
        const nextIdx = maxIdx + 1;
        cpe.params.set(`${objName}${nextIdx}.Enable`, { value: 'true', type: 'xsd:boolean' });
        nextBody = wrapSoap(id, `<cwmp:AddObjectResponse><InstanceNumber>${nextIdx}</InstanceNumber><Status>0</Status></cwmp:AddObjectResponse>`);
      } else if (body.DeleteObject) {
        const objName = txt(body.DeleteObject.ObjectName);
        for (const k of Array.from(cpe.params.keys())) {
          if (k.startsWith(objName)) cpe.params.delete(k);
        }
        nextBody = wrapSoap(id, `<cwmp:DeleteObjectResponse><Status>0</Status></cwmp:DeleteObjectResponse>`);
      } else if (body.Reboot) {
        nextBody = wrapSoap(id, `<cwmp:RebootResponse/>`);
        setTimeout(() => {
          runSession(cpe, ['1 BOOT', 'M Reboot']).catch(() => {});
        }, 5000);
      } else if (body.FactoryReset) {
        nextBody = wrapSoap(id, `<cwmp:FactoryResetResponse/>`);
        setTimeout(() => {
          runSession(cpe, ['0 BOOTSTRAP']).catch(() => {});
        }, 5000);
      } else {
        break;
      }
    }
  } catch (err) {
    console.error(`[SIM] ${cpe.serial} error:`, err.message);
  } finally {
    cpe.busy = false;
  }
}

async function main() {
  const cpes = new Map();
  for (let i = 0; i < COUNT; i++) {
    const cpe = makeCpe(i);
    cpes.set(cpe.serial, cpe);
  }

  const crServer = http.createServer((req, res) => {
    const serial = (req.url || '/').replace(/^\/+/, '').split('?')[0];
    const cpe = cpes.get(serial);
    if (!cpe) {
      res.writeHead(404);
      res.end('Not found');
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/plain' });
    res.end('OK');
    setImmediate(() => runSession(cpe, ['6 CONNECTION REQUEST']));
  });

  crServer.listen(CR_PORT, '127.0.0.1', () => {
    console.log(`[SIM] Connection Request listener di http://127.0.0.1:${CR_PORT}`);
  });

  console.log(`[SIM] Menjalankan ${COUNT} CPE simulasi ke ${ACS_URL} (interval ${INTERVAL_SEC}d)`);

  // Initial bootstrap staggered slightly
  for (const cpe of cpes.values()) {
    await runSession(cpe, ['0 BOOTSTRAP']);
  }
  console.log(`[SIM] ${COUNT} CPE selesai bootstrap awal.`);

  setInterval(() => {
    for (const cpe of cpes.values()) {
      runSession(cpe, ['2 PERIODIC']);
    }
  }, INTERVAL_SEC * 1000);
}

main();
