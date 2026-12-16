# Profil vendor Native ACS

Satu file JSON per profil, nama file = `<key>.json`. File ditanam ke biner saat kompilasi
(daftar `BUILTIN` di `src/profiles.rs`; tes `every_profile_file_is_embedded` gagal bila lupa)
dan divalidasi saat layanan start — profil rusak membuat `salfanet-acs` tidak mau jalan.

Profil dipilih ulang pada setiap Inform dan dicatat di `acs_devices.profile_key/version/status`.
Panel Native ACS di detail ONU menampilkannya, dan "Ambil parameter" memakai `refresh`.

## Format

```json
{
  "key": "zte-tr098",
  "version": 1,
  "vendor": "ZTE",
  "status": "unverified",
  "data_model": "tr098",
  "extends": "generic-tr098",
  "match": { "manufacturer": ["zte"], "oui": ["F46D04"], "product_class": ["F670L"] },
  "params": {
    "optical.rx_power": { "paths": ["InternetGatewayDevice.WANDevice.1.X_..._RXPower"], "encoding": "auto_dbm" }
  },
  "refresh": ["InternetGatewayDevice.DeviceInfo."],
  "notes": "...",
  "sources": ["..."]
}
```

- `match`: setiap kategori yang diisi harus cocok (ATAU di dalam satu kategori). Profil paling
  spesifik menang (ProductClass 4, OUI 2, Manufacturer 1). Tidak ada yang cocok → `generic-tr098`
  atau `generic-tr181`. Profil tanpa `match` hanya boleh untuk `generic-*`.
- `extends`: mewarisi `params` (anak menimpa per domain) dan `refresh` (bila anak tidak mengisi).
- `params`: domain normal → kandidat path (dicoba berurutan; segmen `*` = instance apa pun) +
  `encoding`. Domain yang dikenal ada di `DOMAINS` (`src/profiles.rs`). Path rahasia
  (password/passphrase/PSK) ditolak.
- `encoding` daya optik: `dbm`, `dbm_x10`, `dbm_x100`, `dbm_x1000` (0,001 dBm, satuan TR-181),
  `mw`, `uw`, `uw_x10` (0,1 µW), `auto_dbm` (tebakan rentang — hanya untuk profil `unverified`).
  Suhu: `celsius`, `celsius_x10`, `celsius_x256`. Lain: `string`, `integer`, `boolean`.

## Bukti dari GenieACS (survei lapangan)

Path dan satuan boleh diisi dari modem nyata yang sudah terdaftar di GenieACS asalkan dibuktikan: (1) path ada di pohon
parameter model itu, (2) satuan cocok dengan `VirtualParameters` operator dan/atau RX ONU yang diukur OLT, (3) hasilnya
dicatat di `sources` beserta model, firmware, jumlah perangkat, dan tanggal. Itu **belum** menaikkan `status` (tetap `unverified`):
bukti ini tidak melewati Native ACS. Skrip dan laporan: `tools/acs-survey/`, `docs/acs/GENIEACS_PARAMETER_SURVEY.md`.
Jangan menebak: node/satuan tanpa data nyata dibuang dari profil, bukan diisi `auto_dbm`.

Nilai daya/suhu boleh bersuffix satuan (`-10.89  dBm`, `45 °C`); satuan lain atau teks sembarang ditolak.

## Status — naikkan hanya dengan bukti

| Status | Syarat |
|---|---|
| `unverified` | Path dari spesifikasi/pemakaian umum, belum diuji. |
| `simulator_tested` | Lolos E2E melawan simulator. Bukan bukti modem fisik; `auto_dbm` tidak boleh. |
| `physical_verified` | Diuji di modem fisik. `sources` wajib berisi model + firmware + tanggal uji. |
| `firmware_verified` | Seperti di atas, per versi firmware. |
| `unsupported` | Diketahui tidak bisa dipakai. |

Cara memverifikasi: pada ONT uji, jalankan "Ambil parameter" dari panel Native ACS, cocokkan path
dan nilai mentah dengan tampilan web modem / OLT (RX OLT vs RX modem), tetapkan `encoding` pasti,
tulis model+firmware di `sources`, naikkan `version` dan `status`.
