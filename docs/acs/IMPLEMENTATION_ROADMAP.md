# Roadmap implementasi Native ACS

Status: Phase 0 selesai (dokumen ini). Satu fase = satu atau beberapa PR kecil;
merge hanya atas persetujuan pemilik. Fitur besar di balik SystemConfig
`acs_engine` (bawaan `genieacs`) sampai lolos uji. Status setiap fase dicatat di
`docs/acs/IMPLEMENTATION_PROGRESS.md` (dibuat di Phase 1).

## Urutan dan ketergantungan

| # | Fase | Bergantung | Hasil yang bisa diverifikasi | Bukti selesai |
|---|---|---|---|---|
| 0 | Audit & rancangan | — | 4 dokumen ini, simulator legacy disimpan | Review pemilik |
| 1 | Kerangka layanan Rust | 0 | `acs/` Cargo workspace; `/healthz`, `/readyz`, `/metrics`; shutdown halus; konfigurasi env; CI job `cargo fmt --check`, `clippy -D warnings`, `test`, `build --release`, `cargo audit` | CI hijau; biner berjalan dan menjawab health |
| 2 | Protokol CWMP inti | 1 | Inform/InformResponse, empty POST, 204, cookie sesi, GPV/SPV/GPN/GetRPCMethods/AddObject/DeleteObject/Reboot/FactoryReset/Download/TransferComplete, fault CWMP; parser aman (XXE, ukuran) | Tes unit SOAP + tes integrasi dengan simulator baru |
| 5a | Simulator diperbaiki (dimajukan) | 0 | Validasi writable/tipe, GPN, GetRPCMethods, fault 9000/9005/9006/9007/9008, factory default, auth, timeout, jitter, IP/MAC valid, state persisten, seed deterministik | Tes simulator sendiri; dipakai tes Phase 2 |
| 6 | Revisi DB A–B | 2 | Tabel `acs_devices`, events, sessions, parameters, state | Upgrade/downgrade di SQLite & PostgreSQL |
| 3 | Profil vendor | 6 | Skema JSON + validator; profil generik TR-098/TR-181 + vendor target, semua berstatus `unverified` atau `simulator_tested` | Tes pencocokan profil |
| 4 | Normalisasi parameter | 3 | Domain optik/wifi/wan/lan; konversi dBm/mW/µW/skala | Tes konversi per encoding (angka dari dokumentasi/perangkat, bukan dari simulator) |
| 10 | Antrean tugas | 6 | Tugas persisten, klaim atomik, idempotensi, retry/backoff, kedaluwarsa, `unknown_outcome`, pulih setelah restart | Tes restart di tengah tugas |
| 7 | Pemetaan ONU ↔ ACS | 6 | Normalisasi SN heksa/ASCII, tingkat keyakinan, ambigu, riwayat | Tes pemetaan + migrasi baris lama |
| 8 | Unified View ONU | 4, 7, 10 | Panel ACS di `ViewOnu.tsx` lewat `acs_backend` (GenieACS & Native), sumber dan waktu tiap nilai terlihat, tombol mengikuti kapabilitas | Tes backend + cek UI Playwright |
| 9 | Hibrida OMCI/ACS | 8 | Kunci per-ONU, kepemilikan domain, verifikasi baca-ulang | Tes konflik bersamaan |
| 11 | Menu ACS | 8, 10 | Overview, perangkat, belum terpetakan, profil, tugas & fault, firmware, pengaturan | Data nyata dari API, tanpa data tiruan |
| 12 | Diagnosis OLT × ACS | 8 | Tabel korelasi; integrasi ke `diagnosis.py`, peta, notifikasi dengan dedupe | Tes diagnosis |
| 13 | Pengerasan keamanan | 2, 10 | Kebijakan enrolment, kredensial per perangkat, rate limit, SSRF connection request | Tes keamanan + `SECURITY_AUDIT.md` |
| 14 | Performa | 10 | Uji beban 16/100/500/1.000/5.000/10.000 CPE (SQLite & PostgreSQL) | `PERFORMANCE_BENCHMARK.md` dengan angka nyata |
| 15 | Deploy | 1, 14 | systemd + Apply Update otomatis, Docker, Windows ZIP; `DEPLOYMENT_GUIDE.md`, `ROLLBACK_GUIDE.md` | Instalasi bersih & update dari versi lama |
| 16–17 | Uji fisik & perapian | semua | Matriks kompatibilitas; status profil naik hanya dengan bukti perangkat | `DEVICE_COMPATIBILITY_MATRIX.md`, `TEST_REPORT.md` |

Phase 5 dipecah: perbaikan protokol simulator (5a) dimajukan karena dibutuhkan
sebagai lawan uji Phase 2; skenario beban 5.000–10.000 CPE tetap di Phase 14.

## Di luar cakupan (keputusan 2026-12-10)

- Multi-tenant (Phase 13 versi SaaS): ditunda; rancangan tidak menghalangi
  penambahan kolom pemilik nanti.
- Mengubah adapter OLT non-ZTE.

## Yang perlu dari pemilik

- Modem lab untuk verifikasi fisik (minimal ZTE F670L/F609 dan Huawei
  EG8145V5) dan izin memakai satu ONU uji yang boleh di-reboot/di-reset.
- Keputusan kapan `acs_engine=native` boleh diaktifkan di produksi.
- Akses rute dari CPE pelanggan ke port 7547 server NMS (saat ini CPE mengarah
  ke GenieACS; mengganti ACS URL di modem adalah perubahan produksi yang harus
  dijadwalkan).

## Perkiraan jujur

Ini pekerjaan berbulan-bulan, bukan satu sesi. Setiap PR akan menyebut dengan
jelas apa yang sudah diuji (unit/integrasi/simulator) dan apa yang masih
menunggu verifikasi perangkat fisik.
