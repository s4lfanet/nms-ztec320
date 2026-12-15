# Rencana migrasi bertahap ke Rust

Tujuan: bagian NMS yang benar-benar berat berpindah ke Rust **tanpa** mengubah perilaku, dan setiap
tahap bisa dikembalikan ke Python kapan saja. Prinsipnya sama dengan Native ACS (`acs/`): layanan
Rust terpisah, Flask tetap melayani UI dan API.

## Titik mundur (rollback)

- Branch `backup/pre-rust-migration` di GitHub = kondisi `main` sebelum migrasi (`8521233`).
- Bundle git lengkap `nms-ztec320-pre-rust-2026-12-15.bundle` (semua branch) disimpan di luar server.
- Tag `backup/pre-rust-2026-12-15` dibuat manual: `git tag backup/pre-rust-2026-12-15 8521233 && git push origin backup/pre-rust-2026-12-15`.
- Database produksi tidak ikut repo: klik **Backup sekarang** di Update Sistem sebelum tiap tahap diaktifkan.

## Tahap 0 — backup (selesai)

## Tahap 1 — ukur dulu (PR ini)

Kartu **Pemakaian proses NMS** (Update Sistem) menampilkan CPU dan RAM proses NMS per job latar
(`backend/process_stats.py`, `GET /api/system/health` → `process`). 100% = satu inti penuh. Biarkan
beberapa hari di VPS pada jam sibuk, lalu urutan tahap 2 ditentukan dari angka nyata, bukan tebakan.

### Baseline Python di sandbox (bukan VPS)

Python 3.13, 2 inti, satu thread, fungsi murni tanpa jaringan/DB:

| Komponen | Hasil |
|---|---|
| `flow_collector.parse_packet` NetFlow v5 (30 flow/paket) | ± 1,2 juta flow/dtk |
| `flow_collector.Aggregator.add` | ± 1,4 juta flow/dtk |
| `trap_receiver.parse_trap` SNMPv2c (pysnmp) | ± 3.900 trap/dtk |

Kesimpulan awal: parsing dan agregasi flow sudah jauh di atas beban ISP menengah (puluhan ribu
flow/dtk pun masih muat di satu inti), jadi kolektor flow **belum tentu** layak dipindah. Pengurai
trap berbasis pysnmp paling lambat per paket, tetapi 3.900/dtk tetap jauh di atas badai trap OLT
yang wajar. Angka VPS dari kartu baru yang menentukan; dokumen ini diperbarui setelah itu.

## Tahap 2a — percobaan: pengurai NetFlow Rust (`flowparse/`, belum dipakai NMS)

Dijalankan sebagai uji coba atas permintaan, walau data VPS (flow-collector ≈ 7% satu inti, seluruh
proses NMS ≈ 8%) belum menunjukkan kebutuhan mendesak. Isinya hanya pengurai paket (bytes → flow),
**tidak** tersambung ke NMS: tidak ada perubahan perilaku, tidak ada saklar yang perlu dinyalakan.

- `flowparse/src/lib.rs`: padanan setia `flow_collector.parse_packet` (v5, v9, IPFIX, templat per exporter/domain).
- `backend/tests/test_flowparse_parity.py`: urutan paket sah, terpotong, bermutasi, dan acak dijalankan di Python dan
  Rust; hasil harus identik (8 seed × 400 paket + kasus templat per exporter/domain). CI job `flowparse` menjalankannya.
- Beda yang disengaja: bidang angka NetFlow > 16 byte dipotong ke 128 bit (eksportir nyata memakai 1-8 byte).
- Kecepatan, paket v5 yang sama, sandbox 2 inti, satu thread: Rust ± 6,6 juta flow/dtk vs Python ± 1,2 juta
  (± 5×). Bukan angka VPS, dan parsing hanya sebagian kecil biaya kolektor (UDP, agregasi, tulis DB).

Langkah berikut bila ingin dipakai (belum dikerjakan): layanan UDP Rust yang memakai pustaka ini dan
mengirim flow ke NMS, diawasi seperti `acs_supervisor`, dengan saklar `rust_flow_enabled` (bawaan mati)
dan jalur Python tetap. Jalur rilis biner (CI + unduhan ber-SHA-256 seperti ACS) perlu dibuat dulu supaya
update tetap otomatis tanpa langkah manual di VPS.

## Tahap 2 — kandidat, urut menurut data tahap 1

1. Hanya komponen yang di kartu terbukti memakai CPU terus-menerus.
2. Kandidat (bukan keputusan): penerima trap, kolektor NetFlow, poller SNMP.
3. Tiap komponen = layanan Rust terpisah yang menulis ke tabel yang sama, diawasi
   `acs_supervisor`-style supervisor. Format data keluar identik dengan versi Python.

Syarat sebuah tahap dianggap selesai:

- Saklar `SystemConfig` per komponen (`rust_<nama>_enabled`, bawaan **mati**). Mati = jalur Python
  lama, tanpa perubahan kode.
- Uji banding: paket/trap yang sama (rekaman dari perangkat nyata) menghasilkan hasil identik di
  Python dan Rust sebelum saklar dinyalakan.
- Tes otomatis untuk kedua jalur, migrasi/izin berlaku otomatis lewat updater web, tanpa langkah
  manual di VPS.
- Pengukuran kartu sebelum dan sesudah, ditulis di PR.

## Tahap 3 — yang tetap Python

Flask untuk UI/API, ORM SQLAlchemy, migrasi skema, laporan, AI agent, dan tool CLI. Memindahkan
semua itu mahal dan berisiko, sementara bukan sumber beban.

## Yang tidak dilakukan

- Tidak ada penulisan ulang total, tidak ada perubahan skema yang destruktif.
- Simulator bukan bukti kompatibilitas perangkat fisik; uji di perangkat nyata tetap wajib.
