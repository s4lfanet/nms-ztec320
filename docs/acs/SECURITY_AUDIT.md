# Audit Keamanan Native ACS (Phase 13)

Tanggal: 2026-12-11 · Lingkup: layanan `acs/` (Rust), integrasi NMS (`backend/acs_*.py`, `routes_acs*.py`),
panel & menu Native ACS. Uji ulang setiap kali endpoint CWMP, API internal, atau penanganan rahasia berubah.

## Model ancaman

| Pihak | Akses | Risiko utama |
|---|---|---|
| CPE / siapa pun yang mencapai port CWMP | `POST /` port CWMP | Mendaftarkan perangkat palsu, banjir Inform, menebak kredensial ACS, URL Connection Request berbahaya (SSRF) |
| Pengguna NMS | API NMS (login + izin) | Menjalankan aksi tanpa izin, melihat rahasia modem |
| Proses lain di server | API internal ACS | Membuat tugas tanpa token |

## Kontrol yang ada (dengan bukti uji)

| # | Kontrol | Lokasi | Bukti |
|---|---|---|---|
| 1 | API internal hanya loopback (kecuali diizinkan eksplisit), token Bearer ≥ 24 karakter, perbandingan waktu-konstan | `config.rs`, `app.rs` | `tests/http.rs`, `config::tests` |
| 2 | Basic auth CPE → ACS opsional, waktu-konstan | `cwmp/server.rs` | `basic_auth_enforced_when_configured` |
| 3 | **Blokir brute force**: kredensial SALAH ≥ `ACS_CWMP_AUTH_FAIL_MAX` dalam 10 menit → IP diblokir `ACS_CWMP_AUTH_BLOCK_SECS` (429 + `Retry-After`, termasuk dengan kata sandi benar). Tantangan awal tanpa header `Authorization` tidak dihitung | `cwmp/limit.rs` | `repeated_wrong_credentials_block_ip_even_with_right_password`; E2E: 5 gagal → IP diblokir, `blocked_ips=1` |
| 4 | **Batas Inform per IP** (`ACS_CWMP_INFORMS_PER_MIN`, jendela 1 menit) + batas sesi global, body, waktu, konkurensi | `cwmp/limit.rs`, `server.rs` | `informs_rate_limited_per_ip`; E2E: 40 CPE dari 1 IP → 17 ditolak 429 |
| 5 | Tabel pembatas berukuran terbatas (200 rb IP), entri kedaluwarsa dibersihkan; bila penuh gagal-terbuka + metrik `acs_cwmp_limiter_full_total` | `cwmp/limit.rs` | `full_table_fails_open_after_sweeping_expired` |
| 6 | **Kebijakan pendaftaran** `ACS_ENROLMENT=known_only`: perangkat baru ditolak 403 tanpa sesi & tanpa baris DB; daftar tunggu (maks 1000, di memori); persetujuan dicatat sebagai event `ENROLMENT APPROVED` + log audit NMS | `cwmp/enrolment.rs`, `persist::approve_device`, `routes_acs_admin.py` | `known_only_sqlite` + PostgreSQL; E2E: 3 ditolak → 2 disetujui → hanya 2 yang terdaftar |
| 7 | **Connection Request dengan kebijakan alamat** (anti-SSRF): hanya `http://`; tolak loopback, unspecified, link-local (termasuk `169.254.169.254`), multicast, broadcast, `0.0.0.0/8`, IPv4-mapped IPv6 dinormalkan, alamat bind layanan, **alamat antarmuka host mana pun** (uji bind UDP), `ACS_CR_DENY_CIDRS`; wajib di `ACS_CR_ALLOW_CIDRS` bila diisi; bawaan IP tujuan = IP asal Inform terakhir; nama host di-resolve sekali dan SEMUA alamat diperiksa, koneksi ke alamat yang sudah diperiksa; tanpa redirect; respons maks 16 KB; timeout; jeda per perangkat | `connreq.rs` | `policy_*`, `url_parsing`; E2E: loopback/API internal, alamat server, metadata, IP beda dari Inform, di luar daftar izin, HTTPS → semua `blocked` |
| 8 | Digest (RFC 2617, MD5, qop=auth) & Basic untuk CR; kredensial tidak pernah dicatat (`Debug` menyamarkan) | `connreq.rs`, `config.rs` | `digest_matches_rfc2617_example`, `digest_round_trip_and_wrong_password`, `security_options_phase13`; E2E simulator Digest: `sent` → tugas selesai 0,26 dtk |
| 9 | Rahasia di payload tugas dienkripsi Fernet; hasil GPV tidak memuat nilai; respons API menyamarkan `***` | `crypto.rs`, `tasks.rs`, `routes_acs.py` | Phase 8/10 + E2E Phase 9 |
| 10 | Semua endpoint NMS memakai `permission_required` (`view_onus` / `genieacs_manage` / `configure_onu`), CSRF header, log audit | `routes_acs*.py` | `test_acs_*` termasuk `test_enrolment_requires_manage_permission` |
| 11 | Tidak ada rahasia di log | — | E2E: token, kata sandi CWMP, kata sandi CR tidak muncul di log; 0 baris ERROR |

