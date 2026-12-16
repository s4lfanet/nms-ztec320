# Benchmark Performa Native ACS (Phase 14)

Semua angka di bawah **hasil ukur nyata** (2026-12-11; baris n=500 ditambahkan di Phase 16), bukan perkiraan. Ulangi dengan:

```bash
cd acs && cargo build --release && cd ..
python3 tools/acs-benchmark/run_benchmark.py --db sqlite   --counts 16,100,500,1000,5000,10000 --out sqlite.json
python3 tools/acs-benchmark/run_benchmark.py --db postgres --pg-url postgresql://user@host/dbkosong --counts 16,100,500,1000,5000,10000
```

Skrip menghapus tabel ACS di DB tujuan — jangan arahkan ke DB produksi.

## Lingkungan

| | |
|---|---|
| Mesin | VM 2 vCPU Intel Xeon @ 2.30 GHz, RAM 7 GB, kernel 6.18 |
| Layanan | `salfanet-acs` release (LTO), `ACS_DB_MAX_CONNECTIONS=5`, batas per IP dimatikan (semua CPE simulator dari 127.0.0.1) |
| DB | SQLite 3 (WAL, file baru) · PostgreSQL 16.15 lokal (database baru) |
| Beban | `tools/cpe-simulator` (Node 22) **di mesin yang sama** — simulator ikut memakai 2 vCPU yang sama, jadi angka ini batas bawah |
| Konkurensi | 100 sesi CWMP bersamaan (16 untuk n=16) |

Skenario per jumlah CPE (`n`):
- **cold** — semua CPE baru: Inform `0 BOOTSTRAP`+`1 BOOT`, INSERT perangkat + ±13 parameter + profil.
- **warm** — CPE yang sama Inform lagi (UPDATE).
- **tasks** — 1 tugas `GetParameterValues DeviceInfo.` per CPE diantrekan lewat API internal (8 thread), lalu satu putaran Inform: sesi berisi 1 RPC, hasil disimpan, tugas `completed`.

## Hasil — SQLite

| n | cold sesi/dtk | cold p50 / p95 / p99 (ms) | warm sesi/dtk | warm p95 | tasks sesi/dtk | tasks p95 | tugas selesai | antre/dtk | CPU ACS cold | RSS puncak |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 16 | 160 | 40 / 95 / 95 | 278 | 50 | 149 | 102 | 16/16 | 543 | 0,02 s | 11,6 MB |
| 100 | 402 | 196 / 203 / 242 | 566 | 155 | 260 | 368 | 100/100 | 1 272 | 0,10 s | 16,9 MB |
| 500 | 723 | 126 / 214 / 283 | 746 | 200 | 402 | 362 | 500/500 | 1 444 | 0,38 s | 19,0 MB |
| 1 000 | 927 | 95 / 169 / 201 | 947 | 154 | 395 | 371 | 1 000/1 000 | 1 825 | 0,64 s | 19,2 MB |
| 5 000 | 903 | 104 / 173 / 214 | 865 | 183 | 332 | 431 | 5 000/5 000 | 1 735 | 3,81 s | 21,6 MB |
| 10 000 | 899 | 105 / 165 / 253 | 1 119 | 137 | 350 | 382 | 9 999/9 999 ¹ | 2 051 | 8,15 s | 22,6 MB |

Ukuran DB n=10 000: berkas utama 39,7 MB (131 653 baris parameter). WAL dibatasi 64 MB (lihat temuan 1).

## Hasil — PostgreSQL

| n | cold sesi/dtk | cold p50 / p95 / p99 (ms) | warm sesi/dtk | warm p95 | tasks sesi/dtk | tasks p95 | tugas selesai | antre/dtk | CPU ACS cold | RSS puncak |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 16 | 260 | 53 / 55 / 55 | 286 | 50 | 167 | 94 | 16/16 | 1 096 | 0,01 s | 8,1 MB |
| 100 | 542 | 167 / 170 / 172 | 559 | 166 | 310 | 312 | 100/100 | 2 188 | 0,02 s | 12,5 MB |
| 500 | 787 | 109 / 219 / 226 | 748 | 211 | 442 | 404 | 500/500 | 2 371 | 0,17 s | 13,7 MB |
| 1 000 | 958 | 94 / 186 / 219 | 991 | 159 | 476 | 305 | 1 000/1 000 | 2 925 | 0,30 s | 14,0 MB |
| 5 000 | 1 299 | 71 / 109 / 205 | 1 346 | 112 | 397 | 315 | 5 000/5 000 | 2 561 | 1,41 s | 14,8 MB |
| 10 000 | 1 021 | 92 / 141 / 213 | 1 150 | 121 | 353 | 447 | 9 999/9 999 ¹ | 2 015 | 3,74 s | 14,6 MB |

Ukuran database n=10 000: 61 MB. CPU ACS lebih rendah karena kerja DB ada di proses PostgreSQL.

¹ Simulator menghasilkan 2 CPE dengan serial sama (acak 32-bit, peluang ±1 % di 10 000) → 9 999 perangkat unik; bukan kegagalan ACS. Semua putaran: **0 error** simulator, **0 baris ERROR** di log ACS.

