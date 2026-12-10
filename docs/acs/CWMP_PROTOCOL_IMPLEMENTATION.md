# Implementasi protokol CWMP (Phase 2)

Kode: `acs/src/cwmp/`. Acuan: TR-069 Amendment 6 (Broadband Forum), bagian
3.4 (HTTP), 3.5 (SOAP), 3.7 (sesi), Lampiran A (RPC dan kode fault).

## Modul

| File | Isi |
|---|---|
| `xml.rs` | DOM kecil di atas quick-xml 0.42 dengan batas: DOCTYPE ditolak, hanya 5 entity bawaan + referensi karakter, kedalaman ≤ 32, elemen ≤ 100.000. Namespace di-resolve ke URI. |
| `model.rs` | Tipe pesan: `Inform`, `DeviceId`, `ParamValue`, `Fault`, `AcsRequest`, `Response`, dll. |
| `parse.rs` | Envelope CPE → `CpeEnvelope` (ID header, versi namespace, isi pesan). |
| `write.rs` | Serializer pesan ACS + `validate()` sebelum kirim. |
| `session.rs` | Mesin status satu sesi; trait `WorkSource` (sumber tugas) dan `EventSink` (penerima Inform/TransferComplete). |
| `store.rs` | Sesi aktif di memori: batas jumlah, umur idle, satu sesi per perangkat. |
| `server.rs` | Endpoint HTTP Axum, cookie sesi, Basic auth opsional, metrik. |

## Dukungan RPC

| Arah | RPC | Status |
|---|---|---|
| CPE → ACS | Inform, GetRPCMethods, TransferComplete, AutonomousTransferComplete | Dijawab |
| CPE → ACS | RPC lain (mis. RequestDownload, Kicked) | Fault 8000 *Method not supported* |
| ACS → CPE | GetRPCMethods, GetParameterValues, SetParameterValues, GetParameterNames, GetParameterAttributes, SetParameterAttributes, AddObject, DeleteObject, Reboot, FactoryReset, Download, Upload, ScheduleInform | Serializer + parser respons + korelasi |

Versi: namespace `urn:dslforum-org:cwmp-1-0` s.d. `1-4` diterima; ACS menjawab
dengan versi yang dipakai CPE pada Inform sesi itu.

## Sesi

1. POST berisi `Inform` → sesi baru + cookie `acs_session` → `InformResponse`
   (`MaxEnvelopes=1`, ID header disalin).
2. CPE boleh mengirim permintaannya (GetRPCMethods, TransferComplete) → dijawab.
3. POST kosong → giliran ACS: `WorkSource::next()`; ada tugas → permintaan
   dengan ID `acs-N`; tidak ada → **HTTP 204**, sesi ditutup.
4. Jawaban CPE dicocokkan: ID header (bila CPE mengirimnya) dan jenis respons
   harus sesuai permintaan. Hasil ke `WorkSource::complete()`:

| Hasil | Kapan |
|---|---|
| `Response` | Jawaban sesuai |
| `Fault` | CPE mengirim SOAP Fault (kode 9xxx, termasuk daftar `SetParameterValuesFault`) |
| `ProtocolError` | ID tidak cocok, jenis respons salah, atau permintaan gagal `validate()` (tidak pernah dikirim) |
| `Unknown` | Sesi berakhir sebelum ada jawaban (POST kosong, timeout, Inform baru). Permintaan **mungkin sudah dijalankan** — bukan "gagal", tidak boleh di-fallback otomatis ke OMCI. |

Aturan tambahan: Inform baru dari perangkat yang sama menggantikan sesi lama;
CPE tanpa dukungan cookie dilayani lewat IP hanya bila tepat satu sesi aktif
dari IP itu (CPE di balik NAT yang sama tidak ditebak); batas RPC per sesi
(bawaan 256) mencegah loop tak berujung; sesi idle > `ACS_CWMP_SESSION_TIMEOUT_SECS`
(bawaan 30) ditutup oleh sweeper tiap 5 detik.

## Keamanan yang sudah ada

- XXE/billion laughs: DOCTYPE ditolak sebelum entity apa pun diproses (diuji lewat HTTP: 400).
- Body > `ACS_MAX_BODY_BYTES` (bawaan 1 MB) → 413 (diuji dengan body 2 MB).
- Kunci per sesi: pesan dalam satu sesi diproses berurutan.
- Basic auth opsional (`ACS_CWMP_USERNAME/PASSWORD`), perbandingan waktu-konstan.
  Basic mengirim password tanpa enkripsi bila tanpa TLS — pakai di jaringan
  manajemen tertutup; Digest dan TLS dijadwalkan di Phase 13.
- Nilai parameter tidak ditulis ke log (hanya jumlah parameter dan kode event).

## Yang belum (sengaja)

- Antrean tugas persisten: produksi memakai `NoWork`, jadi setiap sesi berakhir
  setelah Inform (Phase 10). Inform hanya dicatat di log (`LogSink`) sampai tabel
  `acs_*` ada (Phase 6).
- Connection Request (ACS memanggil CPE), Digest auth, TLS, kebijakan enrolment (Phase 13).
- Retry 8005 dan `HoldRequests` dari ACS.

## Bukti uji

- 42 tes otomatis (`cargo test`): parser untuk prefiks `SOAP-ENV`/`soap`/`soapenv`
  dan versi 1-0..1-2, Inform tanpa ID, Fault dengan `SetParameterValuesFault`,
  respons GPV/GPN/AddObject, escape serializer, validasi permintaan, dan alur
  HTTP: pertukaran RPC lengkap dengan korelasi ID, jenis respons salah, POST kosong
  saat menunggu, timeout, penggantian sesi, cadangan tanpa cookie, batas sesi
  (503), Basic auth, pesan rusak/yatim, fault 8000.
- Interop dengan `tools/cpe-simulator/simulate-cpe.legacy.js` terhadap biner
  release: 16 CPE (bootstrap + periodic) → 48 Inform, 0 error parse, semua sesi
  tertutup 204; 200 CPE bootstrap berurutan → 200 Inform, 0 error. Ini hanya uji
  kecocokan protokol dengan simulator, **bukan** benchmark (belum ada tulis DB)
  dan **bukan** bukti kompatibilitas modem fisik.
