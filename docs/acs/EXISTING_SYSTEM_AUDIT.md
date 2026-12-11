# Audit sistem existing — persiapan Native ACS

Status: Phase 0 · dasar: `main` @ b92dd19d (2026-12-10) · cakupan: bagian yang
bersentuhan dengan ACS/TR-069, OMCI, inventaris ONU, penjadwal, dan deployment.
Audit ini dibuat dari pembacaan kode aktual; bagian yang belum diperiksa ditulis
sebagai "belum diaudit", bukan diasumsikan.

## 1. Ringkasan temuan yang mengubah rancangan

| # | Asumsi master prompt | Kenyataan di kode | Keputusan |
|---|---|---|---|
| 1 | Salfanet NMS multi-tenant SaaS | Satu instansi. `AGENTS.md` bagian atas masih menyebut desain SaaS lama, tetapi catatan #55 di file yang sama menegaskan tidak ada lagi `tenant_id` di route. Hanya ada kolom `tenant_id` sisa di `models.py:1181` dan nama fungsi `_check_onus_for_tenant`; tidak ada isolasi tenant di query, auth, maupun API. | ACS mengikuti model satu instansi (disetujui pemilik, 2026-12-10). Multi-tenant menjadi fase terpisah di luar roadmap ini. |
| 2 | Database PostgreSQL | Default SQLite (`backend/config.py:82-85`), PostgreSQL opsional lewat `DATABASE_URL`; ada build Windows (PyInstaller). | ACS memakai DB yang sama dengan NMS (SQLite atau PostgreSQL). |
| 3 | Backend OLT non-ZTE sudah dihapus | Adapter `hioso`, `hsgq`, `vsol`, `cdata`, `cdata-gpon`, `bdcom` masih terdaftar di `backend/olt_adapters/__init__.py:9-20`. | Tidak diubah oleh pekerjaan ACS. Dicatat untuk keputusan terpisah. |
| 4 | Belum ada integrasi ACS | Integrasi GenieACS lengkap sudah ada (±1.430 baris): klien NBI, 27 endpoint, pemetaan ONU↔perangkat, bulk job, panel TR-069 di View ONU. | Native ACS menggantikan *runtime* GenieACS lewat antarmuka yang sama; fitur existing dipertahankan, bukan diduplikasi. |
| 5 | Redis tersedia | Redis opsional (`cache.py`, `sync_lock.py` jatuh ke file-lock/in-memory tanpa Redis). | ACS tidak boleh mewajibkan Redis. |

## 2. Arsitektur existing

- **Backend**: Flask (±53 rb baris Python, 111 file tes, 915 fungsi tes). Proses
  utama `run_server.py` (Flask + WebSocket FastAPI di 8765). Satu thread latar
  `run_alert_monitor` (`app.py:827`) dan penjadwal subprocess `job_scheduler.py`
  (`auto_sync` 300 s, `traffic_poller` 300 s, `auto_backup`/`db_backup` 3600 s).
- **Frontend**: React 19 + Vite + Tailwind v4, `frontend/dist` di-commit.
  Halaman terkait: `ViewOnu.tsx` (panel OMCI TR-069 + `Tr069Panel` GenieACS),
  `Tr069Profile.tsx` (profil TR-069 OLT + bulk ACS).
- **Migrasi**: Alembic, 20 revisi di `backend/migrations/versions`.
- **Auth**: sesi Flask, izin granular di `AVAILABLE_PERMISSIONS` (`models.py:100`),
  termasuk `manage_tr069` dan `genieacs_manage`. CSRF lewat header
  `X-Requested-With` (`app.py:115`). Token API (`ApiToken`) untuk `/api/v1`.
- **Deployment**: (a) VPS via `install-vps.sh` → systemd `ExecStart run_server.py`,
  (b) Docker Compose (app, postgres 16, redis 7, wa_gateway, nginx),
  (c) Windows ZIP via `.github/workflows/windows-build.yml` + `packaging/windows/salfanet_nms.spec`.

## 3. Integrasi TR-069 existing (GenieACS)

| Komponen | Lokasi | Catatan |
|---|---|---|
| Klien NBI | `backend/genieacs_client.py` (795 baris) | Konfigurasi di `SystemConfig` (`genieacs_nbi_url/user/password`, password terenkripsi `encrypt_field`). Timeout 15 s. Task dikirim `?connection_request`; 202 = antre. |
| Pembacaan parameter | `get_device_params`, `_tr181_params`, `_to_dbm`, `_optical_rx` | Path vendor ditulis langsung di kode (hardcoded), TR-181 hanya sebagian. |
| Aksi | reboot, refresh, Wi-Fi SSID, set params, PPPoE, factory reset, add/delete object, add WAN, bind VLAN | `TR181_UNSUPPORTED` untuk sebagian aksi TR-181. |
| Pemetaan | `GenieacsDeviceMap` (`models.py:1424`), `match_onu_to_device`, `sync_device_maps` | Cocok berdasarkan SN persis lalu MAC ±1 oktet; pin manual. Tidak ada tingkat keyakinan, riwayat, deteksi ambigu. Baris auto yang tak lagi cocok dihapus tanpa jejak audit. |
| Bulk | `backend/acs_bulk.py`, tabel `acs_bulk_jobs`/`acs_bulk_job_items` | ThreadPool 4 worker, jeda 0,2 s. Status batal disimpan di set in-memory `_cancel`; job yang sedang jalan tidak pulih setelah restart (tetap "running"). |
| Endpoint | `backend/routes_genieacs.py` (27 route) | `/api/genieacs/*` dan `/api/onu/<id>/tr069/*`. |
| Tes | `test_genieacs.py`, `test_acs_bulk.py` | Memakai mock NBI. |

