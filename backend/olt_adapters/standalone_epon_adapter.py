"""Multi-vendor SNMP OLT Adapter for HSGQ, VSOL, C-Data, BDCOM, Huawei, FiberHome, Raisecom, Dasan.

Provides SNMP-based ONU collection, optical RX/TX power normalization, and rack data
for monitoring and alerting.
"""

import logging
import re
from models import OLT, ONU, OLTPort, OLTUplink
from .base import BaseOLTAdapter
from .normalized import RackData, NormalizedSlot, NormalizedPort, NormalizedPsu
from .snmp_oids import VENDOR_OIDS, HSGQ_PROFILES, HSGQ_PON_ONLINE
from .hioso_adapter import format_mac_or_sn, parse_optical_dbm, parse_onu_suffix

logger = logging.getLogger(__name__)


def _norm_index_keys(res):
    """'16777472.0.0' → '16777472' (ekor nol pada indeks tabel optik HSGQ)."""
    if not res:
        return res
    out = {}
    for k, v in res.items():
        parts = str(k).strip('.').split('.')
        if len(parts) > 1 and all(p == '0' for p in parts[1:]):
            k = parts[0]
        out.setdefault(str(k), v)
    return out


def _centi_dbm(v):
    """Nilai optik HSGQ: integer = dBm × 100 (-2122 → -21.22). None bila tak valid."""
    try:
        x = float(str(v).split()[0])
    except Exception:
        return None
    if x in (0, -1, 65535, -65535, 2147483647, -2147483648):
        return None
    d = round(x / 100.0, 2)
    return d if -60.0 <= d <= 15.0 else None


