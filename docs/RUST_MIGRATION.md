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

### Hasil ukur di VPS produksi (2026-12-16)

- Proses NMS ≈ 8–18% satu inti (flow-collector 7–8%, flow-resolver ≈ 4%, alert-monitor ≈ 2%, lainnya ≈ 0%), RAM ≈ 380–760 MB.
- CPU server 36–40% dari 4 inti (≈ 1,4 inti), beban 2,4–3,9, **iowait 21,7%**; semua proses terlihat hanya ≈ 0,15 inti.
  Sisanya bukan kode NMS: dugaan steal host VPS / softirq / disk lambat (kartu kini menampilkan rinciannya).
- Kesimpulan: tidak ada job NMS yang layak dipindah ke Rust demi CPU saat ini. Langkah berikut yang berguna adalah
  memverifikasi `flowd` di VPS (opsional) dan menyelidiki penyebab CPU/disk di luar NMS; porting trap/SNMP poller
  ditunda sampai data menunjukkan kebutuhan.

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

## Tahap 2b — mesin flowd (opsional, bawaan MATI)

Pengaturan → Monitoring SNMP → Trafik Aplikasi → centang **Mesin Rust (eksperimental)** (SystemConfig
`flow_rust_enabled`, bawaan 0). Tanpa dicentang, tidak ada yang berubah.

Pembagian kerja:

| Rust (`salfanet-flowd`, proses anak) | Python (tetap) |
|---|---|
| terima UDP, urai v5/v9/IPFIX, klasifikasi lokal/remote, agregasi per IP remote | pengenalan layanan (`flow_names`), penulisan DB, prune, UI/API |
| batch JSON per baris di stdout tiap 10 dtk (selalu, sebagai detak jantung) | `Aggregator.merge_batch` menerapkan nama layanan lalu `flush_*` seperti biasa |

Keselamatan:

- Biner diunduh otomatis dari rilis `flowd-<hash tree flowparse/>` (CI `flowparse-release.yml`, SHA-256
  diverifikasi) — sama dengan Native ACS, tanpa langkah manual di VPS.
- Biner tak ada / platform tak didukung / unduhan gagal → jalur Python berjalan seperti biasa.
- flowd error, mati, atau tanpa detak jantung 40 dtk → dimulai ulang; 3 kali gagal dalam 10 menit →
  kembali ke Python selama 30 menit, lalu dicoba lagi. Status tampil di kartu pengaturan.
- Port UDP dilepas Python sebelum flowd memakainya, dan sebaliknya saat kembali ke Python.
- flowd berhenti sendiri (dengan batch terakhir) saat stdin tertutup, jadi tidak ada proses yatim.
- Rollback: hilangkan centang, atau `backup/pre-rust-migration` untuk mengembalikan kode.

Uji: `test_flow_rust.py` mengirim paket acak/rusak lewat UDP sungguhan ke flowd lalu membandingkan
agregasi (per kunci, termasuk antrean resolver) dengan `Aggregator.add` Python; plus uji supervisor
(unduh, fallback setelah 3 gagal, detak jantung). CI job `flowparse` menjalankannya.

Ukuran awal (sandbox, 40.000 paket v5 × 30 flow, bukan VPS; sebagian paket hilang karena batas buffer UDP
sandbox sehingga dibandingkan per paket): Python ± 66 µs CPU/paket, flowd ± 21 µs/paket (± 3×, sudah
termasuk syscall terima), RSS flowd ± 13 MB. Dengan beban VPS saat ini (flow-collector ≈ 7% satu inti)
penghematan nyata sekitar 5% satu inti; manfaatnya naik bila jumlah router/flow bertambah.

Belum dilakukan: uji dengan MikroTik nyata di VPS. Urutan aman: aktifkan, pantau kartu **Pemakaian proses
NMS** dan halaman Trafik Aplikasi beberapa hari, bandingkan total dengan jalur Python sebelumnya.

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

## Skala ONU: 1000–2000 ONU per OLT (ukuran 2026-12-16)

Benchmark sintetis (SQLite, sandbox, 4 OLT × 2000 ONU = 8000 ONU):

| Bagian | Hasil |
|---|---|
| `GET /api/all-onus` (halaman 1, cari, filter, urut) | 10–30 ms |
| `/api/dashboard`, `/pulse` | ±1 ms (cache) |
| Simpan hasil sinkron, OLT 2000 ONU, sebelum | 6,3 s |
| Simpan hasil sinkron, sesudah (tanpa N+1, commit tiap 100) | 2,3 s |
| Sinkron pertama OLT baru (2000 ONU baru) | ±29 s (flush per ONU, sekali saja) |

Kesimpulan: pembacaan lewat API sudah ringan di 8000 ONU. Hambatan ada di jalur
simpan hasil sinkron (ORM Python), bukan di bahasa. Itu diperbaiki di Python
lebih dulu (PR ini). Rust untuk pengumpulan SNMP baru layak bila waktu
`[timing]` di VPS asli menunjukkan walk SNMP (jaringan ke OLT) yang dominan;
ini belum bisa diukur tanpa OLT.

## Tahap 3 — yang tetap Python

Flask untuk UI/API, ORM SQLAlchemy, migrasi skema, laporan, AI agent, dan tool CLI. Memindahkan
semua itu mahal dan berisiko, sementara bukan sumber beban.

## Yang tidak dilakukan

- Tidak ada penulisan ulang total, tidak ada perubahan skema yang destruktif.
- Simulator bukan bukti kompatibilitas perangkat fisik; uji di perangkat nyata tetap wajib.
