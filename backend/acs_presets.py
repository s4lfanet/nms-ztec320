"""Preset Native ACS — setara "preset" GenieACS, dibuat aman.

Preset = kondisi + aksi. Kondisi: kode event Inform (`0 BOOTSTRAP`, `1 BOOT`, `2 PERIODIC`, ... kosong = semua),
filter modem (model data, pabrikan, produk, tag wajib). Aksi (hanya yang aman/idempoten):
  add_tag / remove_tag   — ubah tag NMS (tidak menyentuh modem);
  refresh_params         — antrekan GetParameterValues (hanya MEMBACA modem);
  run_provision          — majukan pemeriksaan aturan Provision (aturan itu sendiri tetap dry_run/apply sendiri).
Preset tidak pernah menulis parameter modem langsung: penyetelan hanya lewat aturan Provision yang punya dry_run.
Cara kerja: tiap siklus memproses event baru (id > watermark) sekali saja; preset baru mulai dari event terakhir
(riwayat lama tidak diputar ulang). Mode `dry_run` hanya menghitung modem yang cocok.
"""
import json
import time
from datetime import datetime, timezone

import acs_client
from extensions import logger
from models import (AcsDevice, AcsDeviceEvent, AcsDeviceTag, AcsPreset, AcsProvRule, AcsProvState, db)

EVENT_BATCH = 500
MAX_ACTIONS = 6
MAX_TAGS = 20
CREATED_BY = 'nms-preset'
ACTION_TYPES = ('add_tag', 'remove_tag', 'refresh_params', 'run_provision', 'run_workflow')
AUTO_WORKFLOWS = ('fh_acl_rules', 'zte_http_wan')   # tanpa argumen; nokia_pppoe hanya manual (butuh VLAN/akun)
EVENT_CODES = ('0 BOOTSTRAP', '1 BOOT', '2 PERIODIC', '3 SCHEDULED', '4 VALUE CHANGE', '6 CONNECTION REQUEST',
               '7 TRANSFER COMPLETE', '8 DIAGNOSTICS COMPLETE', 'M Reboot')


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _split(s):
    return [x.strip().lower() for x in (s or '').split(',') if x.strip()]


def load_actions(p):
    try:
        v = json.loads(p.actions or '[]')
    except ValueError:
        return []
    return [a for a in v if isinstance(a, dict)][:MAX_ACTIONS]


def validate_actions(raw, norm_tags):
    if not isinstance(raw, list) or not raw:
        return None, 'aksi wajib diisi'
    if len(raw) > MAX_ACTIONS:
        return None, f'maksimal {MAX_ACTIONS} aksi'
    out = []
    for a in raw:
        t = a.get('type') if isinstance(a, dict) else None
        if t not in ACTION_TYPES:
            return None, 'jenis aksi tidak dikenal'
        if t in ('add_tag', 'remove_tag'):
            tags, err = norm_tags([a.get('tag')])
            if err or len(tags) != 1:
                return None, err or 'tag aksi wajib diisi'
            out.append({'type': t, 'tag': tags[0]})
        elif t == 'run_workflow':
            if a.get('kind') not in AUTO_WORKFLOWS:
                return None, 'workflow otomatis harus fh_acl_rules atau zte_http_wan'
            out.append({'type': t, 'kind': a['kind']})
        elif t == 'run_provision':
            rid = a.get('rule_id')
            if not isinstance(rid, int) or db.session.get(AcsProvRule, rid) is None:
                return None, 'aturan Provision tidak ditemukan'
            out.append({'type': t, 'rule_id': rid})
        else:
            out.append({'type': t})
    return out, None


def device_matches(p, d, tags):
    if p.data_model and p.data_model != d.data_model:
        return False
    man = _split(p.manufacturers)
    if man and not any(m in (d.manufacturer or '').lower() for m in man):
        return False
    prod = f'{d.product_class or ""} {d.model_name or ""}'.lower()
    if _split(p.products) and not any(x in prod for x in _split(p.products)):
        return False
    if any(x in prod for x in _split(p.skip_products)):
        return False
    return not p.require_tag or p.require_tag in tags


