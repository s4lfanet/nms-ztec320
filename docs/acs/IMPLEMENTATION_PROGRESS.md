# Progres implementasi Native ACS

Diperbarui setiap PR. Status: ✅ selesai & teruji · 🟡 sebagian · ⏳ belum.
"Teruji" berarti otomatis (unit/integrasi/simulator) kecuali ditulis "fisik".

| Fase | Status | PR | Catatan |
|---|---|---|---|
| 0 — Audit & rancangan | ✅ | #226 | 4 dokumen di `docs/acs/`, simulator legacy disimpan |
| 1 — Kerangka layanan Rust | ✅ | #227 | Lihat rincian di bawah |
| 2 — Protokol CWMP inti | 🟡 | #228 | Mesin protokol & sesi selesai; antrean tugas (Phase 10) dan penyimpanan DB (Phase 6) belum, jadi produksi hanya menerima Inform. Rincian: `CWMP_PROTOCOL_IMPLEMENTATION.md` |
| 5a — Simulator diperbaiki | ⏳ | | |
| 6 — DB (revisi A) | ✅ | (PR ini) | `acs_devices`, `acs_device_events`, `acs_parameters`; Inform tersimpan |
| 3, 4, 6–17 | ⏳ | | Urutan di `IMPLEMENTATION_ROADMAP.md` |

## Phase 1 — rincian

Dikerjakan: crate `acs/` (`salfanet-acs` 0.1.0, Rust 2024, MSRV 1.88): konfigurasi
dari env dengan validasi (token wajib ≥24, API internal hanya loopback, rentang
angka), normalisasi `DATABASE_URL` gaya SQLAlchemy → sqlx (SQLite `mode=rw`,
`postgresql+driver` → `postgres`), pool SQLx Any (SQLite & PostgreSQL) dengan
`busy_timeout` 5 s, `/healthz`, `/readyz`, `/metrics` (Bearer), `/api/v1/status`
(Bearer, perbandingan waktu-konstan), batas body/timeout/konkurensi, shutdown
halus SIGTERM/Ctrl-C, log teks/JSON tanpa token/password. Job CI `acs`: fmt,
clippy `-D warnings`, test (termasuk Postgres 16 service), build release, `cargo audit`.

Bukti:

- 17 tes (10 unit + 7 integrasi) lulus lokal; tes PostgreSQL dijalankan terhadap
  PostgreSQL 16 lokal dan lulus.
- Biner release (5,7 MB) dijalankan sungguhan: konfigurasi tanpa token / bind
  publik ditolak (exit 2); health/ready/status/metrics benar; token tidak muncul
  di log; SIGTERM → exit 0; RSS ±7,5 MB saat idle.
- `cargo audit`: 2 advisory pada dependensi transitif (`ctutils` RUSTSEC-2026-0385,
  `libsqlite3-sys` RUSTSEC-2026-0459) diperbaiki dengan memperbarui lockfile
  (ctutils 0.4.9, libsqlite3-sys 0.40.0); kini bersih.

Belum (sengaja, fase berikutnya): endpoint CWMP (Phase 2), tabel `acs_*`
(Phase 6), pemasangan di VPS/Docker/Windows (Phase 15). Layanan ini belum
dijalankan oleh instalasi apa pun.

## Phase 2 — rincian

Dikerjakan: parser/serializer SOAP aman (quick-xml 0.42), 4 RPC dari CPE, 13 RPC
dari ACS, mesin sesi dengan korelasi ID dan hasil `Response/Fault/ProtocolError/Unknown`,
penyimpanan sesi terbatas, endpoint HTTP di port terpisah (nonaktif bila
`ACS_CWMP_BIND` kosong), Basic auth opsional, metrik `acs_cwmp_*`.

Bukti: 42 tes otomatis lulus; interop dengan simulator legacy (16 dan 200 CPE)
tanpa error; XXE → 400 dan body 2 MB → 413 lewat HTTP sungguhan; RSS ±6–8 MB.
`cargo audit`: quick-xml dinaikkan 0.39 → 0.42 karena RUSTSEC-2026-0194/0195; kini bersih.
Ditemukan & diperbaiki saat uji biner: metrik CWMP tidak muncul di `/metrics`
(sudah ada tes regresi).

Status 🟡 karena: belum ada sumber tugas nyata (Phase 10) dan Inform belum
disimpan (Phase 6). Belum diuji dengan modem fisik.

## Phase 6 — rincian

Dikerjakan: model `AcsDevice`/`AcsDeviceEvent`/`AcsParameter` di `backend/models.py`
+ revisi Alembic `i9a0b1c2d3e4` (aditif, downgrade bersih); DDL untuk tes Rust
dihasilkan dari model (`backend/acs_schema.py` → `acs/schema/*.sql`) dan dijaga
`tests/test_acs_schema.py` (file = model, migrasi = model, downgrade bersih);
`acs_device_events` masuk `TELEMETRY_TABLES` backup. Di Rust: `persist.rs`
(upsert perangkat per `device_key`, event, parameter hanya ditulis bila berubah,
nilai password/PSK tidak disimpan, waktu UTC naif seperti kolom NMS, dialek
SQLite/PostgreSQL), pemangkas event 30 hari per jam, `/readyz` gagal dengan
`reason: schema` bila tabel belum dibuat NMS, metrik `acs_db_write_failures_total`.
Gagal tulis DB tidak memutus sesi CWMP (modem tetap mendapat InformResponse).

Bukti: 50 tes Rust (SQLite + PostgreSQL 16 lokal), 3 tes Python baru, seluruh
1.064 tes backend lulus. E2E: DB dibuat Flask `db.create_all()` (WAL) → biner
ACS + simulator 200 CPE selama ±10 dtk → 800 Inform, 0 gagal tulis, sementara
proses Python lain menulis 1.846 kali ke DB yang sama tanpa satu pun "database is
locked"; data dibaca kembali lewat model SQLAlchemy (tipe `datetime` benar).
Itu bukan benchmark kapasitas (Phase 14).

Belum: tampilan di NMS (Phase 8/11), pemetaan ONU (Phase 7), tugas (Phase 10).
