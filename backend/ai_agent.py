"""AI agent NMS (baca-saja) — tanya jawab status jaringan lewat WhatsApp/Telegram/web.

Provider:
  * anthropic — Claude API (https://api.anthropic.com), kunci dari console.anthropic.com
  * openai    — endpoint OpenAI-compatible (OpenAI, Gemini, OpenRouter, Ollama, dll.)

Agent hanya punya tool BACA dari database NMS (tanpa perintah ke OLT, tanpa
mengubah data). Pengirim WhatsApp/Telegram wajib terdaftar (whitelist atau
nomor HP user aktif yang punya izin 'ai_agent').
"""
import json
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone, timedelta

import httpx

from extensions import logger
from models import db, SystemConfig, ONU, OLT, Notification, User, encrypt_field, decrypt_field

PERM = 'ai_agent'
MAX_TOOL_ROUNDS = 6
HISTORY_TURNS = 8
HISTORY_TTL = 30 * 60
REQUEST_TIMEOUT = 90
TEST_TIMEOUT = 60
MODELS_TIMEOUT = 15  # tahap 1 tes koneksi: daftar model (cepat, tanpa generate)

DEFAULTS = {
    'ai_enabled': '0',
    'ai_provider': 'anthropic',
    'ai_base_url': '',
    'ai_model': '',
    'ai_max_tokens': '1024',
    'ai_allowed_senders': '',   # nomor WA / chat id Telegram, pisah koma/baris
    'ai_channel_whatsapp': '1',
    'ai_channel_telegram': '0',
    'ai_stt_base_url': '',      # transkripsi suara (OpenAI-compatible /audio/transcriptions)
    'ai_stt_model': '',
}
STT_DEFAULT_BASE = 'https://api.openai.com/v1'
STT_DEFAULT_MODEL = 'whisper-1'
STT_TIMEOUT = 60
STT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_MODEL = {'anthropic': 'claude-haiku-5-5', 'openai': 'gpt-4o-mini'}
DEFAULT_BASE = {'anthropic': 'https://api.anthropic.com', 'openai': 'https://api.openai.com/v1'}


# Model yang sudah dipensiunkan penyedia → penggantinya. Config lama yang
# tersimpan otomatis dipindahkan (sekali, lalu disimpan) supaya user tidak
# terjebak error 404 setelah update.
RETIRED_MODELS = {
    'generativelanguage.googleapis.com': {'gemini-2.5-flash': 'gemini-3.8-flash'},
}


def _upgrade_retired_model(cfg):
    for host, mapping in RETIRED_MODELS.items():
        if host in (cfg.get('ai_base_url') or '') and cfg.get('ai_model') in mapping:
            new = mapping[cfg['ai_model']]
            try:
                row = SystemConfig.query.filter_by(key='ai_model').first()
                if row:
                    row.value = new
                    db.session.commit()
            except Exception:
                db.session.rollback()
            cfg['ai_model'] = new
    return cfg


# ─────────────────────────────── konfigurasi ────────────────────────────────

def get_config(include_key=False):
    rows = {r.key: r.value for r in SystemConfig.query.filter(SystemConfig.key.like('ai_%')).all()}
    cfg = {k: rows.get(k, v) or v for k, v in DEFAULTS.items()}
    provider = cfg['ai_provider'] if cfg['ai_provider'] in DEFAULT_MODEL else 'anthropic'
    cfg['ai_provider'] = provider
    cfg['ai_model'] = cfg['ai_model'] or DEFAULT_MODEL[provider]
    cfg['ai_base_url'] = (cfg['ai_base_url'] or DEFAULT_BASE[provider]).rstrip('/')
    _upgrade_retired_model(cfg)
    key = decrypt_field(rows.get('ai_api_key_enc', '') or '')
    cfg['has_key'] = bool(key)
    stt_key = decrypt_field(rows.get('ai_stt_key_enc', '') or '')
    cfg['has_stt_key'] = bool(stt_key)
    if include_key:
        cfg['api_key'] = key
        cfg['stt_api_key'] = stt_key
    return cfg


def save_config(data):
    def put(k, v):
        row = SystemConfig.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(SystemConfig(key=k, value=v))
    for k in DEFAULTS:
        if k in data:
            v = data[k]
            if isinstance(v, bool):
                v = '1' if v else '0'
            put(k, str(v).strip()[:2000])
    if data.get('api_key'):
        put('ai_api_key_enc', encrypt_field(str(data['api_key']).strip()))
    if data.get('clear_api_key'):
        put('ai_api_key_enc', '')
    if data.get('stt_api_key'):
        put('ai_stt_key_enc', encrypt_field(str(data['stt_api_key']).strip()))
    if data.get('clear_stt_api_key'):
        put('ai_stt_key_enc', '')
    db.session.commit()


def _transcribe_gemini(cfg, audio_bytes, content_type, lang):
    """Google Gemini: kirim audio inline ke generateContent memakai kunci & model AI utama."""
    import base64
    if not audio_bytes:
        return False, 'Rekaman kosong'
    if len(audio_bytes) > STT_MAX_BYTES:
        return False, 'Rekaman terlalu besar'
    model = cfg['ai_stt_model'] or cfg['ai_model']
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    prompt = ('Transkripsikan ucapan pada audio ini persis apa adanya dalam bahasa '
              + ('Inggris' if (lang or 'id').lower().startswith('en') else 'Indonesia')
              + '. Balas hanya dengan teks transkripsi, tanpa komentar. Jika tidak ada ucapan, balas kosong.')
    body = {'contents': [{'parts': [{'text': prompt},
                                    {'inline_data': {'mime_type': (content_type or 'audio/wav').split(';')[0],
                                                     'data': base64.b64encode(audio_bytes).decode()}}]}],
            'generationConfig': {'temperature': 0}}
    try:
        r = httpx.post(url, json=body, headers={'x-goog-api-key': cfg['api_key']}, timeout=STT_TIMEOUT)
    except httpx.HTTPError as e:
        logger.warning('stt gemini gagal: %s', type(e).__name__)
        return False, 'Layanan Gemini tidak terjangkau'
    if r.status_code != 200:
        logger.warning('stt gemini http %s', r.status_code)
        return False, f'Gemini menolak permintaan transkripsi (HTTP {r.status_code}). Cek kunci/model.'
    try:
        parts = r.json()['candidates'][0]['content']['parts']
        text = ''.join(p.get('text', '') for p in parts).strip()
    except (ValueError, KeyError, IndexError, TypeError):
        return False, 'Respons Gemini tidak valid'
    return (True, text) if text else (False, 'Tidak ada ucapan terdeteksi')


def transcribe(audio_bytes, filename='voice.webm', content_type='audio/webm', lang='id'):
    """Ubah rekaman suara jadi teks lewat endpoint /audio/transcriptions (OpenAI-compatible).

    Kunci: kunci STT khusus; bila kosong dan penyedia utama OpenAI-compatible
    dengan base yang sama, pakai kunci AI utama. Return (ok, teks_atau_pesan)."""
    cfg = get_config(include_key=True)
    if (not cfg['ai_stt_base_url'] and not cfg.get('stt_api_key')
            and 'generativelanguage.googleapis.com' in cfg['ai_base_url'] and cfg.get('api_key')):
        return _transcribe_gemini(cfg, audio_bytes, content_type, lang)
    base = (cfg['ai_stt_base_url'] or STT_DEFAULT_BASE).rstrip('/')
    model = cfg['ai_stt_model'] or STT_DEFAULT_MODEL
    key = cfg.get('stt_api_key') or ''
    if not key and cfg['ai_provider'] == 'openai' and cfg['ai_base_url'].rstrip('/') == base:
        key = cfg.get('api_key') or ''
    if not key and 'localhost' not in base and '127.0.0.1' not in base:
        return False, 'Kunci API transkripsi suara belum diisi (Pengaturan AI Agent → Suara).'
    if not audio_bytes:
        return False, 'Rekaman kosong'
    if len(audio_bytes) > STT_MAX_BYTES:
        return False, 'Rekaman terlalu besar'
    headers = {'authorization': f'Bearer {key}'} if key else {}
    data = {'model': model, 'response_format': 'json'}
    if lang:
        data['language'] = lang[:2].lower()
    try:
        r = httpx.post(f'{base}/audio/transcriptions', headers=headers, data=data,
                       files={'file': (filename, audio_bytes, content_type)}, timeout=STT_TIMEOUT)
    except httpx.HTTPError as e:
        logger.warning('stt gagal: %s', type(e).__name__)
        return False, 'Layanan transkripsi tidak terjangkau'
    if r.status_code != 200:
        logger.warning('stt http %s', r.status_code)
        return False, f'Transkripsi ditolak penyedia (HTTP {r.status_code}). Cek kunci/model/alamat.'
    try:
        text = (r.json().get('text') or '').strip()
    except ValueError:
        return False, 'Respons transkripsi tidak valid'
    return (True, text) if text else (False, 'Tidak ada ucapan terdeteksi')


def _digits(s):
    return ''.join(ch for ch in str(s or '') if ch.isdigit())


def _norm_phone(s):
    d = _digits(s)
    if d.startswith('0'):
        d = '62' + d[1:]
    return d


def sender_allowed(channel, sender):
    """Pengirim boleh bertanya? WA: whitelist atau nomor HP user aktif ber-izin."""
    cfg = get_config()
    allowed = [x.strip() for x in cfg['ai_allowed_senders'].replace('\n', ',').split(',') if x.strip()]
    if channel == 'telegram':
        return str(sender).strip() in allowed
    phone = _norm_phone(sender)
    if not phone:
        return False
    if phone in {_norm_phone(a) for a in allowed}:
        return True
    for u in User.query.filter(User.phone.isnot(None), User.phone != '').all():
        if _norm_phone(u.phone) == phone and getattr(u, 'is_active', True) and \
                (u.is_super_admin or u.has_permission(PERM)):
            return True
    return False


# ─────────────────────────────────── tools ──────────────────────────────────

def _iso(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone(timedelta(hours=7))).strftime('%Y-%m-%d %H:%M WIB')


def _onu_brief(o):
    prefix = 'epon-onu' if o.card == 'epon' else 'gpon-onu'
    return {
        'id': o.id, 'name': o.name, 'pppoe': o.pppoe or None,
        'olt': o.olt.name if o.olt else o.olt_id,
        'interface': f'{prefix}_{o.frame}/{o.slot}/{o.port}:{o.onu_id}',
        'status': o.status, 'rx_power_dbm': o.rx_power,
        'serial': o.serial_number,
    }


def tool_summary(_args):
    out = []
    from helpers import onu_counts_by_olt
    live = onu_counts_by_olt()
    zero = {'total': 0, 'online': 0, 'los': 0, 'dyinggasp': 0, 'offline': 0}
    for olt in OLT.query.order_by(OLT.name).all():
        lc = live.get(olt.id, zero)
        out.append({
            'olt': olt.name, 'vendor': olt.vendor, 'online': bool(olt.is_online),
            'connection': olt.connection_status, 'temperature_c': olt.temperature,
            'onu_total': lc['total'], 'onu_online': lc['online'],
            'onu_offline': lc['offline'], 'onu_los': lc['los'],
            'onu_dying_gasp': lc['dyinggasp'], 'last_sync': _iso(olt.last_sync),
        })
    return {'olts': out}


def tool_search_onu(args):
    q = str(args.get('query') or '').strip()
    limit = max(1, min(int(args.get('limit') or 10), 25))
    if len(q) < 2:
        return {'error': 'query minimal 2 karakter'}
    like = f'%{q}%'
    rows = ONU.query.filter(db.or_(
        ONU.name.ilike(like), ONU.pppoe.ilike(like), ONU.serial_number.ilike(like),
        ONU.description.ilike(like))).limit(limit).all()
    return {'count': len(rows), 'onus': [_onu_brief(o) for o in rows]}


def tool_onu_detail(args):
    o = db.session.get(ONU, int(args.get('onu_id') or 0))
    if not o:
        return {'error': 'ONU tidak ditemukan'}
    d = _onu_brief(o)
    d.update({
        'description': o.description, 'tx_power_dbm': o.tx_power,
        'onu_rx_power_dbm': o.onu_rx_power, 'distance_m': o.distance,
        'last_down_reason': o.last_dereg_reason, 'model': o.actual_type or o.onu_type,
        'last_online': _iso(o.last_online), 'last_offline': _iso(o.last_offline),
        'last_seen': _iso(o.last_seen),
        'teknisi': (o.technician.full_name or o.technician.username) if o.technician else None,
        'odp': (f"{o.odp_port.odp.name} port {o.odp_port.port_number}"
                if getattr(o, 'odp_port', None) and getattr(o.odp_port, 'odp', None) else None),
    })
    return d


