# Rencana migrasi database ACS

Status: Phase 0 (rancangan). Semua migrasi lewat Alembic
(`backend/migrations/versions`) dan, untuk instalasi lama, juga didaftarkan di
`migrate_schema()` (`add_col`) sesuai AGENTS #82. Tidak ada migrasi yang
menghapus atau mengubah tipe kolom existing.

## 1. Prinsip

- **Aditif saja.** Tabel baru berprefiks `acs_`; tabel lama hanya mendapat kolom
  baru yang boleh NULL / punya default.
- **Dua dialek.** Tipe dipilih yang sama di SQLite dan PostgreSQL (Integer,
  String, Text, DateTime naif UTC, Boolean). JSON disimpan sebagai `Text`.
- **Backup dulu.** Migrasi ACS hanya berjalan setelah `db_backup` berhasil
  membuat salinan pada start yang sama; gagal backup → migrasi ACS dilewati dan
  dicatat (NMS tetap jalan dengan `acs_engine=genieacs`).
- **Rollback.** Setiap revisi punya `downgrade()` yang hanya membuang tabel/kolom
  ACS yang ditambahkan revisi itu. Data NMS existing tidak tersentuh.

## 2. Perubahan pada tabel existing

| Tabel | Kolom baru | Alasan |
|---|---|---|
| `genieacs_device_map` | — (tidak diubah) | **Keputusan Phase 7 berubah dari rancangan awal:** pemetaan Native ACS memakai tabel baru `acs_device_map` + `acs_map_history` (revisi `k1c2d3e4f5a6`). Mengubah unique constraint tabel lama di SQLite berarti membangun ulang tabel produksi, dan tabel terpisah membuat GenieACS & Native ACS dapat berjalan berdampingan selama transisi. |
| `acs_bulk_jobs` | `engine` (str, default `'genieacs'`) | Bulk job mencatat mesin yang dipakai. |

## 3. Tabel baru (urutan revisi)

**Revisi A — inti (Phase 6, dikerjakan: `i9a0b1c2d3e4`)** — `acs_devices`,
`acs_device_events`, `acs_parameters` (parameter dimajukan dari Revisi B).
`acs_sessions` ditunda: riwayat percobaan per tugas (`acs_task_attempts`, Phase 10)
lebih berguna daripada log semua sesi periodik. Model ada di `backend/models.py`
(`AcsDevice`, `AcsDeviceEvent`, `AcsParameter`); tabel dibuat `db.create_all()`
saat NMS start (instalasi yang tidak memakai Alembic) dan oleh revisi Alembic.

Rancangan awal (untuk acuan):

| Tabel | Kolom utama | Indeks / unik |
|---|---|---|
| `acs_devices` | id, device_key (`OUI-ProductClass-Serial`), oui, product_class, serial, manufacturer, model, sw_version, hw_version, data_model (`tr098`/`tr181`), conn_req_url, last_inform_at, last_boot_at, first_seen_at, enrolled (bool), profile_id, profile_status | unik `device_key`; indeks `serial`, `last_inform_at` |
| `acs_device_events` | id, device_id, code (mis. `0 BOOTSTRAP`), command_key, at | indeks `(device_id, at)`; retensi 30 hari |
| `acs_sessions` | id, device_id, started_at, ended_at, rpc_count, outcome, fault_code | indeks `(device_id, started_at)`; retensi 7 hari |

**Revisi B — parameter (Phase 3–4)**

| Tabel | Kolom utama | Catatan |
|---|---|---|
| `acs_parameters` | device_id, path, value, xsd_type, writable, updated_at | unik `(device_id, path)`; ditulis hanya bila nilai berubah; rahasia (password/PSK) disimpan terenkripsi atau tidak disimpan |
| `acs_device_state` | device_id, domain (mis. `optical.rx_power`), raw_path, raw_value, value, unit, source, validated, profile_version, updated_at | unik `(device_id, domain)` — keadaan terkini ternormalisasi |
| `acs_optical_samples` | device_id, at, rx_dbm, tx_dbm, temp_c | riwayat terpisah dari keadaan terkini; agregat per jam mengikuti pola `onu_rx_hourly` |
| `acs_profiles` | id, key, vendor, match JSON, body JSON, version, status (`unverified`/`simulator_tested`/`physical_verified`/`firmware_verified`/`unsupported`) | profil bawaan dimuat dari file JSON di repo; baris DB hanya untuk override lokal |

**Revisi C — tugas (Phase 10)**

| Tabel | Kolom utama | Catatan |
|---|---|---|
| `acs_tasks` | id, device_id, kind, payload JSON, status, priority, idempotency_key, not_before, expires_at, attempts, claimed_by, claimed_at, result JSON, fault_code, fault_string, created_by, created_at, finished_at | unik `idempotency_key`; indeks `(device_id, status, priority)`. Klaim atomik: `UPDATE … WHERE status='queued' AND id=?` (SQLite) / `FOR UPDATE SKIP LOCKED` (PostgreSQL) |
| `acs_task_attempts` | task_id, started_at, ended_at, outcome, detail | riwayat percobaan |
| `acs_map_history` | onu_id, device_id, action (`link`/`unlink`/`replace`/`pin`), confidence, by_user, at, note | jejak audit pemetaan (Phase 7) |

**Revisi D — firmware & template (Phase 10–11)**: `acs_firmware`
(file, model, hw, checksum sha256, ukuran), `acs_firmware_jobs`,
`acs_templates` (versi, isi JSON, cakupan vendor/model/firmware).

## 4. Volume dan retensi

- Parameter: hanya diff yang ditulis; refresh pohon penuh hanya saat
  `0 BOOTSTRAP`, perangkat baru, atau permintaan manual.
- Event 30 hari, sampel optik mentah 48 jam + per jam 90 hari. Event dipangkas
  oleh layanan ACS sendiri (tugas per jam di proses `salfanet-acs`) karena ACS
  pemilik penulisan tabel itu; tidak menambah job di NMS.
- `db_backup` mengosongkan tabel telemetri pada salinan backup
  (`TELEMETRY_TABLES`); `acs_optical_samples`, `acs_device_events`,
  `acs_sessions` ditambahkan ke daftar itu.

## 5. Prosedur uji migrasi

1. Salin DB produksi (SQLite) → jalankan `upgrade` → jalankan seluruh tes
   backend → `downgrade` → bandingkan skema dan isi tabel non-ACS (harus identik).
2. Ulangi pada PostgreSQL 16 (Docker Compose).
3. Instalasi lama tanpa Alembic terbaru: start aplikasi → `migrate_schema()`
   menambah kolom; tes `test_migrate_schema.py` diperluas untuk kolom baru.

## 6. Risiko

- **SQLite terkunci** saat Rust dan Flask menulis bersamaan → WAL + busy
  timeout + transaksi pendek; diukur di uji beban.
- **Pergantian nama model** `GenieacsDeviceMap` → alias saja, nama tabel tetap.
- **Data pemetaan lama**: baris `match_method='mac'` diberi `confidence='possible'`
  dan tidak dihapus; pengguna meninjau dari daftar "Perlu ditinjau".