## Beban berkelanjutan (SQLite)

3 000 CPE, Periodic Inform 60 dtk ±50 % jitter (≈ 50 Inform/dtk, setara ±15 000 CPE dengan interval 300 dtk), 190 dtk:

| Inform | Error | p50 | p95 / p99 (termasuk lonjakan boot awal) | CPU ACS | RSS |
|---:|---:|---:|---|---:|---:|
| 11 030 | 0 | 3,5 ms | 107 / 190 ms | 8,1 % dari 1 inti | 18,8 MB |

## Kesimpulan untuk perencanaan

- **10 000 ONT dengan interval 300 dtk = ±33 Inform/dtk.** Kapasitas terukur 900–1 300 sesi/dtk di 2 vCPU yang juga menjalankan simulator → cadangan ±27–39×. SQLite cukup untuk satu instance NMS skala ini.
- **Badai boot** (listrik padam, 10 000 ONT Inform bersamaan): seluruhnya terlayani dalam ±10–11 dtk tanpa error; `ACS_CWMP_MAX_SESSIONS` (bawaan 10 000) dan batas per IP (bawaan 20/menit) menjadi rem.
- **Tugas massal**: 10 000 tugas GPV diantrekan dalam ±5 dtk dan dijalankan ±350 sesi/dtk.
- **Memori** stabil < 25 MB sampai 10 000 CPE.
- PostgreSQL ±1,1–1,4× lebih cepat pada skala besar dan memakai CPU ACS lebih sedikit; disarankan bila ACS & NMS berbagi DB dengan beban tulis lain yang tinggi.
- Latensi p95 100–200 ms pada uji ledakan didominasi antrean 100 sesi bersamaan di 2 vCPU yang dipakai bersama simulator; pada beban berkelanjutan p50 3,5 ms.

## Temuan & perbaikan

1. **WAL SQLite tumbuh ke puncak (±190 MB di 10 000 CPE) dan tidak menyusut.** Diperbaiki: koneksi ACS memasang `PRAGMA journal_size_limit = 64 MB` (`acs/src/db.rs`); diukur ulang: WAL 64 MB, berkas utama 39,7 MB.

## Batasan

- Simulator dan ACS di mesin yang sama melalui loopback; latensi jaringan nyata (VLAN manajemen) belum termasuk.
- Parameter per Inform ±13 (DeviceInfo/ManagementServer/WAN). Modem nyata dengan refresh pohon penuh mengirim ratusan parameter per GPV — waktu sesi lebih lama, uji dengan modem fisik belum dilakukan.
- NMS (Flask) tidak berjalan bersamaan saat benchmark; pada SQLite bersama, tulisan NMS ikut berebut kunci tulis (`busy_timeout` 5 dtk).

## Beban realistis — modem berparameter banyak (2026-12-16)

Benchmark di atas memakai ±13 parameter per modem. Modem nyata (mis. FiberHome HG6045F3) melapor 850–2 700
parameter bila pohon penuh diambil. Alat: `tools/acs-benchmark/load_realistic.py <cpe> <parameter>` (simulator
`--extra-params`). PC dev Windows 12 inti logis, SQLite, 100 sesi bersamaan, simulator di mesin yang sama.

| 1 000 modem | CPU ACS | RSS puncak | Catatan |
|---|---|---|---|
| Inform rutin (warm) | ±2 ms CPU per Inform (≈0,7 % satu inti pada interval 5 mnt) | 19 MB | 500 sesi/dtk |
| Pohon penuh, 850 param/modem | 53 dtk CPU total | 127 MB | 1 000 selesai, 38 dtk, 880 rb baris, DB 159 MB |
| Pohon penuh, 2 700 param/modem (sebelum perbaikan) | 149 dtk CPU | 332 MB | 974–988 selesai, sisanya `running` tersangkut |
| Pohon penuh, 2 700 param/modem (sesudah perbaikan) | 113 dtk CPU | 227 MB | **1 000 selesai, 0 error log**, 79 dtk, 2,73 juta baris, DB 490 MB |

Temuan & perbaikan:

1. **Hasil GPV besar hilang saat ratusan sesi selesai bersamaan.** 100 sesi berebut pool 5 koneksi; menunggu koneksi > 5 dtk → `pool timed out` /
   `database is locked`; tugas ditandai selesai tanpa nilai tersimpan atau tersangkut `running` (hanya dipulihkan saat restart).
   Perbaikan (`acs/src/tasks.rs`): (a) semaphore penulisan hasil tugas (1 untuk SQLite, 4 untuk PostgreSQL) — sesi mengantre tanpa batas
   pool; (b) bila penyimpanan GPV gagal, tugas tidak lagi `completed` tetapi diulang dengan backoff (GPV baca-saja); (c) `maintain()` menandai
   tugas `running` tanpa hasil > 10 menit sebagai `unknown`.
2. **Ukuran DB** tumbuh linear: ±160 KB per modem (850 param) sampai ±490 KB (2 700 param). Pohon penuh 1 000 modem = ratusan MB.