def tool_problem_onus(args):
    limit = max(1, min(int(args.get('limit') or 15), 40))
    q = ONU.query.filter(ONU.status != 'online')
    if args.get('olt'):
        q = q.join(OLT, ONU.olt_id == OLT.id).filter(OLT.name.ilike(f"%{args['olt']}%"))
    rows = q.order_by(ONU.last_offline.desc().nullslast()).limit(limit).all()
    weak = []
    if args.get('include_weak_signal', True):
        weak = ONU.query.filter(ONU.status == 'online', ONU.rx_power.isnot(None),
                                ONU.rx_power < -27).order_by(ONU.rx_power).limit(limit).all()
    return {
        'not_online': [dict(_onu_brief(o), last_offline=_iso(o.last_offline),
                            reason=o.last_dereg_reason) for o in rows],
        'weak_signal_below_-27dbm': [_onu_brief(o) for o in weak],
    }


def tool_recent_alerts(args):
    hours = max(1, min(int(args.get('hours') or 24), 168))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = (Notification.query.filter(Notification.created_at >= since)
            .order_by(Notification.created_at.desc()).limit(25).all())
    return {'hours': hours, 'alerts': [
        {'time': _iso(n.created_at), 'severity': n.severity, 'category': n.category,
         'title': n.title, 'message': (n.message or '')[:300]} for n in rows]}


def tool_incidents(args):
    """Insiden gangguan massal (ODP/ODC/JC/OTB) — aktif, atau yang baru selesai."""
    import json as _json
    from models import Incident, User
    status = str(args.get('status') or 'active')
    q = Incident.query
    if status == 'active':
        q = q.filter(Incident.status.in_(('open', 'acknowledged', 'en_route', 'on_site')))
    rows = q.order_by(Incident.opened_at.desc()).limit(max(1, min(int(args.get('limit') or 10), 25))).all()
    out = []
    for i in rows:
        names = []
        for part in (i.assigned_user_ids or '').split(','):
            if part.strip().isdigit():
                u = db.session.get(User, int(part))
                if u:
                    names.append(u.full_name or u.username)
        out.append({'id': i.id, 'titik': f'{i.node_type.upper()} {i.node_name}', 'status': i.status,
                    'dugaan_penyebab': {'power': 'listrik padam', 'fiber': 'kabel putus'}.get(i.cause, 'campuran'),
                    'terdampak': i.affected_count, 'dibuka': _iso(i.opened_at),
                    'diterima_oleh': i.acknowledged_by or None, 'penanggung_jawab': names or None,
                    'selesai': _iso(i.resolved_at), 'penyebab_akhir': i.resolution_note or None,
                    'jumlah_onu_tercatat': len(_json.loads(i.affected_onu_ids or '[]'))})
    return {'incidents': out}


# ── alat tambahan: FTTH, OLT, trafik, riwayat, MikroTik, TR069 (baca-saja) ──

_NODE_LABEL = {'otb': 'OTB', 'jc': 'JC', 'odc': 'ODC', 'odp': 'ODP'}


def _maps(lat, lng):
    return f'https://maps.google.com/?q={lat},{lng}' if lat is not None and lng is not None else None


def _node_brief(t, n):
    return {'type': _NODE_LABEL.get(t, t), 'id': n.id, 'name': n.name,
            'location': getattr(n, 'location', '') or None, 'maps': _maps(n.latitude, n.longitude)}


def _chain(t, node):
    """Jalur ke hulu: ODP → ODC/JC → OTB (urut dari yang terdekat)."""
    from ftth_topology import parents_of, get_node
    out, seen, cur = [], set(), (t, node)
    for _ in range(25):
        ps = parents_of(cur[0], cur[1])
        if not ps or ps[0] in seen:
            break
        seen.add(ps[0])
        n = get_node(*ps[0])
        if not n:
            break
        out.append(_node_brief(ps[0][0], n))
        cur = (ps[0][0], n)
    return out


def _resolve_onu(args):
    if args.get('onu_id'):
        return db.session.get(ONU, int(args['onu_id']))
    q = str(args.get('query') or '').strip()
    if len(q) >= 2:
        like = f'%{q}%'
        return ONU.query.filter(db.or_(ONU.name.ilike(like), ONU.pppoe.ilike(like),
                                       ONU.serial_number.ilike(like))).first()
    return None


def tool_onu_location(args):
    from ftth_topology import get_node
    o = _resolve_onu(args)
    if not o:
        return {'error': 'ONU tidak ditemukan (beri onu_id atau query)'}
    out = {'onu': _onu_brief(o),
           'teknisi': (o.technician.full_name or o.technician.username) if o.technician else None}
    port = getattr(o, 'odp_port', None)
    if not port:
        out['odp'] = 'ONU belum dipetakan ke port ODP mana pun di FTTH.'
        return out
    odp = get_node('odp', port.odp_id)
    out['odp'] = dict(_node_brief('odp', odp), port=port.port_number) if odp else None
    out['pelanggan'] = {'nama': port.customer_name or None, 'hp': port.customer_phone or None,
                        'kabel_drop_m': port.cable_length_meters}
    if odp:
        out['jalur_ke_hulu'] = _chain('odp', odp)
    return out


def tool_ftth_node(args):
    """Cari titik FTTH (OTB/JC/ODC/ODP) per nama; satu hasil → detail lengkap."""
    from ftth_topology import NODE_MODELS, collect_downstream_onus
    from models import FTTHODPPort, Incident
    q = str(args.get('name') or '').strip()
    types = [args['type'].lower()] if str(args.get('type') or '').lower() in NODE_MODELS else list(NODE_MODELS)
    if len(q) < 1:
        return {'error': 'isi name'}
    hits = []
    for t in types:
        m = NODE_MODELS[t]
        exact = m.query.filter(db.func.lower(m.name) == q.lower()).all()
        rows = exact or m.query.filter(db.or_(m.name.ilike(f'%{q}%'), m.location.ilike(f'%{q}%'))).limit(10).all()
        hits += [(t, n) for n in rows]
    if not hits:
        return {'error': f'titik FTTH "{q}" tidak ditemukan'}
    if len(hits) > 1:
        return {'count': len(hits), 'matches': [_node_brief(t, n) for t, n in hits[:15]],
                'hint': 'pilih satu nama lalu panggil lagi'}
    t, n = hits[0]
    onus = collect_downstream_onus(t, n.id)
    status = {}
    for o in onus:
        status[o.status or 'unknown'] = status.get(o.status or 'unknown', 0) + 1
    d = dict(_node_brief(t, n), model=getattr(n, 'model', '') or None,
             splitter=getattr(n, 'splitter_model', '') or None, description=n.description or None,
             jalur_ke_hulu=_chain(t, n), onu_hilir_total=len(onus), onu_hilir_status=status,
             onu_tidak_online=[_onu_brief(o) for o in onus if o.status != 'online'][:20])
    if t == 'odp':
        ports = FTTHODPPort.query.filter_by(odp_id=n.id).order_by(FTTHODPPort.port_number).all()
        d['port_total'] = n.total_ports
        d['port_terpakai'] = sum(1 for p in ports if p.onu_id or p.status == 'used')
        d['ports'] = [{'port': p.port_number, 'status': p.status, 'pelanggan': p.customer_name or None,
                       'onu': p.onu.name if p.onu else None, 'onu_status': p.onu.status if p.onu else None}
                      for p in ports]
    inc = Incident.query.filter_by(node_type=t, node_id=n.id).filter(
        Incident.status.in_(('open', 'acknowledged', 'en_route', 'on_site'))).first()
    d['insiden_aktif'] = {'id': inc.id, 'status': inc.status, 'terdampak': inc.affected_count} if inc else None
    return d


def tool_ftth_free_ports(args):
    """ODP yang masih punya port kosong (untuk pasang baru)."""
    from models import FTTHODP, FTTHODPPort
    q = str(args.get('query') or '').strip()
    limit = max(1, min(int(args.get('limit') or 10), 30))
    odps = FTTHODP.query
    if q:
        odps = odps.filter(db.or_(FTTHODP.name.ilike(f'%{q}%'), FTTHODP.location.ilike(f'%{q}%')))
    out = []
    for odp in odps.all():
        ports = FTTHODPPort.query.filter_by(odp_id=odp.id).all()
        used = {p.port_number for p in ports if p.onu_id or p.status == 'used'}
        free = [i for i in range(1, (odp.total_ports or 0) + 1) if i not in used]
        if free:
            out.append(dict(_node_brief('odp', odp), port_kosong=free, jumlah_kosong=len(free)))
    out.sort(key=lambda x: -x['jumlah_kosong'])
    return {'count': len(out), 'odps': out[:limit]}


def _find_olt(name):
    if not name:
        return None
    return OLT.query.filter(OLT.name.ilike(f'%{name}%')).first()


def tool_olt_detail(args):
    """Port PON (jumlah ONU), uplink (status, utilisasi, error), kipas, suhu."""
    from models import OLTPort, OLTUplink, Fan
    olt = _find_olt(args.get('olt'))
    if not olt:
        return {'error': 'OLT tidak ditemukan', 'olts': [o.name for o in OLT.query.all()]}
    pons = OLTPort.query.filter_by(olt_id=olt.id).order_by(OLTPort.port_number).all()
    ups = OLTUplink.query.filter_by(olt_id=olt.id).order_by(OLTUplink.port_number).all()
    fans = Fan.query.filter_by(olt_id=olt.id).order_by(Fan.fan_number).all()
    return {
        'olt': olt.name, 'ip': olt.ip_address, 'vendor': olt.vendor, 'model': olt.model,
        'firmware': olt.firmware_version, 'temperature_c': olt.temperature,
        'online': bool(olt.is_online), 'last_sync': _iso(olt.last_sync),
        'pon_ports': [{'port': p.port_name or p.port_interface, 'nama': p.name or None,
                       'admin': p.admin_status, 'onu': p.onu_count, 'online': p.onu_online,
                       'offline': p.onu_offline, 'sfp_tx': p.sfp_tx_power or None,
                       'sfp_temp': p.sfp_temperature or None} for p in pons],
        'uplinks': [{'port': u.port_name, 'speed': u.speed, 'admin': u.admin_status, 'oper': u.oper_status,
                     'desc': u.description or None, 'in': u.input_rate, 'out': u.output_rate,
                     'util_in': u.input_utilization, 'util_out': u.output_utilization,
                     'crc_errors': u.crc_errors, 'dropped': u.dropped} for u in ups],
        'fans': [{'fan': f.fan_number, 'status': f.status, 'rpm': f.rpm} for f in fans],
    }


def tool_traffic(args):
    """Trafik per port (Mbps) dari log yang sudah tersimpan: rata-rata & puncak."""
    from models import TrafficLog, TrafficLogHourly
    hours = max(1, min(int(args.get('hours') or 24), 24 * 30))
    olt = _find_olt(args.get('olt'))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    ptype = args.get('port_type') if args.get('port_type') in ('uplink', 'pon') else None
    agg = {}
    if hours <= 3:
        q = TrafficLog.query.filter(TrafficLog.recorded_at >= since)
        if olt:
            q = q.filter(TrafficLog.olt_id == olt.id)
        if ptype:
            q = q.filter(TrafficLog.port_type == ptype)
        for r in q.all():
            a = agg.setdefault((r.olt_id, r.port_name), {'rx': [], 'tx': [], 'rxp': 0, 'txp': 0, 'type': r.port_type})
            a['rx'].append(r.rx_mbps or 0); a['tx'].append(r.tx_mbps or 0)
            a['rxp'] = max(a['rxp'], r.rx_mbps or 0); a['txp'] = max(a['txp'], r.tx_mbps or 0)
    else:
        q = TrafficLogHourly.query.filter(TrafficLogHourly.hour_start >= since)
        if olt:
            q = q.filter(TrafficLogHourly.olt_id == olt.id)
        if ptype:
            q = q.filter(TrafficLogHourly.port_type == ptype)
        for r in q.all():
            a = agg.setdefault((r.olt_id, r.port_name), {'rx': [], 'tx': [], 'rxp': 0, 'txp': 0, 'type': r.port_type})
            a['rx'].append(r.rx_mbps_avg or 0); a['tx'].append(r.tx_mbps_avg or 0)
            a['rxp'] = max(a['rxp'], r.rx_mbps_peak or 0); a['txp'] = max(a['txp'], r.tx_mbps_peak or 0)
    names = {o.id: o.name for o in OLT.query.all()}
    rows = [{'olt': names.get(k[0], k[0]), 'port': k[1], 'type': a['type'],
             'rx_avg_mbps': round(sum(a['rx']) / len(a['rx']), 1), 'tx_avg_mbps': round(sum(a['tx']) / len(a['tx']), 1),
             'rx_peak_mbps': round(a['rxp'], 1), 'tx_peak_mbps': round(a['txp'], 1)}
            for k, a in agg.items() if a['rx']]
    rows.sort(key=lambda r: -(r['rx_peak_mbps'] + r['tx_peak_mbps']))
    if not rows:
        return {'hours': hours, 'ports': [], 'note': 'belum ada data trafik pada rentang ini'}
    return {'hours': hours, 'ports': rows[:30]}


