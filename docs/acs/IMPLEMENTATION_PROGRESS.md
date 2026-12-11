# Progres implementasi Native ACS

Diperbarui setiap PR. Status: ✅ selesai & teruji · 🟡 sebagian · ⏳ belum.
"Teruji" berarti otomatis (unit/integrasi/simulator) kecuali ditulis "fisik".

| Fase | Status | PR | Catatan |
|---|---|---|---|
| 0 — Audit & rancangan | ✅ | #226 | 4 dokumen di `docs/acs/`, simulator legacy disimpan |
| 1 — Kerangka layanan Rust | ✅ | #227 | Lihat rincian di bawah |
| 2 — Protokol CWMP inti | ✅ | #228 | Mesin protokol & sesi; kini dipakai antrean tugas (Phase 10) dan penyimpanan (Phase 6). Rincian: `CWMP_PROTOCOL_IMPLEMENTATION.md` |
| 5a — Simulator diperbaiki | ✅ | #235 | `tools/cpe-simulator/simulate-cpe.js` + 9 tes, job CI `cpe-simulator` |
| 6 — DB (revisi A) | ✅ | #229 | `acs_devices`, `acs_device_events`, `acs_parameters`; Inform tersimpan |
| 10 — Antrean tugas | ✅ | #230 | Persisten, retry/unknown, rahasia terenkripsi, API internal; dikirim saat Inform berikutnya |
| 7 — Pemetaan ONU ↔ ACS | ✅ | #231 | Rekonsiliasi otomatis + manual, riwayat, API |
| 8 — Panel Native ACS di View ONU | ✅ | #232 | Data perangkat, parameter, event, tugas, aksi refresh/reboot/factory reset |
| 3 — Profil vendor | ✅ | #233 | Skema + validator, 5 profil (semua `unverified`), dipilih saat Inform, akar refresh |
| 4 — Normalisasi | ✅ | #234 | `acs_device_state` per domain, satuan dari profil, nilai tak wajar ditandai |
| 9 — Hibrida OMCI/ACS | ✅ | #236 | Kunci per ONU, pemilik domain, ubah WiFi/PPPoE via ACS + verifikasi baca-ulang |
| 11 — Menu Native ACS | ✅ | #237 | Ringkasan, perangkat, tugas, profil, pengaturan, firmware |
| 12 — Diagnosis OLT × ACS | ✅ | #238 | Temuan korelasi di diagnosis ONU, alert layanan ACS, tool AI `acs_native` |
| 13 — Keamanan | ✅ | #239 | `known_only`, batas Inform per IP, blokir brute force, Connection Request anti-SSRF, `SECURITY_AUDIT.md` |
| 14 — Benchmark | ✅ | #240 | 16–10 000 CPE, SQLite & PostgreSQL, `PERFORMANCE_BENCHMARK.md` |
| 15 — Deploy | ✅ | #241 | Supervisor proses di NMS, rilis biner otomatis, Docker, Windows, panduan deploy & rollback |
| 16–17 — Matriks & laporan uji | ✅ dokumen · ⏳ uji fisik | (PR ini) | `DEVICE_COMPATIBILITY_MATRIX.md`, `TEST_REPORT.md`; uji modem fisik menunggu perangkat |

## Phase 1 — rincian

Dikerjakan: crate `acs/` (`salfanet-acs` 0.1.0, Rust 2024, MSRV 1.94 — sqlx 0.9 membutuhkannya; dikoreksi di Phase 16): konfigurasi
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

## Phase 10 — rincian

