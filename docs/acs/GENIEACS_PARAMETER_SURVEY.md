# Survei parameter modem dari GenieACS produksi (Des 2026)

Tujuan: mengetahui **parameter TR-069 apa yang benar-benar dilaporkan tiap model modem** (path, tipe, satuan),
supaya profil vendor Native ACS (`acs/profiles/*.json`) berisi bukti, bukan tebakan. Sebelum survei ini semua
profil `unverified` dan satuan optiknya `auto_dbm` (ditebak dari rentang).

- **Sumber:** GenieACS produksi `192.168.54.254` (NBI `:7557`), 16 Des 2026 — dipakai juga oleh NMS
  (`genieacs_nbi_url`, 219 ONU terpetakan lewat `genieacs_device_map`).
- **Cakupan:** 672 perangkat, 20 model, 6 merek (Huawei, ZTE, FiberHome, CDTC, CIOT, ZICG). **Semuanya TR-098** (`InternetGatewayDevice.*`); tidak ada TR-181.
- **Keamanan:** hanya `GET`. Field kata sandi/kunci tidak dibaca; SSID, username PPPoE, dan IP disamarkan.
  Skrip: `tools/acs-survey/` (dapat diulang saat modem baru masuk).
- **Status:** ini bukti dari modem nyata **melalui GenieACS**, belum melalui Native ACS (belum ada modem yang
  mengarah ke Native ACS). Sesuai `acs/profiles/README.md`, status profil tetap `unverified`; naik hanya setelah satu
  uji "Ambil parameter" lewat Native ACS (lihat prosedur di `DEVICE_COMPATIBILITY_MATRIX.md`).

## Tiga lapis bukti

1. **Inventaris path** (`acs_discover.py`): satu perangkat terbaru per model, pohon parameter ditelusuri untuk 14 domain Native ACS.
2. **Satuan vs hitungan operator** (`acs_units.py`, 672 perangkat): nilai mentah dikonversi sebagai dBm dan sebagai 0,1 µW,
   lalu dibandingkan dengan `VirtualParameters.RXPower/TXPower` — dBm yang dihitung provision operator.
3. **Silang ke OLT** (214 ONU): RX modem dari ACS dibandingkan dengan "RX ONU" yang diukur OLT di NMS. Keduanya diukur modem
   yang sama, jadi harus cocok.

## Inventaris per model

Semua path di bawah dimulai `InternetGatewayDevice.WANDevice.1.` kecuali disebut lain. "RX/TX" = daya optik.

| Model (jumlah, firmware contoh) | Node optik | RX/TX (tipe → satuan) | Suhu | WLAN 2,4 / 5 GHz | Profil |
|---|---|---|---|---|---|
| Huawei HG8145V5 (441, V5R022C10S197), EG8041V5 (61), EG8021V5 (10) | `X_GponInterafceConfig` | `xsd:int` → **dBm bulat** | `…TransceiverTemperature` int °C | 1 / **5** | `huawei-tr098` |
| Huawei HG8245H5 (11), HS8145C5 (9), EG8141A5 (3), HG8245H (2), HS8145C (1), HG8240T5 (1) | `X_GponInterafceConfig` | `xsd:int` → dBm bulat | idem | 1 saja (HG8240T5 tanpa WiFi) | `huawei-tr098` |
| ZTE F679D (49, V9.2.10P5N4A), F670L (32, V9.0.11P2N38D) — **GPON** | `X_ZTE-COM_WANPONInterfaceConfig` | `xsd:string` → **dBm desimal** (`'-18.93'`) | `…TransceiverTemperature` string °C | 1–4 / **5–8** | `zte-tr098` |
| ZTE F663NV3A (14), F609 (2) — **EPON** | `X_CMCC_EponInterfaceConfig` | `xsd:int` → **0,1 µW** | `…TransceiverTemperature` int **1/256 °C** | 1–4 / – | `zte-epon-cmcc-tr098` |
| ZTE F677V2 (1) — EPON | `X_CU_WANEPONInterfaceConfig.OpticalTransceiver` | `xsd:int` → 0,1 µW | `…OpticalTransceiver.Temperature` 1/256 °C | 1–4 / – | `zte-f677v2-tr098` |
| ZICG F663NV3A XPON (1), CIOT GM220-S (1) | `X_CT-COM_EponInterfaceConfig` | `xsd:int` → 0,1 µW | `…TransceiverTemperature` 1/256 °C | 1(–4) / – | `ctcom-tr098` |
| CDTC FD512XW-R460 (10, V3.2.20) — EPON | `DeviceInfo.XponInterface` | `xsd:string` → **dBm bersuffix** (`'-10.89  dBm'`) | `X_CT-COM_EponInterfaceConfig.TransceiverTemperature` 1/256 °C | 1–4 / – | `cdtc-tr098` |
| FiberHome HG6145D2 (20, RP4437), HG6045F3 (3, RP3440) | `X_FH_GponInterfaceConfig` (+ `X_FH_EponInterfaceConfig` di HG6045F3) | GPON `xsd:string` dBm desimal; EPON `xsd:int` dBm bulat | `…TransceiverTemperature` °C | 1–8 semua ber-Channel 2,4 GHz / **belum diketahui** | `fiberhome-tr098` |