## 4. OMCI (telnet ZTE) dan potensi konflik dengan ACS

- `routes_onu.py:2063+` mengonfigurasi Wi-Fi/LAN/VEIP/TR-069 ONU lewat
  `pon-onu-mng` (OMCI) di OLT ZTE. Panel GenieACS di halaman yang sama dapat
  mengubah SSID/PPPoE yang sama lewat TR-069.
- **Tidak ada kunci per-ONU lintas metode.** Kunci yang ada hanya per-OLT untuk
  sinkronisasi (`sync_lock.py`: Redis `SET NX EX` → `flock` → `threading.Lock`).
- **Tidak ada catatan kepemilikan konfigurasi** (OMCI vs ACS) dan tidak ada
  verifikasi baca-ulang setelah tulis pada jalur GenieACS (task 202 dianggap
  sukses "antre").
- Pada ONU ZTE yang dikonfigurasi Wi-Fi via OMCI, perubahan via TR-069 bisa
  ditimpa OLT saat ONU re-register (perilaku tergantung firmware — **belum
  diverifikasi** di perangkat).

## 5. Data optik existing

`ONU.rx_power` = RX OLT (OID .18), `ONU.onu_rx_power` = RX ONU (OID .10),
`ONU.tx_power` = TX ONU (OID .11) — semuanya dari SNMP/telnet OLT
(`models.py:260-262`). Nilai RX dari ACS hanya ditampilkan di panel TR-069, tidak
disimpan. Sumber harus tetap dipisah (lihat INTEGRATION_ARCHITECTURE §6).

## 6. Simulator `simulate-cpe.js` (baseline disimpan di `tools/cpe-simulator/simulate-cpe.legacy.js`)

Node ESM + `fast-xml-parser`, 16 template vendor (TR-098 kecuali Nokia TR-181),
RPC: Inform, GPV, SPV, AddObject, DeleteObject, Reboot, FactoryReset;
Connection Request HTTP di 127.0.0.1:7548.

Kelemahan terverifikasi dari kode (nomor baris file legacy):

| Kelemahan | Bukti |
|---|---|
| SPV menerima parameter apa pun, tanpa cek writable/tipe, selalu `Status 0` | 331-339 |
| GetParameterNames, GetRPCMethods, Get/SetParameterAttributes tidak ada; RPC tak dikenal → sesi diputus tanpa Fault 9000 | 369-371 |
| FactoryReset tidak mengembalikan parameter default | 364-368 |
| Inform hanya 3 parameter; *forced inform parameters* (mis. `DeviceSummary`/`SpecVersion`, `ProvisioningCode`, `ParameterKey`, `ExternalIPAddress`) tidak dikirim | 210-214 |
| IP WAN tidak valid setelah ±245 perangkat (`10.120.x.${10+idx}`), MAC tidak valid setelah idx 89 (`padStart(2)` desimal) | 80, 82 |
| Connection Request URL hardcoded loopback, tanpa autentikasi | 81, 387-402 |
| `fetch` tanpa timeout; periodic inform serentak tanpa jitter; interval tidak mengikuti SPV `PeriodicInformInterval` | 262, 412-416 |
| AddObject mencari indeks dengan `startsWith(objName)`; DeleteObject tanpa validasi skema | 341-358 |
| Nilai optik/uptime statis; state tidak persisten | 67-77, 84 |

Catatan encoding RX yang **perlu verifikasi fisik**: template ZTE mengirim
`round(10^(dBm/10) × 10000)` (satuan 0,1 µW); Huawei memakai path
`X_GponInterafceConfig` (ejaan "Interafce" ini memang dipakai sebagian firmware
Huawei, tetapi tidak semua). Mapping simulator tidak boleh dijadikan bukti.

## 7. Risiko dan utang teknis yang relevan

1. **Bulk job tidak pulih setelah restart** (`acs_bulk.py` thread + `_cancel` in-memory).
2. **Pemetaan menghapus auto-match diam-diam** (`sync_device_maps`, `elif existing and not existing.pinned: delete`).
3. **Path vendor hardcoded** di `genieacs_client.py`; menambah vendor = mengubah kode.
4. **SQLite + dua proses penulis** (Flask dan layanan ACS) berisiko `database is locked` pada beban tinggi; perlu WAL + busy timeout + penulisan batch, dan rekomendasi PostgreSQL di atas ±500 CPE (angka ini hipotesis, harus diukur di Phase 5).
5. **Tidak ada kunci operasi per-ONU** antara OMCI dan TR-069.
6. **`GET /api/onu/<id>/tr069` hanya `login_required`** (`routes_genieacs.py:76-77`), tanpa `view_onus`; catatan AGENTS #47 mewajibkan `view_onus` untuk endpoint yang menghubungi perangkat. Diperbaiki saat endpoint dipindah ke lapisan ACS (Phase 8).

## 8. Belum diaudit pada Phase 0

Kebocoran memori, N+1 query, dan *race* di luar jalur ACS; jalur EPON non-ZTE;
`wa_gateway`; perubahan lokal di server produksi (tidak dapat diakses dari sini).
Butir ini dicatat agar tidak dianggap bersih.