def _tags_of(ids):
    out = {i: set() for i in ids}
    for did, tag in db.session.query(AcsDeviceTag.device_id, AcsDeviceTag.tag).filter(AcsDeviceTag.device_id.in_(ids)):
        out[did].add(tag)
    return out


def max_event_id():
    return db.session.query(db.func.max(AcsDeviceEvent.id)).scalar() or 0


def _do(a, d, tags, p, bucket):
    """Jalankan satu aksi untuk satu modem. → True bila ada perubahan/antrean."""
    t = a['type']
    if t == 'add_tag':
        if a['tag'] in tags or len(tags) >= MAX_TAGS:
            return False
        db.session.add(AcsDeviceTag(device_id=d.id, tag=a['tag'], created_at=_now(), created_by=CREATED_BY))
        tags.add(a['tag'])
        return True
    if t == 'remove_tag':
        if a['tag'] not in tags:
            return False
        AcsDeviceTag.query.filter_by(device_id=d.id, tag=a['tag']).delete()
        tags.discard(a['tag'])
        return True
    if t == 'run_provision':
        n = AcsProvState.query.filter_by(device_id=d.id, rule_id=a['rule_id']).update({'checked_at': datetime(1970, 1, 1)})
        return bool(n)
    if t == 'run_workflow':
        import acs_workflows
        return acs_workflows.create(d, a['kind'], {}, None, CREATED_BY, auto=True) is not None
    if t == 'refresh_params':
        import routes_acs
        from acs_autorefresh import ROOTS
        if d.data_model not in ROOTS or not acs_client.configured():
            return False
        names = routes_acs._refresh_roots(d, ROOTS[d.data_model])
        acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': names}, created_by=CREATED_BY,
                               idempotency_key=f'preset{p.id}-{d.id}-{bucket}')
        return True
    return False


BUILTINS = [  # padanan 6 preset GenieACS multitab (presets/presets.json); semuanya mulai nonaktif + dry_run
    {'key': 'bootstrap', 'name': 'bootstrap — tandai baru & ambil parameter', 'events': '0 BOOTSTRAP',
     'desc': 'Preset "bootstrap": modem baru/factory reset diberi tag "baru" dan parameternya diambil ulang (GenieACS: clear data model).',
     'actions': [{'type': 'add_tag', 'tag': 'baru'}, {'type': 'refresh_params'}]},
    {'key': 'default', 'name': 'default — segarkan parameter berkala', 'events': '2 PERIODIC',
     'desc': 'Preset "default": setiap Inform berkala, ambil ulang parameter (paling sering sekali per jam per modem).',
     'actions': [{'type': 'refresh_params'}]},
    {'key': 'inform', 'name': 'inform — periksa ACS & Connection Request', 'events': '',
     'desc': 'Preset "inform": tiap event, majukan pemeriksaan aturan "ACS & Connection Request" (provision inform2).',
     'actions': [{'type': 'run_provision', 'rule': 'acs_core'}]},
    {'key': 'connreq', 'name': 'connreq — periksa Connection Request', 'events': '',
     'desc': 'Preset "connreq": tiap event, majukan pemeriksaan aturan "Connection Request saja".',
     'actions': [{'type': 'run_provision', 'rule': 'acs_connreq'}]},
    {'key': 'useradmin', 'name': 'useradmin — periksa akun admin modem', 'events': '',
     'desc': 'Preset "useradmin": tiap event, majukan pemeriksaan aturan "User & super admin modem" (provision useradmin2).',
     'actions': [{'type': 'run_provision', 'rule': 'acs_admin'}]},
    {'key': 'remoteweb', 'name': 'remoteweb — akses web remote (WAN)', 'events': '',
     'desc': 'Preset "remoteweb": tiap event, periksa aturan "Akses web remote" dan pastikan objek ACL FiberHome / aturan web ZTE ada.',
     'actions': [{'type': 'run_provision', 'rule': 'acs_remote_web'}, {'type': 'run_workflow', 'kind': 'fh_acl_rules'},
                 {'type': 'run_workflow', 'kind': 'zte_http_wan'}]},
]