Domain lain (semua model TR-098): `DeviceInfo.UpTime` (`xsd:unsignedInt`); WAN PPPoE di
`WANConnectionDevice.N.WANPPPConnection.M.{Username,ExternalIPAddress,ConnectionStatus}` — **N berbeda per model** (Huawei N=2
kecuali HG8245H5 N=1; ZTE N=1; FiberHome N=2), jadi profil memakai wildcard `*`; `LANDevice.1.Hosts.HostNumberOfEntries`
hanya ada di cache GenieACS untuk sebagian model (F663NV3A, HG6045F3) — Native ACS meminta subtree `LANDevice.` saat refresh.

## Pembuktian satuan (lapis 2 dan 3)

| Keluarga | Hasil terhadap `VirtualParameters` operator | Silang ke OLT |
|---|---|---|
| Huawei `X_GponInterafceConfig` | RX **539/539** dan TX **523/523** cocok sebagai dBm | 129 ONU: median Δ **+0,5 dB**, maks 1,04 dB |
| ZTE GPON `X_ZTE-COM_WANPON` | RX 79/81 cocok sebagai dBm (2 sisanya belum dijelaskan) | F679D 32 ONU: Δ 0,00, maks 0,14; F670L 30 ONU: Δ 0,00, maks 0,08 |
| FiberHome `X_FH_Gpon` | RX 23/23, TX 23/23 cocok sebagai dBm | 23 ONU: Δ 0,00, maks 0,10 |
| CMCC / CT-COM / CU EPON | cocok sebagai **0,1 µW** pada RX 19/19 dan TX 18/18; **0 cocok sebagai dBm** | tidak ada ONU EPON yang terpetakan ke NMS |
| CDTC `DeviceInfo.XponInterface` | cocok sebagai dBm (teks bersuffix) 10/10 | — |

Seluruh 214 ONU yang dicocokkan ke OLT: **100% selisih ≤ 2 dB**, rata-rata |Δ| 0,32 dB. Sisa ±0,5–1 dB pada Huawei murni karena modem hanya
melaporkan dBm **bulat** (dipotong ke arah nol, jadi nilai ACS sedikit lebih optimistis dari OLT).

Contoh bukti 0,1 µW: mentah `280` = 28 µW = −15,53 dBm (operator: −15,53); `654` → −11,84; `17218` (TX) = 1,7218 mW = +2,36 dBm (operator: +2,36).

## Yang terkoreksi di profil

| Profil | Sebelum | Sesudah (terbukti) |
|---|---|---|
| `huawei-tr098` | suhu di `…X_GponInterafceConfig.Temperature` (**tidak ada**); satuan `auto_dbm` | `…TransceiverTemperature`; `dbm` |
| `zte-tr098` | suhu `.Temperature` (**tidak ada**); `auto_dbm`; ONU ZTE EPON tidak terbaca sama sekali | `.TransceiverTemperature`; `dbm`; EPON dipindah ke profil sendiri |
| `fiberhome-tr098` | **tanpa parameter optik** (sengaja kosong menunggu dump nyata) | `X_FH_Gpon/EponInterfaceConfig`; `dbm`/`celsius` |
| `ctcom-tr098` | `.Temperature`; `auto_dbm`; path GPON tanpa data | `.TransceiverTemperature`; `uw_x10`/`celsius_x256`; path GPON **dihapus** (belum ada data) |
| baru | — | `zte-epon-cmcc-tr098`, `zte-f677v2-tr098`, `cdtc-tr098` |

