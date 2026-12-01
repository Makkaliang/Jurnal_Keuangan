<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/assets/logo-horizontal-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="web/assets/logo-horizontal.png" />
    <img alt="Mahika Dashboard Keuangan Pribadi" src="web/assets/logo-horizontal.png" width="380" />
  </picture>
</p>

# Jurnal Keuangan Mahika (Web + Bot Telegram + AI OCR & PDF Parser)

Sistem pencatatan keuangan pribadi self-hosted yang menggabungkan **Dashboard Web Mahika**, **Bot Telegram** untuk input struk harian secepat kilat, **Gemini AI** (OCR foto struk dan ekstraktor mutasi bank PDF), serta database **SQLite WAL** dengan mekanisme backup otomatis.

---

## Ringkasan Arsitektur Sistem

| Komponen | Lokasi | Peran |
|---|---|---|
| **Web Dashboard Mahika** | `web/index.html` | Single-page web app mobile-first & desktop sidebar dengan 9 tema Soft Dark/Light (termasuk Mahika Signature) |
| **HTTP API Server** | `app/server.py` | Threaded REST API berbasis Python stdlib dengan autentikasi PIN, Cookie HttpOnly, Bearer token, dan CORS |
| **Bot Telegram** | `app/telegram_bot.py` | Long-polling bot untuk foto struk, input teks cepat, tombol koreksi inline, dan rekap siklus |
| **AI OCR & PDF Parser** | `app/receipt_ocr.py` | Gemini Vision untuk foto struk + Gemini PDF parser (proses penuh di memori, mendukung PDF berpassword via `pypdf`) |
| **SQLite WAL Repository** | `app/db.py` | Ledger atomik (`BEGIN IMMEDIATE`), saldo multi-dompet otomatis, siklus gajian, deteksi duplikat, dan backup pra-migrasi |

---

## Panduan Fitur Aktif

### 1. Siklus Gajian (Payday Cycle, Default Tanggal 25)
- Pencatatan dan analitik bulanan menggunakan rentang **Siklus Gajian** yang dapat diatur dari tanggal **1 sampai 28** di menu **Pengaturan**.
- Default awal diset ke **tanggal 25**:
  - Periode **Des 2026** mencakup transaksi mulai **25 Nov 2026 s.d. 24 Des 2026**.
  - Saat kalender memasuki tanggal 25 pada suatu bulan, periode aktif otomatis maju ke siklus bulan berikutnya (mis. 26 Nov otomatis masuk siklus `2026-12`).
  - Pilih **Tanggal 1** di Pengaturan jika ingin kembali menggunakan bulan kalender biasa (`1 - 30/31`).
- Filter siklus ini berlaku konsisten di seluruh Beranda, Buku Mutasi, Anggaran, grafik Arus Kas 6 Siklus, perhitungan **Kuota Harian (Batas Aman Harian)**, Ekspor CSV, serta perintah Bot Telegram `/bulan` dan `/rekap`.

### 2. Beranda & KPI Real-Time
- **Hero Card Total Saldo**: Menampilkan total aset seluruh dompet, rincian Aset Likuid vs Investasi, Arus Bersih siklus aktif, serta **Kuota Harian** berdasarkan sisa anggaran dibagi sisa hari menuju akhir siklus.
- **4 Kartu KPI**: Pemasukan, Pengeluaran (% dari batas anggaran), Rasio Tabungan, dan jumlah struk berstatus `Perlu Cek`.
- **Grafik Interaktif**: Arus Kas 6 Siklus (mode Batang atau Kurva) dan Donut Porsi Pengeluaran yang dapat diketuk untuk langsung memfilter Buku Mutasi.

### 3. Multi-Dompet & Transfer Atomik
- Kelola berbagai rekening (`Bank`, `E-Wallet`, `Kas Tunai`, `Tabungan`, `Investasi`) di tab **Dompet & Struk**.
- Satu dompet ditandai sebagai **Default Bot** (`Kas Utama` secara bawaan) yang otomatis terpotong setiap kali Bot Telegram mencatat pengeluaran.
- **Pindah Saldo (Transfer)** memotong dompet asal dan menambah dompet tujuan secara atomik dalam satu transaksi SQLite tanpa menggelembungkan total pemasukan maupun pengeluaran.
- Menghapus atau mengubah nominal transaksi otomatis mengembalikan/menyesuaikan saldo dompet terkait.