Dikerjakan: tabel `acs_tasks` + `acs_task_attempts` (model, revisi Alembic
`j0b1c2d3e4f5`, DDL uji); `acs/src/tasks.rs` sebagai `WorkSource` nyata:
klaim atomik per perangkat (prioritas lalu urutan), riwayat percobaan,
kebijakan hasil (sukses → `completed`; fault 9002/9004 → ulang dengan jeda
60 dtk × 2ⁿ maks 1 jam; fault lain/protokol → `failed`; sesi putus → baca-saja
diulang, yang mengubah perangkat → `unknown`), pemulihan tugas `running` saat
start, kedaluwarsa (bawaan 7 hari, maks 30), pemangkasan tugas selesai > 90 hari,
idempotency key. Nilai rahasia (password/PSK, kredensial download) disimpan
terenkripsi Fernet dengan kunci yang sama dengan `encrypt_field` NMS
(`CREDENTIAL_ENCRYPTION_KEY`/`SECRET_KEY`), dikirim asli ke CPE, lalu payload
disamarkan permanen setelah tugas selesai/kedaluwarsa/dibatalkan; tanpa kunci,
tugas berisi rahasia ditolak (422). API internal (Bearer): `POST/GET /api/v1/tasks`,
`GET /api/v1/tasks/{id}`, `POST /api/v1/tasks/{id}/cancel`. Metrik `acs_tasks_*`.

Bukti: 56 tes Rust (SQLite + PostgreSQL 16), termasuk interop Fernet dua arah
dengan Python `cryptography` memakai rumus kunci NMS (`tests/crypto_compat.rs`,
wajib di CI; token dibuat saat tes, tanpa literal di repo). E2E biner release + simulator legacy: GPV, SPV berisi PSK, dan
Reboot dibuat lewat API → ketiganya `completed`; payload terenkripsi buatan Rust
didekripsi `decrypt_field` NMS; PSK tidak muncul sebagai teks biasa di DB maupun log.

Batasan: tanpa Connection Request (Phase 13), tugas menunggu Inform periodik
berikutnya (`delivery: next_inform`). Verifikasi baca-ulang setelah tulis dan
kunci OMCI↔ACS ada di Phase 9. Simulator legacy menerima SPV apa pun (kelemahan
yang tercatat), jadi `completed` di E2E belum membuktikan validasi sisi CPE.

## Phase 7 — rincian

Dikerjakan (sisi NMS, Python): tabel `acs_device_map` + `acs_map_history`
(revisi `k1c2d3e4f5a6`; tabel baru, bukan mengubah `genieacs_device_map`);
`backend/acs_mapping.py`: normalisasi serial (ASCII/heksa `48575443…`↔`HWTC…`,
pemisah, huruf besar) dan MAC, bukti dari serial, MAC WAN/PPPoE (dibandingkan
dengan caller-id sesi PPPoE dan serial ONU EPON berupa MAC), username PPPoE;
tingkat `exact`/`high` (otomatis), `possible`/`ambiguous` (tidak otomatis);
satu ONU ↔ satu perangkat; perebutan ONU oleh dua perangkat → keduanya ambigu;
tautan basi ditandai `stale`; penggantian modem hanya lewat bukti kuat; tautan
manual dikunci. Dijalankan link poller tiap `acs_map_minutes` (bawaan 10, 0 =
mati) hanya bila `acs_devices` berisi. API: `GET /api/acs/devices`
(filter/cari/paging + klasifikasi & kandidat), `GET /api/onu/<id>/acs`,
`POST /api/acs/map`, `DELETE /api/acs/map/<onu_id>`, `POST /api/acs/reconcile`,
`GET /api/acs/map-history`. Baca = `view_onus`, ubah = `genieacs_manage`.
Hapus ONU → tautan ikut dihapus, riwayat tetap.

Bukti: 12 tes baru (normalisasi, semua tingkat keyakinan, ambigu, stale/restore,
penggantian modem, manual tidak ditimpa, hapus ONU, API + izin dengan header CSRF
benar); 5.000 ONU × 5.000 perangkat direkonsiliasi 0,51 dtk; seluruh 1.076 tes
backend lulus. E2E: dua perangkat yang dibuat biner ACS dari simulator tertaut
`exact` ke ONU yang serialnya disimpan dalam bentuk heksa.

Belum: UI (Phase 8/11). Serial TR-069 vs GPON pada modem fisik tiap vendor belum
diverifikasi — bisa berbeda dari asumsi (ditangani lewat tautan manual).

