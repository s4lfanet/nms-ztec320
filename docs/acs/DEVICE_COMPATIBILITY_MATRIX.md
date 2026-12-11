# Matriks Kompatibilitas Perangkat Native ACS (Phase 16)

**Status per 2026-12-11: belum ada modem fisik yang diuji terhadap Native ACS.** Semua baris di
bawah berstatus *belum terverifikasi*. Hasil simulator dicatat terpisah dan **tidak** dipakai untuk
menaikkan status profil (aturan: status hanya naik dengan bukti perangkat nyata di `sources` profil).

Legenda: ✅ terverifikasi di modem fisik · 🧪 lolos di simulator saja · ⏳ menunggu perangkat · — tidak berlaku

## Profil vendor bawaan

| Profil | Data model | Cocok bila | Status profil | Catatan terbuka |
|---|---|---|---|---|
| `generic-tr098` | TR-098 | data model TR-098 tanpa profil vendor | unverified | dasar pewarisan profil vendor |
| `generic-tr181` | TR-181 | data model TR-181 | unverified | dipakai simulator Nokia G-240W-F |
| `huawei-tr098` | TR-098 | manufacturer mengandung `huawei` | unverified | satuan RX/TX per firmware belum dikonfirmasi (`auto_dbm`); WLAN 5 GHz = instance 5 |
| `zte-tr098` | TR-098 | `zte` | unverified | RX/TX mungkin µW×10 pada sebagian firmware (ditangani `auto_dbm` + catatan "satuan ditebak") |
| `fiberhome-tr098` | TR-098 | `fiberhome` | unverified | WLAN 5 GHz = instance 2 pada model AN5506 |
| `nokia-tr098` | TR-098 | `nokia`, `alcatel`, `alcl` | unverified | objek optik ekstensi ALU; firmware TR-181 jatuh ke `generic-tr181` |
| `ctcom-tr098` | TR-098 | `vsol`, `cdata`, `ciot`, `zicg`, `rteg`, `cmcc`, `raisecom`, `bdcom` | unverified | ekstensi CT-COM/CMCC, GPON lalu EPON; daftar manufacturer perlu dicek dari Inform nyata |

## Matriks fitur

| Fitur | Huawei EG8145V5 / HG8245H5 | ZTE F670L / F609 | FiberHome AN5506-04-FA | Nokia G-240W-F (TR-181) | Bukti |
|---|---|---|---|---|---|
| Inform + BOOTSTRAP/BOOT, simpan perangkat | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 2/6, benchmark 10 000 CPE |
| Basic auth CPE → ACS | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 13 E2E |
| Profil dipilih otomatis | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 3 |
| GetParameterValues (*Ambil parameter*) | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 8 E2E |
| Normalisasi RX/TX optik | 🧪 ⏳ | 🧪 ⏳ (µW×10) | 🧪 ⏳ | 🧪 ⏳ | Phase 4 |
| Ubah SSID/kata sandi WiFi (SPV + baca ulang) | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 9 E2E |
| Ubah PPPoE | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 9 E2E |
| Reboot / Factory reset | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 7/10 |
| Download firmware + TransferComplete | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 7/11 |
| Connection Request (Digest) | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 13/15 E2E |
| Fault SPV (9008 dll.) ditampilkan | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | 🧪 ⏳ | Phase 5a |
| Diagnosis OLT × ACS (selisih RX) | ⏳ | ⏳ | ⏳ | ⏳ | butuh RX OLT asli + modem asli |

## Prosedur verifikasi satu model (untuk menaikkan status profil)

Lakukan di **satu ONU uji** (bukan pelanggan), modem mengarah ke Native ACS, layanan aktif.

1. Catat: vendor, model, versi hardware & firmware (`DeviceInfo.SoftwareVersion`), OLT & port.
2. Inform muncul di tab Perangkat; profil terpilih sesuai.
3. *Ambil parameter* → bandingkan RX/TX di panel dengan:
   - `show gpon onu detail-info` / RX OLT di NMS (selisih wajar ≤ 2 dB), dan
   - halaman web modem (Status → Optical). Catat nilai mentah & satuan.
4. Ubah SSID 2,4 GHz (dan 5 GHz bila ada) → status *Terverifikasi* (baca ulang cocok) → cek di HP.
5. Ubah kata sandi WiFi → HP tersambung dengan kata sandi baru.
6. (Opsional, ONU uji) Ubah PPPoE → sesi PPPoE naik di MikroTik.
7. Reboot dari panel → event `1 BOOT` & `M Reboot` tercatat.
8. Connection Request: perintah terkirim < 5 dtk (`delivery=connection_request`); bila gagal catat hasil (`unreachable`/`auth_failed`).
9. Firmware hanya bila ada image resmi untuk model itu.
10. Simpan bukti (tangkapan layar + ekspor parameter tanpa rahasia), lalu ubah profil:
    `"status": "verified"` + entri `sources` berisi model, firmware, tanggal, siapa — lalu PR.

| Tanggal | Model | HW / FW | OLT | Langkah lolos | Gagal / catatan | Penguji |
|---|---|---|---|---|---|---|
| — | — | — | — | — | menunggu perangkat | — |