### 4. Buku Mutasi & Arsip Foto Struk
- Pencarian real-time berdasarkan merchant, catatan, kategori, atau nama dompet.
- Filter cepat berdasarkan tipe (`Pemasukan`, `Pengeluaran`, `Pindah Saldo`), dompet, kategori, dan status `Perlu Cek`.
- Ketuk baris transaksi untuk melihat foto struk asli, rincian item hasil OCR, tombol konfirmasi, edit, atau hapus.

### 5. Scan Struk AI (Web, Tanpa Simpan Foto di Disk)
- Klik **Scan AI** dari Aksi Cepat, ikon **Barcode** di kanan bawah Hero Card, atau di dalam form Catat Transaksi.
- Pilih foto struk dari kamera/galeri; server menjalankan Gemini Vision OCR sepenuhnya **di memori** (tidak pernah menyimpan foto permanen ke `data/receipts/`) lalu mengisi merchant, nominal, kategori, tanggal, metode bayar, dan rincian item secara otomatis.
- Dilengkapi auto-retry bertahap (`2s`, `4s`, `6s`) dan model cadangan (`GEMINI_FALLBACK_MODEL`) apabila API Gemini sedang sibuk (`503`/`429`/timeout).

### 6. Impor Mutasi Bank (PDF)
- Tersedia lewat tombol **Impor PDF** di tab **Mutasi** maupun di panel **Pengaturan**.
- Alur mobile-friendly:
  1. Pilih dompet bank sumber dan unggah file e-statement PDF (maksimal 10 MB; mendukung BCA, Mandiri, BNI, BRI, Jago, SeaBank, Jenius).
  2. Jika PDF dikunci bank, sistem akan meminta **password PDF** (HTTP `422 pdf_password_required`) dan mendekripsinya di memori.
  3. AI mengekstrak seluruh baris transaksi dan memetakan Debit (`Keluar`), Kredit (`Masuk`), serta top-up/pindah dana (`Pindah`) ke kategori yang relevan.
  4. **Deteksi Duplikat Otomatis**: Baris yang tipe, nominal, dan tanggalnya (+-1 hari) cocok dengan transaksi yang sudah ada (termasuk input Bot Telegram) otomatis diberi badge **Duplikat?** dan **tidak dicentang**.
  5. Tinjau, ubah kategori/dompet tujuan bila perlu, lalu klik **Simpan X Transaksi Terpilih** (disimpan atomik sekaligus).
- **Kebijakan Privasi PDF**: File PDF mutasi bank hanya diproses di memori dan **tidak pernah disimpan permanen di disk server**.

### 7. Anggaran Global & Per Kategori
- Atur batas pengeluaran global per siklus di tab **Anggaran** untuk mengaktifkan kalkulasi Kuota Harian otomatis.
- Atur batas masing-masing kategori (`Makan & Minum`, `Transportasi`, `Belanja Harian`, dll.) dengan indikator status `Aman`, `Mendekati` (>=75%), dan `Overbudget` (>100%).

### 8. Ekspor CSV, 9 Tema Soft Dark/Light, Mode Privasi & Panduan
- **Ekspor CSV**: Unduh seluruh mutasi siklus aktif dengan proteksi anti-formula-injection (aman dibuka di Excel/Google Sheets).
- **9 Palet Tema (18 Tampilan)**: Mahika Signature (Navy & Amber Gold resmi), Nordic Sage, Dusk Slate, Mocha Velvet, Dusty Lavender, Oceanic Mist, Matcha & Clay, Rosewood Pearl, dan Midnight Denim (masing-masing tersedia versi **Soft Dark** & **Soft Light**).
- **Mode Privasi**: Tombol ikon mata di Hero Card atau switch di Pengaturan untuk memburamkan seluruh angka Rupiah saat dibuka di tempat umum.
- **Panduan Penggunaan**: Tersedia khusus di dalam menu **Pengaturan** dan hanya dibuka saat Anda menekan tombolnya (tidak pernah memunculkan pop-up otomatis di form transaksi).