## Phase 8 — rincian

- **Rust**: hasil `GetParameterValues` kini disimpan ke `acs_parameters` (rahasia terenkripsi seperti
  Inform; kolom `value` kosong) dan `acs_tasks.result` hanya berisi `{rpc, count, stored}` —
  nilai parameter tidak pernah tersimpan di hasil tugas.
- **Backend**: `acs_client.py` (API internal ACS, `ACS_INTERNAL_URL`/`ACS_INTERNAL_TOKEN`, batas 5 dtk;
  `AcsUnavailable` → 503, `AcsRejected` → 400). `GET /api/onu/<id>/acs` memuat perangkat, kandidat
  (bila belum tertaut), parameter (rahasia `***`, maks 2000), 20 event, 20 tugas tanpa payload;
  `result` lama yang masih memuat `params` dipangkas menjadi `count`. `POST /api/onu/<id>/acs/action`
  (`genieacs_manage`): `refresh` (GPV akar sesuai data model), `reboot`, `factory_reset`
  (wajib `confirm: "FACTORY RESET"`); ditolak bila belum tertaut (404) atau tautan stale (409);
  kunci idempoten per ONU+aksi+menit. `POST /api/onu/<id>/acs/tasks/<tid>/cancel` hanya untuk tugas
  milik perangkat ONU itu.
- **Frontend**: `components/acs/AcsNativePanel.tsx` di bawah panel GenieACS. Tidak tampil bila
  belum ada perangkat Native ACS sama sekali (instalasi tanpa ACS tidak berubah). Label sumber
  "Native ACS" agar tidak tercampur dengan data OLT/OMCI/GenieACS. Perintah dikirim saat Inform
  berikutnya (Connection Request belum ada) — dinyatakan di UI. Status `unknown` diberi peringatan
  agar perangkat dicek sebelum mengulang.
- **Uji**: Rust (GPV → acs_parameters, PSK tidak tersimpan polos), backend 19 tes (termasuk hasil lama
  tidak membocorkan PSK), vitest 4 tes panel. E2E binary rilis + simulator legacy (10 CPE, TR-098 &
  TR-181): refresh → 37/38 parameter tersimpan, 2 rahasia tersamar, PSK tidak ada di DB/respons/log,
  reboot dibatalkan sebelum terkirim, factory reset tanpa konfirmasi 400. Tampilan diperiksa di 390 px.

Belum: Connection Request (perintah langsung), set parameter (WiFi/PPPoE) dari UI, halaman ACS
tersendiri (Phase 11), panel hibrida OMCI/ACS (Phase 9). Uji di modem fisik belum dilakukan.

## Phase 3 — rincian

- **Profil** di `acs/profiles/*.json` (panduan: `acs/profiles/README.md`), ditanam ke biner dan
  divalidasi saat start (`src/profiles.rs`): key = nama file, domain & `encoding` dari daftar tetap,
  path harus sesuai data model, path rahasia ditolak, `auto_dbm` hanya untuk `unverified`, status
  terverifikasi wajib `sources`, `extends` tanpa lingkaran, tepat satu profil generik per data model.
- **Profil bawaan**: `generic-tr098`, `generic-tr181` (path standar Broadband Forum; satuan optik
  TR-181 0,001 dBm), `huawei-tr098`, `zte-tr098`, `fiberhome-tr098`. Semua `unverified`.
  FiberHome sengaja tanpa path optik/WLAN 5 GHz — belum diketahui, tidak ditebak.
- **Pemilihan** tiap Inform → `acs_devices.profile_key/profile_version/profile_status` (kolom baru:
  model, `migrate_schema` add_col, revisi Alembic `l2d3e4f5a6b7`).
- **API internal**: `GET /api/v1/profiles`, `GET /api/v1/profiles/{key}` (parameter efektif).
- **"Ambil parameter"** memakai akar `refresh` profil (diwarisi lewat `extends`), cadangan akar
  data model. Panel menampilkan profil + statusnya.