def tool_onu_history(args):
    """Riwayat status ONU (putus/nyambung) dan tren redaman harian."""
    from models import OnuStatusHistory, OnuRxHourly
    o = _resolve_onu(args)
    if not o:
        return {'error': 'ONU tidak ditemukan (beri onu_id atau query)'}
    days = max(1, min(int(args.get('days') or 7), 30))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    hist = (OnuStatusHistory.query.filter(OnuStatusHistory.onu_id == o.id, OnuStatusHistory.created_at >= since)
            .order_by(OnuStatusHistory.created_at.desc()).limit(30).all())
    daily = {}
    for r in OnuRxHourly.query.filter(OnuRxHourly.onu_id == o.id, OnuRxHourly.hour >= since).all():
        dkey = _iso(r.hour)[:10]
        d = daily.setdefault(dkey, {'min': None, 'max': None, 'sum': 0.0, 'n': 0})
        if r.rx_min is not None:
            d['min'] = r.rx_min if d['min'] is None else min(d['min'], r.rx_min)
        if r.rx_max is not None:
            d['max'] = r.rx_max if d['max'] is None else max(d['max'], r.rx_max)
        if r.rx_avg is not None:
            d['sum'] += r.rx_avg; d['n'] += 1
    return {
        'onu': _onu_brief(o), 'days': days,
        'jumlah_putus': sum(1 for h in hist if h.new_status != 'online'),
        'perubahan_status': [{'waktu': _iso(h.created_at), 'dari': h.old_status, 'ke': h.new_status,
                              'alasan': h.dereg_reason or None, 'rx': h.rx_power} for h in hist],
        'rx_harian_dbm': [{'tanggal': k, 'min': v['min'], 'max': v['max'],
                           'avg': round(v['sum'] / v['n'], 2) if v['n'] else None}
                          for k, v in sorted(daily.items())],
    }


def tool_mikrotik(args):
    """Status PPPoE & ping pelanggan dari MikroTik (data poller tersimpan).
    Tanpa onu_id/query → ringkasan per router."""
    from models import MikrotikDevice, OnuLinkState, PppoeSessionEvent
    routers = {m.id: m for m in MikrotikDevice.query.all()}
    if args.get('onu_id') or args.get('query'):
        o = _resolve_onu(args)
        if not o:
            return {'error': 'ONU tidak ditemukan'}
        s = OnuLinkState.query.filter_by(onu_id=o.id).first()
        if not s:
            return {'onu': _onu_brief(o), 'pppoe': 'belum ada data PPPoE untuk ONU ini (belum terhubung ke MikroTik)'}
        r = routers.get(s.mikrotik_id)
        return {'onu': _onu_brief(o), 'router': r.name if r else None,
                'pppoe_user': s.pppoe_user or None, 'ip': s.pppoe_ip or None,
                'sesi_aktif': bool(s.session_up), 'uptime': s.session_uptime or None,
                'mac': s.caller_id or None, 'ping_ms': s.rtt_ms, 'loss_pct': s.loss_pct,
                'kondisi_link': s.link_state, 'dicek': _iso(s.checked_at),
                'putus_24_jam': PppoeSessionEvent.query.filter(
                    PppoeSessionEvent.onu_id == o.id, PppoeSessionEvent.event.in_(('down', 'reconnect')),
                    PppoeSessionEvent.at >= datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)).count()}
    out = []
    for r in routers.values():
        q = OnuLinkState.query.filter_by(mikrotik_id=r.id)
        out.append({'router': r.name, 'host': r.host, 'aktif': bool(r.enabled), 'terhubung': bool(r.last_ok),
                    'cpu_pct': r.cpu_load, 'ram_pct': r.mem_used_pct, 'suhu_c': r.temperature,
                    'uptime': r.ros_uptime or None, 'versi': r.ros_version or None,
                    'error': r.last_error or None, 'dicek': _iso(r.last_polled_at),
                    'pppoe_up': q.filter_by(session_up=True).count(),
                    'pppoe_down': q.filter_by(session_up=False).count()})
    down = (OnuLinkState.query.filter_by(session_up=False).join(ONU, OnuLinkState.onu_id == ONU.id)
            .filter(ONU.status == 'online').limit(15).all())
    return {'routers': out,
            'onu_online_tapi_pppoe_putus': [dict(_onu_brief(db.session.get(ONU, s.onu_id)),
                                                 pppoe_user=s.pppoe_user or None) for s in down]}


def tool_mikrotik_security(args):
    """Keamanan router MikroTik: percobaan login gagal (brute force), IP penyerang + ISP/negara,
    login berhasil terbaru, perubahan akun user, alert keamanan aktif. Data dari log router (poller)."""
    import mikrotik_security
    hours = max(1, min(int(args.get('hours') or 24), 720))
    dev_id = None
    if args.get('router'):
        from models import MikrotikDevice
        q = str(args['router']).lower()
        cands = [m for m in MikrotikDevice.query.all() if q in (m.name or '').lower() or q == (m.host or '').lower()]
        if not cands:
            return {'error': f'Router "{args["router"]}" tidak ditemukan'}
        dev_id = cands[0].id
    d = mikrotik_security.summary(hours=hours, device_id=dev_id, limit=25)
    for a in d['attackers']:
        info = a.pop('info', None) or {}
        a['asal'] = info.get('scope') or ' · '.join(x for x in (
            ' '.join(y for y in (info.get('asn'), info.get('as_name')) if y),
            ', '.join(y for y in (info.get('city'), info.get('country') or info.get('country_code')) if y)) if x) or None
    for r in d['routers']:
        au = r.get('audit') or {}
        if au.get('findings'):
            au['findings'] = [{'tingkat': f['severity'], 'masalah': f['title'], 'perbaikan': f.get('fix', '')}
                              for f in au['findings']]
    for g in d.get('fw_lists', []):
        g['recent'] = [{k: v for k, v in x.items() if k != 'info'} for x in g['recent'][:8]]
    d['catatan'] = ('fails = login gagal; attackers = IP sumber login gagal; alerts kind: bruteforce, distributed, '
                    'success_after_fail (login berhasil setelah gagal — paling berbahaya), new_ip, user_change, '
                    'fw_list (IP masuk address-list firewall nms-*, mis. port scan/SYN flood; daftar *-lan = dari '
                    'jaringan lokal/pelanggan), audit (temuan kritis audit konfigurasi). routers[].audit = skor 0-100 '
                    '& temuan audit konfigurasi. NMS hanya membaca router; blokir IP/perbaikan dilakukan admin di RouterOS.')
    return d


def tool_diagnose(args):
    """Diagnosis otomatis pelanggan: gabungan status ONU, redaman, PPPoE/ping,
    riwayat putus 24 jam, dan insiden FTTH di jalurnya."""
    from diagnosis import diagnose_onu
    o = _resolve_onu(args)
    if not o:
        return {'error': 'ONU tidak ditemukan (beri onu_id atau query)'}
    d = diagnose_onu(o)
    d['onu'] = _onu_brief(o)
    return d


def tool_tr069(args):
    """Info perangkat TR069 dari GenieACS (live, baca-saja): firmware, uptime,
    WAN/PPPoE, SSID, jumlah klien WiFi, terakhir lapor. Tidak menampilkan password."""
    from models import GenieacsDeviceMap
    import genieacs_client
    if not genieacs_client.configured():
        return {'tr069': 'GenieACS eksternal tidak dikonfigurasi (opsional). Pakai tool acs_native untuk data modem '
                         '(Native ACS bawaan NMS).'}
    if not args.get('onu_id') and not args.get('query'):
        hours, stale = genieacs_client.stale_devices()
        faults = genieacs_client.fetch_faults(limit=50)
        return {'modem_tidak_lapor': {'lebih_dari_jam': hours, 'jumlah': len(stale), 'onu': stale[:15]},
                'fault_genieacs': {'jumlah': len(faults),
                                   'contoh': [{'device': f['device'], 'code': f['code'], 'pesan': f['message']}
                                              for f in faults[:10]]}}
    o = _resolve_onu(args)
    if not o:
        return {'error': 'ONU tidak ditemukan (beri onu_id atau query)'}
    m = GenieacsDeviceMap.query.filter_by(onu_id=o.id).first()
    if not m:
        return {'onu': _onu_brief(o), 'tr069': 'ONU belum terpetakan ke perangkat GenieACS'}
    p = genieacs_client.get_device_params(m.device_id)
    if not p:
        return {'onu': _onu_brief(o), 'error': 'GenieACS tidak bisa dihubungi atau perangkat tidak ditemukan'}
    return {'onu': _onu_brief(o), 'model': p.get('model'), 'vendor': p.get('vendor'),
            'firmware': p.get('software_version'), 'uptime_detik': p.get('uptime'),
            'terakhir_lapor': p.get('last_inform'), 'wan_ip': p.get('wan_ip'),
            'pppoe_user': p.get('pppoe_username'), 'klien_wifi': p.get('wifi_clients'),
            'rx_modem_dbm': p.get('optical_rx_dbm'), 'model_data': p.get('data_model'),
            'perangkat_terhubung': [{'nama': h['name'] or None, 'ip': h['ip'] or None, 'via': h['via'] or None}
                                    for h in (p.get('hosts') or []) if h.get('active') is not False][:15],
            'fault': [{'code': f['code'], 'pesan': f['message']} for f in genieacs_client.fetch_faults(m.device_id, 5)],
            'ssid': [{'ssid': s['ssid'], 'band': s['band'], 'aktif': s['active']} for s in p.get('ssids') or []],
            'wan': [{'tipe': w['type'], 'user': w['username'] or None, 'ip': w['ip'] or None,
                     'status': w['status'] or None} for w in p.get('wan_conns') or []]}


# ─────────────────────────── Monitoring SNMP (baca DB) ──────────────────────
# Semua dari tabel hasil poller SNMP — tidak ada SNMP/Telnet langsung dari AI.

def _mbps(bps):
    return round(bps / 1e6, 1) if bps is not None else None


def _snmp_device_find(name):
    from models import SnmpDevice
    q = (name or '').strip()
    if not q:
        return None, []
    d = SnmpDevice.query.filter((SnmpDevice.name.ilike(q)) | (SnmpDevice.host == q)).first()
    if d:
        return d, []
    cands = SnmpDevice.query.filter(SnmpDevice.name.ilike(f'%{q}%') | SnmpDevice.host.ilike(f'%{q}%') |
                                    SnmpDevice.sys_name.ilike(f'%{q}%')).limit(6).all()
    return (cands[0], []) if len(cands) == 1 else (None, [c.name for c in cands])


def _snmp_port_line(p):
    util = round(max(p.in_bps or 0, p.out_bps or 0) / (p.speed_mbps * 1e6) * 100, 1) if p.speed_mbps else None
    return {'port': p.name, 'keterangan': p.alias or None, 'status': p.oper_status,
            'kecepatan_mbps': p.speed_mbps, 'masuk_mbps': _mbps(p.in_bps), 'keluar_mbps': _mbps(p.out_bps),
            'utilisasi_pct': util, 'error_per_detik': round((p.in_err_rate or 0) + (p.out_err_rate or 0), 3) or None,
            'rx_sfp_dbm': p.dom_rx_dbm, 'dipantau': bool(p.watched) or None}


def tool_snmp_devices(args):
    """Ringkasan perangkat Monitoring SNMP: status, masalah aktif, port dipantau, trafik teratas."""
    from models import SnmpDevice
    from routes_snmp import build_summary
    sm = build_summary()
    devs = SnmpDevice.query.order_by(SnmpDevice.name).all()
    return {
        'jumlah': sm['counts'],
        'perangkat': [{'nama': d.name, 'grup': d.group_name or None, 'ip': d.host, 'status': d.status if d.enabled else 'nonaktif',
                       'alasan': d.status_reason or None, 'model': ' '.join(x for x in (d.vendor, d.hardware) if x) or None,
                       'cpu_pct': d.cpu_pct, 'ram_pct': d.mem_pct, 'suhu_c': d.temperature,
                       'uptime_detik': d.uptime_s, 'cek_terakhir': _iso(d.last_poll_at)} for d in devs[:40]],
        'masalah_aktif': [{'perangkat': p['device_name'], 'judul': p['title'], 'tingkat': p['severity'],
                           'sejak': p['since']} for p in sm['problems'][:20]],
        'port_dipantau': [{'perangkat': p['device_name'], 'port': p['name'], 'keterangan': p['alias'] or None,
                           'status': p['oper_status'], 'masuk_mbps': _mbps(p['in_bps']), 'keluar_mbps': _mbps(p['out_bps']),
                           'utilisasi_pct': p['util_pct']} for p in sm['watched_ports'][:20]],
        'trafik_teratas': [{'perangkat': p['device_name'], 'port': p['name'], 'keterangan': p['alias'] or None,
                            'masuk_mbps': _mbps(p['in_bps']), 'keluar_mbps': _mbps(p['out_bps']),
                            'utilisasi_pct': p['util_pct']} for p in sm['top_ports'][:8]],
    }