def seed_builtins(by=None):
    """Pasang preset bawaan yang belum ada (nonaktif + dry_run). Aturan Provision bawaan dipasang dulu bila perlu
    karena aksi `run_provision` menunjuk ke mereka. → jumlah preset baru."""
    import acs_provision
    acs_provision.seed_builtins(by)
    rules = {r.builtin_key: r.id for r in AcsProvRule.query.filter(AcsProvRule.builtin_key.isnot(None))}
    have = {p.builtin_key for p in AcsPreset.query.filter(AcsPreset.builtin_key.isnot(None))}
    now, n, last = _now(), 0, max_event_id()
    for b in BUILTINS:
        if b['key'] in have:
            continue
        acts = []
        for a in b['actions']:
            if a['type'] == 'run_provision':
                if a['rule'] not in rules:
                    break
                a = {'type': 'run_provision', 'rule_id': rules[a['rule']]}
            acts.append(a)
        else:
            db.session.add(AcsPreset(builtin_key=b['key'], name=b['name'], enabled=False, mode='dry_run', events=b['events'],
                                     actions=json.dumps(acts), last_event_id=last, created_at=now, updated_at=now, updated_by=by))
            n += 1
    db.session.commit()
    return n


SEED_KEY = 'acs_seed_ver'
SEED_VER = '1'


def seed_defaults_once():
    """Dipanggil saat server start: pasang aturan Provision + preset bawaan SEKALI per versi (semua nonaktif/dry_run, jadi
    tidak mengubah modem). Setelah itu bawaan yang dihapus operator tidak dipasang ulang otomatis (ada tombol Pasang bawaan)."""
    from models import SystemConfig
    row = SystemConfig.query.filter_by(key=SEED_KEY).first()
    if row is not None and row.value == SEED_VER:
        return 0
    n = seed_builtins('system')
    if row is None:
        db.session.add(SystemConfig(key=SEED_KEY, value=SEED_VER))
    else:
        row.value = SEED_VER
    db.session.commit()
    if n:
        logger.info('acs: %s preset bawaan dipasang (nonaktif, dry-run)', n)
    return n


def run_cycle():
    stats = {'presets': 0, 'events': 0, 'matched': 0, 'executed': 0}
    presets = AcsPreset.query.filter_by(enabled=True).order_by(AcsPreset.id).all()
    bucket = int(time.time() // 3600)
    for p in presets:
        stats['presets'] += 1
        want = set(_split(p.events))
        q = AcsDeviceEvent.query.filter(AcsDeviceEvent.id > p.last_event_id).order_by(AcsDeviceEvent.id).limit(EVENT_BATCH)
        evs = q.all()
        if not evs:
            continue
        stats['events'] += len(evs)
        ids = {e.device_id for e in evs if not want or e.code.lower() in want}
        devs = {d.id: d for d in AcsDevice.query.filter(AcsDevice.id.in_(ids)).all()} if ids else {}
        tagmap = _tags_of(list(devs))
        actions = load_actions(p)
        hit = [d for d in devs.values() if device_matches(p, d, tagmap.get(d.id, set()))]
        stats['matched'] += len(hit)
        p.last_event_id = evs[-1].id
        p.last_run_at = _now()
        if p.mode != 'apply':
            p.matched = (p.matched or 0) + len(hit)
            db.session.commit()
            continue
        done = 0
        for d in hit:
            changed = False
            for a in actions:
                try:
                    changed = _do(a, d, tagmap.setdefault(d.id, set()), p, bucket) or changed
                except acs_client.AcsUnavailable as e:
                    logger.warning('acs preset %s: layanan ACS mati: %s', p.id, e)
                    break
                except acs_client.AcsRejected as e:
                    logger.warning('acs preset %s %s ditolak: %s', p.id, d.device_key, e)
            done += 1 if changed else 0
        p.executed = (p.executed or 0) + done
        stats['executed'] += done
        db.session.commit()
    if stats['executed']:
        logger.info('acs presets: %s', stats)
    return stats