`auto_dbm` bukan hanya tidak pasti, melainkan bisa salah diam-diam: mentah EPON `280` dicoba sebagai dBm, ÷10, ÷100, ÷1000, dan
`280 ÷ 100 = 2,8` jatuh di rentang "wajar" (−40…+5 dBm) sehingga tampil sebagai RX **+2,8 dBm** (sebenarnya −15,53); `243` tampil +2,43
(sebenarnya −16,14). Hanya catatan "satuan ditebak" yang menandainya.

Perubahan kode: `normalize.rs` kini menerima satuan yang menempel pada angka (`-10.893756  dBm`, `45 °C`) — satuan yang dikenal saja;
`12abc` dan satuan sendirian tetap ditolak. Simulator CPE (`tools/cpe-simulator`) disesuaikan agar F670L (dBm) dan F609 (EPON CMCC, 0,1 µW)
meniru modem nyata.

## Batas bukti — jangan dibaca lebih dari yang ada

- **Suhu `celsius_x256`** (EPON CMCC/CT-COM/CU, CDTC) adalah **inferensi dari rentang**: mentah 8504–15581 ÷ 256 = 33–61 °C, sedangkan
  ÷100 atau ÷10 menghasilkan suhu mustahil. Tidak ada pembanding operator untuk suhu. Konfirmasi dengan halaman web modem.
- **Bukti tipis:** `zte-f677v2` (1 perangkat), `ctcom-tr098` (2 perangkat: CIOT, ZICG), `zte-epon-cmcc` (16 perangkat tetapi hanya 2 model).
- **Tidak ada data:** TR-181, Nokia/Alcatel, VSOL, CDATA, Raisecom, BDCOM, dan node GPON varian CT-COM/CMCC. Profil terkait tidak diubah
  (`nokia-tr098`) atau dihapus kandidatnya (GPON di `ctcom-tr098`) — **tidak ditebak**.
- **Huawei hanya dBm bulat**: presisi 1 dB; tidak bisa dipakai untuk mendeteksi penurunan kecil. Gunakan RX OLT untuk resolusi halus.
- Nilai di cache GenieACS hanya parameter yang diminta provision mereka (96–3084 parameter per perangkat); tidak adanya suatu path
  di survei ≠ modem tidak mendukungnya (mis. `Hosts.HostNumberOfEntries`).
- WLAN 5 GHz FiberHome belum terpetakan; klaim lama "instance 2 pada AN5506" tidak terbukti oleh data dan dihapus.

## Temuan sampingan: `tx_power` ONU di NMS (C320) bukan data nyata

Untuk seluruh 214 ONU yang dicocokkan, kolom `onus.tx_power` di NMS bernilai **persis −29,49** (minimum = median = maksimum), sedangkan modem
melaporkan TX nyata ≈ +1…+3 dBm. Jadi TX ONU hasil sync C320 di NMS adalah konstanta, bukan pengukuran (kemungkinan OID `.3.50.12.1.1.11`
tidak berisi TX modem, atau didekode salah). Native ACS dapat menyediakan TX ONU yang nyata. Belum ditindaklanjuti di kode NMS.

## Mengulang survei

```bash
# di host GenieACS (butuh python3, tanpa dependensi); hanya GET ke NBI 127.0.0.1:7557
python3 tools/acs-survey/acs_discover.py            # inventaris semua model (atau: ... HG8145V5 F670L)
python3 tools/acs-survey/acs_units.py               # satuan vs VirtualParameters → /tmp/acs_units_out.json
```

Setelah modem pertama mengarah ke Native ACS: jalankan prosedur verifikasi di `DEVICE_COMPATIBILITY_MATRIX.md`, bandingkan "Ambil parameter"
dengan angka di tabel ini, lalu naikkan status profil modelnya dengan `sources` berisi model, firmware, dan tanggal uji.
