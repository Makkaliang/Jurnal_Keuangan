"""Entry point for the KAS RETRO web dashboard server."""

import argparse
import signal
import sys
import threading

from app.auth import AuthManager
from app.config import load_config
from app.db import FinanceDB
from app.server import create_server
from app.telegram_bot import TelegramReceiptBot


def main() -> int:
    parser = argparse.ArgumentParser(description="KAS RETRO Personal Finance Dashboard Server")
    parser.add_argument("--with-bot", action="store_true", help="Jalankan bot Telegram di thread terpisah")
    args = parser.parse_args()

    cfg = load_config()
    db = FinanceDB(
        cfg.db_path,
        default_budget_idr=cfg.default_budget_idr,
        tz_hours=cfg.timezone_offset_hours,
        backups_dir=cfg.backups_dir,
    )
    auth = AuthManager(
        cfg.dashboard_pin,
        cfg.sessions_path,
        cookie_secure=cfg.cookie_secure,
        static_bearer_token=cfg.api_bearer_token,
    )
    server = create_server(cfg, db, auth)

    bot: TelegramReceiptBot | None = None
    if args.with_bot:
        if not cfg.telegram_bot_token:
            print("[WARN] --with-bot aktif tetapi TELEGRAM_BOT_TOKEN masih kosong.")
        else:
            bot = TelegramReceiptBot(cfg, db)
            t = threading.Thread(target=bot.run_forever, daemon=True)
            t.start()

    def _shutdown(_signum: int, _frame: object) -> None:
        if bot:
            bot.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    if not auth.pin_set:
        print("[WARN] DASHBOARD_PIN belum diatur (minimal 6 karakter). Semua akses data tertutup (fail-closed).")
    print(f"[WEB] KAS RETRO berjalan di http://{cfg.host}:{cfg.port}")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