def tool_snmp_device(args):
    """Detail satu perangkat SNMP: sensor, port turun, port dipantau/tersibuk, tetangga, event terbaru."""
    from models import SnmpPort, SnmpSensor, SnmpEvent, SnmpNeighbor
    d, cands = _snmp_device_find(args.get('device'))
    if not d:
        return {'error': 'Perangkat SNMP tidak ditemukan', 'mungkin_maksud': cands} if cands else \
            {'error': 'Perangkat SNMP tidak ditemukan'}
    ports = SnmpPort.query.filter_by(device_id=d.id, deleted=False).filter(SnmpPort.ignored.is_(False)).all()
    down = [p for p in ports if p.admin_status == 'up' and p.oper_status != 'up']
    busy = sorted((p for p in ports if p.oper_status == 'up'), key=lambda p: max(p.in_bps or 0, p.out_bps or 0), reverse=True)
    return {
        'nama': d.name, 'ip': d.host, 'status': d.status if d.enabled else 'nonaktif', 'alasan': d.status_reason or None,
        'model': ' '.join(x for x in (d.vendor, d.hardware) if x) or None, 'versi': d.os_version or None,
        'serial': d.serial or None, 'lokasi': d.location or d.sys_location or None, 'uptime_detik': d.uptime_s,
        'cpu_pct': d.cpu_pct, 'ram_pct': d.mem_pct, 'suhu_c': d.temperature, 'cek_terakhir': _iso(d.last_poll_at),
        'sensor': [{'jenis': x.kind, 'nama': x.name, 'nilai': x.value, 'satuan': x.unit}
                   for x in SnmpSensor.query.filter_by(device_id=d.id).limit(30).all() if x.value is not None],
        'port_total': len(ports), 'port_aktif': sum(1 for p in ports if p.oper_status == 'up'),
        'port_turun': [{'port': p.name, 'keterangan': p.alias or None, 'sejak': _iso(p.status_changed_at)} for p in down[:15]],
        'port_dipantau': [_snmp_port_line(p) for p in ports if p.watched][:15],
        'port_tersibuk': [_snmp_port_line(p) for p in busy[:8]],
        'tetangga': [{'port_lokal': n.local_if_index, 'nama': n.remote_name or None, 'port_lawan': n.remote_port or None,
                      'ip': n.remote_ip or None, 'via': n.protocol}
                     for n in SnmpNeighbor.query.filter_by(device_id=d.id).limit(20).all()],
        'event_terbaru': [{'waktu': _iso(e.created_at), 'pesan': e.message}
                          for e in SnmpEvent.query.filter_by(device_id=d.id).order_by(SnmpEvent.created_at.desc()).limit(10).all()],
    }


def tool_snmp_port(args):
    """Detail satu port: trafik sekarang & 24 jam, error, redaman SFP, MAC/pelanggan di port itu, event port."""
    from models import SnmpPort, SnmpSample, SnmpEvent
    from routes_snmp import _port_macs
    d, cands = _snmp_device_find(args.get('device'))
    if not d:
        return {'error': 'Perangkat SNMP tidak ditemukan', 'mungkin_maksud': cands} if cands else \
            {'error': 'Perangkat SNMP tidak ditemukan'}
    q = (args.get('port') or '').strip()
    base = SnmpPort.query.filter_by(device_id=d.id, deleted=False)
    p = base.filter((SnmpPort.name.ilike(q)) | (SnmpPort.alias.ilike(q))).first() if q else None
    if not p and q:
        cands = base.filter(SnmpPort.name.ilike(f'%{q}%') | SnmpPort.alias.ilike(f'%{q}%')).limit(8).all()
        if len(cands) != 1:
            return {'error': f'Port "{q}" tidak ditemukan di {d.name}' if not cands else 'Port lebih dari satu yang cocok',
                    'pilihan': [c.name + (f' ({c.alias})' if c.alias else '') for c in cands]}
        p = cands[0]
    if not p:
        return {'error': 'Sebutkan nama port (mis. sfp-sfpplus1, ether3, atau keterangannya)'}
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
    stats = {}
    for metric in ('in', 'out'):
        vals = [v for (v,) in db.session.query(SnmpSample.value).filter(
            SnmpSample.port_id == p.id, SnmpSample.metric == metric, SnmpSample.ts >= since).all()]
        if vals:
            stats[metric] = {'rata_mbps': _mbps(sum(vals) / len(vals)), 'puncak_mbps': _mbps(max(vals))}
    sfp = json.loads(p.sfp_info) if p.sfp_info else {}
    macs = _port_macs(p, d)
    return {
        'perangkat': d.name, **_snmp_port_line(p), 'mtu': p.mtu, 'duplex': p.duplex or None,
        'masuk_pps': p.in_pps, 'keluar_pps': p.out_pps, 'berubah_status': _iso(p.status_changed_at),
        'trafik_24_jam': stats or None,
        'sfp': {'tipe': sfp.get('type'), 'vendor': sfp.get('vendor'), 'panjang_gelombang_nm': sfp.get('wavelength_nm'),
                'rx_dbm': p.dom_rx_dbm, 'tx_dbm': p.dom_tx_dbm, 'suhu_c': p.dom_temp_c,
                'rx_loss': p.dom_rx_loss} if (sfp or p.dom_rx_dbm is not None) else None,
        'mac_terlihat': sum(1 for m in macs if m['active']),
        'mac': [{'mac': m['mac'], 'ip': m['ip'] or None, 'vlan': m['vlan'], 'aktif': m['active']} for m in macs[:15]],
        'event_port': [{'waktu': _iso(e.created_at), 'pesan': e.message} for e in SnmpEvent.query.filter_by(
            device_id=d.id, port_id=p.id).order_by(SnmpEvent.created_at.desc()).limit(8).all()],
    }


def tool_find_mac(args):
    """Cari MAC / IP di tabel ARP & MAC semua perangkat SNMP (+ pelanggan PPPoE yang memakainya)."""
    from routes_snmp import search_tables
    r = search_tables(args.get('query') or '', limit=25)
    if r['kind'] == 'text':
        return {'error': 'Masukkan MAC (format bebas, boleh sebagian, min 4 karakter heksa) atau IP'}
    return {'jenis': r['kind'], 'hasil': [{
        'mac': x['mac'], 'ip': x.get('ip') or None, 'perangkat': x['device'], 'port': x['port'] or None,
        'keterangan_port': x['port_alias'] or None, 'vlan': x.get('vlan'), 'masih_terlihat': x['active'],
        'terakhir_terlihat': x['last_seen'],
        'pelanggan': ({'onu_id': x['onu']['id'], 'nama': x['onu']['name'], 'pppoe': x['onu']['pppoe']} if x.get('onu') else None),
    } for x in r['results']]}



# ─────────────────── Trafik Aplikasi (NetFlow/IPFIX, baca DB) ───────────────────
def _fmt_bytes(n):
    n = float(n or 0)
    for u in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or u == 'TB':
            return f"{n:.1f} {u}" if u != 'B' else f"{int(n)} B"
        n /= 1024


def _flow_call(func, path, **params):
    """Panggil view routes_flow (tanpa login) dengan query params; kembalikan JSON dict."""
    from flask import current_app
    from urllib.parse import urlencode
    qs = urlencode({k: v for k, v in params.items() if v not in (None, '')})
    with current_app.test_request_context(f'{path}?{qs}'):
        res = getattr(func, '__wrapped__', func)(*([params['_ip']] if '_ip' in params else []))
        if isinstance(res, tuple):
            res = res[0]
        return res.get_json()


def _view_call(func, path, *a, **params):
    """Panggil view routes_snmp (tanpa login) → JSON dict."""
    from flask import current_app
    from urllib.parse import urlencode
    qs = urlencode({k: v for k, v in params.items() if v not in (None, '')})
    with current_app.test_request_context(f'{path}?{qs}'):
        res = getattr(func, '__wrapped__', func)(*a)
        if isinstance(res, tuple):
            res = res[0]
        return res.get_json()


def _need_device(args):
    dev, cands = _snmp_device_find(args.get('device'))
    if dev:
        return dev, None
    return None, ({'error': 'Perangkat SNMP tidak ditemukan', 'mungkin_maksud': cands} if cands else {'error': 'Perangkat SNMP tidak ditemukan'})


def tool_snmp_vlans(args):
    """VLAN satu perangkat SNMP: daftar VLAN (port tagged/untagged) dan VLAN per port (PVID)."""
    import routes_snmp
    dev, err = _need_device(args)
    if err:
        return err
    j = _view_call(routes_snmp.snmp_device_vlans, f'/api/snmp/devices/{dev.id}/vlans', dev.id)
    if not j.get('vlans') and not j.get('ports'):
        return {'perangkat': dev.name, 'catatan': 'Belum ada data VLAN (perangkat tidak mengirim Q-BRIDGE / tabel MAC belum dibaca).'}
    return {'perangkat': dev.name,
            'vlan': [{'vlan': v['vlan'], 'nama': v['name'] or None, 'untagged': v['untagged'], 'tagged': v['tagged']} for v in j['vlans'][:80]],
            'per_port': [{'port': p['port'], 'keterangan': p['alias'] or None, 'pvid': p['pvid'],
                          'anggota': [f"{m['vlan']}{'T' if m['tagged'] else 'U'}" for m in p['member']],
                          'vlan_terlihat_di_mac': p['seen']} for p in j['ports'][:80]]}


def tool_snmp_wireless(args):
    """Wireless MikroTik satu perangkat: radio (SSID, frekuensi, klien) dan klien dengan sinyal terlemah."""
    import routes_snmp
    dev, err = _need_device(args)
    if err:
        return err
    j = _view_call(routes_snmp.snmp_device_wireless, f'/api/snmp/devices/{dev.id}/wireless', dev.id)
    if not j.get('radios') and not j.get('clients'):
        return {'perangkat': dev.name, 'catatan': 'Tidak ada data wireless (bukan AP MikroTik atau tabel belum dibaca).'}
    cl = j['clients']
    return {'perangkat': dev.name, 'total_klien': len(cl),
            'radio': [{'interface': r['name'], 'ssid': r['ssid'] or None, 'freq_mhz': r['freq'], 'klien': r['clients'],
                       'noise_dbm': r['noise'], 'ccq_pct': r['ccq']} for r in j['radios']],
            'klien_terlemah': [{'mac': c['mac'], 'pelanggan': c['customer'] or None, 'interface': c['iface'], 'sinyal_dbm': c['signal'],
                                'snr_db': c['snr'], 'uptime_detik': c['uptime_s']} for c in cl[:15]],
            'klien_sinyal_buruk': sum(1 for c in cl if c['signal'] is not None and c['signal'] < -75)}


def tool_snmp_billing(args):
    """Billing per port (burstable 95%): pemakaian vs komitmen, kelebihan, biaya per pelanggan."""
    import routes_snmp
    j = _view_call(routes_snmp.snmp_billing, '/api/snmp/billing', month=str(args.get('month') or '').strip() or None,
                   customer=str(args.get('customer') or '').strip() or None)
    if not j.get('success', True) and j.get('message'):
        return {'error': j['message']}
    rows = j.get('ports') or []
    if not rows:
        return {'bulan': j.get('month'), 'catatan': 'Belum ada port ber-pelanggan/komitmen (isi di panel detail port).'}
    return {'bulan': j['month'], 'catatan': 'p95 dihitung dari rata-rata per jam (arah terbesar)',
            'total_biaya_kelebihan': sum(r['overage_cost'] or 0 for r in rows),
            'port': [{'pelanggan': r['customer'] or None, 'perangkat': r['device_name'], 'port': r['port'],
                      'komitmen_mbps': r['commit_mbps'], 'p95_mbps': r['billing_p95_mbps'], 'kelebihan_mbps': r['overage_mbps'],
                      'biaya_kelebihan': r['overage_cost'], 'cakupan_data_pct': r['coverage_pct']} for r in rows[:60]]}


