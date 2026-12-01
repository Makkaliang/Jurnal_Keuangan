"""Entry point for the KAS RETRO Telegram receipt bot."""

import signal
import sys

from app.config import load_config
from app.db import FinanceDB
from app.telegram_bot import TelegramReceiptBot


def main() -> int:
    cfg = load_config()
    db = FinanceDB(
        cfg.db_path,
        default_budget_idr=cfg.default_budget_idr,
        tz_hours=cfg.timezone_offset_hours,
        backups_dir=cfg.backups_dir,
    )
    bot = TelegramReceiptBot(cfg, db)

    def _shutdown(_signum: int, _frame: object) -> None:
        bot.stop()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    bot.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