- **Uji**: Rust 26 unit + integrasi (SQLite & PostgreSQL 16), backend 1087, vitest 53.
  E2E simulator: Huawei→huawei-tr098, ZTE→zte-tr098, FiberHome→fiberhome-tr098,
  Nokia (TR-181)→generic-tr181; refresh berakar profil membaca jumlah parameter yang sama dengan
  seluruh pohon (37/38). Catatan: simulator mengirim `OpticalSignalLevel` dalam dBm, bukan
  0,001 dBm seperti spesifikasi — diperbaiki di Phase 5a; normalisasi (Phase 4) akan menandai
  nilai di luar rentang, bukan menyesuaikan diri dengan simulator.

Belum: normalisasi nilai (Phase 4), override profil lokal dari DB, verifikasi modem fisik.

## Phase 4 — rincian

- **Rust `src/normalize.rs`**: tiap parameter yang masuk (Inform dan hasil "Ambil parameter")
  dinormalisasi memakai profil perangkat → upsert `acs_device_state` (satu baris per domain:
  nilai, satuan, nilai & path mentah, encoding, versi profil, waktu). Domain yang tidak ada di
  parameter baru tidak disentuh. Pola `*` = indeks instance angka; instance terkecil yang terisi
  dipilih.
- **Konversi**: dBm, dBm×10/×100/×1000, mW, µW, 0,1 µW (→ 10·log₁₀), °C, °C×10, °C/256, teks,
  bilangan bulat, boolean. `auto_dbm` = tebakan rentang, ditandai "satuan ditebak".
- **Tidak mengarang nilai**: tak bisa diubah / di luar rentang fisik → `value` NULL, `valid` false,
  alasan + nilai mentah tetap tersimpan. RX di atas −8 dBm (jenuh penerima GPON) dan TX di bawah
  +0,5 dBm (minimum ONU G.984.2) tetap ditampilkan tapi diberi peringatan "periksa satuan".
- **NMS**: model `AcsDeviceState` (+ Alembic `m3e4f5a6b7c8`, `ACS_SERVICE_TABLES`, `/readyz`
  mewajibkan tabelnya), `acs_state.py` (umur; basi bila > 2× interval inform yang dilaporkan,
  min. 10 menit). `GET /api/onu/<id>/acs` memuat `state` + `olt` (RX dari OLT, terpisah).
- **UI**: blok "Nilai terbaca dari modem" — nilai + umur, nilai mentah bila tak valid, catatan
  satuan; RX OLT berdampingan dengan RX ACS, masing-masing berlabel sumbernya.
- **Uji**: Rust 33 unit (angka uji dari definisi satuan, bukan simulator) + integrasi SQLite &
  PostgreSQL; backend 25 tes ACS; vitest. E2E simulator: Huawei 13 domain terisi; TR-181
  simulator (dBm, bukan 0,001 dBm) → RX/TX tertangkap peringatan satuan, bukan diterima diam-diam.

Belum: satuan pasti per vendor (butuh modem fisik), tool AI untuk nilai ACS (Phase 12).

## Phase 5a — rincian

- `tools/cpe-simulator/simulate-cpe.js` + `lib.js` (logika murni) menggantikan simulator lama
  sebagai alat uji; `simulate-cpe.legacy.js` tetap disimpan apa adanya.
- Menutup semua kelemahan di `EXISTING_SYSTEM_AUDIT.md` §6: SPV atomik dengan 9005/9006/9007/9008,
  GPN, GetRPCMethods, Get/SetParameterAttributes, RPC tak dikenal → 9000, FactoryReset ke nilai
  pabrik, Inform dengan parameter wajib, MAC/IP valid sampai jutaan CPE, Basic auth, timeout,
  jitter, interval ikut SPV, Connection Request (opsional auth), state persisten, seed
  deterministik, Download → TransferComplete, ScheduleInform. TR-181 optik dalam 0,001 dBm.