def _flow_range(args):
    r = str(args.get('range') or '24h')
    return r if r in ('1h', '6h', '24h', '7d', '30d') else '24h'


def tool_traffic_flow(args):
    """Trafik Aplikasi: layanan teratas (Google, YouTube, Meta, ...) & pelanggan teratas per router."""
    import routes_flow
    dev = None
    if args.get('device'):
        dev, cands = _snmp_device_find(args.get('device'))
        if not dev:
            return {'error': 'Perangkat SNMP tidak ditemukan', 'mungkin_maksud': cands} if cands else \
                {'error': 'Perangkat SNMP tidak ditemukan'}
    rng = _flow_range(args)
    params = {'range': rng, 'device_id': dev.id if dev else None}
    ov = _flow_call(routes_flow.overview, '/api/flow/overview', **params)
    cl = _flow_call(routes_flow.clients, '/api/flow/clients', **params)
    if not ov.get('services') and not ov.get('down') and not ov.get('up'):
        return {'perangkat': dev.name if dev else 'semua', 'rentang': rng,
                'catatan': 'Belum ada data Trafik Aplikasi. Aktifkan kolektor di tab Trafik Aplikasi perangkat SNMP '
                           'dan jalankan traffic-flow di MikroTik (UDP 2055).'}
    return {
        'perangkat': dev.name if dev else 'semua router', 'rentang': rng,
        'total_unduh': _fmt_bytes(ov.get('down')), 'total_unggah': _fmt_bytes(ov.get('up')),
        'pelanggan_terlihat': ov.get('clients'), 'persen_tidak_dikenali': ov.get('unresolved_share'),
        'layanan_teratas': [{'layanan': x['service'], 'unduh': _fmt_bytes(x['down']), 'unggah': _fmt_bytes(x['up']),
                             'porsi_pct': x['share']} for x in ov['services'][:12]],
        'pelanggan_teratas': [{'ip': c['ip'], 'pppoe': c.get('user') or None, 'onu': c.get('onu') or None,
                               'total': _fmt_bytes(c['total']),
                               'layanan': [t['service'] for t in c.get('top_services', [])]}
                              for c in (cl.get('clients') or [])[:10]],
    }


def tool_traffic_flow_client(args):
    """Trafik Aplikasi satu pelanggan (IP atau username PPPoE): mengakses layanan apa saja."""
    import routes_flow
    from models import PppoeSessionEvent
    q = str(args.get('query') or '').strip()
    if not q:
        return {'error': 'Isi query: IP atau username PPPoE'}
    ip = q
    if not q.replace('.', '').isdigit():
        ev = (PppoeSessionEvent.query.filter(PppoeSessionEvent.pppoe_user.ilike(f'%{q}%'), PppoeSessionEvent.event == 'up')
              .order_by(PppoeSessionEvent.at.desc()).first())
        if not ev or not ev.ip:
            return {'error': 'Pelanggan/IP tidak ditemukan di riwayat sesi PPPoE'}
        ip = ev.ip
    dev = None
    if args.get('device'):
        dev, _c = _snmp_device_find(args.get('device'))
    rng = _flow_range(args)
    d = _flow_call(routes_flow.client_detail, f'/api/flow/client/{ip}', _ip=ip, range=rng,
                   device_id=dev.id if dev else None)
    if not d.get('services'):
        return {'ip': ip, 'rentang': rng, 'catatan': 'Tidak ada data Trafik Aplikasi untuk IP ini pada rentang tersebut.'}
    return {'ip': ip, 'pppoe': d.get('user') or None, 'onu': d.get('onu') or None, 'rentang': rng,
            'layanan': [{'layanan': x['service'], 'unduh': _fmt_bytes(x['down']), 'unggah': _fmt_bytes(x['up'])}
                        for x in d['services'][:15]]}


def tool_acs_native(args):
    """Data modem dari Native ACS (baca DB, tanpa menghubungi modem): tautan ke ONU, inform terakhir,
    profil, nilai ternormalisasi (RX/TX/WiFi/WAN), temuan korelasi OLT × ACS. Tanpa onu_id/query:
    ringkasan armada (perangkat, diam > 24 jam, belum tertaut, tugas gagal 24 jam)."""
    import acs_correlate
    from datetime import timedelta
    from models import AcsDevice, AcsDeviceMap, AcsTask
    if not args.get('onu_id') and not args.get('query'):
        now = acs_correlate._now()
        total = AcsDevice.query.count()
        silent = AcsDevice.query.filter((AcsDevice.last_inform_at.is_(None)) |
                                        (AcsDevice.last_inform_at < now - timedelta(hours=24))).count()
        mapped = AcsDeviceMap.query.count()
        failed = AcsTask.query.filter(AcsTask.status.in_(('failed', 'unknown')),
                                      AcsTask.created_at >= now - timedelta(hours=24)).count()
        return {'perangkat': total, 'diam_lebih_24_jam': silent, 'belum_tertaut_onu': total - mapped,
                'tugas_gagal_atau_tidak_pasti_24_jam': failed}
    o = _resolve_onu(args)
    if not o:
        return {'error': 'ONU tidak ditemukan (beri onu_id atau query)'}
    s = acs_correlate.summary(o)
    if s is None:
        return {'onu': _onu_brief(o), 'native_acs': 'ONU belum tertaut ke perangkat Native ACS'}
    return {'onu': _onu_brief(o), 'native_acs': s, 'rx_menurut_olt': o.onu_rx_power if o.status == 'online' else None,
            'temuan': [f['text'] for f in acs_correlate.findings(o)]}


def tool_down_detector(args):
    """Status situs/layanan (Facebook, X, YouTube, ...) dan DNS dari Down Detector (baca DB hasil poller;
    tidak melakukan pengecekan sendiri). `query` menyaring nama/host situs."""
    import downdetector as dd
    from models import DdState, DdTarget, DnsCheck
    q = (args.get('query') or '').strip().lower()
    rows = []
    for t in DdTarget.query.filter_by(enabled=True).order_by(DdTarget.sort, DdTarget.id).all():
        if q and q not in t.name.lower() and q not in t.host.lower():
            continue
        st = {s.source: s for s in DdState.query.filter_by(target_id=t.id).all()}
        v = dd.verdict({k: x.status for k, x in st.items()})
        rows.append({'situs': t.name, 'host': t.host, 'vonis': v,
                     'sumber': {k: {'status': x.status, 'ms': x.latency_ms, 'detail': x.detail} for k, x in st.items()}})
    bermasalah = [r for r in rows if r['vonis'] in ('down', 'isp_issue', 'nms_issue', 'degraded')]
    since = dd._now() - __import__('datetime').timedelta(minutes=10)
    dns_bad = {}
    for c in DnsCheck.query.filter(DnsCheck.ts >= since, DnsCheck.ok.is_(False)).all():
        dns_bad.setdefault(c.resolver, set()).add(c.domain if not c.flag else f'{c.domain} (jawaban {c.answers} mencurigakan)')
    return {'total': len(rows), 'bermasalah': bermasalah, 'semua': rows if q else [r['situs'] + ': ' + r['vonis'] for r in rows],
            'dns_gagal_10_menit': {k: sorted(v)[:10] for k, v in dns_bad.items()},
            'catatan': 'isp_issue = normal dari server NMS tetapi gagal dari MikroTik (masalah jaringan ISP/upstream/DNS router).'}