---

## Panduan Bot Telegram

1. **Kirim Foto Struk**: Kirim foto langsung ke bot. Tambahkan caption opsional untuk mempercepat klasifikasi, misalnya `#makan qris` atau nominal koreksi seperti `48k`.
2. **Input Teks Cepat**: Tanpa foto, cukup ketik pesan seperti:
   - `35k kopi susu qris #makan`
   - `150rb isi bensin pertamina debit #transport`
   - `1.2jt bayar kost transfer #tagihan`
3. **Tombol Inline di Balasan Bot**:
   - **Konfirmasi**: Menandai struk berstatus `Perlu Cek` menjadi `Terkonfirmasi`.
   - **Ganti Kategori**: Memilih kategori pengeluaran lewat tombol 2 kolom.
   - **Ubah Nominal / Ubah Merchant**: Memperbarui nilai transaksi sekaligus menyesuaikan saldo dompet.
   - **Hapus**: Menghapus catatan, foto struk, dan mengembalikan saldo dompet.

### Daftar Perintah Bot Telegram

| Perintah | Fungsi |
|---|---|
| `/hari` | Ringkasan pengeluaran hari ini beserta daftar transaksi terbaru |
| `/bulan` | Rekap siklus gajian aktif, sisa anggaran, batas harian, dan 5 kategori terbesar |
| `/rekap` | Alias untuk `/bulan` (bisa ditambah argumen periode, mis. `/rekap 2026-12`) |
| `/cari <kata>` | Cari transaksi berdasarkan nama merchant, catatan, atau kategori |
| `/batal` | Hapus transaksi terakhir yang Anda kirim dari chat dan kembalikan saldo |
| `/status` | Cek status Gemini OCR, jumlah catatan/struk, ukuran DB, dan sisa disk |
| `/id` | Menampilkan Chat ID Telegram Anda untuk konfigurasi whitelist `.env` |

---

## Rekomendasi Alur Pemakaian Harian & Bulanan

1. **Setup Awal (Sekali di Awal)**:
   - Tambahkan semua dompet aktif Anda di tab **Dompet** beserta saldo riil saat ini.
   - Pastikan **Tanggal Mulai Siklus** di **Pengaturan** sesuai tanggal gajian Anda (default `25`).
   - Atur **Anggaran Global** dan batas kategori utama di tab **Anggaran**.
2. **Saat Tanggal Gajian (Tgl 25)**:
   - Catat gaji di tab Beranda (`+ Catat` -> tipe **Masuk** -> kategori **Gaji**).
   - Catat alokasi tabungan/investasi antar dompet memakai tipe **Pindah** agar saldo bank dan rekening investasi akurat.
3. **Aktivitas Harian**:
   - Foto struk belanja atau ketik pengeluaran cepat langsung di **Bot Telegram**.
   - Sesekali cek kartu **Perlu Cek Struk** di web untuk memastikan nominal OCR sudah tepat.
4. **Akhir Siklus (Tgl 23-24)**:
   - Unduh mutasi e-statement PDF dari aplikasi mobile banking Anda.
   - Jalankan **Impor PDF** di Web Mahika untuk menangkap biaya admin, auto-debit, dan transfer yang belum sempat dicatat manual; duplikat dari bot otomatis dilewati.
   - Unduh **Ekspor CSV** jika ingin menyimpan arsip spreadsheet bulanan.

---

## Ringkasan API, Keamanan & Backup

### Autentikasi & Keamanan
- Seluruh endpoint `/api/*` (kecuali `/api/health`, `/api/session`, `/api/login`, `/api/logout`) wajib terautentikasi menggunakan **Cookie sesi HttpOnly** (`POST /api/login` dengan `<PIN>`) atau header `Authorization: Bearer <TOKEN>`.
- Login dilengkapi rate-limit lockout setelah 5 kali PIN salah berturut-turut per IP.
- Akses cross-origin hanya diizinkan untuk domain yang terdaftar di `CORS_ALLOWED_ORIGINS` pada `.env`.
- Validasi ketat `receipt_path` mencegah path traversal di luar `data/receipts/`.

### Daftar Endpoint Utama