- Uji: 9 tes `node --test` (job CI baru `cpe-simulator`). E2E dengan binary ACS rilis:
  200 CPE `--once` 0 error (p95 ≈ 110 ms, ±430 sesi/dtk di sandbox, SQLite); kredensial salah →
  semua ditolak; SPV ke parameter read-only → tugas `failed` 9003 dengan rincian 9008 per
  parameter; SPV SSID → `completed` dan terbukti lewat GPV baca-ulang; RX/TX TR-181 ternormalisasi
  tanpa peringatan; PSK tidak ada di DB/log.
- Catatan: ZTE di simulator memakai 0,1 µW untuk RX (tiruan). Dengan profil `zte-tr098`
  (`auto_dbm`) nilai seperti 70 (0,1 µW ≈ −21,5 dBm) akan dibaca sebagai 0,7 dBm dan ditandai
  peringatan satuan — contoh nyata mengapa satuan ZTE wajib diverifikasi di modem fisik.

## Phase 9 — rincian

- **Kunci per ONU** (`onu_config_lock`, `backend/onu_config.py`): jalur OMCI (`section-config`,
  `wan-service` POST/DELETE, lewat dekorator `omci_guard`) dan jalur ACS saling menolak 409
  `onu_locked`. OMCI memegang kunci selama permintaan (maks 180 dtk); ACS sampai perubahan
  selesai/diverifikasi (2× interval inform, 15 mnt–6 jam). Kunci kedaluwarsa boleh diambil alih.
  Reboot/factory reset via ACS ditolak selama ONU terkunci.
- **Pemilik domain** (`onu_config_owner`: wifi/lan/wan → omci|acs): diperbarui hanya bila
  perubahan berhasil (OMCI: respons sukses; ACS: `verified`/`applied`). Mengubah lewat metode
  lain → 409 `owner_conflict`; UI meminta konfirmasi lalu mengirim `override_owner`.
- **Ubah lewat ACS** `POST /api/onu/<id>/acs/config` (`genieacs_manage` + `configure_onu`):
  WiFi (SSID/password per WLAN) dan PPPoE (username/password, wajib ketik "UBAH PPPOE", username
  lama disimpan sebagai snapshot). Path diturunkan server dari `acs_parameters` (klien hanya
  memilih kunci WLAN dari daftar server). SPV lalu GPV baca-ulang; status `acs_config_change`:
  pending → verified | applied (hanya rahasia) | mismatch | failed | unknown | expired | cancelled.
  Tidak ada fallback ke OMCI. Rahasia tidak disimpan di perubahan maupun log.
- **Perbaikan penting**: kunci & catatan perubahan di-commit sebelum memanggil layanan ACS —
  transaksi tulis SQLite yang terbuka sempat membuat layanan ACS menunggu sampai timeout (temuan E2E).
- **UI**: bagian "Ubah lewat ACS" di panel (WLAN + pita, PPPoE, pemilik, kunci, riwayat status);
  sisi OMCI di detail ONU memakai `fetchOmciConfig` (konfirmasi pemilik).
- **Uji**: backend 9 tes baru (kunci, pemilik, verifikasi, mismatch, rahasia saja, gagal,
  layanan mati, pembersihan saat ONU dihapus); vitest 3 tes. E2E binary rilis + simulator:
  ubah SSID+password di TR-098 dan TR-181 → `verified`, OMCI 409 selama tertunda, PPPoE
  `verified` dengan snapshot, password tidak ada di DB/log.

Belum: OMCI belum diverifikasi baca-ulang (bergantung CLI OLT); domain LAN lewat ACS; uji modem fisik.

## Phase 11 — rincian

