# Arsitektur integrasi Native ACS

Status: Phase 0 (rancangan) · bergantung pada `EXISTING_SYSTEM_AUDIT.md`.
Keputusan pemilik (2026-12-10): satu instansi (bukan multi-tenant), database
mengikuti NMS (SQLite atau PostgreSQL), satu PR per fase dan merge hanya atas
persetujuan.

## 1. Prinsip

1. **Satu sumber skema**: tabel ACS dibuat oleh Alembic (konvensi repo yang
   ada). Layanan Rust hanya membaca/menulis tabel itu; tidak menjalankan migrasi
   sendiri. Ini mencegah dua sistem migrasi yang saling bertabrakan.
2. **Satu antarmuka ACS di Flask**: semua route, AI agent, bulk job, dan UI
   memanggil `acs_backend` (modul baru) yang punya dua implementasi —
   `GenieAcsBackend` (membungkus `genieacs_client.py` yang ada) dan
   `NativeAcsBackend` (memanggil API internal layanan Rust). Pemilihan lewat
   SystemConfig `acs_engine` = `genieacs` (bawaan, perilaku sekarang) | `native` | `off`.
3. **Tidak ada fitur yang hilang saat migrasi**: GenieACS tetap bisa dipakai
   sampai Native ACS lolos uji fisik; beralih dan kembali cukup mengganti
   `acs_engine`.
4. **Simulator terpisah dari produksi**: `tools/cpe-simulator/` tidak ikut
   paket Windows/Docker produksi dan tidak pernah menulis ke inventaris ONU.

## 2. Komponen

```
             CPE (TR-069)                          Browser / PWA
                 │ HTTP(S) :7547                        │ HTTPS
                 ▼                                      ▼
   ┌───────────────────────────┐   127.0.0.1:7549   ┌──────────────────────┐
   │ salfanet-acs (Rust)       │◄──────────────────►│ Flask NMS            │
   │  cwmp server · session    │  API internal       │  acs_backend         │
   │  rpc dispatcher · tasks   │  (token bersama)    │  routes_acs (baru)   │
   │  profiles · normalizer    │                     │  routes_genieacs     │
   │  conn-request · metrics   │                     │  mapping · diagnosa  │
   └─────────────┬─────────────┘                     └──────────┬───────────┘
                 │  SQLx (SQLite WAL / PostgreSQL)              │ SQLAlchemy
                 └──────────────────────┬───────────────────────┘
                                        ▼
                              DB NMS (tabel acs_*)
```

Modul Rust (`acs/` workspace Cargo, satu biner `salfanet-acs`):

| Modul | Tanggung jawab |
|---|---|
| `soap` | Parser/serializer SOAP CWMP dengan quick-xml; DTD/entity ditolak (anti-XXE/billion laughs), batas ukuran body. |
| `cwmp` | Status sesi (Inform → InformResponse → RPC ACS → 204), korelasi `cwmp:ID`, cookie sesi, empty POST, fault. |
| `session` | Sesi aktif di memori dengan batas jumlah & umur; satu sesi per perangkat. |
| `registry` | Upsert identitas perangkat (OUI-ProductClass-Serial), last inform, event. |
| `tasks` | Antrean tugas persisten (tabel `acs_tasks`), klaim atomik per perangkat, status siklus hidup (Phase 10). |
| `profiles` | Profil vendor JSON + validasi skema (Phase 3). |
| `normalize` | Pemetaan parameter mentah → domain normal (optik, wifi, wan, lan). |
| `connreq` | Connection Request (HTTP digest) dengan kebijakan alamat (blok loopback/link-local/metadata). |
| `api` | API internal Axum, hanya bind ke 127.0.0.1, token `ACS_INTERNAL_TOKEN`. |
| `ops` | `/healthz`, `/readyz`, metrik Prometheus, shutdown halus. |

## 3. Port dan proses

| Port | Bind | Fungsi |
|---|---|---|
| 7547 | konfigurable (bawaan 0.0.0.0) | Endpoint CWMP untuk CPE |
| 7549 | 127.0.0.1 | API internal + metrik (tidak diekspos) |
| 7548 | 127.0.0.1 | Connection Request simulator (hanya dev/uji) |

- **VPS**: unit systemd terpisah `salfanet-acs.service` (user `salfanet`,
  `Restart=on-failure`), dipasang dan diperbarui otomatis oleh Apply Update /
  `update_vps.sh` (preferensi pemilik: tanpa langkah manual di VPS). Biner
  diunduh dari rilis GitHub atau dibangun di CI; tidak memerlukan toolchain
  Rust di VPS.
- **Docker**: service `acs` di `docker-compose.yml`.
- **Windows**: biner `salfanet-acs.exe` ikut ZIP; dijalankan oleh `run_server.py`
  sebagai proses anak bila `acs_engine=native`.

## 4. Database bersama

- Tabel prefiks `acs_` (rinciannya di `DATABASE_MIGRATION_PLAN.md`).
- **SQLite**: WAL, `busy_timeout` 5 s, penulisan Rust dibatch per sesi CWMP
  (satu transaksi per Inform), parameter hanya ditulis bila nilainya berubah.
  Batas aman jumlah CPE pada SQLite ditentukan dari uji beban Phase 5 — sampai
  ada angka, dokumentasi menyarankan PostgreSQL untuk instalasi besar.
