# API eksternal Native ACS (setara NBI GenieACS)

Sistem lain (billing, dashboard, skrip, bot) bisa membaca dan memerintah Native ACS lewat REST API:
`https://<host-NMS>/api/v1/acs/...`. Bentuk respons semua endpoint: `{"success": bool, "data": ..., "error": str|null, "meta": {...}}`.

## Autentikasi
1. Buat token di menu **Kustomisasi** (bagian token API). Token hanya tampil sekali.
2. Kemampuan (abilities): `acs:read` (baca), `acs:write` (tugas dan tag), atau `*` (semua).
3. Kirim di setiap permintaan: `Authorization: Bearer snms_...`. Tidak perlu header `X-Requested-With`.
4. Pemilik token harus punya izin `view_onus` (baca); untuk tulis juga `genieacs_manage` (+ `configure_onu` untuk set parameter). Mencabut izin user ikut memutus integrasi.
5. Batas laju bersama API v1: 100 permintaan/menit per token.

## Baca (`acs:read`)
| Endpoint | Keterangan |
|---|---|
| `GET /devices` | Daftar modem. Filter: `serial`, `model`, `manufacturer`, `device_key`, `mac`, `tag`, `q`, `online=true|false`; `page`, `per_page` (≤200). |
| `GET /devices/<ref>` | Detail satu modem. `<ref>` = id, `device_key`, atau serial. `?params=InternetGatewayDevice.DeviceInfo.,...` menambah nilai parameter (diawali salah satu prefix). Nilai rahasia tidak pernah dikembalikan (`secret: true`, `value: null`). |
| `GET /devices/<ref>/tasks` | 20 tugas terakhir modem. |
| `GET /tasks` | Tugas lintas modem. `status`, `limit` (≤200). |
| `GET /tasks/<id>` | Satu tugas. |
| `GET /tags` | Daftar tag + jumlah modem. |

## Tulis (`acs:write`)
`POST /devices/<ref>/tasks` dengan salah satu body:
```json
{"name": "refresh"}
{"name": "reboot"}
{"name": "setParameterValues", "parameterValues": [["InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID", "NamaBaru"]]}
```
- `setParameterValues`: maks 20 pasang; hanya parameter yang sama dengan yang boleh diubah dari halaman konfigurasi modem (WiFi, WAN/PPPoE, admin web, LAN) dengan validasi nilai yang sama. Setelah set, NMS otomatis membaca ulang untuk verifikasi.
- Modem yang tertaut ke ONU ikut aturan kunci konfigurasi ONU (423 bila sedang dikunci, 409 bila tautan basi).
- Tidak tersedia lewat API: factory reset, tambah/hapus objek, firmware.
- Jawaban: `data.task`, `data.delivery` (`connection_request` atau `next_inform`), `data.connection_request`. Pantau hasil lewat `GET /tasks/<id>`.

`POST /devices/<ref>/tags` body `{"add": ["lantai-2"], "remove": ["uji"]}` — hanya label di NMS, tidak menyentuh modem.

Semua tindakan tulis tercatat di log aktivitas sebagai `api:<nama token>`.

## Contoh
```bash
curl -H "Authorization: Bearer $TOKEN" "https://nms.contoh.id/api/v1/acs/devices?online=false&per_page=20"
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"name":"refresh"}' https://nms.contoh.id/api/v1/acs/devices/ZTEG0000B002/tasks
```


## Mode kompatibel GenieACS NBI (`/api/v1/acs/nbi`)

**Cara cepat:** NMS → ACS Native → Pengaturan → kartu **Akses NBI** → *Aktifkan NBI*. Kartu menampilkan URL, username `radius`, dan password (token `acs:read,acs:write`, tampil sekali; *Buat ulang password* mencabut yang lama, *Nonaktifkan* mencabut akses). Tidak ada port terpisah — NBI lewat web NMS. Token ini terikat ke akun yang mengaktifkan (butuh izin `view_onus`, `genieacs_manage`, `configure_onu`).

Untuk aplikasi yang sudah bisa bicara ke GenieACS (contoh: **Salfanet Radius**), Native ACS menyediakan lapisan
yang meniru NBI GenieACS. Aplikasi cukup diarahkan ke alamat NMS dan memakai token Bearer — tanpa ubah kode.

- Alamat dasar: `http://<ip-nms>:<port>/api/v1/acs/nbi` (atau `https://<domain-nms>/api/v1/acs/nbi`)
- Autentikasi: `Authorization: Bearer snms_...`, atau HTTP Basic dengan **username bebas dan kata sandi = token** (agar klien GenieACS yang hanya bisa Basic tetap jalan) (buat di NMS → Kustomisasi, kemampuan `acs:read,acs:write`).
  Factory reset hanya jalan bila token juga punya kemampuan `acs:reset` (tidak termasuk `*`).
- `GET /devices?query=<json>&projection=a,b&limit=&skip=` — dokumen berbentuk GenieACS
  (`_id`, `_deviceId`, `_lastInform`, parameter bertingkat dengan `_value`/`_type`/`_writable`).
  Query yang didukung: `_id`, `_deviceId._SerialNumber/_Manufacturer/_OUI/_ProductClass`, `_lastInform`
  (`$gt/$gte/$lt/$lte`), path parameter (`path` atau `path._value`), operator `$eq $ne $in $nin $regex`,
  serta `$or` / `$and`. Operator lain ditolak (400).
- `POST /devices/<id>/tasks[?connection_request]` — `getParameterValues`, `refreshObject`, `setParameterValues`
  (maks 20 pasang, hanya parameter yang diizinkan), `reboot`, `factoryReset`, `addObject`, `deleteObject`.
  `download` (firmware) tidak didukung (501).
- `GET /tasks`, `DELETE /tasks/<id>`, `GET /faults` (dari tugas gagal).
- `presets`, `provisions`, `virtual_parameters`, `files`, `config`: daftar selalu kosong dan tulis ditolak (501) —
  di Native ACS gunakan menu Provisioning/Preset di NMS.
- Nilai parameter rahasia tidak pernah dikembalikan. Semua aksi dicatat sebagai `nbi:<nama token>`.