TOOLS = [
    ('nms_summary', 'Ringkasan semua OLT: status OLT, suhu, jumlah ONU online/offline/LOS/dying-gasp.',
     {'type': 'object', 'properties': {}}, tool_summary),
    ('search_onu', 'Cari ONU/pelanggan berdasarkan nama, username PPPoE, serial/MAC, atau deskripsi.',
     {'type': 'object', 'properties': {'query': {'type': 'string'}, 'limit': {'type': 'integer'}},
      'required': ['query']}, tool_search_onu),
    ('onu_detail', 'Detail satu ONU (redaman RX/TX, jarak, alasan putus terakhir, waktu online/offline).',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}}, 'required': ['onu_id']},
     tool_onu_detail),
    ('problem_onus', 'Daftar ONU yang tidak online (offline/LOS/dying gasp) dan ONU dengan redaman lemah.',
     {'type': 'object', 'properties': {'olt': {'type': 'string'}, 'limit': {'type': 'integer'},
                                       'include_weak_signal': {'type': 'boolean'}}}, tool_problem_onus),
    ('recent_alerts', 'Alert/gangguan terbaru dalam N jam terakhir (default 24).',
     {'type': 'object', 'properties': {'hours': {'type': 'integer'}}}, tool_recent_alerts),
    ('incidents', 'Insiden gangguan massal (ODP/ODC/JC/OTB): titik, status penanganan, dugaan penyebab, '
                  'jumlah pelanggan terdampak, teknisi. status=active (default) atau all.',
     {'type': 'object', 'properties': {'status': {'type': 'string', 'enum': ['active', 'all']},
                                       'limit': {'type': 'integer'}}}, tool_incidents),
    ('onu_location', 'Lokasi fisik pelanggan/ONU: ODP & nomor port, nama/HP pelanggan, jalur ke hulu '
                     '(ODC/JC/OTB) dengan link Google Maps, teknisi. Beri onu_id atau query (nama/PPPoE/SN).',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'}}}, tool_onu_location),
    ('ftth_node', 'Detail titik FTTH (OTB/JC/ODC/ODP) per nama: lokasi+Maps, jalur hulu, isi port ODP, '
                  'jumlah ONU hilir per status, ONU hilir yang mati, insiden aktif.',
     {'type': 'object', 'properties': {'name': {'type': 'string'},
       'type': {'type': 'string', 'enum': ['otb', 'jc', 'odc', 'odp']}}, 'required': ['name']}, tool_ftth_node),
    ('ftth_free_ports', 'ODP yang masih punya port kosong untuk pasang baru (filter nama/lokasi opsional).',
     {'type': 'object', 'properties': {'query': {'type': 'string'}, 'limit': {'type': 'integer'}}},
     tool_ftth_free_ports),
    ('olt_detail', 'Detail satu OLT: port PON (jumlah ONU online/offline, SFP), uplink (status, '
                   'utilisasi, CRC error), kipas, suhu, firmware.',
     {'type': 'object', 'properties': {'olt': {'type': 'string'}}, 'required': ['olt']}, tool_olt_detail),
    ('traffic', 'Trafik port OLT (uplink/PON) dalam N jam terakhir: rata-rata & puncak Mbps.',
     {'type': 'object', 'properties': {'olt': {'type': 'string'}, 'hours': {'type': 'integer'},
       'port_type': {'type': 'string', 'enum': ['uplink', 'pon']}}}, tool_traffic),
    ('onu_history', 'Riwayat ONU N hari: kapan putus/nyambung & alasannya, tren redaman RX harian.',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'},
       'days': {'type': 'integer'}}}, tool_onu_history),
    ('mikrotik', 'Status PPPoE pelanggan dari MikroTik: sesi aktif, IP, uptime, ping/loss. Tanpa ONU → '
                 'ringkasan router (CPU, RAM, suhu, versi) & ONU yang online tapi PPPoE putus.',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'}}}, tool_mikrotik),
    ('mikrotik_security', 'Keamanan router MikroTik (dari log router): brute force/percobaan login gagal, IP penyerang '
                          'beserta ISP & negara, login berhasil terbaru, perubahan akun user router, alert keamanan aktif '
                          'dan analisisnya. Filter router (nama/IP) & jam (default 24).',
     {'type': 'object', 'properties': {'router': {'type': 'string'}, 'hours': {'type': 'integer'}}},
     tool_mikrotik_security),
    ('diagnose', 'Diagnosis otomatis keluhan pelanggan ("internet mati/lemot/putus-putus"): status optik, '
                 'redaman, PPPoE & ping, jumlah putus 24 jam, gangguan massal di jalurnya, plus saran tindakan. '
                 'Pakai ini PERTAMA untuk keluhan pelanggan.',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'}}}, tool_diagnose),
    ('tr069', 'Info modem dari GenieACS/TR069 (live): firmware, uptime, WAN IP, PPPoE, SSID, redaman '
              'versi modem, perangkat terhubung, fault, terakhir lapor. Tanpa ONU → ringkasan modem yang '
              'tidak lapor ke ACS dan daftar fault GenieACS.',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'}}}, tool_tr069),
    ('acs_native', 'Data modem dari Native ACS bawaan NMS (TR-069): profil, inform terakhir, RX/TX modem, SSID, '
                   'status WAN, dan selisih dengan data OLT. Tanpa onu_id/query: ringkasan armada Native ACS.',
     {'type': 'object', 'properties': {'onu_id': {'type': 'integer'}, 'query': {'type': 'string'}}}, tool_acs_native),
    ('down_detector', 'Status realtime situs/layanan populer (Facebook, X, YouTube, WhatsApp, TikTok, dst.) dari server NMS dan '
                      'dari MikroTik, plus kegagalan DNS. Pakai untuk "Facebook down?", "internet lambat ke YouTube?", "DNS bermasalah?".',
     {'type': 'object', 'properties': {'query': {'type': 'string'}}}, tool_down_detector),
    ('snmp_devices', 'Ringkasan Monitoring SNMP (router/switch/server non-OLT): status tiap perangkat, CPU/RAM/suhu, '
                     'masalah aktif (perangkat/port turun, utilisasi, error, redaman SFP), port dipantau, trafik teratas.',
     {'type': 'object', 'properties': {}}, tool_snmp_devices),
    ('snmp_device', 'Detail satu perangkat SNMP per nama/IP: sensor, port turun, port dipantau & tersibuk, '
                    'tetangga LLDP/CDP/MNDP, event terbaru.',
     {'type': 'object', 'properties': {'device': {'type': 'string'}}, 'required': ['device']}, tool_snmp_device),
    ('snmp_port', 'Detail satu port perangkat SNMP (nama port atau keterangannya): trafik sekarang & 24 jam, '
                  'utilisasi, error, redaman SFP RX/TX, MAC/IP yang terlihat di port itu, event port.',
     {'type': 'object', 'properties': {'device': {'type': 'string'}, 'port': {'type': 'string'}},
      'required': ['device', 'port']}, tool_snmp_port),
    ('find_mac', 'Cari MAC (format bebas/sebagian) atau IP di tabel ARP & MAC semua perangkat SNMP: di perangkat '
                 'dan port mana terlihat, VLAN, kapan terakhir, dan pelanggan PPPoE yang memakainya.',
     {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}, tool_find_mac),
    ('traffic_flow', 'Trafik Aplikasi (NetFlow/IPFIX dari MikroTik): pelanggan mengakses layanan apa (Google, YouTube, '
                     'Meta, TikTok, Netflix, dll.) — layanan teratas & pelanggan teratas, per perangkat SNMP '
                     '(opsional) dan rentang 1h/6h/24h/7d/30d.',
     {'type': 'object', 'properties': {'device': {'type': 'string'},
       'range': {'type': 'string', 'enum': ['1h', '6h', '24h', '7d', '30d']}}}, tool_traffic_flow),
    ('traffic_flow_client', 'Layanan apa saja yang diakses satu pelanggan (IP atau username PPPoE) dari data Trafik '
                            'Aplikasi: unduh/unggah per layanan.',
     {'type': 'object', 'properties': {'query': {'type': 'string'}, 'device': {'type': 'string'},
       'range': {'type': 'string', 'enum': ['1h', '6h', '24h', '7d', '30d']}}, 'required': ['query']},
     tool_traffic_flow_client),
    ('snmp_vlans', 'VLAN satu perangkat SNMP (switch/router): daftar VLAN dengan port tagged/untagged, PVID dan VLAN per port.',
     {'type': 'object', 'properties': {'device': {'type': 'string'}}, 'required': ['device']}, tool_snmp_vlans),
    ('snmp_wireless', 'Wireless MikroTik (AP): radio/SSID/frekuensi/jumlah klien dan klien dengan sinyal terlemah '
                      '(nama pelanggan bila cocok PPPoE).',
     {'type': 'object', 'properties': {'device': {'type': 'string'}}, 'required': ['device']}, tool_snmp_wireless),
    ('snmp_billing', 'Billing per port (burstable 95%): pemakaian bulanan vs komitmen Mbps, kelebihan dan biaya per pelanggan. '
                     'Opsional month (YYYY-MM) dan customer.',
     {'type': 'object', 'properties': {'month': {'type': 'string'}, 'customer': {'type': 'string'}}}, tool_snmp_billing),
]
_TOOL_FN = {t[0]: t[3] for t in TOOLS}


def _strip_empty(v):
    if isinstance(v, dict):
        return {k: _strip_empty(x) for k, x in v.items() if x not in (None, '', [], {})}
    if isinstance(v, list):
        return [_strip_empty(x) for x in v]
    return v


def _compact(result):
    """JSON hasil tool sehemat mungkin (tanpa spasi, tanpa field kosong) → hemat token."""
    return json.dumps(_strip_empty(result), ensure_ascii=False, default=str, separators=(',', ':'))


def run_tool(name, args):
    fn = _TOOL_FN.get(name)
    if not fn:
        return {'error': f'tool tidak dikenal: {name}'}
    try:
        return fn(args or {})
    except Exception as e:
        logger.warning(f'[AI] tool {name} error: {e}')
        return {'error': f'{type(e).__name__}: {str(e)[:200]}'}


def wa_format(text):
    """Ubah markdown umum (yang sering dipakai Gemini/GPT) ke format WhatsApp:
    butir '* ' → '- ', **tebal** → *tebal*, judul '#' → *judul*, backtick dibuang.
    Dipakai untuk jawaban WA/Telegram/web supaya tidak tampil simbol mentah."""
    if not text:
        return text
    t = re.sub(r'```[a-zA-Z]*\n?', '', text)
    t = t.replace('`', '')
    t = re.sub(r'^(\s*)[*+•]\s+', r'\1- ', t, flags=re.M)
    t = re.sub(r'^\s*#{1,6}\s*(.+?)\s*#*\s*$', r'*\1*', t, flags=re.M)
    t = re.sub(r'\*\*(.+?)\*\*', r'*\1*', t)
    t = re.sub(r'__(.+?)__', r'_\1_', t)
    t = re.sub(r'\*{2,}', '*', t)
    return t.strip()


SYSTEM_PROMPT = (
    "Kamu asisten NOC untuk {nms}. Jawab dalam Bahasa Indonesia, singkat dan jelas "
    "(cocok dibaca di WhatsApp: tanpa tabel markdown, pakai daftar pendek bila perlu). "
    "Format WhatsApp: tebal pakai *satu bintang*, butir daftar pakai '- ', tanpa backtick, "
    "tanpa judul '#'. "
    "Pilih tool yang tepat: lokasi/ODP pelanggan → onu_location; titik FTTH → ftth_node; port kosong → "
    "ftth_free_ports; port/uplink OLT → olt_detail; trafik → traffic; sering putus/riwayat → onu_history; "
    "situs/layanan populer (Facebook, X, YouTube, dst.) down atau DNS bermasalah → down_detector; "
    "PPPoE/internet pelanggan → mikrotik; modem/SSID/WiFi → acs_native (Native ACS bawaan NMS, utama) dan tr069 (GenieACS eksternal, opsional; hanya bila dikonfigurasi); router/switch/server yang dipantau SNMP "
    "→ snmp_devices, satu perangkat → snmp_device, satu port/uplink-nya → snmp_port; cari MAC atau IP di "
    "jaringan (di port mana) → find_mac; pelanggan mengakses apa/Google/YouTube/Meta/TikTok/layanan teratas → traffic_flow, satu pelanggan → traffic_flow_client; serangan/brute force/login mencurigakan ke router MikroTik → mikrotik_security; VLAN di switch/port → snmp_vlans; sinyal klien wireless/AP → snmp_wireless; tagihan/kelebihan/komitmen bandwidth pelanggan → snmp_billing; sesi BGP/OSPF ada di sensor jenis 'routing' pada snmp_device (nilai 1 = sehat). Untuk keluhan pelanggan, mulai dari "
    "diagnose, tambah onu_location bila perlu kunjungan, lalu beri kesimpulan singkat. "
    "Selalu ambil data lewat tool sebelum menyebut angka atau status — jangan menebak. "
    "Kamu hanya bisa MEMBACA data NMS; jika diminta reboot/ubah konfigurasi, jelaskan "
    "bahwa itu harus dilakukan lewat aplikasi NMS. Redaman RX normal -8 s/d -27 dBm. "
    "Waktu sekarang: {now}."
)


def _system_prompt():
    name = 'Salfanet NMS'
    try:
        row = SystemConfig.query.filter_by(key='nms_name').first()
        if row and row.value:
            name = row.value
    except Exception:
        pass
    now = datetime.now(timezone(timedelta(hours=7))).strftime('%Y-%m-%d %H:%M WIB')
    return SYSTEM_PROMPT.format(nms=name, now=now)


# ───────────────────────────── klien provider ───────────────────────────────

def _call_anthropic(cfg, messages):
    tools = [{'name': n, 'description': d, 'input_schema': s} for n, d, s, _ in TOOLS]
    msgs = list(messages)
    for _ in range(MAX_TOOL_ROUNDS):
        r = httpx.post(f"{cfg['ai_base_url']}/v1/messages", timeout=REQUEST_TIMEOUT, json={
            'model': cfg['ai_model'], 'max_tokens': int(cfg['ai_max_tokens'] or 1024),
            'system': _system_prompt(), 'tools': tools, 'messages': msgs,
        }, headers={'x-api-key': cfg['api_key'], 'anthropic-version': '2023-06-01',
                    'content-type': 'application/json'})
        if r.status_code >= 400:
            raise RuntimeError(_api_error('Claude API', r))
        data = r.json()
        content = data.get('content') or []
        msgs.append({'role': 'assistant', 'content': content})
        calls = [c for c in content if c.get('type') == 'tool_use']
        if data.get('stop_reason') != 'tool_use' or not calls:
            return '\n'.join(c.get('text', '') for c in content if c.get('type') == 'text').strip()
        msgs.append({'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': c['id'],
             'content': _compact(run_tool(c['name'], c.get('input')))}
            for c in calls]})
    return 'Maaf, pertanyaan ini butuh terlalu banyak langkah. Coba persempit pertanyaannya.'


def _extra_params(cfg):
    """Parameter tambahan per penyedia. Gemini (model 'thinking') dibatasi
    reasoning_effort=low supaya cepat membalas — tanpa ini Gemini 3.x bisa
    berpikir lama hingga koneksi timeout. Penyedia lain tidak diberi
    parameter ini (model non-reasoning OpenAI menolaknya)."""
    if 'generativelanguage.googleapis.com' in (cfg.get('ai_base_url') or ''):
        return {'reasoning_effort': 'low'}
    return {}


def _timeout_message(cfg, seconds):
    return (f"{cfg['ai_model']} tidak membalas dalam {seconds} detik. Penyedia mungkin sedang sibuk atau "
            f"model berpikir terlalu lama — coba lagi, atau pakai model yang lebih ringan "
            f"(mis. gemini-3.5-flash-lite). Pastikan juga server NMS bisa mengakses internet.")


def _api_error(label, r):
    """Pesan error penyedia yang ringkas & bisa ditindaklanjuti (bukan JSON mentah)."""
    msg = ''
    try:
        data = r.json()
        if isinstance(data, list) and data:
            data = data[0]
        err = data.get('error') if isinstance(data, dict) else None
        if isinstance(err, dict):
            msg = err.get('message') or ''
        elif isinstance(err, str):
            msg = err
    except Exception:
        pass
    msg = (msg or r.text or '').strip().replace('\n', ' ')[:220]
    hint = ''
    if r.status_code == 404 and 'model' in msg.lower():
        hint = ' → nama model tidak tersedia; ganti kolom Model di halaman AI Agent.'
    elif r.status_code in (401, 403):
        hint = ' → API key salah/tidak berlaku.'
    elif r.status_code == 429:
        hint = ' → batas pemakaian/kuota penyedia tercapai; coba lagi nanti.'
    return f'{label} {r.status_code}: {msg}{hint}'


def _auth_headers(cfg):
    if cfg['ai_provider'] == 'anthropic':
        return {'x-api-key': cfg.get('api_key') or '', 'anthropic-version': '2023-06-01',
                'content-type': 'application/json'}
    h = {'content-type': 'application/json'}
    if cfg.get('api_key'):
        h['authorization'] = f"Bearer {cfg['api_key']}"
    return h


def _suggest_models(ids, model):
    """Pilih beberapa model dari daftar untuk disarankan (utamakan 'flash')."""
    fam = (model or '').split('-')[0]
    same = [i for i in ids if fam and i.startswith(fam)] or list(ids)
    flash = [i for i in same if 'flash' in i] or same
    return sorted(flash, key=lambda i: ('lite' not in i, i))[:4]


