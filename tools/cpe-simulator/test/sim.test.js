import { test } from 'node:test';
import assert from 'node:assert/strict';
import { makeCpe, handleRpc, applyAfter, parser, buildInform, macFor, wanIpFor, isWritable, VENDORS } from '../lib.js';

const ENV = (body) => `<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soap-env:Header><cwmp:ID>1</cwmp:ID></soap-env:Header><soap-env:Body>${body}</soap-env:Body></soap-env:Envelope>`;
const rpc = (c, body) => handleRpc(c, parser.parse(ENV(body)).Envelope.Body, '1');
const spv = (pairs) => `<cwmp:SetParameterValues><ParameterList>${pairs.map(([n, v]) => `<ParameterValueStruct><Name>${n}</Name><Value>${v}</Value></ParameterValueStruct>`).join('')}</ParameterList><ParameterKey>k1</ParameterKey></cwmp:SetParameterValues>`;
const faultCode = (xml) => xml.match(/<FaultCode>(\d+)<\/FaultCode>/)?.[1];
const huawei = () => makeCpe(0, 1);   // VENDORS[0] = Huawei TR-098
const nokia = () => makeCpe(5, 1);    // VENDORS[5] = Nokia TR-181

test('armada deterministik per seed, MAC & IP valid dan unik sampai 10.000 CPE', () => {
  assert.equal(makeCpe(3, 7).serial, makeCpe(3, 7).serial);
  assert.notEqual(makeCpe(3, 7).serial, makeCpe(3, 8).serial);
  const macs = new Set(); const ips = new Set();
  for (let i = 0; i < 10000; i++) {
    const m = macFor(i); const ip = wanIpFor(i);
    assert.match(m, /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/);
    assert.match(ip, /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}$/);
    const last = Number(ip.split('.')[3]);
    assert.ok(last >= 1 && last <= 254 && ip.split('.').every((o) => Number(o) <= 255));
    macs.add(m); ips.add(ip);
  }
  assert.equal(macs.size, 10000); assert.equal(ips.size, 10000);
});

test('TR-181 OpticalSignalLevel memakai satuan spesifikasi (0,001 dBm, bilangan bulat)', () => {
  const v = Number(nokia().params['Device.Optical.Interface.1.OpticalSignalLevel'].value);
  assert.ok(Number.isInteger(v) && v <= -14000 && v >= -27000, String(v));
});

test('Inform memuat parameter wajib (ParameterKey, ProvisioningCode, IP WAN, interval)', () => {
  const x = buildInform(huawei(), [['0 BOOTSTRAP']]);
  for (const n of ['ManagementServer.ParameterKey', 'DeviceInfo.ProvisioningCode', 'WANPPPConnection.1.ExternalIPAddress', 'PeriodicInformInterval', 'ConnectionRequestURL'])
    assert.ok(x.includes(n), n);
  assert.ok(!/KeyPassphrase|Password/.test(x), 'rahasia tidak boleh ada di Inform');
});

test('SPV: nama tak dikenal 9005, read-only 9008, tipe salah 9006, nilai salah 9007 — atomik', () => {
  const c = huawei();
  const ssid = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID';
  const before = c.params[ssid].value;
  const r = rpc(c, spv([
    [ssid, 'Baru'],
    ['InternetGatewayDevice.Tidak.Ada', 'x'],
    ['InternetGatewayDevice.DeviceInfo.SerialNumber', 'X'],
    ['InternetGatewayDevice.ManagementServer.PeriodicInformInterval', 'abc'],
    ['InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase', 'pendek'],
  ])).xml;
  assert.equal(faultCode(r), '9003');
  for (const code of ['9005', '9008', '9006', '9007']) assert.ok(r.includes(`<FaultCode>${code}</FaultCode>`), code);
  assert.equal(c.params[ssid].value, before, 'tidak ada yang berubah bila satu gagal');
  const ok = rpc(c, spv([[ssid, 'Baru'], ['InternetGatewayDevice.ManagementServer.PeriodicInformInterval', '60']])).xml;
  assert.ok(ok.includes('<Status>0</Status>'));
  assert.equal(c.params[ssid].value, 'Baru');
  assert.equal(c.params['InternetGatewayDevice.ManagementServer.ParameterKey'].value, 'k1');
});

