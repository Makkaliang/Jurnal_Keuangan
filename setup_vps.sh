#!/usr/bin/env bash
# Installer otomatis VPS Ubuntu / Debian untuk KAS RETRO (web dashboard + bot Telegram 24/7)
set -euo pipefail

APP_DIR="/opt/kas-retro"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Memasang dependensi sistem ==="
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip sqlite3

echo "=== Menyalin aplikasi ke $APP_DIR ==="
sudo mkdir -p "$APP_DIR/data/receipts"
sudo cp -r "$SRC_DIR/app" "$SRC_DIR/web" "$SRC_DIR/tests" "$APP_DIR/"
sudo cp "$SRC_DIR/run_dashboard.py" "$SRC_DIR/run_bot.py" "$SRC_DIR/requirements.txt" "$SRC_DIR/.env.example" "$APP_DIR/"

if [ ! -f "$APP_DIR/.env" ]; then
  sudo cp "$SRC_DIR/.env.example" "$APP_DIR/.env"
  sudo chmod 600 "$APP_DIR/.env"
  echo ">>> PENTING: Edit $APP_DIR/.env untuk mengisi DASHBOARD_PIN, TELEGRAM_BOT_TOKEN, ALLOWED_TELEGRAM_IDS, dan GEMINI_API_KEY <<<"
fi

echo "=== Menyiapkan virtual environment Python ==="
sudo python3 -m venv "$APP_DIR/venv"
sudo "$APP_DIR/venv/bin/pip" install --upgrade pip || true

cat <<EOF | sudo tee /etc/systemd/system/kas-retro-web.service >/dev/null
[Unit]
Description=KAS RETRO Personal Finance Web Dashboard
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP_DIR/venv/bin/python $APP_DIR/run_dashboard.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat <<EOF | sudo tee /etc/systemd/system/kas-retro-bot.service >/dev/null
[Unit]
Description=KAS RETRO Telegram Receipt Bot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP_DIR/venv/bin/python $APP_DIR/run_bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable kas-retro-web kas-retro-bot
sudo systemctl restart kas-retro-web kas-retro-bot

echo ""
echo "Selesai. Langkah berikutnya:"
echo "1. Edit konfigurasi: sudo nano $APP_DIR/.env"
echo "2. Restart layanan : sudo systemctl restart kas-retro-web kas-retro-bot"
echo "3. Cek log web     : sudo journalctl -u kas-retro-web -f"
echo "4. Cek log bot     : sudo journalctl -u kas-retro-bot -f"