## Temuan & sisa risiko

| Tingkat | Temuan | Status / mitigasi |
|---|---|---|
| Sedang | CWMP lewat HTTP polos: kredensial Basic & isi SOAP terbaca di jaringan | Jalankan di VLAN manajemen tertutup, atau taruh di balik reverse proxy TLS (Nginx) — CPE harus dikonfigurasi `https://`. Layanan tidak menangani TLS sendiri |
| Sedang | Kredensial CPE → ACS sama untuk semua modem | Batasan TR-069 umum; dibantu blokir brute force + `known_only` |
| Rendah | CPE di balik NAT bersama berbagi satu IP → bisa kena batas Inform | Naikkan `ACS_CWMP_INFORMS_PER_MIN` atau `0`; metrik `acs_cwmp_rate_limited_total` menunjukkan penolakan |
| Rendah | Daftar tunggu `known_only` & blokir IP hanya di memori → hilang saat restart | Disengaja (tidak menulis DB untuk perangkat asing); CPE mencoba lagi pada Inform berikutnya |
| Rendah | Connection Request HTTPS belum didukung | Ditolak jelas (`blocked`); tugas tetap jalan saat Periodic Inform |
| Info | CR ke modem di balik NAT pelanggan tidak bisa sampai | Hasil `unreachable`/`blocked`, tugas tetap antre (`delivery=next_inform`). STUN/UDP CR (TR-111) belum diimplementasi |
| Info | Kredensial CR harus sudah tertanam di modem (`ManagementServer.ConnectionRequestUsername/Password`) | Atur lewat profil TR069 OLT / provisioning; belum diatur otomatis oleh ACS |

## Rekomendasi produksi

1. `ACS_CWMP_BIND` hanya di antarmuka VLAN manajemen; firewall: port CWMP hanya dari subnet CPE.
2. Isi `ACS_CWMP_USERNAME/PASSWORD` (acak, ≥ 16 karakter) dan `ACS_ENROLMENT=known_only` setelah armada awal terdaftar.
3. Isi `ACS_CR_ALLOW_CIDRS` dengan subnet manajemen CPE; biarkan `ACS_CR_REQUIRE_PEER_MATCH=1`.
4. Pantau metrik `acs_cwmp_auth_failures_total`, `acs_cwmp_auth_blocked_total`, `acs_cwmp_rate_limited_total`, `acs_cwmp_enrolment_rejected_total`, `acs_connreq_total`.

## Yang BELUM diuji

- Modem fisik (Huawei/ZTE/FiberHome) — Digest CR dan perilaku 403 pada `known_only` hanya diuji dengan simulator di network namespace terpisah.
- TLS di depan CWMP.
