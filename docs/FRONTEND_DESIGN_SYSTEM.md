# Design System — Salfanet NMS (Industrial Network Console)

Sumber kebenaran: `frontend/src/noc.css` (dimuat terakhir di `main.tsx`). Lapisan `glass.css` dan `aurora.css` serta toggle "gaya" sudah dihapus.

## Warna
Nilai aktif ada di `noc.css` (token Linear). Jangan menulis hex di komponen; pakai token/kelas Tailwind (`text-tx1`, `bg-surface`, `border-brd`, `text-accent`).

| Token | Gelap | Terang |
|---|---|---|
| `--bg-primary` (latar aplikasi) | #010102 | #E9EDF2 |
| `--bg-surface` / `--bg-card` | #0F1011 | #F6F8FA |
| `--bg-glass` (permukaan sekunder) | #141516 | #EAEEF3 |
| `--border-color` | #23252A | #D3DAE3 |
| `--text-1 / -2 / -3` | #F7F8F8 / #D0D6E0 / #8A8F98 | #17212E / #526174 / #566477 |
| `--color-accent` | #5E6AD2 (teks aksen #828FFF) | #4F5BC4 |

Ilustrasi login (`auth.css`) memakai token yang sama, jadi ikut tema; jangan mengunci warna di panel itu.

Status (satu arti per warna; teks/ikon wajib menyertai warna): online hijau, offline/LOS merah, DyingGasp/warning amber, sinkron biru, tidak diketahui abu. Varian terang digelapkan agar kontras ≥ 4,5:1.

## Tipografi
Inter Variable (UI) dan JetBrains Mono Variable (IP, MAC, SN, PON, CLI; kelas `.font-mono`/`.mono`/`code`), dipasang lokal lewat `@fontsource-variable` — tanpa Google Fonts. Angka tabel/statistik `tabular-nums`. Body 14 px, tabel 12–14, judul halaman 20–24, judul seksi 14–16.

## Bentuk & jarak
Spasi 4/8/12/16/20/24/32. Radius: tombol & input 6, kartu 8, dialog 12 (`--radius-sm/md/lg`). Border 1 px. Shadow hanya untuk elemen melayang (popover/dialog). Tanpa gradient, blur, glow.

## Gerak
120–200 ms (`--motion-fast/base`), hanya untuk transisi sidebar, dialog, drawer, dropdown, tema, loading. `prefers-reduced-motion` mematikan semua animasi.

## Komponen
Pakai `components/ui` (Button, Card, Input, Select, Modal, Sheet, Tabs, Badge, Stepper, DataList, StatusStrip, ActionMenu, Skeleton, EmptyState, ErrorState, Notice) dan kelas bersama (`.glass-card`, `.btn-*`, `.input-field`, `.data-table`, `.badge-*`) — semuanya sudah bergaya datar lewat `noc.css`. Jangan membuat komponen baru bila yang ada bisa diperbaiki.

## Aturan
- Popover/menu: `bg-surface` + `border-brd`, bukan transparan.
- Garis pemisah baris & grid grafik: `line` / `--chart-grid`, bukan `brd`.
- Teks UI baru lewat `t()`; kunci id/en harus sama.

## Gaya Linear (DESIGN.md)

Token warna, radius, dan tombol mengikuti `docs/design/linear.DESIGN.md` (dari VoltAgent/awesome-design-md, lisensi MIT): canvas #010102, surface #0F1011, hairline #23252A, aksen lavender #5E6AD2 (teks aksen di gelap #828FFF), radius tombol/input 8 · kartu 12 · dialog 16. Font Linear bersifat proprietary, jadi tetap Inter + JetBrains Mono. Semua perubahan ada di `frontend/src/noc.css`; mode terang tetap soft dengan aksen #4F5BC4.
