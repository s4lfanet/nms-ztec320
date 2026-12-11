# Laporan Uji Native ACS (Phase 17)

Tanggal: 2026-12-11. Cakupan: Phase 0–15 (PR #226–#241). Semua angka dari eksekusi nyata di
lingkungan pengembangan; uji modem fisik **belum dilakukan** (lihat bagian akhir).

## Ringkasan

| Rangkaian | Jumlah | Hasil |
|---|---:|---|
| Rust `acs/` (unit + integrasi SQLite & PostgreSQL 16) | 85 | ✅ lolos; `cargo fmt`, `clippy -D warnings` bersih |
| Backend Python (seluruh `backend/tests`) | 1 123 | ✅ lolos |
| Frontend (vitest) | 60 | ✅ lolos; `tsc` & ESLint bersih |
| Simulator CPE (`node --test`) | 10 | ✅ lolos |
| CI GitHub per PR (acs, backend, frontend, ui-responsive, cpe-simulator, GitGuardian) | — | dipantau per PR |

## Uji ujung-ke-ujung (simulator, bukan perangkat)

| # | Skenario | Hasil |
|---|---|---|
| 1 | 200 CPE campuran vendor, Inform + profil + normalisasi (Phase 5a) | 0 error |
| 2 | Kata sandi CWMP salah ditolak | ✅ |
| 3 | GPV dari panel ONU; PSK tidak pernah keluar di hasil tugas/API/log (Phase 8) | ✅ |
| 4 | Ubah WiFi TR-098 & TR-181, baca ulang terverifikasi; OMCI ditolak 409 selama perubahan ACS berjalan (Phase 9) | ✅ |
| 5 | Ubah PPPoE dengan snapshot; tidak ada rahasia di DB/log | ✅ |
| 6 | Fault SPV 9008 tercatat dengan detail | ✅ |
| 7 | `known_only`: 3 CPE asing ditolak 403 tanpa baris DB → 2 disetujui → hanya 2 terdaftar (Phase 13) | ✅ |
| 8 | Connection Request Digest (simulator di network namespace terpisah) → tugas selesai 0,26 dtk | ✅ |
| 9 | 6 URL Connection Request berbahaya (loopback/API internal, alamat server, metadata, IP beda, di luar CIDR, HTTPS) → semua `blocked` | ✅ |
| 10 | 40 Inform dari 1 IP → 17 ditolak 429; brute force → IP diblokir walau kata sandi benar | ✅ |
| 11 | Benchmark 16–10 000 CPE, SQLite & PostgreSQL: 0 error, 900–1 300 sesi/dtk (Phase 14) | ✅ |
| 12 | NMS `run_server.py` sungguhan: aktifkan layanan dari API → berjalan 7 dtk → Inform → tautkan ONU → *Ambil parameter* via CR selesai 0,34 dtk → nonaktifkan → proses berhenti, tidak ada proses yatim (Phase 15) | ✅ |
| 13 | Diagnosis OLT × ACS: 6 jenis temuan + alert layanan ACS + tool AI (Phase 12, unit/integrasi) | ✅ |

## Keamanan & rahasia

- Pemindaian rahasia (GitGuardian) di setiap PR; nilai uji dibentuk saat runtime.
- Setiap E2E memeriksa log NMS & ACS: tidak ada token, kata sandi CWMP/CR, PSK, atau PPPoE.
- Rincian kontrol: `SECURITY_AUDIT.md`.

## Perapian (Phase 16–17)

- Kode mati dihapus: `onu_config.METHODS` (konstanta tak terpakai), `acs_supervisor.instance_dir`.
- Pemindaian `vulture` modul ACS: sisa temuan hanya fungsi rute/handler yang dipanggil Flask (positif palsu).
- Semua fungsi API klien frontend ACS terpakai; Rust bebas peringatan `dead_code` (clippy).
- Benchmark n=500 dilengkapi sesuai roadmap.

## Belum diuji / risiko terbuka

| Item | Kenapa | Langkah |
|---|---|---|
| Modem fisik (Huawei, ZTE, FiberHome, lainnya) | belum ada perangkat uji yang mengarah ke Native ACS | `DEVICE_COMPATIBILITY_MATRIX.md` — prosedur 10 langkah per model |
| Satuan RX/TX tiap firmware | hanya dari pola integrasi GenieACS | verifikasi langkah 3 matriks |
| Build musl, image Docker, paket Windows | toolchain/daemon tidak tersedia di sandbox | dijalankan CI (`acs-release.yml`, `windows-build.yml`) |
| TLS di depan CWMP, CR via STUN (TR-111) | di luar cakupan | `SECURITY_AUDIT.md` |
| SQLite dipakai bersama NMS di beban tulis tinggi | benchmark tanpa NMS berjalan | pantau `acs_db_write_failures_total`; pertimbangkan PostgreSQL |

## Kesimpulan

Fungsi Native ACS lengkap dan teruji ujung-ke-ujung terhadap simulator dan NMS sungguhan, dengan
kontrol keamanan terbukti dan performa jauh di atas kebutuhan 10 000 ONT. **Belum layak disebut
siap produksi penuh** sampai minimal satu model per vendor utama lolos prosedur verifikasi fisik;
sampai saat itu layanan bawaannya nonaktif dan GenieACS tetap menjadi jalur utama.
