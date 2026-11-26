# KAS RETRO | Dashboard Keuangan Pribadi & Rekap Foto Struk Telegram

Aplikasi web dan bot Telegram ringan untuk mencatat pengeluaran pribadi lewat foto struk di Telegram atau input langsung di browser, dirancang untuk berjalan 24/7 di VPS Ubuntu/Debian dengan tema buku kas retro 1980-an (mode kertas terang dan mode CRT amber gelap).

## Fitur Utama

1. **Bot Telegram Rekap Foto Struk (`run_bot.py`)**:
   - Kirim foto struk belanja atau tagihan langsung ke bot Telegram Anda.
   - Jika `GEMINI_API_KEY` diisi, Gemini Vision otomatis membaca merchant, total IDR (memahami pemisah ribuan titik seperti `Rp 45.000`), rincian item, kategori, dan metode bayar.
   - Jika `GEMINI_API_KEY` kosong atau pembacaan ragu, caption Telegram (contoh: `45k warung padang #makan qris`) dipakai sebagai fallback otomatis dan transaksi ditandai **Perlu Cek**.
   - Balasan bot dilengkapi tombol inline: `Konfirmasi`, `Ganti Kategori`, `Ubah Nominal`, dan `Hapus`.
   - Mendukung input teks cepat (`35k kopi susu qris`) serta perintah `/hari`, `/bulan`, `/rekap`, `/cari`, `/batal`, `/status`, dan `/id`.
2. **Dashboard Web Retro (`run_dashboard.py`)**:
   - Login PIN fail-closed dengan cookie `HttpOnly` dan proteksi brute-force per IP.
   - Buku kas bulanan, meteran anggaran & kuota aman harian, arsip galeri foto struk, pemeriksa bukti struk modal, grafik harian/6 bulanan, pengelolaan kategori, dan ekspor CSV aman.
   - Tema ganda WCAG AA: Kertas Buku Kas 1980 (terang) dan Monitor CRT Amber (gelap), serta responsif untuk HP hingga desktop.
3. **Arsitektur VPS Hemat Resource**:
   - Inti backend memakai Python 3 standard library + SQLite mode WAL (tanpa Node/Docker/database berat), sehingga aman dipakai berdampingan dengan bot trading crypto di VPS yang sama.

---

## Struktur Proyek

- `app/config.py`: pembaca `.env` dan environment variable.
- `app/db.py`: repository SQLite WAL (`kas_retro.db`) untuk kategori, transaksi, anggaran, dan state edit bot.
- `app/auth.py`: verifikasi PIN (`hmac.compare_digest`), rate limit lockout, dan sesi cookie.
- `app/receipt_ocr.py`: integrasi Gemini Vision REST API + parser Rupiah/caption Indonesia.
- `app/telegram_bot.py`: bot polling Telegram + pengunduh foto struk ke `data/receipts/YYYY-MM/`.
- `app/server.py`: server HTTP + REST API + upload struk web + ekspor CSV.
- `web/`: antarmuka HTML, CSS, dan JavaScript tanpa build step.
- `setup_vps.sh`: installer `systemd` otomatis untuk VPS Ubuntu/Debian.

---

## Cara Setup & Deploy di VPS

### 1. Siapkan Token & PIN
1. Buat bot baru di `@BotFather` pada Telegram, salin tokennya ke `TELEGRAM_BOT_TOKEN`.
2. (Opsional tapi disarankan) Ambil API key gratis/berbayar dari Google AI Studio untuk `GEMINI_API_KEY`.
3. Tentukan PIN login dashboard minimal 6 karakter untuk `DASHBOARD_PIN`.

### 2. Instal di VPS (Ubuntu / Debian)
Salin folder `kas-retro` ke VPS (misalnya via `git clone` atau `scp`), lalu jalankan:

```bash
cd kas-retro
chmod +x setup_vps.sh
./setup_vps.sh
```

Edit file konfigurasi `/opt/kas-retro/.env`:

```bash
sudo nano /opt/kas-retro/.env
```

Isi minimal variabel berikut:
- `DASHBOARD_PIN=123456` (ganti dengan PIN Anda sendiri)
- `TELEGRAM_BOT_TOKEN=...`
- `GEMINI_API_KEY=...` (opsional)

Lalu restart kedua service:

```bash
sudo systemctl restart kas-retro-web kas-retro-bot
```

Kirim `/id` ke bot Telegram Anda, salin angka Chat ID ke `ALLOWED_TELEGRAM_IDS` di `.env`, lalu restart `kas-retro-bot` agar hanya akun Telegram Anda yang bisa mengirim struk:

```bash
sudo systemctl restart kas-retro-bot
```

### 3. Reverse Proxy HTTPS (Disarankan di VPS)
Jika dashboard dibuka lewat domain (misal `kas.domainanda.com`), pasang Caddy atau Nginx di depan `127.0.0.1:8787`, dan set `COOKIE_SECURE=true` serta `PUBLIC_BASE_URL=https://kas.domainanda.com` di `.env`.

Contoh **Caddyfile**:

```caddy
kas.domainanda.com {
    reverse_proxy 127.0.0.1:8787
}
```

Contoh blok **Nginx**:

```nginx
server {
    listen 443 ssl http2;
    server_name kas.domainanda.com;
    client_max_body_size 20M;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

Jika hanya diakses sementara lewat SSH tunnel dari laptop:

```bash
ssh -L 8787:127.0.0.1:8787 user@ip-vps-anda
```

Lalu buka `http://127.0.0.1:8787` di browser.

### 4. Backup Data
Semua catatan dan foto struk berada di folder `data/` (`/opt/kas-retro/data/`). Untuk backup aman SQLite tanpa menghentikan layanan:

```bash
sqlite3 /opt/kas-retro/data/kas_retro.db ".backup '/root/kas_retro_backup.db'"
tar -czf /root/kas_retro_receipts.tar.gz /opt/kas-retro/data/receipts
```