def _check_models(cfg):
    """Tahap 1 tes koneksi: GET daftar model (cepat). Memisahkan masalah
    jaringan VPS, API key, dan nama model SEBELUM panggilan chat yang lama.
    Return (ok, pesan_error_atau_None, detik). Endpoint yang tidak mendukung
    daftar model (status selain 401/403) dilewati — tidak dianggap gagal."""
    base = cfg['ai_base_url']
    url = f"{base}/v1/models" if cfg['ai_provider'] == 'anthropic' else f"{base}/models"
    host = httpx.URL(base).host or base
    t0 = time.monotonic()
    try:
        r = httpx.get(url, timeout=MODELS_TIMEOUT, headers=_auth_headers(cfg))
    except httpx.TimeoutException:
        return False, (f'Server NMS tidak mendapat jawaban dari {host} dalam {MODELS_TIMEOUT} detik '
                       f'(bahkan untuk daftar model). Masalahnya di jaringan VPS → cek DNS, firewall, '
                       f'atau proxy keluar; bukan di API key/model.'), 0
    except httpx.HTTPError as e:
        return False, f'Server NMS tidak bisa menjangkau {host}: {e}. Cek DNS/internet VPS.', 0
    secs = time.monotonic() - t0
    if r.status_code in (401, 403):
        return False, _api_error('AI API', r), secs
    if r.status_code >= 400:
        return True, None, secs
    try:
        data = r.json()
        items = data.get('data') if isinstance(data, dict) else None
        ids = [str(m.get('id') or '').removeprefix('models/') for m in items or [] if isinstance(m, dict)]
        ids = [i for i in ids if i]
    except Exception:
        ids = []
    model = (cfg.get('ai_model') or '').removeprefix('models/')
    if ids and model not in ids:
        sug = ', '.join(_suggest_models(ids, model))
        return False, (f'API key valid, tetapi model "{model}" tidak tersedia untuk key ini. '
                       f'Ganti kolom Model, mis.: {sug}.'), secs
    return True, None, secs


def test_connection():
    """Tes 2 tahap untuk konfigurasi yang TERSIMPAN: (1) daftar model — cepat,
    mengecek jaringan, API key, dan nama model; (2) panggilan chat kecil tanpa
    tool. Return (ok, pesan)."""
    cfg = get_config(include_key=True)
    if cfg['ai_provider'] == 'anthropic' and not cfg.get('api_key'):
        return False, 'API key belum diisi.'
    ok, err, list_secs = _check_models(cfg)
    if not ok:
        return False, err
    t0 = time.monotonic()
    try:
        if cfg['ai_provider'] == 'anthropic':
            r = httpx.post(f"{cfg['ai_base_url']}/v1/messages", timeout=TEST_TIMEOUT, json={
                'model': cfg['ai_model'], 'max_tokens': 64,
                'messages': [{'role': 'user', 'content': 'Balas satu kata: OK'}],
            }, headers=_auth_headers(cfg))
            if r.status_code >= 400:
                return False, _api_error('Claude API', r)
            text = ''.join(c.get('text', '') for c in r.json().get('content') or [])
        else:
            r = httpx.post(f"{cfg['ai_base_url']}/chat/completions", timeout=TEST_TIMEOUT, json={
                **_extra_params(cfg),
                'model': cfg['ai_model'], 'max_tokens': 256,
                'messages': [{'role': 'user', 'content': 'Balas satu kata: OK'}],
            }, headers=_auth_headers(cfg))
            if r.status_code >= 400:
                return False, _api_error('AI API', r)
            text = ((r.json().get('choices') or [{}])[0].get('message') or {}).get('content') or ''
        secs = time.monotonic() - t0
        return True, (f"Terhubung ke {cfg['ai_model']} — balasan: {text.strip()[:60] or '(kosong)'} "
                      f"({secs:.1f} dtk)")
    except httpx.TimeoutException:
        return False, (f"Jaringan & API key OK (daftar model terjawab dalam {list_secs:.1f} dtk), tetapi "
                       + _timeout_message(cfg, TEST_TIMEOUT))
    except httpx.HTTPError as e:
        return False, f'Tidak bisa terhubung ke {cfg["ai_base_url"]}: {e}'


