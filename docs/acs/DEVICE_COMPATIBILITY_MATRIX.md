# Matriks Kompatibilitas Perangkat Native ACS (Phase 16)

**Status per 2026-12-11: belum ada modem fisik yang diuji terhadap Native ACS.** Semua baris di
bawah berstatus *belum terverifikasi*. Hasil simulator dicatat terpisah dan **tidak** dipakai untuk
menaikkan status profil (aturan: status hanya naik dengan bukti perangkat nyata di `sources` profil).

**Pembaruan 2026-12-16:** path dan satuan optik profil kini didukung **bukti data lapangan** dari GenieACS produksi
(672 modem, 20 model, dicocokkan ke OLT untuk 214 ONU) — lihat `GENIEACS_PARAMETER_SURVEY.md`. Itu bukan verifikasi lewat Native ACS:
status profil tetap `unverified` sampai satu uji "Ambil parameter" di bawah dijalankan.

Legenda: ✅ terverifikasi di modem fisik · 🧪 lolos di simulator saja · ⏳ menunggu perangkat · 📊 bukti data GenieACS (belum lewat Native ACS) · — tidak berlaku

## Profil vendor bawaan

| Profil | Data model | Cocok bila | Status profil | Catatan terbuka |
|---|---|---|---|---|
| `generic-tr098` | TR-098 | data model TR-098 tanpa profil vendor | unverified | dasar pewarisan profil vendor |
| `generic-tr181` | TR-181 | data model TR-181 | unverified | dipakai simulator Nokia G-240W-F |
| `huawei-tr098` | TR-098 | manufacturer mengandung `huawei` | unverified 📊 | RX/TX = dBm bulat (539 modem, 9 model); suhu `…TransceiverTemperature`; WLAN 5 GHz = instance 5. Presisi 1 dB (dibulatkan modem) |
| `zte-tr098` | TR-098 | `zte` | unverified 📊 | khusus ZTE GPON (F679D, F670L): dBm desimal; 2 dari 81 RX tidak cocok operator (belum dijelaskan) |
| `zte-epon-cmcc-tr098` | TR-098 | ProductClass `F663NV3A`, `F609` | unverified 📊 | EPON, node `X_CMCC_EponInterfaceConfig`, RX/TX 0,1 µW, suhu 1/256 °C (inferensi rentang) |
| `zte-f677v2-tr098` | TR-098 | ProductClass `F677V2` | unverified 📊 | ekstensi CU; **1 perangkat** saja |
| `fiberhome-tr098` | TR-098 | `fiberhome` | unverified 📊 | HG6145D2/HG6045F3: dBm; **WLAN 5 GHz belum diketahui** (tidak dipetakan) |
| `cdtc-tr098` | TR-098 | `cdtc` | unverified 📊 | FD512XW-R460: RX/TX teks bersuffix `dBm` (butuh pengurai toleran satuan) |
| `nokia-tr098` | TR-098 | `nokia`, `alcatel`, `alcl` | unverified | **tanpa data nyata**; objek optik ekstensi ALU; firmware TR-181 jatuh ke `generic-tr181` |
| `ctcom-tr098` | TR-098 | `vsol`, `cdata`, `ciot`, `zicg`, `rteg`, `cmcc`, `raisecom`, `bdcom` | unverified 📊 | hanya EPON (0,1 µW) dan baru 2 modem (CIOT, ZICG); node GPON dihapus (tanpa data); VSOL/CDATA/Raisecom/BDCOM belum ada datanya |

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