| Method & Endpoint | Fungsi |
|---|---|
| `POST /api/login` / `POST /api/logout` | Masuk dengan `<PIN>` (mengembalikan Cookie + Bearer token) / tutup sesi |
| `GET /api/summary?month=YYYY-MM` | KPI siklus, saldo likuid/investasi, batas harian, arus kas 6 siklus, breakdown kategori |
| `GET/POST/PATCH/DELETE /api/wallets` | CRUD dompet & saldo (dompet `is_default` tidak bisa dihapus langsung) |
| `GET/POST/PATCH/DELETE /api/transactions` | Mutasi terfilter siklus, tipe, dompet, kategori, pencarian; hapus otomatis pulihkan saldo |
| `POST /api/transfers` | Pindah saldo antar dompet secara atomik |
| `POST /api/scan-receipt` | Upload foto struk, jalankan Gemini Vision OCR, kembalikan preview JSON |
| `POST /api/import/parse-statement` | Analisa PDF mutasi bank di memori (HTTP `422 pdf_password_required` jika terkunci) + cek duplikat |
| `POST /api/transactions/batch` | Simpan hasil impor PDF secara atomik (commit semua atau rollback penuh) |
| `GET/PATCH /api/budgets` | Baca & ubah anggaran global maupun per kategori |
| `GET/PATCH /api/settings` | Baca & ubah `monthly_budget_idr` serta `cycle_start_day` (1-28) |
| `GET /api/categories?kind=all` | Daftar kategori (`expense`, `income`, `system`, atau `all`) |
| `GET /api/export.csv?month=YYYY-MM` | Ekspor mutasi siklus aktif ke format CSV |

### Backup SQLite WAL Otomatis
- Database beroperasi dalam mode **WAL (`PRAGMA journal_mode=WAL`)** dengan foreign key aktif.
- Sebelum setiap migrasi skema dijalankan, `FinanceDB` otomatis membuat snapshot SQLite utuh menggunakan `sqlite3.Connection.backup()`, memverifikasi integritasnya lewat `PRAGMA quick_check`, dan menyimpannya ke `data/backups/` dengan izin `0600`.

---

## Instalasi, Konfigurasi & Unit Test Lokal

1. Salin konfigurasi contoh dan isi variabel rahasia Anda di `.env` (jangan pernah commit `.env` ke Git):
   ```env
   HOST=0.0.0.0
   PORT=8765
   DASHBOARD_PIN=<PIN>
   TELEGRAM_BOT_TOKEN=<TELEGRAM_BOT_TOKEN>
   ALLOWED_TELEGRAM_IDS=<TELEGRAM_CHAT_ID>
   GEMINI_API_KEY=<GEMINI_API_KEY>
   GEMINI_MODEL=gemini-3.5-flash-lite
   GEMINI_FALLBACK_MODEL=gemini-2.5-flash
   DEFAULT_BUDGET_IDR=5000000
   PUBLIC_BASE_URL=http://<VPS_IP>:8765
   ```
2. Pasang dependensi Python (terutama `pypdf` & `cryptography` untuk membuka PDF mutasi bank berpassword):
   ```bash
   python -m venv venv
   venv/bin/pip install -r requirements.txt
   ```
3. Jalankan seluruh unit test & integration test:
   ```bash
   python -m unittest discover -s tests -v
   ```
4. Jalankan server web & bot Telegram secara lokal:
   ```bash
   python run_web.py
   python run_bot.py
   ```
   Akses dashboard lokal di `http://127.0.0.1:8765/`.

---

## Roadmap Fase 2

- **Target Tabungan (Savings Goals)**: Progress tracker khusus untuk dana darurat, liburan, atau pembelian besar yang terhubung ke dompet tabungan/investasi.
- **Tagihan Rutin (Recurring Bills)**: Pengingat otomatis tagihan bulanan (listrik, internet, cicilan, langganan) di web dan Bot Telegram.
- **Catatan Kewajiban / Utang-Piutang**: Pencatatan cicilan dan piutang yang terpisah dari pengeluaran rutin.
- **HTTPS Otomatis (Reverse Proxy + TLS)**: Pengamanan koneksi web dengan domain khusus dan sertifikat TLS (Caddy/Nginx + Let's Encrypt).