def _call_openai(cfg, messages):
    tools = [{'type': 'function', 'function': {'name': n, 'description': d, 'parameters': s}}
             for n, d, s, _ in TOOLS]
    msgs = [{'role': 'system', 'content': _system_prompt()}] + [
        {'role': m['role'], 'content': m['content']} for m in messages]
    headers = {'content-type': 'application/json'}
    if cfg.get('api_key'):
        headers['authorization'] = f"Bearer {cfg['api_key']}"
    for _ in range(MAX_TOOL_ROUNDS):
        r = httpx.post(f"{cfg['ai_base_url']}/chat/completions", timeout=REQUEST_TIMEOUT, json={
            **_extra_params(cfg),
            'model': cfg['ai_model'], 'max_tokens': int(cfg['ai_max_tokens'] or 1024),
            'messages': msgs, 'tools': tools,
        }, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(_api_error('AI API', r))
        msg = (r.json().get('choices') or [{}])[0].get('message') or {}
        calls = msg.get('tool_calls') or []
        msgs.append({k: v for k, v in msg.items() if k in ('role', 'content', 'tool_calls')})
        if not calls:
            return (msg.get('content') or '').strip()
        for c in calls:
            fn = c.get('function') or {}
            try:
                args = json.loads(fn.get('arguments') or '{}')
            except ValueError:
                args = {}
            msgs.append({'role': 'tool', 'tool_call_id': c.get('id'),
                         'content': _compact(run_tool(fn.get('name'), args))})
    return 'Maaf, pertanyaan ini butuh terlalu banyak langkah. Coba persempit pertanyaannya.'


# ──────────────────────── perintah cepat (tanpa AI) ─────────────────────────
# Template /perintah dijawab langsung dari database — 0 token, instan, tetap
# jalan walau API key belum diisi. Teks bebas (bukan '/…') diteruskan ke AI.

def _fmt_rx(v):
    return f'{v:.2f} dBm' if isinstance(v, (int, float)) else '-'


def _fmt_onu_line(o):
    extra = f" ({o['reason']})" if o.get('reason') else ''
    rx = f" | RX {_fmt_rx(o.get('rx_power_dbm'))}" if o.get('status') == 'online' else ''
    return f"- {o.get('name') or '-'} | {o['olt']} {o['interface']} | {o['status']}{rx}{extra}"


def _cmd_menu(_arg):
    return ('*Perintah cepat NMS* (tanpa AI, gratis):\n'
            '/ringkasan — status semua OLT\n'
            '/cari <nama/PPPoE/SN> — cari pelanggan\n'
            '/onu <ID atau nama> — detail satu ONU\n'
            '/gangguan [nama OLT] — ONU offline/LOS/dying gasp\n'
            '/redaman [nama OLT] — ONU online dengan RX < -27 dBm\n'
            '/alert [jam] — alert terbaru (default 6 jam)\n'
            '/insiden — gangguan massal yang sedang ditangani\n'
            '/diagnosa <ID atau nama> — kenapa internet pelanggan bermasalah\n'
            '/snmp [nama perangkat] — status router/switch Monitoring SNMP\n'
            '/mac <MAC atau IP> — MAC/IP itu terlihat di perangkat & port mana\n'
            '/keamanan [router] — serangan/login mencurigakan ke MikroTik 24 jam\n'
            '/reset — mulai percakapan AI baru\n\n'
            'Pertanyaan bebas (tanpa /) dijawab oleh AI.')


def _cmd_summary(_arg):
    rows = tool_summary({})['olts']
    if not rows:
        return 'Belum ada OLT.'
    out = ['*Ringkasan OLT*']
    tot = {'t': 0, 'on': 0, 'off': 0, 'los': 0, 'dg': 0}
    for o in rows:
        st = 'ONLINE' if o['online'] else 'OFFLINE'
        temp = f", {o['temperature_c']}°C" if o.get('temperature_c') else ''
        out.append(f"- {o['olt']} [{st}{temp}]: {o['onu_online'] or 0}/{o['onu_total'] or 0} online, "
                   f"LOS {o['onu_los'] or 0}, DG {o['onu_dying_gasp'] or 0}, offline {o['onu_offline'] or 0}")
        tot['t'] += o['onu_total'] or 0; tot['on'] += o['onu_online'] or 0
        tot['los'] += o['onu_los'] or 0; tot['dg'] += o['onu_dying_gasp'] or 0
    out.append(f"Total: {tot['on']}/{tot['t']} online, LOS {tot['los']}, DG {tot['dg']}")
    return '\n'.join(out)


def _cmd_search(arg):
    if len(arg) < 2:
        return 'Format: /cari <nama/PPPoE/SN>, contoh: /cari budi'
    r = tool_search_onu({'query': arg, 'limit': 10})
    if not r.get('onus'):
        return f'Tidak ada ONU yang cocok dengan "{arg}".'
    lines = [f"*{r['count']} ONU cocok \"{arg}\"*"] + [
        _fmt_onu_line(o) + f" | ID {o['id']}" for o in r['onus']]
    if r['count'] == 10:
        lines.append('(maks 10 — persempit kata kunci)')
    return '\n'.join(lines)


def _cmd_onu(arg):
    if not arg:
        return 'Format: /onu <ID atau nama>, contoh: /onu 125 atau /onu budi'
    if arg.isdigit():
        d = tool_onu_detail({'onu_id': int(arg)})
    else:
        r = tool_search_onu({'query': arg, 'limit': 5})
        if not r.get('onus'):
            return f'Tidak ada ONU yang cocok dengan "{arg}".'
        if r['count'] > 1:
            return _cmd_search(arg) + '\nKetik /onu <ID> untuk detail.'
        d = tool_onu_detail({'onu_id': r['onus'][0]['id']})
    if d.get('error'):
        return d['error']
    online = d['status'] == 'online'
    lines = [f"*{d.get('name') or '-'}* (ID {d['id']})",
             f"OLT: {d['olt']} {d['interface']}",
             f"Status: {d['status']}" + (f" — {d['last_down_reason']}" if not online and d.get('last_down_reason') else ''),
             f"PPPoE: {d.get('pppoe') or '-'} | SN: {d.get('serial') or '-'}",
             f"Model: {d.get('model') or '-'}"]
    if online:
        lines.append(f"RX ONU: {_fmt_rx(d.get('onu_rx_power_dbm') or d.get('rx_power_dbm'))} | "
                     f"RX OLT: {_fmt_rx(d.get('rx_power_dbm'))} | TX: {_fmt_rx(d.get('tx_power_dbm'))}")
    if d.get('distance_m'):
        lines.append(f"Jarak: {d['distance_m']} m")
    lines.append(f"Online terakhir: {d.get('last_online') or '-'} | Offline terakhir: {d.get('last_offline') or '-'}")
    return '\n'.join(lines)


def _cmd_problems(arg):
    r = tool_problem_onus({'olt': arg or None, 'limit': 20, 'include_weak_signal': False})
    rows = r['not_online']
    if not rows:
        return 'Tidak ada ONU yang bermasalah' + (f' di OLT "{arg}".' if arg else '. Semua online.')
    head = f"*{len(rows)} ONU tidak online*" + (f' (OLT "{arg}")' if arg else '') + (' — 20 terbaru' if len(rows) == 20 else '')
    return '\n'.join([head] + [_fmt_onu_line(o) for o in rows])


def _cmd_weak(arg):
    q = ONU.query.filter(ONU.status == 'online', ONU.rx_power.isnot(None), ONU.rx_power < -27)
    if arg:
        q = q.join(OLT, ONU.olt_id == OLT.id).filter(OLT.name.ilike(f'%{arg}%'))
    rows = q.order_by(ONU.rx_power).limit(20).all()
    if not rows:
        return 'Tidak ada ONU online dengan redaman di bawah -27 dBm.'
    return '\n'.join([f'*{len(rows)} ONU redaman lemah (< -27 dBm)*'] + [_fmt_onu_line(_onu_brief(o)) for o in rows])


def _cmd_alerts(arg):
    hours = int(arg) if arg.isdigit() else 6
    r = tool_recent_alerts({'hours': hours})
    if not r['alerts']:
        return f'Tidak ada alert dalam {r["hours"]} jam terakhir.'
    return '\n'.join([f"*Alert {r['hours']} jam terakhir* ({len(r['alerts'])})"] + [
        f"- {a['time']} [{a['severity']}] {a['title']}" for a in r['alerts'][:15]])


def _cmd_incidents(_arg):
    rows = tool_incidents({'status': 'active', 'limit': 15})['incidents']
    if not rows:
        return 'Tidak ada insiden gangguan aktif.'
    label = {'open': 'belum diterima', 'acknowledged': 'diterima', 'en_route': 'menuju lokasi',
             'on_site': 'di lokasi'}
    out = [f'*{len(rows)} insiden aktif*']
    for i in rows:
        who = i.get('diterima_oleh') or ', '.join(i.get('penanggung_jawab') or []) or '-'
        out.append(f"#{i['id']} {i['titik']} — {i['terdampak']} plg, {i['dugaan_penyebab']}, "
                   f"{label.get(i['status'], i['status'])} ({who})")
    return '\n'.join(out)


def _cmd_diagnose(arg):
    if not arg:
        return 'Format: /diagnosa <ID atau nama>, contoh: /diagnosa budi'
    if arg.isdigit():
        o = db.session.get(ONU, int(arg))
    else:
        r = tool_search_onu({'query': arg, 'limit': 5})
        if not r.get('onus'):
            return f'Tidak ada ONU yang cocok dengan "{arg}".'
        if r['count'] > 1:
            return _cmd_search(arg) + '\nKetik /diagnosa <ID>.'
        o = db.session.get(ONU, r['onus'][0]['id'])
    if not o:
        return 'ONU tidak ditemukan.'
    from diagnosis import diagnose_onu
    d = diagnose_onu(o)
    icon = {'critical': '🔴', 'warning': '🟠', 'info': '🔵', 'ok': '🟢'}
    out = [f"*Diagnosa {o.name or '-'}* (ID {o.id})"]
    out += [f"{icon[f['level']]} {f['text']}" for f in d['findings']]
    p = d.get('pppoe')
    if p:
        ping = f", ping {p['rtt_ms']} ms" if p.get('rtt_ms') is not None else ''
        out.append(f"PPPoE: {'tersambung' if p['session_up'] else 'tidak login'}"
                   f"{' ' + p['ip'] if p.get('ip') else ''}{', uptime ' + p['uptime'] if p.get('uptime') else ''}{ping}")
    e = d['events_24h']
    out.append(f"24 jam: PPPoE putus {e['pppoe_drops']}x, ONU drop {e['onu_drops']}x")
    if d.get('action'):
        out.append(f"Saran: {d['action']}")
    return '\n'.join(out)


def _cmd_snmp(arg):
    if arg:  # /snmp <nama perangkat> → detail singkat
        d = tool_snmp_device({'device': arg})
        if d.get('error'):
            alt = d.get('mungkin_maksud')
            return d['error'] + (f" — mungkin: {', '.join(alt)}" if alt else '')
        res = [f"*{d['nama']}* ({d['ip']}) — {d['status']}" + (f": {d['alasan']}" if d.get('alasan') else '')]
        vals = [f"CPU {round(d['cpu_pct'])}%" if d.get('cpu_pct') is not None else '',
                f"RAM {round(d['ram_pct'])}%" if d.get('ram_pct') is not None else '',
                f"suhu {round(d['suhu_c'])}°C" if d.get('suhu_c') is not None else '']
        res.append(' | '.join(v for v in vals if v) + f" | port aktif {d['port_aktif']}/{d['port_total']}")
        for p in d['port_turun'][:8]:
            res.append(f"- TURUN {p['port']}" + (f" ({p['keterangan']})" if p.get('keterangan') else ''))
        for p in d['port_tersibuk'][:5]:
            res.append(f"- {p['port']}" + (f" ({p['keterangan']})" if p.get('keterangan') else '') +
                       f": ↓{p['masuk_mbps'] or 0} ↑{p['keluar_mbps'] or 0} Mbps" +
                       (f", {p['utilisasi_pct']}%" if p.get('utilisasi_pct') is not None else ''))
        return '\n'.join(res)
    r = tool_snmp_devices({})
    if not r['perangkat']:
        return 'Belum ada perangkat di Monitoring SNMP.'
    c = r['jumlah']
    out = [f"*Monitoring SNMP* — {c['up']} naik, {c['down']} turun, {c['warn']} SNMP gagal, dari {c['total']}"]
    icon = {'up': '🟢', 'down': '🔴', 'warn': '🟠'}
    for d in r['perangkat'][:15]:
        cpu = f", CPU {round(d['cpu_pct'])}%" if d.get('cpu_pct') is not None else ''
        out.append(f"{icon.get(d['status'], '⚪')} {d['nama']} ({d['ip']}){cpu}")
    if r['masalah_aktif']:
        out.append('*Masalah aktif:*')
        out += [f"- {m['perangkat']}: {m['judul']}" for m in r['masalah_aktif'][:10]]
    out.append('Detail: /snmp <nama perangkat>')
    return '\n'.join(out)


def _cmd_mac(arg):
    if not arg:
        return 'Format: /mac <MAC atau IP>, contoh: /mac 4c:5e:0c:aa atau /mac 10.0.0.5'
    r = tool_find_mac({'query': arg})
    if r.get('error'):
        return r['error']
    if not r['hasil']:
        return f'"{arg}" tidak ditemukan di tabel ARP/MAC perangkat SNMP.'
    out = [f"*{len(r['hasil'])} hasil \"{arg}\"*"]
    for h in r['hasil'][:10]:
        where = f"{h['perangkat']} {h['port'] or '-'}" + (f" ({h['keterangan_port']})" if h.get('keterangan_port') else '')
        vlan = f" VLAN {h['vlan']}" if h.get('vlan') is not None else ''
        seen = 'aktif' if h['masih_terlihat'] else f"terakhir {h['terakhir_terlihat'] or '-'}"
        cust = f" — {h['pelanggan']['nama'] or h['pelanggan']['pppoe']}" if h.get('pelanggan') else ''
        out.append(f"- {h['mac']} {h['ip'] or ''} @ {where}{vlan} [{seen}]{cust}")
    return '\n'.join(out)


def _cmd_security(arg):
    d = tool_mikrotik_security({'router': arg} if arg else {})
    if d.get('error'):
        return d['error']
    t = d['totals']
    lines = [f"*Keamanan MikroTik — 24 jam*",
             f"Login gagal: {t['fails']}× dari {t['attackers']} IP · login berhasil: {t['logins']} · "
             f"perubahan user: {t['user_changes']} · alert aktif: {t['open_alerts']}"]
    if d['attackers']:
        lines.append('\n*IP penyerang teratas*')
        for a in d['attackers'][:8]:
            lines.append(f"- {a['ip']} — {a['count']}× ({', '.join(a['via']) or '-'}; user {', '.join(a['users'][:3])})"
                         + (f" · {a['asal']}" if a.get('asal') else ''))
    act = [a for a in d['alerts'] if not a['closed_at']]
    if act:
        lines.append('\n*Alert aktif*')
        for a in act[:6]:
            lines.append(f"- {a['router']}: {a['kind']} {a['key']} ({a['count']}×)")
    fwl = [g for g in d.get('fw_lists', []) if g['active']]
    if fwl:
        lines.append('\n*Ditangkap firewall (aktif)*')
        for g in fwl[:6]:
            lines.append(f"- {g['router']} {g['list']}: {g['active']} IP")
    for r in d['routers']:
        au = r.get('audit') or {}
        if au.get('score') is not None:
            crit = sum(1 for f in au.get('findings', []) if f.get('tingkat') == 'critical')
            lines.append(f"\n🛡️ {r['name']}: skor audit {au['score']}/100" + (f" · {crit} kritis" if crit else ''))
        if r['error']:
            lines.append(f"\n⚠️ {r['name']}: {r['error']}")
    if not t['fails'] and not act:
        lines.append('\nTidak ada percobaan login gagal. ✅')
    return '\n'.join(lines)


QUICK_COMMANDS = {
    'menu': _cmd_menu, 'bantuan': _cmd_menu, 'help': _cmd_menu, 'start': _cmd_menu,
    'ringkasan': _cmd_summary, 'status': _cmd_summary,
    'cari': _cmd_search,
    'onu': _cmd_onu, 'detail': _cmd_onu,
    'gangguan': _cmd_problems, 'down': _cmd_problems, 'los': _cmd_problems,
    'redaman': _cmd_weak,
    'alert': _cmd_alerts,
    'insiden': _cmd_incidents, 'incident': _cmd_incidents,
    'diagnosa': _cmd_diagnose, 'diag': _cmd_diagnose,
    'snmp': _cmd_snmp, 'perangkat': _cmd_snmp,
    'mac': _cmd_mac, 'ip': _cmd_mac,
    'keamanan': _cmd_security, 'security': _cmd_security, 'serangan': _cmd_security,
}


def quick_command(text):
    """Jawaban perintah /… atau None bila bukan perintah cepat."""
    if not text.startswith('/'):
        return None
    head, _, arg = text[1:].partition(' ')
    fn = QUICK_COMMANDS.get(head.lower().split('@')[0])   # '/ringkasan@namabot' (grup Telegram)
    if not fn:
        return None
    try:
        return fn(arg.strip())[:3500]
    except Exception as e:
        logger.warning(f'[AI] quick command {head}: {e}')
        return f'Gagal menjalankan /{head}: {str(e)[:120]}'


# ─────────────────────────────── percakapan ─────────────────────────────────

class _History:
    def __init__(self, max_conv=200):
        self._d = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_conv

    def get(self, key):
        with self._lock:
            ent = self._d.get(key)
            if not ent or time.time() - ent[0] > HISTORY_TTL:
                return []
            return list(ent[1])

    def put(self, key, turns):
        with self._lock:
            self._d[key] = (time.time(), turns[-HISTORY_TURNS * 2:])
            self._d.move_to_end(key)
            while len(self._d) > self._max:
                self._d.popitem(last=False)

    def clear(self, key):
        with self._lock:
            self._d.pop(key, None)


HISTORY = _History()


def ask(conv_key, question):
    """Jawab pertanyaan. Mengembalikan teks balasan (tidak pernah raise)."""
    question = (question or '').strip()[:2000]
    if not question:
        return 'Pertanyaannya kosong.'
    if question.lower() in ('/reset', 'reset', '/baru'):
        HISTORY.clear(conv_key)
        return 'Percakapan direset.'
    cfg = get_config(include_key=True)
    if cfg['ai_enabled'] != '1':
        return 'AI agent NMS belum diaktifkan.'
    quick = quick_command(question)
    if quick is not None:
        return quick
    if question.startswith('/'):
        return 'Perintah tidak dikenal. Ketik /menu untuk daftar perintah.'
    if cfg['ai_provider'] == 'anthropic' and not cfg['api_key']:
        return 'Kunci API AI belum diisi di pengaturan NMS.'
    history = HISTORY.get(conv_key)
    messages = history + [{'role': 'user', 'content': question}]
    try:
        if cfg['ai_provider'] == 'anthropic':
            answer = _call_anthropic(cfg, messages)
        else:
            answer = _call_openai(cfg, messages)
    except httpx.TimeoutException:
        return 'Maaf, AI sedang tidak bisa dihubungi — ' + _timeout_message(cfg, REQUEST_TIMEOUT)
    except Exception as e:
        logger.warning(f'[AI] {cfg["ai_provider"]} error: {e}')
        return f'Maaf, AI sedang tidak bisa dihubungi — {str(e)[:320]}'
    answer = wa_format(answer) or '(tidak ada jawaban)'
    HISTORY.put(conv_key, messages + [{'role': 'assistant', 'content': answer}])
    return answer[:3500]


# ───────────────────────────── Telegram polling ─────────────────────────────

_tg_thread = None


def start_telegram_poller(app):
    """Long-poll getUpdates bot Telegram yang dipakai alert; balas chat ber-whitelist."""
    global _tg_thread
    if _tg_thread and _tg_thread.is_alive():
        return

    def loop():
        offset = None
        while True:
            try:
                with app.app_context():
                    cfg = get_config()
                    from models import BotConfig
                    bot = BotConfig.query.filter_by(bot_type='telegram').first()
                    token = bot.bot_token if bot else ''
                    active = cfg['ai_enabled'] == '1' and cfg['ai_channel_telegram'] == '1' and token
                if not active:
                    time.sleep(30)
                    continue
                params = {'timeout': 25, 'allowed_updates': '["message"]'}
                if offset is not None:
                    params['offset'] = offset
                r = httpx.get(f'https://api.telegram.org/bot{token}/getUpdates', params=params, timeout=35)
                for upd in (r.json().get('result') or []):
                    offset = upd['update_id'] + 1
                    msg = upd.get('message') or {}
                    text = msg.get('text') or ''
                    chat_id = str((msg.get('chat') or {}).get('id', ''))
                    if not text or not chat_id:
                        continue
                    with app.app_context():
                        if not sender_allowed('telegram', chat_id):
                            continue
                        from helpers import log_action
                        reply = ask(f'tg:{chat_id}', text)
                        try:
                            log_action('ai_question', 'ai', target=f'telegram:{chat_id}', detail=text[:200])
                        except Exception:
                            pass
                    httpx.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=15,
                               json={'chat_id': chat_id, 'text': reply})
            except Exception as e:
                logger.warning(f'[AI] telegram poller: {e}')
                time.sleep(10)

    _tg_thread = threading.Thread(target=loop, name='ai-telegram-poller', daemon=True)
    _tg_thread.start()
