# Down Detector & DNS Monitor

Menu **Down Detector** (grup Pantau). Memantau situs/layanan populer dan DNS secara realtime; tampilan diperbarui tiap 5 detik, pengecekan berjalan tiap `dd_interval` detik (bawaan 30).

## Cara kerja

| Sumber | Cara cek | Yang diukur |
|---|---|---|
| `nms` | DNS → TCP 443 → TLS terverifikasi → `HEAD /` dari server NMS | tersedia/tidak, latensi, status HTTP (5xx = gagal) |
| `mt:<id>` | `/ping` nama domain lewat API RouterOS dari tiap MikroTik aktif | balasan, RTT; DNS router ikut terukur |

Vonis per situs:

- **Normal / Lambat** — sumber sehat; lambat bila latensi > `dd_slow_ms`.
- **Down** — gagal di semua sumber.
- **Masalah di jaringan ISP** — normal dari NMS tetapi gagal dari MikroTik (upstream/peering, DNS router, pemblokiran).
- **Hanya gagal dari NMS** — koneksi server NMS yang bermasalah (tidak dialert).
- Status "down" baru dinyatakan setelah `dd_fail_threshold` kegagalan beruntun (bawaan 3) agar satu paket hilang tidak memicu alarm.

DNS Monitor mengirim query A (UDP/53) ke tiap resolver × domain: resolver publik (8.8.8.8, 1.1.1.1, 9.9.9.9), resolver kustom/ISP, dan DNS tiap MikroTik aktif. NXDOMAIN, SERVFAIL, timeout, dan jawaban `0.0.0.0` / privat / loopback ditandai (biasanya pemblokiran atau pembajakan DNS).

## Alert

Kategori `down_detector` (lonceng + Telegram/WA lewat siklus alert): vonis *Down* (kritis) dan *Masalah ISP* (peringatan); pesan pulih saat normal kembali. Satu notifikasi terbuka per situs.

## Batasan yang perlu diketahui

- Ping MikroTik memakai ICMP: situs yang memblokir ICMP tampak "gagal" dari router. Matikan opsi *Ping MikroTik* pada situs itu.
- Router harus mengizinkan permintaan DNS dari server NMS (`/ip dns set allow-remote-requests=yes` dan firewall input UDP/53 dari NMS) agar DNS router terpantau; bila tidak, barisnya tampil timeout.
- Pengecekan HTTPS hanya ke alamat IP publik (target yang di-resolve ke IP privat/loopback ditolak) dan target hanya boleh nama domain publik.
- Tidak ada izin baru: lihat = `view_dashboard`, kelola = `settings_ip_olts`.

## Pengaturan (SystemConfig)

`dd_enabled` (1), `dd_interval` (30 dtk, 10–300), `dd_fail_threshold` (3), `dd_slow_ms` (1500), `dns_slow_ms` (300), `dd_retention_hours` (48).

## Dijalankan backend Rust

Khusus pemasangan dengan backend `nms_rust`: isi `NMS_RUST_POLLERS=downdetector` di `backend/.env`, lalu
restart layanan `salfanet-nms` dan `salfanet-nms-rust`. Python berhenti memantau, Rust yang melakukannya.
Jangan diisi bila layanan Rust tidak berjalan, karena pemantauan akan berhenti sama sekali.
Tombol cek manual dan alert tetap dijalankan Python.

## Berkas

`backend/downdetector.py` (probe, status, siklus, alert), `backend/routes_downdetector.py` (API), tabel `dd_*` dan `dns_*` di `models.py` (dibuat otomatis oleh `db.create_all`), `frontend/src/pages/DownDetector.tsx`, tes `backend/tests/test_downdetector.py` dan `frontend/src/__tests__/DownDetector.test.tsx`.