class StandaloneEponAdapter(BaseOLTAdapter):
    """Generic SNMP adapter for HSGQ, VSOL, C-Data, BDCOM, Huawei, FiberHome, Raisecom, Dasan."""

    vendor = 'standalone_epon'
    supported_models = []
    cli_protocol = 'telnet'
    pon_port_prefix = 'epon-olt_1/1/'

    def _default_pon_count(self) -> int:
        model = (self.olt.model or '').upper()
        # HSGQ-E02 / HSGQ-G04 / XPON-08: angka 2 digit setelah E/G/PON = jumlah PON
        m = re.search(r'(?:^|[-\s_])(?:[EG]|X?PON)-?(\d{2})\b', model)
        if m and int(m.group(1)) in (1, 2, 4, 8, 16):
            return int(m.group(1))
        if re.search(r'\b2\s*-?P(?:ON)?\b', model):
            return 2
        if '16' in model:
            return 16
        if '8' in model:
            return 8
        if '2' in model and '2P' in model:
            return 2
        return 4

    def get_rack_data(self, refresh: bool = False) -> RackData:
        olt = self.olt
        brand = (olt.vendor or 'EPON').upper()
        if brand == 'STANDALONE_EPON':
            brand = 'EPON'

        rack = RackData(
            brand=brand,
            model=olt.model or 'OLT',
            supported=True,
            standalone=True,
            uptime=self._format_uptime_db(),
            chassis_temp=olt.temperature,
        )

        onus = ONU.query.filter_by(olt_id=olt.id).all()
        pon_ports_db = OLTPort.query.filter_by(olt_id=olt.id).order_by(OLTPort.port_number).all()
        uplinks_db = OLTUplink.query.filter_by(olt_id=olt.id).order_by(OLTUplink.port_number).all()

        port_stats = {}
        for onu in onus:
            pnum = onu.port or 1
            if pnum not in port_stats:
                port_stats[pnum] = {
                    'total': 0, 'online': 0, 'offline': 0,
                    'los': 0, 'dyinggasp': 0, 'rxPowers': [],
                }
            port_stats[pnum]['total'] += 1
            st = (onu.status or '').lower()
            if st == 'online':
                port_stats[pnum]['online'] += 1
            elif st == 'los':
                port_stats[pnum]['los'] += 1
            elif st == 'dyinggasp':
                port_stats[pnum]['dyinggasp'] += 1
            else:
                port_stats[pnum]['offline'] += 1
            rx_val = onu.onu_rx_power if onu.onu_rx_power is not None else onu.rx_power
            if rx_val is not None:
                port_stats[pnum]['rxPowers'].append(rx_val)

        ports = []
        if pon_ports_db:
            for pp in pon_ports_db:
                s = port_stats.get(pp.port_number, {})
                rxs = s.get('rxPowers', [])
                ports.append(NormalizedPort(
                    port_index=pp.port_number,
                    is_uplink=False,
                    admin_up=(pp.admin_status or 'up').lower() == 'up',
                    oper_up=(s.get('online', 0) > 0) or ((pp.onu_online or 0) > 0),
                    description=pp.name or pp.port_name or f'PON {pp.port_number}',
                    total=s.get('total', pp.onu_count or 0),
                    online=s.get('online', pp.onu_online or 0),
                    offline=s.get('offline', pp.onu_offline or 0),
                    los=s.get('los', 0),
                    dying_gasp=s.get('dyinggasp', 0),
                    sfp_rx_power=round(sum(rxs) / len(rxs), 2) if rxs else None,
                    port_id=pp.id,
                ))
        else:
            max_pon = max([self._default_pon_count()] + list(port_stats.keys()))
            for pnum in range(1, max_pon + 1):
                s = port_stats.get(pnum, {})
                rxs = s.get('rxPowers', [])
                ports.append(NormalizedPort(
                    port_index=pnum,
                    is_uplink=False,
                    admin_up=True,
                    oper_up=s.get('online', 0) > 0,
                    description=f'PON {pnum}',
                    total=s.get('total', 0),
                    online=s.get('online', 0),
                    offline=s.get('offline', 0),
                    los=s.get('los', 0),
                    dying_gasp=s.get('dyinggasp', 0),
                    sfp_rx_power=round(sum(rxs) / len(rxs), 2) if rxs else None,
                ))

        if uplinks_db:
            for ul in uplinks_db:
                ports.append(NormalizedPort(
                    port_index=ul.port_number,
                    is_uplink=True,
                    admin_up=(ul.admin_status or 'up').lower() == 'up',
                    oper_up=(ul.oper_status or 'up').lower() == 'up',
                    description=ul.port_name or f'GE{ul.port_number}',
                    source='ifmib',
                ))
        else:
            for u_idx in range(1, 5):
                ports.append(NormalizedPort(
                    port_index=u_idx,
                    is_uplink=True,
                    admin_up=True,
                    oper_up=olt.is_online,
                    description=f'GE{u_idx}',
                    source='default',
                ))

        rack.pon_port_count = sum(1 for p in ports if not p.is_uplink)
        rack.uplink_port_count = sum(1 for p in ports if p.is_uplink)

        slot = NormalizedSlot(
            slot_index=1,
            card_type=brand,
            is_present=True,
            card_status='inservice' if olt.is_online else 'offline',
            oper_status='up' if olt.is_online else 'down',
            temperature=olt.temperature,
            ports=ports,
        )
        rack.slots.append(slot)
        rack.psus = [NormalizedPsu(index=1, status='normal' if olt.is_online else 'fault')]
        return rack

    def _format_uptime_db(self):
        from snmp_core import format_uptime
        if self.olt.uptime:
            return format_uptime(self.olt.uptime * 100)
        return None

    @staticmethod
    def _int_or_none(v):
        try:
            return int(str(v).split()[0])
        except Exception:
            return None

    def _hsgq_tx_column(self, sc, oids, tx_res):
        """Kolom TX ONU HSGQ tidak konsisten antar sumber (.5 vs .3 di tabel
        optik). Pilih kolom yang nilainya berada di rentang TX ONU (-5..+8 dBm)."""
        def looks_tx(res):
            vals = [v for v in (_centi_dbm(x) for x in res.values()) if v is not None]
            if not vals:
                return False
            vals.sort()
            med = vals[len(vals) // 2]
            return -5.0 <= med <= 8.0
        if looks_tx(tx_res):
            return tx_res
        base = (oids.get('onu_tx') or '').rsplit('.', 1)[0]
        for col in ('3', '5'):
            oid = f'{base}.{col}'
            if not base or oid == oids.get('onu_tx'):
                continue
            try:
                alt = _norm_index_keys(sc._run(sc._walk_async(oid)))
            except Exception:
                continue
            if looks_tx(alt):
                logger.info(f"[HSGQ:{self.olt.name}] TX ONU dari kolom optik .{col}")
                return alt
        return tx_res

    def _hsgq_pick_oids(self, sc) -> dict:
        """Pilih tabel/kolom status HSGQ yang cocok dengan penghitung online OLT."""
        stats = []
        for prof in HSGQ_PROFILES:
            try:
                res = sc._run(sc._walk_async(prof['onu_status']))
            except Exception:
                res = {}
            vals = [self._int_or_none(v) for v in res.values()]
            if vals:
                stats.append((prof, len(vals), sum(1 for v in vals if v == 1)))
        if not stats:
            return {}
        try:
            counts = [self._int_or_none(v) for v in sc._run(sc._walk_async(HSGQ_PON_ONLINE)).values()]
            counts = [c for c in counts if c is not None and c >= 0]
            expected = sum(counts) if counts else None
        except Exception:
            expected = None
        chosen = stats[0]
        if expected is not None:
            chosen = min(stats, key=lambda s: abs(s[2] - expected))
            if chosen[2] != expected:
                logger.warning(f"[HSGQ:{self.olt.name}] tidak ada kolom status yang cocok dengan "
                               f"penghitung OLT ({expected}); pakai {chosen[0]['id']} ({chosen[2]})")
        logger.info(f"[HSGQ:{self.olt.name}] profil SNMP {chosen[0]['id']}: "
                    f"{chosen[1]} ONU, {chosen[2]} online, penghitung OLT {expected}")
        return chosen[0]

    def collect_onus(self) -> list:
        """Collect ONU data via SNMP using vendor-specific OIDs."""
        onus = []
        try:
            from snmp_core import SNMPCollector
            vendor = (self.olt.vendor or '').lower()
            oids = VENDOR_OIDS.get(vendor, {})
            if not oids:
                logger.warning(f"No SNMP OID mapping for vendor '{vendor}'")
                return []

            sc = SNMPCollector(self.olt.ip_address, self.olt.snmp_community or 'public', self.olt.snmp_port or 161)
            if vendor == 'hsgq':
                picked = self._hsgq_pick_oids(sc)
                if picked:
                    oids = picked
            sn_oid = oids.get('onu_sn') or oids.get('onu_mac')
            name_oid = oids.get('onu_name') or oids.get('onu_desc')
            status_oid = oids.get('onu_status')
            rx_oid = oids.get('olt_rx') or oids.get('onu_rx')
            dist_oid = oids.get('onu_distance')

            sn_res = sc._run(sc._walk_async(sn_oid)) if sn_oid else {}
            name_res = sc._run(sc._walk_async(name_oid)) if name_oid else {}
            status_res = sc._run(sc._walk_async(status_oid)) if status_oid else {}
            rx_res = sc._run(sc._walk_async(rx_oid)) if rx_oid else {}
            dist_res = sc._run(sc._walk_async(dist_oid)) if dist_oid else {}
            model_oid = oids.get('onu_model')
            model_res = sc._run(sc._walk_async(model_oid)) if model_oid else {}
            tx_oid = oids.get('onu_tx')
            tx_res = sc._run(sc._walk_async(tx_oid)) if tx_oid else {}
            optic_scale = None
            if vendor == 'hsgq':
                # Laporan lapangan: indeks optik HSGQ ber-ekor ('16777472.0.0')
                # sedangkan tabel status/jarak '16777472' → redaman N/A.
                sn_res, name_res, status_res, rx_res, dist_res, tx_res, model_res = (
                    _norm_index_keys(r) for r in (sn_res, name_res, status_res, rx_res, dist_res, tx_res, model_res))
                tx_res = self._hsgq_tx_column(sc, oids, tx_res)
                optic_scale = _centi_dbm   # nilai mentah = dBm × 100

            all_keys = list(dict.fromkeys(list(status_res.keys()) + list(sn_res.keys()) + list(name_res.keys())))
            for key in all_keys:
                slot, port, onu_id = parse_onu_suffix(key)
                if vendor == 'hsgq' and str(key).isdigit() and int(key) > 0x01000000:
                    # Indeks HSGQ berbasis nol: ONU pertama tiap PON = 0. parse_onu_suffix menaikkannya
                    # jadi 1 sehingga bentrok dengan ONU kedua (satu ONU per PON hilang dari NMS).
                    onu_id = int(key) & 0xFF
                serial = format_mac_or_sn(sn_res.get(key))
                name = str(name_res.get(key, '') or '').strip()

                raw_st = status_res.get(key, 0)
                try:
                    st_int = int(raw_st)
                except Exception:
                    st_int = 1 if str(raw_st).strip().lower() in ('1', 'up', 'online', 'working') else 0

                if st_int == 1 or (vendor == 'bdcom' and st_int == 3):
                    status = 'online'
                else:
                    status = 'offline'

                rx_dbm = (optic_scale or parse_optical_dbm)(rx_res.get(key))
                dist_val = None
                if key in dist_res:
                    try:
                        d = int(float(str(dist_res[key]).split()[0]))
                        if d >= 0:
                            dist_val = d
                    except Exception:
                        pass

                onu_index = slot * 100000 + port * 1000 + onu_id
                onus.append({
                    'frame': 1,
                    'slot': slot,
                    'port': port,
                    'onu_id': onu_id,
                    'onu_index': onu_index,
                    'serial_number': serial or f'{vendor.upper()}-{slot}-{port}-{onu_id}',
                    'name': name or f'ONU_{slot}/{port}:{onu_id}',
                    'description': name,
                    'status': status,
                    'oper_state': 4 if status == 'online' else 2,
                    'reg_status': 1,
                    'rx_power': rx_dbm if status == 'online' else None,
                    'onu_rx_power': rx_dbm if status == 'online' else None,
                    'tx_power': (optic_scale or parse_optical_dbm)(tx_res.get(key)) if status == 'online' else None,
                    'distance': dist_val,
                    'actual_type': str(model_res.get(key, '') or '').strip(),
                    'last_dereg_reason': '',
                    'pppoe': '',
                })
            sc.close()
        except Exception as e:
            logger.error(f"[{self.olt.vendor}:{self.olt.name}] collect_onus failed: {e}")
        return onus

    def poll_olt(self, progress_cb=None, light=False) -> dict:
        """Full or light SNMP poll for non-ZTE OLT."""
        def report(pct, msg):
            if progress_cb:
                progress_cb(pct, msg)
            logger.info(f"  [{self.olt.vendor} {pct}%] {msg}")

        result = {
            'system': {},
            'onus': [],
            'chassis': {},
            'pon_ports': [],
            'uplinks': [],
            'success': False,
            'errors': [],
            'snmp_ok': False,
            'telnet_ok': False,
        }

        if not self.olt.snmp_enabled:
            result['errors'].append('SNMP harus diaktifkan untuk OLT ini')
            return result

        try:
            from snmp_core import SNMPCollector
            report(10, f'Menghubungi SNMP OLT ({self.olt.ip_address})...')
            sc = SNMPCollector(self.olt.ip_address, self.olt.snmp_community or 'public', self.olt.snmp_port or 161)

            sys_info = sc.collect_system_info()
            result['system'] = sys_info

            report(30, 'Mengambil daftar ONU & sinyal optik via SNMP...')
            onus = self.collect_onus()
            result['onus'] = onus

            if not sys_info.get('uptime') and not sys_info.get('description') and not onus:
                result['errors'].append(f'SNMP timeout ke {self.olt.ip_address}:{self.olt.snmp_port or 161}')
                sc.close()
                return result

            result['snmp_ok'] = True
            report(75, f'Terbaca {len(onus)} ONU')

            if not light:
                discovered_ports = sorted({o['port'] for o in onus} | set(range(1, self._default_pon_count() + 1)))
                pon_ports = []
                for pnum in discovered_ports:
                    pon_ports.append({
                        'port_number': pnum,
                        'port_name': f'{self.pon_port_prefix}{pnum}',
                        'admin_status': 'up',
                        'name': f'PON 0/{pnum}',
                        'description': '',
                        'onu_count': sum(1 for o in onus if o['port'] == pnum),
                        'onu_online': sum(1 for o in onus if o['port'] == pnum and o['status'] == 'online'),
                        'onu_offline': sum(1 for o in onus if o['port'] == pnum and o['status'] != 'online'),
                    })
                result['pon_ports'] = pon_ports
                result['chassis'] = {
                    'temperature': None,
                    'fans': [],
                    'cards': [{
                        'slot': 1,
                        'type': 'ETGH',
                        'status': 'inservice',
                        'port_count': len(pon_ports),
                    }],
                }

            result['success'] = True
            report(98, 'Sinkronisasi selesai')
            sc.close()
        except Exception as e:
            result['errors'].append(f'SNMP: {str(e)}')
            logger.error(f"[{self.olt.vendor}:{self.olt.name}] poll_olt failed: {e}")

        return result