- **PostgreSQL**: pool SQLx terbatas (bawaan 5 koneksi) agar tidak merebut
  koneksi Flask.

## 5. Pemetaan ONU ↔ perangkat ACS

Tabel terpisah `acs_device_map` (satu ONU ↔ satu perangkat) + `acs_map_history`
(lihat DATABASE_MIGRATION_PLAN §2 untuk alasannya). Kode: `backend/acs_mapping.py`,
API `backend/routes_acs.py`, dijalankan tiap `acs_map_minutes` (bawaan 10) oleh
link poller. Aturan (Phase 7):

1. SN GPON vendor-specific (mis. `ZTEG12345678`) dinormalisasi: huruf besar,
   tanpa spasi, bentuk heksa `5A544547…` ↔ ASCII `ZTEG…`.
2. Cocok **pasti**: SN TR-069 = SN GPON ternormalisasi, satu kandidat.
3. Cocok **kuat**: MAC (PPPoE/WAN) = MAC terdaftar ONU atau `OnuLinkState.caller_id`, satu kandidat.
4. Cocok **mungkin**: hanya MAC ±1 oktet atau username PPPoE — tidak ditautkan otomatis, tampil sebagai kandidat.
5. **Ambigu** (≥2 kandidat setingkat, atau ≥2 perangkat yakin menunjuk ONU yang sama) → tidak ditautkan.
6. Pin manual tidak pernah ditimpa otomatis. Tautan otomatis yang buktinya hilang
   ditandai `stale` (tidak dihapus); hanya diganti bila ada bukti `exact`/`high`
   baru (mis. modem pelanggan diganti). Semua perubahan dicatat di `acs_map_history`
   (riwayat tetap ada walau ONU dihapus) dan aksi manual juga di `action_logs`.
   IP tidak pernah dipakai sebagai identitas.

## 6. Sumber data optik

Nilai tidak pernah ditimpa lintas sumber. Detail ONU menampilkan baris terpisah:

| Nilai | Sumber | Kolom/lokasi |
|---|---|---|
| RX ONU (downstream) dari OLT | SNMP/telnet OLT | `onus.onu_rx_power` (ada) |
| RX OLT (upstream) | SNMP OLT | `onus.rx_power` (ada) |
| TX ONU dari OLT | SNMP OLT | `onus.tx_power` (ada) |
| RX/TX ONU dari ACS | Inform/GPV | `acs_device_state` (baru), dengan satuan asal, nilai mentah, waktu, versi profil |

Nilai ACS yang lebih tua dari 2 × interval inform ditampilkan "kedaluwarsa";
tidak ada nilai → "N/A".

## 7. OMCI dan ACS hidup berdampingan

- **Kunci operasi per-ONU** (`acs_onu_lock` di Redis bila ada, cadangan baris DB
  dengan TTL) dipegang oleh jalur OMCI (`routes_onu` section wifi/lan/veip/tr069)
  dan jalur ACS selama operasi berlangsung; operasi kedua ditolak 409 dengan
  pesan metode yang sedang berjalan.
- **Kepemilikan konfigurasi** per domain (`wifi`, `wan`, `lan`) disimpan per ONU:
  `omci` | `acs` | `unknown`. UI menampilkan metode yang dipakai dan
  memperingatkan bila pengguna mengubah domain lewat metode yang bukan pemiliknya.
- **Tidak ada fallback otomatis** ACS → OMCI. Hasil ACS yang belum pasti
  (timeout setelah RPC dikirim) = status `unknown_outcome`, bukan gagal.
- Perubahan WAN/VLAN via ACS wajib konfirmasi dan peringatan putusnya jalur
  manajemen; snapshot nilai lama disimpan untuk rollback manual.

## 8. Keamanan

- Autentikasi CPE: HTTP Digest (bawaan) atau Basic hanya di atas TLS; kredensial
  di SystemConfig terenkripsi `encrypt_field`; per-perangkat opsional (Phase 13).
- Kebijakan pendaftaran: `open` (terima perangkat baru) | `known_only` (hanya
  SN yang ada di inventaris ONU) — bawaan `known_only` di produksi.
- Parser menolak DOCTYPE/entity, body > 1 MB (konfigurable), kedalaman XML berlebih.
- Connection Request: alamat dari parameter CPE divalidasi; loopback,
  link-local, 169.254.169.254, dan alamat server sendiri diblok; privat/CGNAT
  diizinkan (alamat modem sah).
- Log tidak pernah memuat nilai parameter yang tergolong rahasia (path berakhiran
  `Password`, `KeyPassphrase`, `PreSharedKey`, `WEPKey`), cookie, atau token.
- API internal hanya 127.0.0.1 + token; Flask menegakkan izin
  (`genieacs_manage` dipakai ulang sebagai izin aksi ACS, `view_onus` untuk baca).

## 9. Hal yang sengaja tidak dilakukan

- Tidak mengaktifkan kembali atau mengubah adapter OLT non-ZTE.
- Tidak membuat halaman detail ONU baru: panel ACS menjadi bagian `ViewOnu.tsx`.
- Tidak menjadikan Redis wajib.
- Tidak menyatakan kompatibilitas vendor tanpa uji perangkat fisik (lihat
  status profil di `IMPLEMENTATION_ROADMAP.md`).