- **Halaman `/dashboard/acs`** (menu Infrastruktur → "Native ACS (TR-069)", izin `view_onus`), tab:
  Ringkasan (status layanan dari `/api/v1/status`, jumlah perangkat/inform/basi/pemetaan,
  per profil, model terbanyak, tugas 24 jam, gagal/tidak pasti 7 hari), Perangkat (filter,
  cari, tautan ke ONU, kandidat + tombol tautkan, firmware), Tugas (lintas perangkat, filter
  status, nama ONU), Profil (dari layanan + jumlah perangkat; bila layanan mati, hanya profil
  yang tercatat), Pengaturan (konfigurasi layanan baca-saja, interval rekonsiliasi — super admin,
  tombol rekonsiliasi).
- **Backend `routes_acs_admin.py`**: `GET /api/acs/overview|tasks|profiles|settings`,
  `PUT /api/acs/settings` (super admin, dijepit 0–1440), `POST /api/acs/devices/<id>/firmware`
  (`genieacs_manage` + `configure_onu`, ketik "UPGRADE FIRMWARE", URL http(s) tanpa kredensial &
  tanpa spasi/kontrol, menghormati kunci ONU) → tugas Download `1 Firmware Upgrade Image`.
- Tidak ada angka tiruan: layanan tak terjangkau dinyatakan apa adanya.
- **Uji**: backend 6 tes, vitest 2 tes (58 total), halaman masuk `scripts/ui_check` (CI
  ui-responsive). Dicek di 390 px dengan data E2E: tanpa overflow, tanpa error konsol.

## Phase 12 — rincian

`backend/acs_correlate.py` (baca DB saja, tidak menghubungi OLT/modem). Data OLT dan data modem tetap
dua sumber terpisah; korelasi hanya menghasilkan temuan, tidak menimpa nilai mana pun.

| Kode temuan | Kondisi | Level |
|---|---|---|
| `acs_rx_mismatch` | ONU online, RX modem valid & segar, selisih dengan RX OLT > `acs_rx_tolerance_db` (3) | warning; info bila satuan modem ditebak |
| `acs_wan_down` | ONU online, `wan.status` segar bukan Connected/Up | warning |
| `acs_native_stale` | ONU online tetapi modem tidak Inform lebih dari batas basi `acs_state` | info |
| `acs_alive_olt_offline` | OLT mencatat tidak online, modem Inform < 10 menit lalu | info |
| `acs_config_problem` | Perubahan via ACS 24 jam terakhir `failed`/`mismatch`/`unknown` | info |
| `acs_map_stale` | Tautan ONU ↔ modem basi (temuan lain tidak dihitung) | info |

- Disisipkan ke `diagnosis.diagnose_onu` (kegagalan baca ACS tidak menggagalkan diagnosis) + saran tindakan.
- Alert `acs_service` (target `acs`/1): hanya bila ACS dikonfigurasi dan punya perangkat; kritis setelah
  `acs_service_down_minutes` (5) tidak terjangkau / DB-skema tidak ok, dedupe, pemulihan otomatis.
- Tool AI `acs_native` (per ONU: profil, inform, nilai ternormalisasi, temuan; tanpa ONU: ringkasan armada).
- Uji: `tests/test_acs_correlate.py` (7). Seluruh backend: 1111 lolos.
- Belum: verifikasi selisih RX OLT vs modem pada modem fisik (bergantung profil vendor terverifikasi).

## Phase 13 — rincian

- Rust: `cwmp/limit.rs` (Inform/menit per IP, blokir IP setelah kredensial salah berulang), `cwmp/enrolment.rs`
  (`ACS_ENROLMENT=open|known_only`, daftar tunggu di memori), `persist::approve_device`, `connreq.rs`
  (Connection Request Digest/Basic + kebijakan alamat), API `/api/v1/enrolment*`,
  `/api/v1/devices/{id}/connection-request`, status & metrik baru. Konfigurasi di `acs/README.md`.
- NMS: setiap tugas dari panel (refresh/reboot/factory reset), ubah konfigurasi, dan firmware langsung
  mencoba Connection Request (`delivery=connection_request` bila diterima; selain itu tetap antre sampai
  Inform berikutnya). Menu Native ACS → Pengaturan: ringkasan keamanan + kartu Persetujuan perangkat.
