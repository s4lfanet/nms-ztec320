export interface GuideStep {
  title: string;
  content: string;
}

export interface Guide {
  id: string;
  category: string;
  page: string;
  title: string;
  description: string;
  steps: GuideStep[];
  tips?: string[];
  prerequisites?: string[];
}

export const guideCategories = [
  'Dashboard',
  'Gangguan & Teknisi',
  'ONU Management',
  'ACS',
  'Templates',
  'Traffic',
  'Monitoring',
  'Infrastructure',
  'Auto Provisioning',
  'System',
  'Activity',
] as const;

export const guides: Guide[] = [
  {
    id: 'dashboard',
    category: 'Dashboard',
    page: '/dashboard',
    title: 'Panduan Dashboard',
    description: 'Monitor status OLT dan ONU secara real-time',
    steps: [
      {
        title: 'Statistik ONU',
        content: 'Kartu statistik menampilkan total: **OLT** (online/offline), **Total ONU** (dengan % online), **ONU Online**, dan **ONU Problem** (gabungan offline + dyinggasp + LOS).\n\nKartu ini bersifat ringkasan saja — belum bisa diklik untuk filter. Untuk filter ONU per status, buka halaman All ONUs.',
      },
      {
        title: 'OLT Cards',
        content: 'Setiap OLT ditampilkan sebagai kartu dengan info: status online/offline, jumlah ONU online/offline dengan progress bar, **Model**, **Suhu**, dan **Uptime**.\n\nKlik tombol **Sync** pada kartu untuk sync OLT tersebut. Klik tombol **Config** untuk ke halaman OLT Configuration — ini yang jadi cara utama drill-down dari sebuah OLT card, karena body kartunya sendiri belum clickable.',
      },
      {
        title: 'Sync All',
        content: 'Tombol **Sync All** di header untuk sync semua OLT sekaligus. Progress sync ditampilkan real-time per OLT.\n\nSync mengumpulkan data ONU via SNMP (light) atau SNMP+CLI (full). Auto-refresh setiap 30 detik.',
      },
    ],
    tips: [
      'Dashboard auto-refresh setiap 30 detik — tidak perlu manual refresh',
      'Banner merah "N gangguan aktif" muncul di atas bila ada insiden gangguan yang belum selesai',
      'WebSocket aktif: alert baru dan hasil sync akan otomatis muncul tanpa refresh',
      'Sort OLT cards by status/name/problems/offline count lewat dropdown di atas grid',
    ],
  },
  {
    id: 'technician-field',
    category: 'Gangguan & Teknisi',
    page: '/dashboard/incidents',
    title: 'Panduan Teknisi Lapangan',
    description: 'Dari notifikasi WA sampai insiden selesai — langkah untuk akun role Technician',
    prerequisites: [
      'Akun dengan role Technician (izin "Receive Alert Notifications")',
      'Nomor WhatsApp terisi di akun Anda (diisi admin di Manajemen User)',
    ],
    steps: [
      {
        title: '1. Cek nomor WA & wilayah Anda',
        content: 'Buka **Profil Saya** (menu avatar di kanan atas). Kartu **Wilayah & notifikasi saya** menunjukkan nomor WA tujuan alert dan wilayah (OLT/OTB/JC/ODC/ODP) yang menjadi tanggung jawab Anda.\n\nBila nomor WA kosong, Anda tidak menerima alert lewat WhatsApp — minta admin mengisinya. Tanpa wilayah, Anda menerima semua alert seperti NOC.',
      },
      {
        title: '2. Terima notifikasi gangguan',
        content: 'Saat banyak pelanggan di satu titik mati bersamaan, Anda menerima **satu** pesan WA berisi: titik dugaan (mis. **ODC Utara**), jumlah pelanggan terdampak, **dugaan penyebab** (⚡ listrik padam bila mayoritas Dying Gasp, ✂️ kabel putus bila mayoritas LOS), link **Google Maps**, dan link **Terima & update insiden**.\n\nBaris **👷 Penanggung jawab** menyebut siapa teknisi wilayah yang ditugaskan.',
      },
      {
        title: '3. Terima insiden',
        content: 'Klik link di WA (login bila diminta) atau buka menu **Insiden Gangguan**. Di halaman insiden, tekan **Terima** — tombolnya ada di bawah layar HP. Sejak itu eskalasi berhenti dan admin melihat nama Anda sebagai penangan.\n\nBila insiden tidak diterima dalam batas waktu (default 15 menit), pesan naik ke **teknisi cadangan**, lalu ke **admin**.',
      },
      {
        title: '4. Berangkat & sampai di lokasi',
        content: 'Tekan **Berangkat** saat menuju lokasi dan **Sampai di lokasi** setelah tiba. Gunakan **Buka di Maps** untuk navigasi dan **Lihat di FTTH** untuk melihat daftar pelanggan di bawah titik itu.\n\nDaftar **Pelanggan terdampak** di halaman insiden menunjukkan status tiap ONU secara langsung (titik hijau = sudah online lagi).',
      },
      {
        title: '5. Catatan & foto',
        content: 'Tulis catatan (mis. "kabel putus di tiang depan balai warga") lalu **Kirim catatan**. Tombol **Foto** membuka kamera HP — foto tersimpan di insiden dan hanya bisa dilihat pengguna yang login.',
      },
      {
        title: '6. Selesaikan',
        content: 'Setelah diperbaiki, tekan **Selesaikan**, pilih penyebab cepat (kabel disambung, listrik PLN, adaptor, splitter, konektor, pulih sendiri) atau tulis sendiri. Penyebab **wajib diisi** — dipakai untuk laporan MTTR dan titik rawan.\n\nBila ONU sudah online lagi sebelum Anda menutup insiden, halaman menampilkan pengingat untuk mengisi penyebab.',
      },
      {
        title: 'Tanya lewat WhatsApp',
        content: 'Bila AI Agent aktif dan nomor Anda diizinkan, kirim **/insiden** ke nomor WA NMS untuk melihat gangguan yang sedang ditangani, **/gangguan** untuk daftar ONU yang mati, atau **/diagnosa <nama>** untuk tahu kenapa internet satu pelanggan bermasalah (optik, PPPoE, putus-nyambung, gangguan massal) beserta saran tindakannya.',
      },
    ],
    tips: [
      'Ikon lonceng di topbar: notifikasi gangguan ODP/ODC/JC/OTB langsung membuka insidennya',
      'Banner merah "N gangguan aktif" di Dashboard membawa ke daftar insiden',
      'Status hanya bisa maju (Terima → Berangkat → Sampai → Selesai); tombol yang dilewati otomatis tercatat',
      'Insiden dengan dugaan listrik padam: cek info PLN/adaptor dulu sebelum berangkat',
    ],
  },
  {
    id: 'incidents',
    category: 'Gangguan & Teknisi',
    page: '/dashboard/incidents',
    title: 'Panduan Insiden Gangguan',
    description: 'Insiden otomatis dari gangguan massal: alur status, peta, laporan, info pelanggan',
    steps: [
      {
        title: 'Dari mana insiden muncul',
        content: 'Setiap siklus alert, NMS mengelompokkan ONU yang mati per titik topologi FTTH. Bila ≥ N ONU di satu **ODP** mati, atau sebagian besar (default 80%) ONU di bawah satu **ODC/JC/OTB** mati, dibuat **satu insiden** untuk titik tertinggi yang cocok — bukan satu per pelanggan.\n\nBila gangguan meluas (ODP → ODC), insiden ODP otomatis **digabung** ke insiden ODC. Bila ONU kembali online sebelum ada yang menerima, insiden ditutup otomatis sebagai "pulih sendiri".',
      },
      {
        title: 'Daftar & detail',
        content: 'Menu **Insiden Gangguan**: filter **Aktif / Selesai / Semua**. Detail berisi status, dugaan penyebab, jumlah terdampak (sekarang & puncak), penanggung jawab, perjalanan waktu (terdeteksi → diterima → berangkat → sampai → selesai), catatan, foto, dan daftar pelanggan terdampak.',
      },
      {
        title: 'Peta gangguan',
        content: 'Di **FTTH → Peta**, titik insiden aktif tampil sebagai lingkaran berdenyut (merah = dugaan kabel putus, kuning = dugaan listrik padam). Klik untuk melihat jumlah terdampak dan membuka insidennya. Tombol **N gangguan aktif** di atas peta membuka daftar insiden. Titik perlu koordinat (latitude/longitude) agar muncul di peta.',
      },
      {
        title: 'Info ke pelanggan',
        content: 'Tombol **Info ke pelanggan** di insiden aktif menyiapkan template pesan (bisa disunting) dan link WhatsApp per pelanggan terdampak yang **nomornya diisi di port ODP**. Pesan dikirim manual dari WA Anda — NMS tidak mengirim ke pelanggan secara otomatis.',
      },
      {
        title: 'Laporan',
        content: 'Tab **Laporan** (7/30/90/365 hari): jumlah insiden, rata-rata waktu **diterima** (MTTA) dan **selesai** (MTTR — hanya insiden yang ditutup teknisi), jumlah yang melewati target TTR, yang pulih sendiri, perbandingan penyebab, **titik paling sering gangguan**, dan kinerja per teknisi.',
      },
    ],
    tips: [
      'Akurasi insiden bergantung pada data FTTH: ONU harus terhubung ke port ODP, dan ODP ke ODC/JC/OTB',
      'ONU yang belum dipetakan ke ODP tetap mendapat alert biasa per PON',
      'Insiden hanya dibaca dari database — tidak ada perintah tambahan ke OLT',
    ],
  },
  {
    id: 'outage-setup',
    category: 'Gangguan & Teknisi',
    page: '/dashboard/settings/alerts',
    title: 'Panduan Admin: Korelasi, Wilayah, Eskalasi, Maintenance',
    description: 'Pengaturan agar gangguan sampai ke teknisi yang tepat dan cepat ditangani',
    prerequisites: [
      'Izin Customization (halaman Pengaturan Alert); mengatur wilayah butuh izin Kelola User',
      'Topologi FTTH terisi: ONU ↔ port ODP, ODP ↔ ODC/JC, ODC ↔ OTB',
    ],
    steps: [
      {
        title: 'Korelasi gangguan massal',
        content: 'Pengaturan Alert → tab **Aturan** → kartu **Korelasi gangguan massal**: sakelar naik ke ODC/JC/OTB, **minimal ONU mati** (default 3) dan **persentase ONU mati** untuk ODC/JC/OTB (default 80%). Mematikan sakelar mengembalikan perilaku lama (hanya per ODP).',
      },
      {
        title: 'Wilayah teknisi',
        content: 'Kartu **Wilayah teknisi**: pilih teknisi, wilayah (OLT/OTB/JC/ODC/ODP), dan peran **Utama** atau **Cadangan**. Alert dikirim ke teknisi utama terdekat: teknisi yang ditugaskan ke ONU (kolom Technician di Semua ONU) → ODP → ODC/JC → OTB → OLT.\n\nTeknisi **tanpa wilayah** (admin/NOC) tetap menerima semua alert. Selama belum ada wilayah sama sekali, semua teknisi menerima semua alert seperti sebelumnya.',
      },
      {
        title: 'Eskalasi & target TTR',
        content: 'Kartu **Eskalasi insiden**: bila insiden belum diterima dalam **N menit** (default 15), WA dikirim ke teknisi **cadangan** wilayah; N menit kemudian ke **admin** (super admin atau izin Kelola User yang punya nomor WA). Tanpa cadangan langsung ke admin.\n\n**Target TTR** (default 3 jam): insiden yang belum selesai setelah sekian jam mendapat satu pengingat ke penanggung jawab dan admin.',
      },
      {
        title: 'Mode maintenance',
        content: 'Kartu **Mode maintenance**: jadwalkan pekerjaan terencana untuk **semua OLT**, **satu OLT**, atau **satu OTB/JC/ODC/ODP**. Selama jadwal berjalan, pelanggan di bawah titik itu tidak memicu alert atau insiden, dan insiden yang sedang berjalan tidak dianggap "pulih".',
      },
      {
        title: 'Nomor WA teknisi',
        content: 'Isi nomor WhatsApp setiap teknisi dan admin di **Manajemen User**. Pesan dikirim lewat WA Gateway (bila aktif) lalu WA Native. Teknisi bisa mengecek nomor & wilayahnya sendiri di Profil Saya.',
      },
    ],
    tips: [
      'Mulai dari satu ODC: isi wilayahnya, lalu pantau satu-dua gangguan sebelum menambah wilayah lain',
      'Isi koordinat ODC/ODP agar pesan WA membawa link Google Maps dan titik muncul di peta gangguan',
    ],
  },
  {
    id: 'all-onus',
    category: 'ONU Management',
    page: '/dashboard/onus',
    title: 'Panduan All ONUs',
    description: 'Kelola semua ONU dari semua OLT dalam satu tabel',
    steps: [
      {
        title: 'Stat Cards & Filter',
        content: 'Kartu statistik di atas tabel menampilkan **Total ONU**, **Online**, **LOS**, dan **DyingGasp** (bukan Offline — Offline hanya bisa dilihat lewat filter status di bawah). Kartu ini ringkasan saja, belum bisa diklik untuk filter tabel.\n\nSignal cards di sampingnya menampilkan distribusi RX power berdasarkan color range yang dikonfigurasi di Customization.',
      },
      {
        title: 'Search & Filter',
        content: 'Gunakan search bar untuk cari ONU by name, OLT, serial number, PPPoE, atau type. Filter OLT berupa deretan tombol pill (bukan dropdown) di bawah search bar — belum ada filter vendor.\n\nSearch di-debounce 400ms — otomatis trigger setelah berhenti mengetik.',
      },
      {
        title: 'Tabel ONU',
        content: 'Tabel menampilkan: OLT, Name, Status, RX ONU, SN/MAC, Type, Distance, Technician, ODP, ID, dan Actions (tidak ada kolom PPPoE terpisah di tabel utama). Klik header kolom untuk sort. Server-side pagination — default 20 ONU per halaman, bisa diganti ke 10/50/100.\n\nKlik **View** untuk detail ONU (ViewOnu page). Klik **Delete** untuk deregister ONU dari OLT.\n\n**Inline edit** (langsung di tabel, tanpa buka modal) hanya untuk kolom **Technician** dan **ODP port** — klik cell-nya langsung. Untuk edit field lain (name, description, ONU ID, actual type/model, lokasi di peta) klik **Edit**, yang membuka modal terpisah, bukan inline.',
      },
      {
        title: 'Match MAC (sesi PPPoE MikroTik)',
        content: 'Tombol **Match MAC** mencocokkan sesi PPPoE aktif di MikroTik dengan ONU berdasarkan MAC, lalu bisa mengisi nama ONU dari username PPPoE secara massal.\n\nPilih mode pencocokan: **Persis**, **Selisih MAC ±1/2/4/8/16** (MAC router = MAC ONU + N, dibandingkan sebagai angka dalam OUI yang sama — paling akurat untuk modem satu batch), atau mode lama **-N oktet terakhir** (hanya mencocokkan awalan). Hasil yang ambigu/bentrok ditandai dan tidak ikut di-apply otomatis.',
      },
      {
        title: 'Export & Signal Refresh',
        content: '**Export CSV**: download semua ONU ke file CSV (semua halaman, tidak hanya halaman current).\n\n**Signal Refresh**: kirim SNMP get RX power ke semua OLT untuk update nilai terbaru. Bisa lambat jika OLT banyak.',
      },
    ],
    tips: [
      'WebSocket aktif: tabel auto-refresh saat OLT sync selesai',
      'Inline edit langsung di tabel hanya untuk Technician & ODP port — field lainnya lewat modal Edit',
      'Column visibility & order bisa diatur di Customization page',
      'Export CSV include semua ONU (tidak terfilter by pagination)',
      'Match MAC butuh MikroTik yang sudah ditambahkan di menu Mikrotik — mulai dari mode Selisih ±1, naikkan bila banyak yang tidak cocok',
      'Kolom Kesehatan di halaman MikroTik menampilkan CPU, RAM, suhu, dan versi RouterOS; NMS mengirim alert bila router tidak terjangkau > 5 menit, CPU ≥ 85% berturut-turut, atau suhu ≥ 70°C',
      'Server NMS tidak bisa ping IP PPPoE pelanggan? Tambahkan rute di kartu "Rute server NMS ke pelanggan" (halaman MikroTik, super admin) — pakai tombol Pasang pada saran rute, lalu uji dengan Tes ping. Helper rute dipasang sekali sebagai root: bash /opt/salfanet-nms/deploy/setup_routes.sh',
      'Sumber ping "Dari server NMS" mem-ping semua pelanggan paralel tiap siklus (status lambat/putus selalu segar) — pastikan server NMS bisa menjangkau IP PPPoE klien; bila tidak, pakai "Dari MikroTik"',
      'Untuk MikroTik buat user khusus NMS dengan group policy read,api,test saja (cukup untuk /ppp/active dan ping), dan pakai api-ssl (port 8729) agar login tidak lewat jaringan tanpa enkripsi',
    ],
  },
  {
    id: 'view-onu',
    category: 'ONU Management',
    page: '/dashboard/onus/:id',
    title: 'Panduan View ONU',
    description: 'Detail lengkap ONU termasuk config, traffic, dan actions',
    steps: [
      {
        title: 'ONU Info',
        content: 'Bagian atas menampilkan info ONU: OLT, interface (GPON/EPON), type, SN/MAC, RX power (OLT/ONU), status, online duration, name, description.\n\nKlik field untuk edit langsung (name, description, actual type, ONU type). Perubahan disimpan ke DB dan OLT secara otomatis.',
      },
      {
        title: 'Traffic Chart',
        content: 'Grafik traffic menampilkan download/upload bandwidth, di-polling setiap 3 detik.\n\nKlik **Refresh Live** untuk re-fetch data terbaru dari OLT. Refresh Live juga membaca model perangkat (Equipment ID) langsung dari ONU dan menyimpannya sebagai **Actual Type** — berguna untuk ONU yang Actual Type-nya kosong karena sedang offline saat sync. Hanya untuk ONU GPON yang sedang online.',
      },
      {
        title: 'WAN Services',
        content: 'Menampilkan 4 WAN service slots. Klik **Edit** pada service untuk konfigurasi VLAN, mode (**PPPoE NAT** / **Wan-IP** / **Bridge - ONU Webpage**), IP, PPPoE credentials.\n\nService 1 biasanya untuk internet, Service 2-4 untuk VLAN lain (IPTV, VoIP, dll).',
      },
      {
        title: 'Actions',
        content: '**Reboot**: restart ONU (ZTE: OMCI reboot, non-ZTE: shutdown/no-shutdown fallback). **Get Status**: fetch status lengkap dari OLT (interface info, optical, history, MAC table). **Show Config**: tampilkan running-config ONU. **Resync Config**: re-collect config dari OLT. **Clear Config**: hapus config ONU. **Nonaktifkan/Aktifkan ONU**: nonaktifkan/aktifkan port ONU tanpa deregister (perlu permission tersendiri). **Reset WiFi**: reset WiFi SSID config. **Reset Pabrik**: factory reset ONU. **Reset + Konfigurasi Ulang**: factory reset ONU tapi config di OLT tetap, lalu dikirim ulang otomatis saat ONU online. **Hapus**: deregister ONU dari OLT.\n\nAksi Resync Config, Reset WiFi, Ganti ONU, dan aksi yang merusak ada di tombol **Lainnya**. Setiap aksi meminta konfirmasi yang menjelaskan akibatnya.\n\n**Replace ONU (Swap SN/MAC)**: Ganti perangkat ONU rusak dengan SN/MAC baru tanpa konfigurasi ulang. Sistem akan: backup config lama → delete ONU lama → register ONU baru → re-apply config. Vendor harus sama (ZTE→ZTE, FiberHome→FiberHome).',
      },
      {
        title: 'Jalur FTTH (Trace Kabel ke Pelanggan)',
        content: 'Kartu **Jalur FTTH** menampilkan rute lengkap dari OLT sampai ke ONU ini: OLT → PON → OTB (core) → JC (splice, kalau ada) → ODC (core) → ODP (port) → pelanggan.\n\nBerguna saat ada komplain pelanggan — langsung kelihatan titik fisik mana saja yang dilewati tanpa perlu buka Tree view manual.\n\nKalau ada bagian rantai yang belum lengkap datanya (mis. ODP belum di-assign ke ODC/JC), muncul kotak merah menandai persis di titik mana data yang kurang.\n\nKalau semua titik di jalur ini sudah diisi **Panjang Kabel** (di FTTH Infrastructure), total redaman jalur (dB) otomatis ditampilkan di bawah kartu ini.',
      },
    ],
    tips: [
      'EPON ONUs memiliki keterbatasan CLI — Remote Access, VEIP, TR069, dan Ethernet section mungkin tidak tersedia',
      'WiFi config untuk EPON diambil dari DB (tidak dari OLT running-config)',
      'Save Config untuk menyimpan perubahan ke startup-config OLT',
      'Kalau ONU belum di-assign ke ODP manapun, kartu Jalur FTTH akan bilang begitu — assign lewat halaman FTTH Infrastructure',
    ],
  },
  {
    id: 'provision-wizard',
    category: 'ONU Management',
    page: '/dashboard/onus/provision',
    title: 'Panduan Provision ONU',
    description: 'Provision ONU dengan konfigurasi VLAN/WAN bebas (tanpa template tetap)',
    steps: [
      {
        title: 'Pilih OLT',
        content: 'Pilih OLT dari dropdown dan mode registrasi (**CLI** atau **SNMP**). Sistem akan scan seluruh ONU yang belum terdaftar (uncfg) di OLT tersebut — belum ada pemilihan PON port spesifik di step ini, scan langsung jalan untuk semua PON port OLT.',
      },
      {
        title: 'Pilih ONU',
        content: 'Pilih ONU dari daftar hasil scan. Untuk mode **Pre-config ONT** (`/dashboard/onus/pre-config`), step ini diganti input **Serial Number manual** — dipakai kalau mau skip proses scan OLT, bukan untuk provision ulang ONU yang sudah terdaftar.',
      },
      {
        title: 'VLAN & WAN (bebas, bukan template)',
        content: 'Berbeda dari Register Wizard, wizard ini **tidak punya konsep Template**. Anda menambahkan sendiri satu-per-satu entry VLAN/WAN yang dibutuhkan: mode (Bridge / DHCP / PPPoE / PPPoE-NAT), tag/untag/Q-in-Q, dan VLAN ID — bisa lebih dari satu service sesuai kebutuhan.',
      },
      {
        title: 'WiFi, TR069 & Review',
        content: 'Konfigurasi WiFi SSID: nama, auth type (Open/WPA/WPA2/Mixed), password, VLAN, plus TR069 profile kalau perlu remote management.\n\nReview semua config sebelum provision. Script CLI preview tersedia untuk verifikasi command yang akan dikirim ke OLT.\n\nDi step Review, tiap ONU punya dropdown **"— ODP (optional) —"** untuk langsung assign ONU tersebut ke port ODP pelanggan saat provisioning — tidak wajib diisi, bisa juga di-assign belakangan lewat menu Assign ODP di FTTH Infrastructure.',
      },
    ],
    tips: [
      'Pakai wizard ini kalau kebutuhan VLAN/WAN tidak cocok dengan template baku manapun — kalau cocok, Register Wizard (dengan Template) biasanya lebih cepat',
      'Pre-config ONT: masukkan Serial Number manual untuk skip scan OLT, bukan untuk provision ulang ONU yang sudah terdaftar',
      'Pastikan ONU sudah online (uncfg) sebelum provision',
      'Assign ODP port saat provisioning bersifat opsional — dropdown hanya menampilkan port yang masih available',
      'Registrasi yang gagal di tengah otomatis dibatalkan di OLT (no onu N) sehingga aman untuk diulang',
    ],
  },
  {
    id: 'register-wizard',
    category: 'ONU Management',
    page: '/dashboard/onus/register',
    title: 'Panduan Register Wizard',
    description: 'Register ONU baru ke OLT dengan template konfigurasi siap pakai',
    steps: [
      {
        title: 'Select OLT',
        content: 'Pilih OLT target dari dropdown dan mode registrasi (CLI/SNMP).\n\nSistem akan cek koneksi CLI ke OLT sebelum lanjut.',
      },
      {
        title: 'Scan ONUs',
        content: 'Sistem scan ONU uncfg di semua PON port OLT yang dipilih.\n\nPilih ONU yang ingin di-register dari daftar.',
      },
      {
        title: 'Configure — 7 Service Template',
        content: 'Pilih salah satu dari 7 template: **Bridge** (transparent bridge mode), **PPPoE** (PPPoE dial-up internet), **ZTE Single** (single SSID + VLAN), **ZTE Dual Band** (dual SSID, dual VLAN, TR069), **ZTE Multi-Service** (1-4 service termasuk IPTV, TR069), **Huawei Full** (multi VLAN, WAN DHCP), **Fiberhome VEIP** (TR069 + Internet + VoIP).\n\nDropdown **TR069 Profile** tersedia bukan cuma untuk Fiberhome VEIP — ZTE Single, ZTE Dual Band, dan ZTE Multi-Service juga punya opsi TR069 yang otomatis mengisi ACS URL/credentials/VLAN dari profile yang dipilih.',
      },
      {
        title: 'Review & Register',
        content: 'Review semua config. Script CLI preview menampilkan exact command yang akan dikirim.\n\nSetiap ONU di daftar punya dropdown **"— ODP (optional) —"** untuk langsung assign ke port ODP pelanggan saat registrasi — opsional, bisa di-assign belakangan juga.\n\nKlik **Register** untuk eksekusi. ONU akan di-register ke OLT dan config diterapkan.',
      },
      {
        title: 'Kalau Registrasi Gagal',
        content: 'Bila ONU sudah terdaftar di OLT tetapi salah satu perintah konfigurasi (tcont/gemport/service-port/WAN/WiFi) ditolak, NMS otomatis **membatalkan registrasi** di OLT (`no onu N`) — OLT dan database tetap bersih, jadi ONU bisa langsung di-register ulang. Pesan error menyebut perintah yang ditolak OLT; perbaiki penyebabnya (mis. profil T-CONT, VLAN, tipe ONU) lalu ulangi.\n\nKalau pesan berisi **"hapus manual"**, OLT tidak bisa dihubungi saat pembatalan — jalankan perintah yang tertera di pesan lewat Terminal OLT.',
      },
    ],
    tips: [
      'Assign ODP port saat registrasi bersifat opsional — dropdown hanya menampilkan port yang masih available',
      'Kalau kebutuhan VLAN/WAN tidak cocok dengan 7 template ini, pakai Provision Wizard yang konfigurasinya bebas',
      'ONU "ghost" sisa registrasi gagal sebelum fitur pembatalan otomatis: jalankan Sync OLT lalu hapus dari All ONUs, atau hapus lewat Terminal (interface gpon-olt_… → no onu N)',
    ],
  },
  {
    id: 'unconfigured-onus',
    category: 'ONU Management',
    page: '/dashboard/onus/unconfigured',
    title: 'Panduan Unconfigured ONUs',
    description: 'Scan dan lihat ONU yang terdeteksi tapi belum terdaftar di sistem',
    steps: [
      {
        title: 'Scan',
        content: 'Scan semua OLT sekaligus, atau pilih satu OLT tertentu. Ada toggle mode scan **CLI** atau **SNMP** — pilih sesuai OLT yang reachable lewat CLI atau tidak.',
      },
      {
        title: 'Hasil Scan',
        content: 'ONU yang ditemukan dikelompokkan per OLT, menampilkan serial number, model, tipe yang cocok (matched type), dan PON port-nya. Ada tombol copy untuk serial number.',
      },
      {
        title: 'Register / Pre-Register',
        content: 'Klik **Register** untuk lanjut ke Register Wizard dengan OLT dan ONU sudah terisi otomatis. Klik **Pre-Register** untuk lanjut ke mode Pre-config ONT (Provision Wizard) dengan serial number sudah terisi.',
      },
    ],
    tips: [
      'Gunakan halaman ini sebagai titik awal saat mau tahu ONU baru apa saja yang siap di-provision, tanpa perlu ingat OLT dan PON port-nya satu-satu',
    ],
  },
  {
    id: 'olt-settings',
    category: 'Infrastructure',
    page: '/dashboard/settings/olts',
    title: 'Panduan OLT Settings',
    description: 'Kelola OLT: tambah, edit, hapus, sync, backup, migrasi',
    steps: [
      {
        title: 'Tambah OLT',
        content: 'Klik **Add OLT** untuk menambah OLT baru. Isi: name, IP address, tipe OLT, SNMP community, CLI credentials (SSH/Telnet) dan port-nya bila bukan 22/23.\n\nTipe OLT: **ZTE** C320/C300/C300-M/C600/C650 (provisioning + monitoring penuh), serta **HiOSO, HSGQ, VSOL, C-Data, BDCOM** (monitoring & alert via SNMP). Untuk HSGQ, NMS otomatis memilih tabel SNMP yang cocok dengan firmware (dibandingkan dengan penghitung ONU online OLT) dan membaca redaman RX/TX; pilih tipe sesuai jumlah PON (mis. HSGQ E02 untuk 2 PON).\n\nTest koneksi SNMP dan CLI sebelum save.',
      },
      {
        title: 'Edit, Sync & Config',
        content: 'Klik **Edit** pada kartu OLT untuk ubah konfigurasi. Klik **Sync** untuk collect data ONU via SNMP/CLI (progress real-time). Klik **Config** untuk ke halaman OLT Configuration (uplinks, PON cards, VLANs, dll). Klik **Delete** untuk hapus OLT (ONU terkait juga akan dihapus).\n\nSync All di bagian atas halaman untuk sync semua OLT sekaligus.',
      },
      {
        title: 'Backup & Config Tools',
        content: '**Save Config**: tulis running-config ke startup-config OLT (permanen). **Export**: download file backup-config OLT. **Backup**: lihat riwayat backup config yang tersimpan.\n\n**Discover**: auto-discover PON slot yang terpasang di OLT.',
      },
      {
        title: 'Migrasi ONU',
        content: '**Migrate PON**: pindahkan ONU antar PON port dalam satu OLT yang sama.\n\n**Cross-OLT Migrate**: pindahkan ONU (beserta config-nya) ke OLT yang berbeda — berguna saat mengganti/mengganti unit OLT.',
      },
    ],
    tips: [
      'SNMP community default: public (read-only). Set write community untuk config via SNMP.',
      'CLI credentials (SSH/Telnet) diperlukan untuk ONU provisioning dan live detail',
      'Pastikan OLT reachable dari server NMS (cek firewall)',
      'Provisioning (register ONU) baru tersedia untuk ZTE — vendor lain saat ini monitoring & alert via SNMP',
      'Port Telnet/SSH custom dipakai juga oleh Terminal OLT',
    ],
  },
  {
    id: 'olt-configuration',
    category: 'Infrastructure',
    page: '/dashboard/settings/olts/:oltId/config',
    title: 'Panduan OLT Configuration',
    description: 'Konfigurasi OLT: uplinks, PON cards, VLAN, ONU types, WAN-IP, speed profile, system',
    steps: [
      {
        title: 'Ringkasan & Port Map',
        content: 'Di atas tab-tab konfigurasi, ada baris statistik (Uplink/GPON/EPON/Fan/Total/Online/LOS/DyingGasp/Offline) dan diagram rack (Port Map) yang menampilkan posisi fisik slot/port OLT.',
      },
      {
        title: 'Uplinks Tab',
        content: 'Lihat dan konfigurasi port uplink OLT: status, speed, VLAN, traffic stats, data optical module/SFP (suhu, voltage, TX/RX power, bias), error counter (CRC/dropped).\n\nKlik port untuk buka Port Config (speed, duplex, negotiation, flow control, admin enable/disable), edit VLAN membership/mode (access/trunk/hybrid), atau atur IP Network (assign IP ke VLAN interface).',
      },
      {
        title: 'PON Cards Tab',
        content: 'Lihat status PON cards: slot, type, status, temperature, ONU count.\n\nEnable/disable PON port, set description.',
      },
      {
        title: 'VLANs Tab',
        content: 'Kelola VLAN di OLT: tambah, rename, hapus VLAN (ID + Name saja — belum ada field description tersendiri untuk VLAN).\n\nVLAN digunakan untuk service-port ONU (internet, IPTV, VoIP).',
      },
      {
        title: 'ONU Types & WAN-IP Profiles Tab',
        content: '**ONU Types**: kelola profil tipe/kapabilitas ONU yang dikenali OLT.\n\n**WAN-IP Profiles**: kelola profil IP statis untuk WAN ONU.',
      },
      {
        title: 'Speed Profiles Tab',
        content: '**TCONT/Traffic profiles**: bandwidth limit untuk ONU GPON.\n\n**EPON SLA Profiles**: profil CIR/PIR upstream-downstream khusus untuk ONU EPON — bagian terpisah dari profile GPON di atas.',
      },
      {
        title: 'System Tab',
        content: 'Menampilkan Device info, Chassis info, Connection Status, Fan Status, dan Card Slots — bukan pengaturan hostname/timezone/NTP.\n\nDi sini juga ada pengelolaan **SNMP community** dan **CLI user** langsung di sisi OLT (tambah/hapus).',
      },
    ],
  },
  {
    id: 'traffic',
    category: 'Traffic',
    page: '/dashboard/traffic',
    title: 'Panduan Traffic Monitoring',
    description: 'Monitor bandwidth usage real-time dan historical',
    steps: [
      {
        title: 'Pilih OLT & Port Type',
        content: 'Pilih OLT dari dropdown, lalu pilih port type: **Uplink** (port uplink OLT) atau **PON** (port PON GPON).\n\nPilih periode: **Live** (grid utama refresh tiap 10 detik), atau historical **1H/6H/1D/3D/7D/30D** dari database. Ada juga search box untuk cari interface tertentu di grid port.',
      },
      {
        title: 'Traffic Chart',
        content: 'Port ditampilkan sebagai grid kartu yang bisa diklik (bukan dropdown) — klik satu kartu untuk buka detail traffic port tersebut. Grafik menampilkan download (inbound) dan upload (outbound) bandwidth dalam **Mbps/Gbps**.\n\nDi dalam modal detail per-port, ada mode Live tersendiri yang update tiap 5 detik. Historical: data dari traffic poller (interval 5 menit).',
      },
    ],
    tips: [
      'Traffic poller berjalan setiap 5 menit via cron — historical data tersimpan di DB',
      'Live traffic menggunakan SNMP get real-time ke OLT',
      'WebSocket aktif: chart auto-update tanpa manual refresh',
    ],
  },
  {
    id: 'ftth',
    category: 'Infrastructure',
    page: '/dashboard/ftth',
    title: 'Panduan FTTH Infrastructure',
    description: 'Kelola infrastruktur FTTH: OTB, JC, ODC, ODP, PON ports, dan peta',
    steps: [
      {
        title: 'Overview Tab',
        content: 'Menampilkan kartu ringkasan OTB/ODF, ODC, ODP, dan ODP-Port terpakai — bukan hitungan "total OLT" atau "total PON port" tersendiri. Di bawahnya ada breakdown **Per OLT** dan **Per PON Port**.\n\nKlik baris di breakdown untuk pindah ke tab Tree (belum otomatis memfilter ke OLT/PON port yang diklik, sekadar shortcut pindah tab).',
      },
      {
        title: 'Tree Tab',
        content: 'Tampilan pohon (hierarki) dari seluruh rantai fiber: OLT/PON → (opsional lewat JC) → OTB/ODF → (opsional lewat JC) → ODC → (opsional lewat JC) → ODP → (opsional lewat JC) → port pelanggan. Setiap segmen bisa punya JC di tengahnya, termasuk sebelum OTB (feeder trunk) dan sebelum pelanggan (kabel drop). ODP sendiri juga bisa berjenjang (ODP diberi makan dari port ODP lain, bukan langsung dari ODC) — lihat langkah "ODP Berjenjang" di bawah.\n\nKlik panah untuk expand/collapse tiap node. Ikon di setiap baris untuk tambah ODC, tambah JC, tambah ODP, edit, atau hapus — tergantung jenis node-nya. Node JC ditandai warna ungu dengan ikon sambungan. Baris OTB yang di-feed dari JC (bukan langsung dari PON) menampilkan anotasi "Fed by JC" menggantikan info OLT.',
      },
      {
        title: 'PON Ports Tab',
        content: 'Lihat semua PON port di semua OLT sebagai kartu: OLT, slot/port, ONU count, capacity, utilization. Kartu ini belum bisa diklik untuk buka detail ONU/ODP terkait — untuk itu, cek tab PON Cards di halaman OLT Configuration.\n\nSaat **Add PON Port**: pilih dulu **OLT**-nya (dari OLT yang sudah terdaftar) — muncul dropdown **PON Port (dari OLT nyata)** berisi port asli hasil sync OLT tersebut (bukan ketik manual), lengkap dengan jumlah ONU di tiap port. Pilih salah satu untuk isi otomatis PON Name/Frame/Slot/Port. Kalau OLT-nya belum terdaftar atau belum pernah sync, tetap bisa isi manual seperti biasa.',
      },
      {
        title: 'OTB/ODF, ODC, ODP Tabs',
        content: '**OTB/ODF**: Optical Terminal Box / Optical Distribution Frame — titik koneksi fiber dari OLT.\n\n**ODC**: Optical Distribution Cabinet — distribusi fiber ke area.\n\n**ODP**: Optical Distribution Point — distribusi fiber ke rumah pelanggan.\n\nKelola (tambah/edit/hapus) dan lihat port utilization. Warna tube/core (standar TIA-598) ditampilkan sampai level ODC secara langsung; di level ODP warna ini hanya muncul kalau ODP tersebut di-feed lewat JC (feed langsung dari ODC tidak menampilkan warna tube/core lagi karena sudah dianggap satu core utuh).\n\nSaat tambah/edit OTB, ODC, atau ODP, ada toggle **"Fed From"**: pilih apakah node ini disambung langsung (OTB dari PON, ODC dari OTB, ODP dari ODC), atau lewat titik sambungan **JC** (lihat langkah berikutnya).',
      },
      {
        title: 'ODP Berjenjang / Splitter Cascade (opsional)',
        content: 'Selain OTB/ODC/JC, sebuah ODP juga bisa punya "Fed From" = **ODP Lain (Cascade)** — dipakai kalau di lapangan ada ODP kedua yang splitter-nya disambung ke salah satu **port keluaran** ODP pertama (bukan ke core mentah, karena output ODP sudah berupa cahaya yang di-split).\n\nSaat pilih ODP Lain, isi dulu **ODP Parent**-nya, lalu pilih **port** mana dari ODP itu yang jadi sumber ODP baru ini. Satu port hanya bisa dipakai untuk salah satu: jadi feed ODP anak, atau dipasangi ONU pelanggan langsung — tidak bisa dua-duanya.\n\nDi Tree view, ODP yang punya anak cascade menampilkan panah expand/collapse dan ikon tambah ODP baru untuk cascade lebih lanjut (berjenjang beberapa level). Menghapus ODP parent tidak menghapus ODP anaknya — anaknya cuma "dilepas" (port parent-nya jadi kosong), sama seperti perilaku JC.',
      },
      {
        title: 'Budget Optik Splitter (ODC & ODP, opsional)',
        content: 'Selain **Splitter Model** (label bebas seperti "1:8"), ODC dan ODP juga punya field angka untuk hitungan power budget: **Ratio Splitter** (Even/Uneven — rata atau tidak rata antar output), **Tap Loss** dan **Through Loss** (dB). Semua opsional — kosongkan kalau belum punya data spec splitter-nya.',
      },
      {
        title: 'Panjang & Redaman Kabel (opsional)',
        content: 'Tiap node (OTB, ODC, ODP, port ODP, JC) punya field **Panjang Kabel Masuk (m)** dan **Redaman (dB/km)** — merepresentasikan kabel yang masuk ke node itu dari parent-nya. Default redaman 0.35 dB/km (standar fiber single-mode).\n\nKalau semua node di satu jalur pelanggan sudah diisi panjangnya, total redaman jalur otomatis dihitung dan ditampilkan di kartu **Jalur FTTH** pada halaman View ONU pelanggan tersebut. Kalau ada satu saja yang kosong, total tidak ditampilkan (bukan menampilkan angka yang salah).',
      },
      {
        title: 'Status Core & Riwayat (OTB, ODC, JC)',
        content: 'Saat edit OTB, ODC, atau JC yang sudah tersimpan, muncul panel **Status Core** — grid nomor core 1 sampai Total Cores, otomatis berwarna sesuai status (tersedia/dipakai) begitu ada node lain yang di-set untuk memakai core tersebut. Klik satu core untuk lihat riwayat perubahan status (siapa, kapan, dari status apa ke status apa).\n\nIni murni panel status — bukan tempat mengubah assignment. Assignment core tetap diatur lewat "Fed From" di form ODC/ODP/JC seperti biasa; panel ini cuma menampilkan apa yang tercatat dari situ.',
      },
      {
        title: 'JC (Joint Closure / Titik Sambungan) Tab',
        content: 'JC adalah titik sambungan (closure) di sepanjang jalur fiber — dipakai kalau kabel di segmen manapun (OLT/PON→OTB, OTB→ODC, ODC→ODP, atau ODP→pelanggan) melewati titik splice di lapangan, bukan sambungan langsung.\n\nJC bisa diletakkan di mana saja: PON→JC→OTB, OTB→JC→ODC, ODC→JC→ODP, ODP→JC→pelanggan (kabel drop), bahkan JC berantai (JC→JC). Setiap JC punya "Fed From (parent)" sendiri (PON Port, OTB, ODC, ODP Port, atau JC lain) — untuk "ODP Port (Drop Cable)", parent dipilih 2 langkah: ODP dulu, baru port pelanggannya.\n\n**Fibers per Tube** (opsional): isi kalau closure ini terdiri dari lebih dari 1 tube (mis. 2 tube × 12 core) — dipakai untuk menghitung warna tube/core TIA-598 pada splice.\n\n**Splices**: setelah JC tersimpan, buka **Edit / Manage Splices** untuk mencatat sambungan core — pilih Tube + posisi core di sisi masuk (dari parent) dan sisi keluar (ke downstream), warna tube/core langsung ditampilkan di kedua sisi. Core keluar inilah yang muncul sebagai pilihan saat mengatur "Fed From" = JC di OTB/ODC/ODP/port pelanggan.',
      },
      {
        title: 'Draw Fiber Path & Auto Route',
        content: 'Di tab **Map**, tombol **Draw Fiber Path** untuk menggambar jalur kabel manual di peta (klik titik demi titik, lalu Save Path) — bisa untuk jalur apa saja termasuk yang melewati JC.\n\nTombol **Auto Route (OSRM)** untuk membuat jalur otomatis mengikuti jalan antara dua titik: klik titik awal lalu titik akhir pada marker di peta.',
      },
      {
        title: 'FTTH Map',
        content: 'Peta interaktif (OpenStreetMap) menampilkan lokasi OLT, JC, ODC, ODP pada peta dengan warna berbeda per jenis (lihat legenda di atas peta).\n\nKlik marker untuk detail dan highlight jalur koneksinya. Garis menampilkan koneksi fiber (OLT → [JC] → ODC → [JC] → ODP → ONU).',
      },
      {
        title: 'Dampak Downstream (Trace Kabel Putus)',
        content: 'Di Tree view, tiap baris OTB/JC/ODC/ODP punya ikon **orang (Users)** — klik untuk lihat berapa pelanggan yang terdampak kalau titik itu putus/bermasalah, lengkap dengan daftar nama dan status online/offline mereka.\n\nBerguna untuk prioritas perbaikan: kalau kabel utama (OTB atau JC awal) putus, langsung kelihatan berapa banyak pelanggan yang kena dibanding kalau cuma satu ODC/ODP yang bermasalah.\n\nUntuk trace jalur satu pelanggan spesifik (bukan sebaliknya), buka halaman **View ONU** pelanggan tersebut — ada kartu **Jalur FTTH** yang menampilkan rute lengkap dari OLT sampai ke pelanggan itu.',
      },
      {
        title: 'Export & Import',
        content: 'Di kanan atas halaman: tombol **Tambah …** (sesuai tab yang dibuka), **Refresh**, dan menu **⋯** berisi **Ekspor CSV** / **Impor CSV** untuk backup atau migrasi data infrastruktur FTTH secara massal. Tab daftar (PON, OTB/ODF, JC, ODC, ODP) punya kotak pencarian nama/induk/lokasi. Di Ringkasan, chip status ONU dan kartu OTB/ODC/ODP bisa diklik untuk membuka daftarnya.',
      },
    ],
    tips: [
      'Topologi FTTH yang lengkap (ONU ↔ port ODP ↔ ODC/JC ↔ OTB) dipakai untuk korelasi gangguan massal dan wilayah teknisi — lihat panduan Gangguan & Teknisi',
      'Peta: lingkaran merah/kuning berdenyut = insiden gangguan aktif di titik itu; link dari WA (?tab=odc&odc=ID) langsung membuka daftar pelanggan terdampak',
      'JC bersifat opsional — kalau jalur fiber memang langsung tanpa titik sambungan, tidak perlu dibuat JC sama sekali, cukup OTB → ODC → ODP seperti biasa',
      'JC di segmen OLT→OTB dan ODP→pelanggan jarang dipakai (biasanya OLT-OTB satu lokasi, drop cable langsung) — tapi kalau memang ada sambungan fisik di situ, sekarang bisa dicatat juga, bukan cuma di OTB→ODC / ODC→ODP',
      'Menghapus JC tidak menghapus OTB/ODC/ODP/port pelanggan/JC lain yang tersambung ke situ — mereka cuma "dilepas" (feed source-nya jadi kosong), supaya data infrastruktur riil tidak ikut hilang',
      'Nomor core "in" pada splice pakai penomoran tube milik parent (OTB/ODC/JC sumbernya), nomor core "out" pakai penomoran tube milik JC itu sendiri',
      'Dampak downstream dan Jalur FTTH sama-sama jalan lewat berapa pun hop JC di tengahnya, tidak terbatas satu tingkat saja',
    ],
  },
  {
    id: 'customization',
    category: 'System',
    page: '/dashboard/customization',
    title: 'Panduan Customization',
    description: 'Kustomisasi tampilan: kolom, filter, RX colors, timezone',
    steps: [
      {
        title: 'Desktop & Mobile',
        content: 'Tab **Desktop**: atur visibilitas dan urutan kolom di tabel All ONUs untuk tampilan desktop (drag-and-drop untuk reorder, toggle checkbox untuk show/hide).\n\nTab **Mobile**: atur kolom yang tampil di tampilan mobile (layar kecil) — tidak ada batas jumlah kolom yang dipaksakan sistem, tapi disarankan dipilih secukupnya saja untuk tampilan optimal.',
      },
      {
        title: 'Signal Filter',
        content: 'Set threshold RX power untuk kategori **Good** dan **Critical**.\n\nONU dengan RX power di atas threshold Good = hijau. Di antara Good dan Critical = warning. Di bawah Critical = danger.',
      },
      {
        title: 'RX Colors',
        content: 'Konfigurasi color range untuk RX power display.\n\nSet range (min-max dBm), label, dan warna untuk setiap range. Preview tersedia untuk verifikasi.',
      },
      {
        title: 'Timezone',
        content: 'Pilih timezone sistem yang digunakan untuk **auto-backup scheduling**, **UI display**, dan **logging**.\n\nDatabase tetap simpan timestamp dalam UTC, hanya display yang dikonversi ke timezone yang dipilih.\n\n**Penting**: Setting "At time" di OLT auto-backup config menggunakan timezone ini. Misal "02:00" dengan timezone Asia/Jakarta = backup jam 02:00 WIB.',
      },
    ],
  },
  {
    id: 'templates',
    category: 'Templates',
    page: '/dashboard/templates',
    title: 'Panduan Templates',
    description: 'Kelola template konfigurasi ONU',
    steps: [
      {
        title: 'Template List',
        content: 'Lihat semua template konfigurasi ONU — 7 template bawaan (built-in) ditambah template kustom yang tersimpan di database.\n\nTemplate **bawaan** (Bridge, PPPoE, ZTE Single, ZTE Dual Band, ZTE Multi-Service, Huawei Full, Fiberhome VEIP) bersifat read-only — klik untuk lihat detail konfigurasinya saja, tidak bisa diedit dari sini.\n\nTemplate **kustom** (dibuat sendiri lewat **Add Template**, tersimpan di database) punya ikon pensil untuk Edit.',
      },
      {
        title: 'Template Types',
        content: '**Bridge**: transparent bridge mode.\n\n**PPPoE**: PPPoE dial-up internet.\n\n**ZTE Single**: single SSID + VLAN.\n\n**ZTE Dual Band**: dual SSID (2.4GHz + 5GHz), dual VLAN, TR069.\n\n**ZTE Multi-Service**: 1-4 service sekaligus, termasuk IPTV, TR069.\n\n**Huawei Full**: multi VLAN, WAN DHCP, untuk Huawei ONU.\n\n**Fiberhome VEIP**: TR069 + Internet + VoIP, untuk Fiberhome ONU.',
      },
    ],
    tips: [
      'Template digunakan oleh Register Wizard (dan bisa jadi acuan konfigurasi manual di Provision Wizard)',
      'Perubahan template kustom tidak mempengaruhi ONU yang sudah ter-provision',
      'TR069 Profile dikelola terpisah di TR069 Profile page',
    ],
  },
  {
    id: 'tr069',
    category: 'Templates',
    page: '/dashboard/templates/tr069-profile',
    title: 'Panduan TR069 Profile',
    description: 'Kelola TR069/ACS profile untuk remote management ONU',
    steps: [
      {
        title: 'Native ACS vs GenieACS',
        content: 'ACS URL di profile biasanya mengarah ke **Native ACS** bawaan NMS (`http://<IP server>:<port CWMP>/`). **GenieACS eksternal bersifat opsional**: bagian GenieACS (panel TR-069 di Detail ONU dan pengaturannya) hanya tampil penuh bila `genieacs_nbi_url` diisi, dan terlipat bila tidak dipakai.',
      },
      {
        title: 'Profile List',
        content: 'Lihat semua TR069 profile. Setiap profile berisi: ACS URL, username, password, VLAN, dan mode VLAN (Tag/Untag).\n\nKlik **Add Profile** untuk buat profile baru (perlu permission `manage_tr069`).',
      },
      {
        title: 'Default OLT (auto-apply)',
        content: 'Profile bisa ditandai sebagai **Default OLT** — kalau diisi, profile ini otomatis dipakai setiap kali registrasi ONT baru di OLT tersebut, tanpa perlu pilih manual satu-satu.',
      },
      {
        title: 'Usage',
        content: 'TR069 profile dipakai oleh 4 template: ZTE Single, ZTE Dual Band, ZTE Multi-Service, dan Fiberhome VEIP — dipilih dari dropdown saat konfigurasi ONU di Register/Provision Wizard.',
      },
      {
        title: 'Pemantauan GenieACS (eksternal, opsional)',
        content: 'Kartu **Pemantauan GenieACS** di halaman ini menampilkan:\n**Modem tidak lapor** — ONU online tetapi modemnya tidak inform ke GenieACS lebih dari 24 jam. Perintah TR-069 tidak akan sampai ke modem ini; cek VLAN/IP manajemen dan setelan ACS di modem.\n**Fault GenieACS** — perintah/preset yang gagal. Selama fault ada, perintah berikutnya di jalur yang sama ditahan; klik **Hapus & coba lagi** setelah penyebabnya dibereskan.\n\nPemetaan ONU ↔ modem disinkronkan otomatis tiap 30 menit (tombol Sync tetap bisa dipakai kapan saja).'
      },
      {
        title: 'Operasi massal modem',
        content: 'Kartu **Operasi massal modem** mengirim satu perintah ke banyak modem: refresh, reboot, set periodic inform, upgrade firmware, atau set parameter.\n\n1. Pilih target: OLT, model ONU, dan/atau titik FTTH (semua pelanggan di bawahnya).\n2. Klik **Pratinjau target** — periksa daftar; modem bertanda *tidak lapor* akan menerima perintah saat lapor berikutnya.\n3. Klik **Jalankan ke N modem** lalu konfirmasi.\n\nPerintah dikirim bertahap (maks 500 modem), progres dan hasil per modem tampil di **Riwayat operasi massal**, dan bisa dibatalkan. Untuk reboot/firmware, sebaiknya di luar jam sibuk dan coba dulu pada satu ODP.'
      },
      {
        title: 'Perintah ke modem',
        content: 'Di Detail ONU → panel TR-069, perintah (refresh, reboot, ganti SSID, dll.) dikirim lewat **Native ACS** (atau GenieACS bila Anda mengisi NBI URL-nya). Pengelolaan lengkap modem ada di halaman **ACS** (lihat Panduan Native ACS). Bila modem langsung merespons, muncul **dikirim**. Bila modem tidak menjawab *connection request* (mis. di balik NAT), muncul **antre** — perintah tetap dijalankan otomatis saat modem lapor (inform) berikutnya, tidak perlu diulang.\n\nModem TR-181 (parameter Device.*) didukung untuk melihat info, ganti SSID/password, PPPoE, dan refresh; tambah/hapus SSID dan WAN untuk TR-181 diatur langsung dari GenieACS.'
      },
    ],
  },
  {
    id: 'user-management',
    category: 'System',
    page: '/dashboard/users',
    title: 'Panduan User Management',
    description: 'Kelola user dan role dengan permission granular',
    steps: [
      {
        title: 'User List',
        content: 'Lihat semua user beserta role-nya, status, dan last login.\n\nKlik **Add User** untuk tambah user baru. Klik user untuk edit atau ganti role-nya.',
      },
      {
        title: 'Roles — permission granular, bukan tier tetap',
        content: 'Buka tab **Roles** untuk kelola role. Role di sistem ini **bukan** tiga tingkat tetap "Admin/Technician/Viewer" — tiap role adalah kumpulan permission granular yang bisa dikustomisasi sendiri (17 permission tersedia: akses semua OLT, tambah/konfigurasi/hapus/reboot/reset/clear-config/disable ONU, edit name/description ONU, settings OLT, kelola template, kelola user, kelola TR069, customization, view dashboard, view ONU, terima alert).\n\nRole bawaan sistem: **Full Access** (semua permission), **Viewer** (view-only), **Limited**, dan **Technician** (akses lapangan). Admin bisa membuat role kustom baru dengan kombinasi permission apapun lewat tab Roles.',
      },
    ],
    tips: [
      'Technician bisa di-assign ke ONU spesifik via kolom Technician di All ONUs',
      'Isi nomor WhatsApp teknisi — tanpa nomor, teknisi tidak menerima alert/insiden/eskalasi lewat WA',
      'Wilayah teknisi (OLT/OTB/JC/ODC/ODP) diatur di Pengaturan Alert → Aturan → Wilayah teknisi',
      'Berhati-hati memberi permission "Kelola User" ke role kustom — user dengan permission ini bisa mengubah role atau menghapus akun manapun termasuk akun super admin, sistem saat ini tidak mengecualikan akun super admin dari itu',
    ],
  },
  {
    id: 'my-profile',
    category: 'System',
    page: '/dashboard/profile',
    title: 'Panduan My Profile',
    description: 'Ubah profil, password, dan (khusus super admin) branding sistem',
    steps: [
      {
        title: 'Profil & Password',
        content: 'Ubah nama lengkap, atau ganti password — wajib mengisi **password lama**, password baru minimal 8 karakter dan bukan password umum/bawaan.\n\nLogin memakai password bawaan installer memunculkan jendela **wajib ganti password** yang tidak bisa ditutup; semua fitur terkunci sampai password diganti.',
      },
      {
        title: 'Notifikasi Push di Perangkat Ini',
        content: 'Kartu **Web Push** di halaman ini bisa dipakai semua role: klik **Aktifkan Web Push** untuk menerima alert gangguan sebagai notifikasi HP/desktop walau aplikasi ditutup, lalu **Kirim Test** untuk mencoba. Lihat panduan Notifikasi Push untuk detailnya.',
      },
      {
        title: 'Wilayah & notifikasi saya',
        content: 'Untuk akun yang menerima alert (role Technician), kartu **Wilayah & notifikasi saya** menampilkan nomor WA tujuan alert dan wilayah tanggung jawab (utama/cadangan). Nomor WA dan wilayah diatur oleh admin.',
      },
      {
        title: 'Branding (Super Admin)',
        content: 'Khusus akun super admin: bisa ubah **Sidebar/Brand Name** dan upload logo perusahaan (PNG/JPG/WEBP/GIF, maksimal 2MB) — dipakai di halaman login, sidebar, dan topbar.',
      },
      {
        title: 'Permission (Read-only)',
        content: 'Halaman ini juga menampilkan daftar permission yang dimiliki akun Anda saat ini — read-only, untuk referensi kalau ada fitur yang tidak muncul/tidak bisa diakses.',
      },
    ],
    tips: [
      'Halaman ini hanya bisa diakses lewat menu avatar user di topbar — belum ada link-nya di sidebar',
    ],
  },
  {
    id: 'alert-settings',
    category: 'System',
    page: '/dashboard/settings/alerts',
    title: 'Panduan Alert Settings',
    description: 'Konfigurasi notifikasi alert ONU dan OLT',
    steps: [
      {
        title: 'Alert Rules',
        content: 'Set threshold untuk alert: ONU offline, LOS, dyinggasp, RX power rendah/berubah, ONU unconfigured. OLT offline, CPU/memory/temperature tinggi.\n\nEnable/disable alert per kategori, dan pilih channel notifikasi per rule.',
      },
      {
        title: 'Notification Channels — 4 tab',
        content: 'Ada 4 channel notifikasi, masing-masing tab sendiri: **In-App** (bell icon di topbar), **Telegram Bot**, **WhatsApp** (gateway pihak ketiga), dan **WA Native** (gateway WhatsApp self-hosted, khusus super admin).\n\nCooldown/dedup antar notifikasi sudah diatur otomatis oleh sistem (tidak ada input manual untuk itu di halaman ini) — bervariasi 1-6 jam tergantung jenis alert.',
      },
      {
        title: 'Debounce & Auto-Resolve',
        content: '**Debounce**: alert ONU offline/dyinggasp/los baru fire setelah kondisi tersebut bertahan kurang lebih 120 detik sejak pertama kali terdeteksi (berapa kali "cek" yang dilewati tergantung interval cron yang dikonfigurasi di tab Cron Job). Mencegah false alert dari status flap sesaat.\n\n**Auto-Resolve**: ONU kembali online → alert lama otomatis di-resolve. OLT health normal → alert auto-resolved.',
      },
      {
        title: 'Gangguan massal, wilayah, eskalasi, maintenance',
        content: 'Di tab **Aturan** ada empat kartu tambahan: **Korelasi gangguan massal**, **Wilayah teknisi**, **Eskalasi insiden**, dan **Mode maintenance**. Lihat panduan **Admin: Korelasi, Wilayah, Eskalasi, Maintenance** untuk penjelasan lengkap.',
      },
      {
        title: 'Cron Job (Super Admin)',
        content: 'Tab khusus super admin untuk atur interval pengecekan alert (10-3600 detik, ada shortcut 30/60/120/300/600s), timezone sistem, dan tombol **Re-check Now** untuk trigger pengecekan manual di luar jadwal.',
      },
    ],
    tips: [
      'Read notifications > 7 hari auto-delete saat alert check cycle',
      'Bell badge count hanya include active (non-resolved) unread notifications',
      'Tab WA Native dan Cron Job hanya terlihat untuk akun super admin',
      'Notifikasi push HP: nyalakan toggle Web Push di tiap alert rule (default mati), lalu tiap user mengaktifkan push di perangkatnya',
    ],
  },
  {
    id: 'alert-history',
    category: 'System',
    page: '/dashboard/alerts/history',
    title: 'Panduan Alert History',
    description: 'Riwayat alert yang telah terjadi',
    steps: [
      {
        title: 'Alert Log',
        content: 'Lihat riwayat alert dengan kolom: Tipe, OLT, ONU, Value, dan Waktu. Tipe **GANGGUAN ODP** dan **GANGGUAN ODC/JC/OTB** mencatat gangguan massal hasil korelasi (nilai = jumlah ONU mati); penanganannya ada di menu Insiden Gangguan.\n\nFilter tersedia berdasarkan **tipe alert** saja (tombol pilihan tipe + "Semua") — belum ada filter date range, severity, atau OLT terpisah di halaman ini.',
      },
    ],
  },
  {
    id: 'action-logs',
    category: 'Activity',
    page: '/dashboard/logs',
    title: 'Panduan Activity Log',
    description: 'Riwayat aksi user di sistem',
    steps: [
      {
        title: 'Log Entries',
        content: 'Lihat semua aksi user: login, logout, ONU provision, config change, delete, sync, dll.\n\nMenampilkan: timestamp, user, category, action, target, detail, dan IP address.\n\nFilter tersedia lewat search box (bebas ketik, cari di action/target/detail) dan dropdown **category** (auth/olt/onu/user/role/general) — belum ada filter per user atau date range di UI.',
      },
    ],
  },
  {
    id: 'olt-logs',
    category: 'Activity',
    page: '/dashboard/olt-logs',
    title: 'Panduan OLT Logs',
    description: 'Riwayat status, alarm, dan command log dari OLT',
    steps: [
      {
        title: '5 Tab Log',
        content: '**ONU Status History**: setiap perubahan status ONU (online/offline/dll) lengkap dengan RX power, alasan, dan sumber datanya — bisa difilter by status.\n\n**Alarm Log**, **Command Log**, **SNMP Log**, **NMS Sync Log**: masing-masing punya tab sendiri untuk troubleshooting di levelnya masing-masing.',
      },
      {
        title: 'Pilih OLT & Jumlah Baris',
        content: 'Tiap tab punya selector OLT dan selector jumlah baris yang ditampilkan (100/200/500/1000), plus tombol refresh manual.',
      },
    ],
    tips: [
      'Gunakan Command Log kalau perlu lihat persis command CLI apa yang dikirim sistem ke OLT — berguna saat troubleshooting provisioning yang gagal',
    ],
  },
  {
    id: 'acs-native',
    category: 'ACS',
    page: '/dashboard/acs',
    title: 'Panduan Native ACS',
    description: 'Server TR-069 bawaan NMS: kelola modem, tag, provisioning, preset, dan workflow',
    steps: [
      {
        title: 'Apa itu Native ACS',
        content: 'Native ACS adalah server TR-069/CWMP bawaan NMS (ditulis dengan Rust). Modem melapor (**Inform**) ke ACS ini, lalu NMS bisa membaca parameter, mengubah setelan, dan reboot. **GenieACS eksternal tidak wajib** — semua fitur di panduan ini jalan tanpanya.\n\nURL ACS yang diisi di modem: `http://<IP server NMS>:<port CWMP>/` (port lihat tab **Pengaturan**). Interval Inform paling pas **300 detik**.',
      },
      {
        title: 'Tab Ringkasan',
        content: 'Menampilkan status layanan (berjalan/berhenti, versi, database), jumlah perangkat, Inform 1 jam terakhir, modem **diam** (tanpa Inform > 24 jam), perangkat belum/sudah tertaut ke ONU, tugas gagal 24 jam, dan sebaran per profil/model.\n\nKlik kartu **Modem diam** untuk langsung membuka daftar modem yang lama tidak lapor.',
      },
      {
        title: 'Tab Perangkat',
        content: 'Daftar semua modem: serial, MAC, model, IP, status, Inform terakhir, dan ONU yang tertaut. Cari lewat serial/MAC/model/IP/nama ONU, atau filter: tertaut, belum tertaut, tautan basi, tautan manual, online, offline, diam.\n\nPemetaan **ONU ↔ modem** dibuat otomatis (rekonsiliasi). Hanya kecocokan pasti/tinggi yang ditautkan otomatis; tautan manual tidak pernah ditimpa. Klik **Rekonsiliasi sekarang** di tab Pengaturan bila perlu.',
      },
      {
        title: 'Tag & Aturan Tag',
        content: 'Tag adalah label bebas pada modem (maks 20 per modem) untuk pengelompokan, mis. `zte`, `lantai-2`, `uji-coba`. Tambah satu per satu di detail modem, atau **Tag massal** untuk semua modem di halaman yang tampil.\n\nTombol **Aturan tag** membuat tag otomatis: pilih kolom (vendor, OUI, product class, model), cara cocok (sama dengan/mengandung), nilai, dan tag-nya. Aturan hanya **menambah** tag, dicek ±5 menit, atau langsung lewat **Simpan & terapkan**.',
      },
      {
        title: 'Detail Modem',
        content: 'Klik modem untuk melihat hardware, jumlah Inform, parameter (RX/TX optik, PPPoE, WiFi, host), dan **Label** (nama bebas). Dari sini bisa: **Ambil parameter** (refresh), reboot, ganti SSID/password, dan membuka ONU terkait. Versi firmware modem ditampilkan, tetapi upgrade firmware tidak tersedia di NMS.\n\nSerial dan MAC modem ditampilkan dan dipakai untuk pemetaan. Parameter yang ditandai **rahasia** tidak pernah disimpan; password Connection Request hanya disimpan sementara di memori.',
      },
      {
        title: 'Tab Tugas & Fault',
        content: '**Tugas** = antrean perintah ke modem (refresh, set parameter, reboot). Perintah dikirim saat modem lapor atau lewat Connection Request. Tugas yang gagal diulang bertahap (jeda 1 menit, 2, 4, … maks 1 jam).\n\n**Fault** berisi tugas gagal/tak pasti. Setelah penyebabnya dibereskan, klik **Tandai ditangani** (atau **Tandai semua ditangani**).',
      },
      {
        title: 'Tab Profil',
        content: 'Profil bawaan layanan ACS per vendor/model. Status profil baru naik setelah diuji di modem fisik, jadi cek dulu di satu modem sebelum dipakai massal.',
      },
      {
        title: 'Tab Provisioning',
        content: 'Aturan yang **menulis parameter** ke modem lewat SetParameterValues (ACS URL, Connection Request, NTP, admin web, dll.). Aturan bawaan sudah terpasang tetapi **nonaktif** dan **simulasi (dry-run)**.\n\n1. Centang **Aktif** (masih simulasi, tidak menulis).\n2. Klik **Pratinjau** — lihat modem mana yang akan berubah/sudah sesuai/diblokir/gagal.\n3. Bila benar, ubah **Mode** ke **Terapkan** lalu ketik kata konfirmasi `AKTIFKAN PROVISIONING`.\n\nButuh izin `configure_onu`. Mulailah dari satu aturan dan satu model modem.',
      },
      {
        title: 'Tab Preset',
        content: 'Preset bereaksi pada **event Inform** (BOOTSTRAP, BOOT, PERIODIC, CONNECTION REQUEST, dll.) dengan filter vendor/produk/tag. Aksinya: tambah/hapus tag, ambil parameter (hanya baca), jalankan aturan Provisioning, atau jalankan workflow. Preset tidak menulis parameter modem sendiri.\n\nSama seperti provisioning: **Aktifkan** (dry-run, hanya menghitung "Cocok") → **Cek filter** → **Jalankan sungguhan** dengan konfirmasi `AKTIFKAN PRESET`. Preset hanya memproses event setelah aktif (tanpa memutar ulang riwayat). Tombol **Pasang bawaan** memasang ulang preset standar.',
      },
      {
        title: 'Workflow per modem',
        content: 'Di detail modem ada kartu **Workflow** untuk rangkaian langkah yang dijalankan bertahap dan diverifikasi (satu perintah, tunggu, baca ulang): **Nokia PPPoE** (buat WAN PPPoE: VLAN, username, password), **FiberHome ACL**, dan **ZTE HTTP WAN**.\n\nHanya jalan atas klik operator + konfirmasi `JALANKAN WORKFLOW` (izin `configure_onu`), maks 24 langkah/30 menit, satu workflow per modem. Password PPPoE dienkripsi dan tidak pernah ditampilkan. Uji dulu pada satu modem.',
      },
      {
        title: 'Tab Pengaturan',
        content: 'Layanan: aktif/nonaktif, port CWMP, user/password CWMP, kredensial Connection Request, mulai ulang, dan log layanan. **Pendaftaran perangkat**: *Terbuka* (semua modem lolos autentikasi diterima) atau *Hanya yang disetujui* (modem baru menunggu persetujuan Anda). **Interval rekonsiliasi** pemetaan ONU dan **ambil parameter otomatis** tiap N jam juga diatur di sini.',
      },
      {
        title: 'Integrasi API (setara NBI)',
        content: 'Sistem eksternal (billing, dashboard, skrip) bisa memakai REST API `/api/v1/acs/*` dengan token Bearer: baca modem, tugas, dan tag (`acs:read`), serta kirim **refresh**, **reboot**, **ubah parameter** yang diizinkan, dan ubah tag (`acs:write`). Buat token di menu **Kustomisasi**. Contoh perintah dan alamat dasar ada di kartu *Integrasi API* pada tab **Pengaturan**; dokumentasi lengkap di `docs/acs/NBI_API.md`. Factory reset dan hapus objek tidak tersedia lewat API.',
      },
      {
        title: 'Dipakai Salfanet Radius (mode GenieACS)',
        content: 'Salfanet Radius bisa memakai Native ACS ini sebagai pengganti GenieACS. Di NMS: **ACS Native → Pengaturan → kartu Akses NBI** → tekan **Aktifkan NBI**, lalu salin URL, username (`radius`), dan password (hanya tampil sekali; bila hilang, *Buat ulang password*). Tidak ada port terpisah — alamat NBI memakai web NMS. Di Radius: **Pengaturan → GenieACS** → pilih penyedia *Native ACS (NMS)*, tempel ketiganya, lalu tekan **Tes koneksi**. Untuk kebutuhan khusus (mis. izin factory reset `acs:reset`) buat token manual di **Kustomisasi**. Preset, Provision, dan Virtual Parameter tidak dipakai di mode ini — atur lewat tab Provisioning/Preset di NMS. Detail endpoint ada di `docs/acs/NBI_API.md`.',
      },
    ],
    tips: [
      'Setelah semua modem terdaftar, ubah pendaftaran ke *Hanya yang disetujui* (`ACS_ENROLMENT=known_only`) agar modem asing tidak ikut mendaftar',
      'CWMP berjalan lewat HTTP + Basic auth tanpa TLS — batasi port CWMP hanya untuk jaringan manajemen modem',
      'Provisioning, Preset, dan Workflow selalu mulai dari simulasi; uji di satu modem sebelum diterapkan luas',
      'Perubahan lewat Update Sistem (biner ACS terbaru diunduh dan bawaan seed terpasang otomatis) — tidak ada langkah manual di VPS',
    ],
  },
  {
    id: 'snmp-devices',
    category: 'Monitoring',
    page: '/dashboard/devices',
    title: 'Panduan Monitoring SNMP',
    description: 'Pantau router, switch, server, dan perangkat lain lewat SNMP',
    steps: [
      {
        title: 'Tambah Perangkat',
        content: 'Klik **Tambah perangkat**: nama, IP/hostname, port, versi SNMP (v1/v2c/v3), community atau user SNMPv3 (auth + enkripsi), lokasi, catatan. Gunakan **Tes koneksi** sebelum menyimpan. Setelah disimpan, NMS menjalankan **discovery** untuk membaca model, port, dan sensor.\n\nMikroTik: aktifkan dengan `/snmp set enabled=yes` lalu buat community di `/snmp community`.',
      },
      {
        title: 'Status & Ringkasan',
        content: 'Kartu ringkasan: **Naik**, **Turun**, **SNMP diam** (perangkat bisa di-ping tetapi SNMP tidak menjawab), dan **Belum dicek**. Cari berdasarkan nama/IP/model/lokasi. **Discovery ulang** dipakai bila port atau model berubah.',
      },
      {
        title: 'Detail Perangkat',
        content: 'Tab **Ringkasan**, **Port** (status, trafik, error), **Log kejadian**, dan **Grafik** (CPU, memori, trafik, suhu). Port yang mati dan uptime tampil di kartu.',
      },
      {
        title: 'Tools Tambahan',
        content: '**Cari MAC** menelusuri MAC di tabel switch/router, **Topologi** menggambar hubungan antar perangkat, **Laporan** merangkum kondisi, dan **Keamanan MikroTik** memeriksa setelan rawan. **Maintenance** dan **perangkat induk** mencegah alarm berantai saat perangkat induk mati/diperbaiki.',
      },
    ],
    tips: [
      'Gunakan community/kredensial baca-saja untuk SNMP',
      'Alarm perangkat masuk ke riwayat alert dan notifikasi sesuai Pengaturan Alert',
    ],
  },
  {
    id: 'down-detector',
    category: 'Monitoring',
    page: '/dashboard/down-detector',
    title: 'Panduan Down Detector & DNS',
    description: 'Pantau situs populer dan DNS secara realtime dari server NMS dan dari MikroTik',
    steps: [
      {
        title: 'Down Detector',
        content: 'Mengecek situs populer (media sosial, video, pesan, game, cloud, pencarian) dari dua sumber: **server NMS** (HTTPS) dan **MikroTik** (ping nama domain). Ringkasan: Dipantau, Normal, Lambat, Down, Masalah ISP.\n\nVonis membantu menentukan lokasi masalah: **Down** = gagal dari semua sumber (layanannya yang bermasalah), **Masalah di jaringan ISP** = normal dari NMS tetapi gagal dari MikroTik (cek upstream/peering/DNS router), **Hanya gagal dari NMS** = cek internet server NMS.',
      },
      {
        title: 'DNS Monitor',
        content: 'Mengirim query A langsung ke tiap resolver (publik, DNS ISP, kustom, MikroTik) dan menampilkan rata-rata waktu, gagal, serta jawaban **mencurigakan** (0.0.0.0, IP privat/loopback, atau dibelokkan) yang menandakan pemblokiran/hijack DNS.',
      },
      {
        title: 'Pengaturan',
        content: 'Aktifkan pemantauan, interval cek (detik), jumlah gagal beruntun sebelum dianggap down (mencegah alarm palsu), batas lambat web/DNS (ms), lama simpan riwayat (jam). **Cek sekarang** menjalankan pengecekan seketika. Tanpa MikroTik aktif, hanya cek dari server NMS yang berjalan — tambahkan router di Pengaturan MikroTik.',
      },
    ],
    tips: [
      'Klik kartu target untuk membuka riwayat latensinya',
    ],
  },
  {
    id: 'reports',
    category: 'Monitoring',
    page: '/dashboard/reports',
    title: 'Panduan Laporan',
    description: 'Unduh laporan ONU dan OLT dalam CSV atau PDF',
    steps: [
      {
        title: 'Jenis Laporan',
        content: '**Inventaris ONU** (status, RX/TX, jarak, PPPoE), **RX power buruk** (online dengan RX di bawah ambang), **Offline lama** (≥ N hari), **Ringkasan alarm** (N hari terakhir), dan **SLA/Uptime OLT** (persentase online per OLT dan jumlah ONU per status).',
      },
      {
        title: 'Filter & Unduh',
        content: 'Isi **ID OLT** untuk membatasi ke satu OLT (kosong = semua), atur parameter (ambang RX, jumlah hari), lalu unduh sebagai **CSV** atau **PDF**. Butuh izin `view_onus`.',
      },
    ],
  },
  {
    id: 'mikrotik-settings',
    category: 'Infrastructure',
    page: '/dashboard/settings/mikrotik',
    title: 'Panduan MikroTik Settings',
    description: 'Hubungkan MikroTik (server PPPoE) untuk mencocokkan sesi pelanggan dengan ONU',
    steps: [
      {
        title: 'Tambah Router',
        content: 'Klik tambah, isi nama, IP, **mode API** (`api` atau `rest`), port (8728 / 8729 SSL, atau port REST), SSL, user, dan password. Gunakan **Tes koneksi** — hasilnya menampilkan identity router dan jumlah sesi aktif. Gunakan user MikroTik khusus dengan izin baca.',
      },
      {
        title: 'Server PPPoE & Match MAC',
        content: 'Daftarkan MikroTik sebagai **PPPoE server**. **Jalankan pencocokan sesi PPPoE** menghubungkan sesi aktif (username, MAC) dengan ONU di NMS, dipakai oleh All ONUs → *Match MAC* dan peta FTTH.',
      },
      {
        title: 'Warna Garis di Peta',
        content: 'Garis ODP→ONU: **hijau** = ping normal, **kuning** = lambat/loss, **merah** = ping timeout, **abu** = tanpa sesi PPPoE.',
      },
    ],
    tips: [
      'Down Detector memakai router aktif di sini untuk pengecekan dari sisi ISP',
    ],
  },
  {
    id: 'ai-assistant',
    category: 'System',
    page: '/dashboard/ai-assistant',
    title: 'Panduan AI Assistant',
    description: 'Tanya jawab status jaringan lewat chat di dalam NMS',
    steps: [
      {
        title: 'Memakai Chat',
        content: 'Ketik pertanyaan dalam bahasa sehari-hari, mis. "ringkasan semua OLT", "ONU mana yang LOS?", "cek pelanggan budi". Asisten membaca data NMS (baca-saja) dan menjawab. Tombol **reset** mengosongkan percakapan.',
      },
      {
        title: 'Prasyarat',
        content: 'Aktifkan dan atur koneksi AI di **Settings → AI Agent** (lihat Panduan AI Agent). Kalau GenieACS eksternal tidak dipakai, pertanyaan modem dijawab dari data **Native ACS**.',
      },
    ],
  },
  {
    id: 'add-onu',
    category: 'ONU Management',
    page: '/dashboard/onus/add',
    title: 'Panduan Tambah ONU Manual',
    description: 'Daftarkan ONU langsung dengan memasukkan parameter sendiri',
    steps: [
      {
        title: 'Pilih OLT & Port',
        content: 'Pilih OLT, **slot (card)**, **PON port**, lalu **ONU Type**. Tambahkan OLT lebih dulu di OLT Settings bila belum ada.',
      },
      {
        title: 'WAN, VLAN & Akun',
        content: 'Isi **WAN Mode**, **VLAN Mode**, VLAN profile (wan-ip), serta PPPoE username/password dan kredensial ACS bila memakai TR-069. Panel **Perintah** menampilkan CLI yang akan dikirim ke OLT sebelum dijalankan.',
      },
    ],
    tips: [
      'Untuk ONU yang terdeteksi otomatis, pakai Register Wizard atau Unconfigured ONUs — lebih aman dan memverifikasi hasilnya',
    ],
  },
  {
    id: 'onu-wizard',
    category: 'ONU Management',
    page: '/dashboard/onus/wizard/register',
    title: 'Panduan ONU Wizard',
    description: 'Wizard langkah-demi-langkah untuk Register, Provision, dan Pre-config ONU',
    steps: [
      {
        title: 'Tiga Mode',
        content: '**Register** mendaftarkan ONU baru yang terdeteksi, **Provision** mengatur WAN/WiFi ONU yang sudah terdaftar, **Pre-config** menyiapkan konfigurasi sebelum ONU terpasang. Pilih lewat alamat `/onus/wizard/register`, `/provision`, atau `/preconfig`.',
      },
      {
        title: 'Isi Konfigurasi',
        content: 'Pilih gaya ONT, PON type, traffic/TCONT profile, upload/download profile, **WAN mode** (PPPoE NAT, dsb.), VLAN (primary, C-VLAN), VEIP, dan **WiFi SSID** (WPA-PSK). Review CLI sebelum dikirim; bila ada perintah konfigurasi yang ditolak OLT saat registrasi, NMS otomatis membatalkan registrasi ONU tersebut.',
      },
    ],
  },
  {
    id: 'system-update',
    category: 'System',
    page: '/dashboard/settings/update',
    title: 'Panduan System Update',
    description: 'Update aplikasi dari GitHub — khusus super admin',
    steps: [
      {
        title: 'Check Now',
        content: 'Bandingkan versi lokal dengan versi terbaru di GitHub, menampilkan daftar commit yang belum masuk kalau ada update.',
      },
      {
        title: 'Apply Update',
        content: 'Jalankan `git pull` + build ulang frontend + restart service secara otomatis. Aplikasi akan sempat tidak bisa diakses beberapa detik selama restart.',
      },
      {
        title: 'Pop-up Update Tersedia',
        content: 'NMS mengecek GitHub otomatis ±15 detik setelah login lalu tiap 6 jam. Bila ada versi baru, super admin melihat dialog **Update tersedia** di tengah halaman (di HP muncul dari bawah) berisi jumlah dan judul perubahan. **Update sekarang** langsung memasang update lalu memuat ulang halaman setelah service hidup kembali; **Abaikan** menyembunyikan pemberitahuan sampai ada commit baru berikutnya; link **Lihat detail** membuka halaman ini.',
      },
    ],
    prerequisites: [
      'Hanya bisa diakses oleh akun dengan permission manage_users (super admin)',
    ],
    tips: [
      'Pastikan tidak ada proses provisioning/sync yang sedang berjalan sebelum Apply Update, karena service akan restart',
      'Setelah update, tutup lalu buka ulang aplikasi PWA (atau hard refresh) agar tampilan terbaru termuat',
    ],
  },
  {
    id: 'auto-provision',
    category: 'Auto Provisioning',
    page: '/dashboard/settings/auto-provision',
    title: 'Panduan Auto Provisioning (ZTP)',
    description: 'Registrasi otomatis modem GPON & EPON yang belum terkonfigurasi — tanpa perlu registrasi manual satu-satu',
    steps: [
      {
        title: 'Cara Kerja',
        content: 'Auto Provisioning (ZTP) adalah bot background yang berjalan tiap **1 menit**. Saat aktif, bot akan: (1) scan ONU yang belum terdaftar (uncfg) di OLT yang diizinkan, (2) deteksi tipe ONU (GPON atau EPON), (3) pilih ONU type yang cocok, (4) ambil ONU ID kosong berikutnya, (5) register ONU via CLI dengan konfigurasi yang sudah diatur di halaman ini, (6) auto-sync OLT + save config supaya ONU baru langsung muncul di sistem.\n\nBot hanya memproses ONU yang **benar-benar baru** — ONU yang serial number-nya sudah ada di database (di OLT manapun) dilewati. Registrasi yang gagal (mis. ONU ID penuh, CLI error) tidak disimpan ke database.',
      },
      {
        title: 'Aktifkan & Pilih OLT Target',
        content: 'Toggle **ON** di pojok kanan atas kartu untuk mengaktifkan bot. Centang OLT mana saja yang boleh di-auto-register — bisa pilih lebih dari satu. Hanya OLT dengan **CLI enabled** dan **monitoring enabled** yang akan diproses; OLT yang tidak memenuhi syarat diam-diam dilewati.\n\nPilih OLT target sebelum mengisi VLAN/profile di bawah, karena dropdown VLAN & profile diambil dari data actual OLT yang dipilih.',
      },
      {
        title: 'VLAN Internet (multi-VLAN)',
        content: 'Pilih satu atau lebih VLAN dari dropdown. Dropdown ini diisi dari **data actual OLT** hasil sync — bukan ketik manual. Jika dropdown kosong, pastikan OLT sudah di-sync dari halaman **OLT Settings** dulu (tombol Sync), lalu klik **Refresh** di samping label.\n\nSetiap VLAN yang dipilih akan dibuatkan **satu service** tersendiri pada ONU yang ter-register. Misal pilih VLAN 30 + 151 → ONU baru akan punya 2 service (service-port 1 untuk VLAN 30, service-port 2 untuk VLAN 151).\n\n**Mode VLAN**: Tag (standar, dengan VLAN tag) atau Untag (transparan, tanpa VLAN tag).',
      },
      {
        title: 'Profile Speed (GPON & EPON)',
        content: '**GPON Upload (TCONT)** dan **GPON Download (Traffic)**: profile bandwidth untuk ONU GPON. Diambil dari data actual OLT (hasil sync) — jika OLT punya profile tersimpan, tampil sebagai dropdown; jika tidak (mis. OLT belum pernah sync atau tidak punya profile), field menjadi **text input** manual.\n\n**EPON SLA**: profile CIR/PIR untuk ONU EPON. Sama seperti GPON — dropdown kalau ada data, text input kalau kosong. Untuk OLT yang hanya GPON (tidak ada card EPON), field ini biasanya kosong dan bisa diisi manual atau dibiarkan kosong (tidak dipakai untuk ONU GPON).\n\nKlik **Refresh** di section VLAN untuk re-fetch data terbaru dari OLT setelah sync.',
      },
      {
        title: 'Live Logs',
        content: 'Panel **Live Logs** di sebelah kanan menampilkan aktivitas bot secara real-time: kapan ONU baru terdeteksi, kapan registrasi berhasil/gagal, dan pesan error. Auto-refresh tiap 10 detik saat ZTP aktif.\n\nGunakan tombol refresh manual (ikon lingkaran) untuk re-fetch log kapan saja.',
      },
    ],
    prerequisites: [
      'OLT target sudah di-sync minimal sekali dari halaman OLT Settings — supaya data VLAN dan speed profile tersimpan di database dan muncul di dropdown',
      'OLT target punya CLI enabled dan credentials yang benar — bot registrasi ONU via CLI, bukan SNMP',
      'Akun Anda punya permission **settings_ip_olts** (kelola OLT) untuk akses halaman ini',
    ],
    tips: [
      'Bot hanya memproses ONU yang serial number-nya belum ada di database — ONU yang sudah terdaftar di OLT manapun dilewati',
      'VLAN & profile diambil dari hasil sync OLT — kalau dropdown kosong, sync OLT dulu lalu klik Refresh',
      'Untuk OLT yang hanya GPON (tidak ada card EPON), field EPON SLA bisa dikosongkan — tidak dipakai untuk ONU GPON',
      'Bot berjalan tiap 1 menit — setelah aktifkan, tunggu maksimal 1 menit untuk pass pertama, atau lihat Live Logs untuk konfirmasi',
      'Registrasi yang gagal tidak disimpan ke database — ONU tetap dalam keadaan uncfg dan akan dicoba lagi di pass berikutnya',
    ],
  },
  {
    id: 'cloudflare',
    category: 'System',
    page: '/dashboard/settings/cloudflare',
    title: 'Panduan Cloudflare Tunnel',
    description: 'Setup Cloudflare Tunnel supaya NMS bisa diakses dari internet tanpa IP publik',
    steps: [
      {
        title: 'Install cloudflared',
        content: 'Klik tombol **Install** untuk pasang aplikasi `cloudflared` di server (download & install paket .deb secara otomatis) — sekali saja per server.',
      },
      {
        title: 'Configure Tunnel',
        content: 'Buat tunnel dulu di dashboard Cloudflare Zero Trust (Networks → Tunnels → Create Tunnel), lalu salin **tunnel token**-nya ke sini bersama domain dan nama tunnel yang diinginkan. Sistem akan menyimpan config ini dan menyiapkan service tunnel-nya.',
      },
      {
        title: 'Start / Stop / View Logs',
        content: 'Setelah dikonfigurasi, kelola tunnel-nya langsung dari halaman ini: **Start** untuk mengaktifkan koneksi ke Cloudflare, **Stop** untuk memutus, dan **View Logs** untuk lihat status koneksi/troubleshooting.',
      },
    ],
    prerequisites: [
      'Akun Cloudflare dengan domain yang sudah terdaftar',
      'Tunnel token dari dashboard Cloudflare Zero Trust (bukan API Token) — dibuat manual di sisi Cloudflare, lalu ditempel ke form Configure Tunnel',
    ],
  },
  {
    id: 'display-preferences',
    category: 'System',
    page: '/dashboard/profile',
    title: 'Panduan Tema & Bahasa',
    description: 'Atur tema gelap/terang dan bahasa antarmuka per user',
    steps: [
      {
        title: 'Ganti Tema',
        content: 'Buka **My Profile → Display Preferences → Theme**. Pilihannya: **Dark** (gelap), **Light** (terang), atau **System** (mengikuti pengaturan OS/browser dan berubah otomatis).\n\nCara cepat: klik ikon matahari/bulan di Topbar untuk toggle gelap/terang langsung.',
      },
      {
        title: 'Ganti Bahasa',
        content: 'Di kartu yang sama, pilih **Language: Indonesia / English**. Perubahan langsung terlihat tanpa reload. Halaman yang sudah diterjemahkan: layout, sidebar, Dashboard, All ONUs, View ONU, dan Login — halaman lain menyusul bertahap.',
      },
      {
        title: 'Tersimpan per User',
        content: 'Preferensi tema & bahasa disimpan di akun Anda (kolom `users.theme` / `users.language`), jadi konsisten di semua perangkat saat login. Sebelum login, preferensi mengikuti localStorage browser.',
      },
    ],
    tips: [
      'Peta Leaflet, grafik Recharts, dan terminal mengikuti tema secara otomatis',
      'Mode "System" cocok untuk laptop yang berganti tema siang/malam otomatis',
      'Pesan error login kini diterjemahkan otomatis sesuai bahasa (error_code dari backend)',
    ],
  },
  {
    id: 'ai-agent',
    category: 'System',
    page: '/dashboard/settings/ai',
    title: 'Panduan AI Agent',
    description: 'Tanya status jaringan lewat WhatsApp/Telegram memakai AI (baca-saja)',
    steps: [
      {
        title: 'Apa yang Bisa Ditanyakan',
        content: 'AI agent membaca data NMS dan menjawab dalam bahasa sehari-hari, misalnya: **"ringkasan semua OLT"**, **"cek pelanggan budi"**, **"ONU mana yang LOS?"**, **"yang redamannya jelek?"**, **"gangguan 6 jam terakhir"**.\n\nUntuk teknisi di lapangan: **"budi di ODP mana?"** (ODP, port, jalur ke ODC/OTB + link Google Maps), **"ODP-RW01 isinya siapa saja?"**, **"ODP kosong di Melati"**, **"budi sering putus seminggu ini?"** (riwayat & tren redaman), **"PPPoE budi nyambung?"** (MikroTik: sesi, IP, ping), **"modem budi SSID-nya apa?"** (GenieACS/TR069), **"uplink C320 ada error?"**, **"trafik uplink 24 jam"**.\n\nAI hanya bisa **membaca** — tidak bisa reboot, register, atau mengubah konfigurasi. Percakapan diingat 30 menit per pengirim; ketik **/reset** untuk mulai baru.',
      },
      {
        title: 'Perintah Cepat (hemat token)',
        content: 'Perintah berawalan **/** dijawab langsung dari database NMS **tanpa AI** — gratis, instan, dan tetap jalan walau API key belum diisi:\n**/ringkasan** — status semua OLT\n**/gangguan [OLT]** — ONU offline/LOS/dying gasp\n**/redaman [OLT]** — ONU online dengan RX < -27 dBm\n**/alert [jam]** — alert terbaru (default 6 jam)\n**/insiden** — gangguan massal yang sedang ditangani\n**/cari <nama/PPPoE/SN>** — cari pelanggan\n**/onu <ID atau nama>** — detail satu ONU\n**/diagnosa <ID atau nama>** — kenapa internet pelanggan bermasalah + saran tindakan\n**/menu** — daftar perintah\n\nGunakan pertanyaan bebas (tanpa /) hanya untuk analisis yang butuh AI, mis. "kenapa budi sering putus?".',
      },
      {
        title: 'Pilih Penyedia AI',
        content: 'Buka **Sistem → AI Agent** (super admin), pilih **Penyedia AI**: Claude (Anthropic), OpenAI, Google Gemini, OpenRouter, atau Ollama (model lokal di server). Alamat API, format, dan model terisi otomatis.\n\nTempel **API key** di kolom di bawahnya — link **Buat API key …** membuka halaman penyedia untuk membuatnya. Key disimpan terenkripsi; kosongkan kolom bila tidak ingin menggantinya. Ollama tidak memerlukan key.\n\nPenyedia lain yang kompatibel OpenAI: pilih **Lainnya (atur manual)**, lalu buka **Pengaturan lanjutan** untuk mengisi Format API, Alamat API, dan model. Langganan Claude Pro/Max atau ChatGPT Plus **tidak bisa** dipakai — gunakan API key yang dibayar per pemakaian. Model harus mendukung *tool calling*.\n\nSetelah **Simpan**, tekan **Tes koneksi** untuk memastikan key dan model benar (mengirim satu pesan pendek).',
      },
      {
        title: 'Kanal & Siapa yang Dijawab',
        content: 'Centang **WhatsApp** (gateway WA Native bawaan NMS) dan/atau **Telegram** (bot yang sama dengan bot alert).\n\nYang dijawab: nomor WA / chat ID Telegram di kolom **Pengirim yang diizinkan**, plus (khusus WhatsApp) nomor HP user aktif yang punya izin **AI Agent** atau super admin. Pengirim lain diabaikan tanpa balasan. Setiap pertanyaan tercatat di Activity Log.',
      },
      {
        title: 'Aktifkan & Uji',
        content: 'Centang **Aktifkan AI Agent** → **Simpan** → uji di kotak **Coba tanya**.\n\nUntuk WhatsApp: buka pengaturan WA Native lalu klik **Start** ulang gateway agar pesan masuk diteruskan ke NMS. Pesan grup diabaikan — tanya lewat chat pribadi ke nomor gateway.',
      },
    ],
    prerequisites: [
      'Akun super admin untuk mengatur; izin AI Agent (di Role) untuk user yang boleh bertanya',
      'API key penyedia AI, atau Ollama yang berjalan di server',
    ],
    tips: [
      'Paling hemat: pakai perintah cepat (/ringkasan, /gangguan, /onu …) untuk pengecekan rutin — 0 token',
      'Paling praktis & akurat untuk pertanyaan bebas: Claude Haiku atau Gemini Flash',
      'Ollama gratis & data tidak keluar server, tapi butuh RAM besar dan model yang mendukung tools (mis. Qwen 2.5 ≥7B)',
      'Bot Telegram yang dipakai AI jangan dipakai aplikasi lain untuk membaca pesan (getUpdates bentrok)',
    ],
  },
  {
    id: 'push-notifications',
    category: 'System',
    page: '/dashboard/profile',
    title: 'Panduan Notifikasi Push (PWA)',
    description: 'Alert gangguan muncul sebagai notifikasi HP walau aplikasi ditutup',
    steps: [
      {
        title: 'Pasang Aplikasi (PWA)',
        content: 'Buka NMS di Chrome Android → menu ⋮ → **Instal aplikasi / Tambahkan ke layar utama**. Notifikasi push juga bekerja di browser desktop, tetapi paling andal di PWA terpasang.',
      },
      {
        title: 'Aktifkan di Perangkat',
        content: 'Setelah login muncul ajakan **Aktifkan notifikasi gangguan?** — klik **Aktifkan** dan izinkan notifikasi. Bisa juga lewat kartu **Web Push** di Profil Saya. Berlaku untuk semua role; bila izin sudah pernah diberikan, perangkat otomatis didaftarkan ulang setelah login.',
      },
      {
        title: 'Pilih Alert yang Dikirim',
        content: 'Di **Alert Settings**, nyalakan toggle **Web Push** pada alert rule yang ingin dikirim ke HP (default mati). Alert kritis (OLT down, LOS) bergetar dan tetap tampil di layar sampai disentuh.',
      },
      {
        title: 'Notifikasi Tidak Mengambang?',
        content: 'Di Android: tekan lama ikon aplikasi NMS → **Info aplikasi → Notifikasi** → aktifkan **Pop-up / Tampilkan di layar**. Beberapa merek HP mematikan ini secara default. Gunakan **Kirim Test** di Profil Saya untuk mencoba.',
      },
    ],
    tips: [
      'Butuh akses HTTPS (domain) — push tidak bekerja lewat http://IP',
      'Banner ajakan yang ditutup dengan "Nanti" muncul lagi setelah 7 hari',
    ],
  },
  {
    id: 'terminal',
    category: 'Infrastructure',
    page: '/dashboard/terminal',
    title: 'Panduan Terminal OLT',
    description: 'Akses CLI OLT (Telnet/SSH) langsung dari browser',
    steps: [
      {
        title: 'Buka Sesi',
        content: 'Pilih OLT dan protokol (**Telnet** atau **SSH**). Terminal memakai port yang diisi di OLT Settings (mendukung port custom selain 22/23) dan kredensial CLI OLT tersebut.',
      },
      {
        title: 'Mengetik & Perintah',
        content: 'Terminal menangani negosiasi Telnet (echo, ukuran layar) sehingga ketikan tampil normal. Gunakan untuk perintah yang belum ada tombolnya di NMS, mis. `show gpon onu state gpon-olt_1/1/1` atau membersihkan ONU ghost (`interface gpon-olt_… → no onu N`).',
      },
    ],
    prerequisites: ['Izin Terminal OLT (olt_terminal) pada role user'],
    tips: [
      'Setiap sesi tercatat di Activity Log',
      'Kalau gagal konek, pesan error menampilkan protokol dan port yang dicoba — cek port di OLT Settings',
    ],
  },
];

export function getGuideById(id: string): Guide | undefined {
  return guides.find(g => g.id === id);
}

export function getGuidesByCategory(category: string): Guide[] {
  return guides.filter(g => g.category === category);
}

export function searchGuides(query: string): Guide[] {
  const q = query.toLowerCase().trim();
  if (!q) return guides;
  return guides.filter(g =>
    g.title.toLowerCase().includes(q) ||
    g.description.toLowerCase().includes(q) ||
    g.category.toLowerCase().includes(q) ||
    g.steps.some(s =>
      s.title.toLowerCase().includes(q) ||
      s.content.toLowerCase().includes(q),
    ) ||
    g.tips?.some(t => t.toLowerCase().includes(q)),
  );
}