test('GPV parsial & 9005; GPN NextLevel; GetRPCMethods; RPC tak dikenal 9000', () => {
  const c = nokia();
  const g = rpc(c, '<cwmp:GetParameterValues><ParameterNames><string>Device.DeviceInfo.</string></ParameterNames></cwmp:GetParameterValues>').xml;
  assert.ok(g.includes('Device.DeviceInfo.SerialNumber') && !g.includes('Device.WiFi'));
  assert.equal(faultCode(rpc(c, '<cwmp:GetParameterValues><ParameterNames><string>Device.Nope</string></ParameterNames></cwmp:GetParameterValues>').xml), '9005');
  const n = rpc(c, '<cwmp:GetParameterNames><ParameterPath>Device.WiFi.</ParameterPath><NextLevel>1</NextLevel></cwmp:GetParameterNames>').xml;
  assert.ok(n.includes('<Name>Device.WiFi.SSID.</Name>') && !n.includes('Device.WiFi.SSID.1.SSID'));
  const w = rpc(c, '<cwmp:GetParameterNames><ParameterPath>Device.WiFi.SSID.1.SSID</ParameterPath><NextLevel>0</NextLevel></cwmp:GetParameterNames>').xml;
  assert.ok(w.includes('<Writable>1</Writable>'));
  assert.ok(rpc(c, '<cwmp:GetRPCMethods/>').xml.includes('<string>GetParameterNames</string>'));
  assert.equal(faultCode(rpc(c, '<cwmp:Upload/>').xml), '9000');
});

test('FactoryReset mengembalikan nilai pabrik; Reboot memberi event M Reboot', () => {
  const c = huawei();
  const ssid = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID';
  const orig = c.params[ssid].value;
  rpc(c, spv([[ssid, 'Diubah']]));
  const fr = rpc(c, '<cwmp:FactoryReset/>');
  assert.deepEqual(applyAfter(c, fr.after), [['0 BOOTSTRAP'], ['1 BOOT']]);
  assert.equal(c.params[ssid].value, orig);
  const rb = rpc(c, '<cwmp:Reboot><CommandKey>ck-1</CommandKey></cwmp:Reboot>');
  assert.deepEqual(applyAfter(c, rb.after), [['1 BOOT'], ['M Reboot', 'ck-1']]);
});

test('Download → TransferComplete tertunda; URL non-HTTP gagal 9010', () => {
  const c = huawei();
  const d = rpc(c, '<cwmp:Download><CommandKey>fw1</CommandKey><FileType>1 Firmware Upgrade Image</FileType><URL>ftp://x/fw.bin</URL></cwmp:Download>');
  const ev = applyAfter(c, d.after);
  assert.ok(ev.some(([e]) => e === '7 TRANSFER COMPLETE'));
  assert.deepEqual(c.pending[0].fault, [9010, 'Download failure']);
});

test('AddObject/DeleteObject memvalidasi path', () => {
  const c = huawei();
  const add = rpc(c, '<cwmp:AddObject><ObjectName>InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.</ObjectName></cwmp:AddObject>').xml;
  assert.ok(add.includes('<InstanceNumber>2</InstanceNumber>'));
  assert.ok(c.params['InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.2.Username']);
  assert.equal(faultCode(rpc(c, '<cwmp:DeleteObject><ObjectName>InternetGatewayDevice.DeviceInfo.</ObjectName></cwmp:DeleteObject>').xml), '9005');
  assert.ok(rpc(c, '<cwmp:DeleteObject><ObjectName>InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.2.</ObjectName></cwmp:DeleteObject>').xml.includes('<Status>0</Status>'));
});

test('hanya parameter konfigurasi yang writable', () => {
  assert.ok(isWritable('Device.WiFi.SSID.2.SSID'));
  assert.ok(!isWritable('Device.DeviceInfo.SerialNumber'));
  assert.equal(VENDORS.length, 6);
});

test('Connection Request Digest diverifikasi seperti modem (RFC 2617)', async () => {
  const { digestOk } = await import('../lib.js');
  const { createHash } = await import('node:crypto');
  const md5 = (s) => createHash('md5').update(s).digest('hex');
  const realm = 'cpe', nonce = 'n1', user = 'cr', pass = ['kunci', 'uji'].join('-');
  const ha1 = md5(`${user}:${realm}:${pass}`), ha2 = md5('GET:/S1');
  const resp = md5(`${ha1}:${nonce}:00000001:c1:auth:${ha2}`);
  const h = `Digest username="${user}", realm="${realm}", nonce="${nonce}", uri="/S1", qop=auth, nc=00000001, cnonce="c1", response="${resp}"`;
  assert.equal(digestOk(h, { user, pass, realm, nonce }), true);
  assert.equal(digestOk(h.replace(resp, '0'.repeat(32)), { user, pass, realm, nonce }), false);
  assert.equal(digestOk('Basic xx', { user, pass, realm, nonce }), false);
});