- Simulator: `--cr-digest` (CR Digest seperti modem nyata).
- Uji: Rust (unit + integrasi SQLite & PostgreSQL), backend `tests/test_acs_security.py` (5), vitest.
  E2E dengan simulator di network namespace terpisah (IP 10.77.0.2, ACS 10.77.0.1): known_only (3 ditolak,
  2 disetujui), CR Digest → tugas selesai 0,26 dtk setelah CR, 6 URL berbahaya semua `blocked`,
  40 Inform dari 1 IP → 17 ditolak 429, brute force → IP diblokir, 0 rahasia di log.
- Belum: uji di modem fisik; TLS di depan CWMP; CR lewat STUN (TR-111).

## Phase 14 — rincian

- `tools/acs-benchmark/run_benchmark.py`: binari release + DB kosong + simulator `--once`; skenario cold/warm/tasks;
  hasil JSON. Angka & kesimpulan di `docs/acs/PERFORMANCE_BENCHMARK.md`.
- Hasil ringkas (2 vCPU, simulator di mesin yang sama): 900–1 300 sesi/dtk, 0 error sampai 10 000 CPE di SQLite
  dan PostgreSQL; 10 000 tugas GPV selesai semua; RSS < 25 MB; beban berkelanjutan 50 Inform/dtk p50 3,5 ms.
- Perbaikan dari benchmark: `PRAGMA journal_size_limit` 64 MB di koneksi SQLite ACS (WAL tak lagi tertahan ±190 MB).

## Phase 15 — rincian

- `backend/acs_supervisor.py`: NMS menjalankan `salfanet-acs` sebagai proses anak (thread `acs-supervisor`);
  pengaturan di UI (super admin) → SystemConfig `acs_*` (rahasia terenkripsi), restart otomatis saat
  konfigurasi berubah, jeda 5→60 dtk bila mati, log `instance/logs/acs.log`. Tanpa unit systemd/sudo baru:
  Apply Update cukup. Mode eksternal bila `ACS_INTERNAL_TOKEN` diset.
- Biner: `ACS_BINARY` → bawaan paket (Docker `/app/bin`, Windows `_internal/bin`) → build lokal → rilis
  GitHub `acs-<hash tree acs/>` (workflow `acs-release.yml`, musl statis, SHA-256 diverifikasi) → versi sebelumnya.
- `acs_client` memakai token/URL supervisor bila environment kosong.
- API `/api/acs/service` (GET/PUT), `/api/acs/service/restart`; kartu *Layanan Native ACS* di Pengaturan.
- Docker: tahap build Rust + port 7547; Windows: `salfanet-acs.exe` ikut paket.
- Dokumen: `DEPLOYMENT_GUIDE.md`, `ROLLBACK_GUIDE.md`.
- Uji: `tests/test_acs_supervisor.py` (7, termasuk siklus hidup dengan biner asli), vitest.
  E2E `run_server.py` sungguhan: aktifkan dari API → berjalan 7 dtk → simulator (namespace terpisah)
  Inform → tautkan ke ONU → *Ambil parameter* dari panel → Connection Request `sent`, tugas selesai
  0,34 dtk → nonaktifkan → proses berhenti; NMS dihentikan → tidak ada proses ACS yatim; 0 rahasia di log.
- Belum terverifikasi di sini (dijalankan CI): build musl, image Docker, paket Windows.

## Phase 16–17 — rincian

- `DEVICE_COMPATIBILITY_MATRIX.md`: profil & fitur per model (semua *belum terverifikasi* di perangkat;
  hasil simulator dipisahkan), prosedur 10 langkah untuk menaikkan status profil.
- `TEST_REPORT.md`: Rust 85, backend 1 123, vitest 60, simulator 10 — semua lolos; 13 skenario E2E.
- Kode mati dihapus (`onu_config.METHODS`, `acs_supervisor.instance_dir`); benchmark n=500 ditambahkan.
- Terbuka: uji modem fisik (Huawei/ZTE/FiberHome), satuan RX/TX per firmware.

