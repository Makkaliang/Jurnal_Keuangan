"""SQLite persistence layer with WAL mode, automatic pre-migration backups, and atomic wallet balances."""

import calendar
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Iterator


TARGET_SCHEMA_VERSION = 2
DEFAULT_WALLET_ID = "kas-utama"

DEFAULT_CATEGORIES = [
    ("makan", "Makan & Minum", 0, 1, "expense"),
    ("transport", "Transportasi", 0, 2, "expense"),
    ("belanja", "Belanja Harian", 0, 3, "expense"),
    ("tagihan", "Tagihan & Utilitas", 0, 4, "expense"),
    ("kesehatan", "Kesehatan", 0, 5, "expense"),
    ("hiburan", "Hiburan & Hobi", 0, 6, "expense"),
    ("kerja", "Kerja & VPS", 0, 7, "expense"),
    ("lainnya", "Lainnya", 0, 8, "expense"),
]

INCOME_CATEGORIES = [
    ("gaji", "Gaji", 0, 101, "income"),
    ("freelance", "Freelance & Bonus", 0, 102, "income"),
    ("dividen", "Dividen & Investasi", 0, 103, "income"),
]

SYSTEM_CATEGORIES = [
    ("transfer", "Pindah Saldo", 0, 999, "system"),
]

ALL_SEED_CATEGORIES = DEFAULT_CATEGORIES + INCOME_CATEGORIES + SYSTEM_CATEGORIES

PAYMENT_METHODS = ("QRIS", "Tunai", "Transfer", "Debit", "Kredit", "E-Wallet")
STATUS_VALUES = ("confirmed", "needs_review")
SOURCE_VALUES = ("telegram", "manual")
TX_TYPES = ("expense", "income", "transfer")
CATEGORY_KINDS = ("expense", "income", "system")
WALLET_TYPES = ("cash", "bank", "ewallet", "savings", "investment")
ACCOUNT_GROUPS = ("liquid", "invest")

SORT_CLAUSES = {
    "newest": "e.occurred_at DESC, e.id DESC",
    "oldest": "e.occurred_at ASC, e.id ASC",
    "highest": "e.amount_idr DESC, e.occurred_at DESC, e.id DESC",
    "lowest": "e.amount_idr ASC, e.occurred_at DESC, e.id DESC",
}


def validate_month_key(month_key: str | None, tz: timezone) -> str:
    if month_key and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month_key.strip()):
        return month_key.strip()
    return datetime.now(tz).strftime("%Y-%m")


def _shift_month(month_key: str, delta_months: int) -> str:
    year, month = (int(x) for x in month_key.split("-"))
    total = year * 12 + (month - 1) + delta_months
    new_year, new_month_zero = divmod(total, 12)
    return f"{new_year:04d}-{new_month_zero + 1:02d}"


def _safe_csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    # Prevent spreadsheet formula injection when CSV is opened in Excel/Sheets.
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def slugify_category(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned[:32] or "kategori"


def slugify_wallet(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned[:32] or "dompet"


class FinanceDB:
    """Thread-safe SQLite repository shared by the HTTP server and Telegram bot."""

    def __init__(
        self,
        db_path: Path,
        default_budget_idr: int = 0,
        tz_hours: int = 7,
        backups_dir: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backups_dir = Path(backups_dir) if backups_dir else (self.db_path.parent / "backups")
        self.default_budget_idr = max(0, int(default_budget_idr))
        self.tz = timezone(timedelta(hours=tz_hours))
        self._lock = threading.Lock()
        self.last_backup_path: Path | None = None
        self._init_schema()

    def _connect(self, *, isolation_level: str | None = "") -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=isolation_level,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        """Opens a read connection and guarantees explicit close on exit (prevents FD/lock leaks)."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _atomic_tx(self) -> Iterator[sqlite3.Connection]:
        """Serializes writers and wraps multi-statement SQLite mutations in BEGIN IMMEDIATE."""
        with self._lock:
            conn = self._connect(isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def _backup_db_unlocked(self, reason: str = "manual") -> Path:
        if not self.db_path.is_file() or self.db_path.stat().st_size == 0:
            raise FileNotFoundError("File database belum ada untuk dibackup.")

        self.backups_dir.mkdir(parents=True, exist_ok=True)
        safe_reason = re.sub(r"[^a-z0-9_-]+", "_", (reason or "manual").lower()).strip("_") or "manual"
        stamp = datetime.now(self.tz).strftime("%Y%m%d_%H%M%S")
        candidate = self.backups_dir / f"{self.db_path.stem}_{safe_reason}_{stamp}.db"
        counter = 1
        while candidate.exists():
            candidate = self.backups_dir / f"{self.db_path.stem}_{safe_reason}_{stamp}_{counter}.db"
            counter += 1

        src = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        dst = sqlite3.connect(str(candidate), timeout=10.0, check_same_thread=False)
        try:
            src.backup(dst)
            check_row = dst.execute("PRAGMA quick_check").fetchone()
            status = str(check_row[0]).lower() if check_row else ""
            if status != "ok":
                raise RuntimeError(f"Verifikasi backup SQLite gagal: {status}")
        except Exception:
            dst.close()
            try:
                candidate.unlink()
            except OSError:
                pass
            raise
        finally:
            try:
                dst.close()
            except Exception:
                pass
            src.close()

        if not candidate.is_file() or candidate.stat().st_size == 0:
            raise RuntimeError("File backup SQLite kosong setelah penyalinan.")

        try:
            os.chmod(candidate, 0o600)
        except OSError:
            pass

        self.last_backup_path = candidate
        return candidate

    def backup_database(self, reason: str = "manual") -> Path:
        """Creates a WAL-safe, quick_check-verified SQLite snapshot in backups_dir."""
        with self._lock:
            return self._backup_db_unlocked(reason=reason)

    def _init_schema(self) -> None:
        # Check before modifying whether an existing pre-v2 database needs automatic backup.
        with self._lock:
            pre_existing = self.db_path.is_file() and self.db_path.stat().st_size > 0
            needs_backup = False
            if pre_existing:
                probe = self._connect(isolation_level=None)
                try:
                    ver = int(probe.execute("PRAGMA user_version").fetchone()[0])
                    tables = {
                        r[0]
                        for r in probe.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    if ver < TARGET_SCHEMA_VERSION and "expenses" in tables:
                        needs_backup = True
                finally:
                    probe.close()

            if needs_backup:
                self._backup_db_unlocked(reason=f"pre_v{TARGET_SCHEMA_VERSION}")

            conn = self._connect(isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                now_iso = self._now_iso()

                # Base tables (idempotent for fresh and upgraded databases).
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS categories (
                        slug TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        budget_idr INTEGER NOT NULL DEFAULT 0,
                        sort_order INTEGER NOT NULL DEFAULT 100,
                        kind TEXT NOT NULL DEFAULT 'expense'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS wallets (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        wallet_type TEXT NOT NULL DEFAULT 'cash',
                        account_group TEXT NOT NULL DEFAULT 'liquid',
                        account_number TEXT NOT NULL DEFAULT '',
                        balance_idr INTEGER NOT NULL DEFAULT 0,
                        color TEXT NOT NULL DEFAULT '#86B39D',
                        icon TEXT NOT NULL DEFAULT 'wallet',
                        is_default INTEGER NOT NULL DEFAULT 0,
                        sort_order INTEGER NOT NULL DEFAULT 100,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS expenses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        occurred_at TEXT NOT NULL,
                        month_key TEXT NOT NULL,
                        amount_idr INTEGER NOT NULL,
                        merchant TEXT NOT NULL,
                        category_slug TEXT NOT NULL REFERENCES categories(slug),
                        payment_method TEXT NOT NULL DEFAULT 'Tunai',
                        notes TEXT NOT NULL DEFAULT '',
                        items_json TEXT NOT NULL DEFAULT '[]',
                        source TEXT NOT NULL DEFAULT 'manual',
                        status TEXT NOT NULL DEFAULT 'confirmed',
                        confidence REAL NOT NULL DEFAULT 1.0,
                        receipt_path TEXT NOT NULL DEFAULT '',
                        telegram_chat_id INTEGER,
                        telegram_message_id INTEGER,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        tx_type TEXT NOT NULL DEFAULT 'expense',
                        wallet_id TEXT REFERENCES wallets(id),
                        to_wallet_id TEXT REFERENCES wallets(id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS bot_edit_states (
                        chat_id INTEGER PRIMARY KEY,
                        expense_id INTEGER NOT NULL,
                        field TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )

                # Non-breaking ALTER TABLE upgrades for existing v1 tables.
                cat_cols = {r["name"] for r in conn.execute("PRAGMA table_info(categories)").fetchall()}
                if "kind" not in cat_cols:
                    conn.execute("ALTER TABLE categories ADD COLUMN kind TEXT NOT NULL DEFAULT 'expense'")
                conn.execute("UPDATE categories SET kind = 'expense' WHERE kind IS NULL OR kind = ''")

                exp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(expenses)").fetchall()}
                if "tx_type" not in exp_cols:
                    conn.execute("ALTER TABLE expenses ADD COLUMN tx_type TEXT NOT NULL DEFAULT 'expense'")
                if "wallet_id" not in exp_cols:
                    conn.execute("ALTER TABLE expenses ADD COLUMN wallet_id TEXT REFERENCES wallets(id)")
                if "to_wallet_id" not in exp_cols:
                    conn.execute("ALTER TABLE expenses ADD COLUMN to_wallet_id TEXT REFERENCES wallets(id)")

                # Seed default wallet if no wallets exist, and guarantee exactly one default wallet.
                wallet_count = int(conn.execute("SELECT COUNT(*) FROM wallets").fetchone()[0])
                if wallet_count == 0:
                    conn.execute(
                        """
                        INSERT INTO wallets (
                            id, name, wallet_type, account_group, account_number,
                            balance_idr, color, icon, is_default, sort_order, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            DEFAULT_WALLET_ID,
                            "Kas Utama",
                            "cash",
                            "liquid",
                            "",
                            0,
                            "#86B39D",
                            "wallet",
                            1,
                            1,
                            now_iso,
                            now_iso,
                        ),
                    )
                else:
                    has_default = conn.execute("SELECT id FROM wallets WHERE is_default = 1 LIMIT 1").fetchone()
                    if not has_default:
                        first_w = conn.execute("SELECT id FROM wallets ORDER BY sort_order ASC, created_at ASC LIMIT 1").fetchone()
                        if first_w:
                            conn.execute("UPDATE wallets SET is_default = 1 WHERE id = ?", (first_w["id"],))

                default_wallet_id = self._get_default_wallet_id(conn)

                # Seed expense, income, and system categories without overwriting user budgets/names.
                for slug, name, budget_idr, sort_order, kind in ALL_SEED_CATEGORIES:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO categories (slug, name, budget_idr, sort_order, kind)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (slug, name, budget_idr, sort_order, kind),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    ("monthly_budget_idr", str(self.default_budget_idr)),
                )

                # Backfill existing rows cleanly without modifying Kas Utama's 0 starting balance.
                conn.execute("UPDATE expenses SET tx_type = 'expense' WHERE tx_type IS NULL OR tx_type = ''")
                conn.execute(
                    "UPDATE expenses SET wallet_id = ? WHERE wallet_id IS NULL OR wallet_id = ''",
                    (default_wallet_id,),
                )

                # Indexes.
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_month ON expenses(month_key, occurred_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_cat ON expenses(month_key, category_slug)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_status ON expenses(month_key, status)")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_expenses_type_month ON expenses(tx_type, month_key, occurred_at DESC)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_wallet ON expenses(wallet_id, month_key)")

                conn.execute(f"PRAGMA user_version = {TARGET_SCHEMA_VERSION}")
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _get_default_wallet_id(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT id FROM wallets WHERE is_default = 1 ORDER BY sort_order ASC LIMIT 1").fetchone()
        if row:
            return str(row["id"])
        fallback = conn.execute("SELECT id FROM wallets ORDER BY sort_order ASC, created_at ASC LIMIT 1").fetchone()
        if fallback:
            return str(fallback["id"])
        return DEFAULT_WALLET_ID

    def _apply_wallet_effect(
        self,
        conn: sqlite3.Connection,
        *,
        tx_type: str,
        amount_idr: int,
        wallet_id: str | None,
        to_wallet_id: str | None,
        sign: int,
        now_iso: str,
    ) -> None:
        """Applies (+1) or reverses (-1) the balance effect of a transaction atomically."""
        amt = int(amount_idr)
        if amt == 0:
            return
        if tx_type == "expense" and wallet_id:
            conn.execute(
                "UPDATE wallets SET balance_idr = balance_idr + ?, updated_at = ? WHERE id = ?",
                (-amt * sign, now_iso, wallet_id),
            )
        elif tx_type == "income" and wallet_id:
            conn.execute(
                "UPDATE wallets SET balance_idr = balance_idr + ?, updated_at = ? WHERE id = ?",
                (amt * sign, now_iso, wallet_id),
            )
        elif tx_type == "transfer" and wallet_id and to_wallet_id:
            conn.execute(
                "UPDATE wallets SET balance_idr = balance_idr + ?, updated_at = ? WHERE id = ?",
                (-amt * sign, now_iso, wallet_id),
            )
            conn.execute(
                "UPDATE wallets SET balance_idr = balance_idr + ?, updated_at = ? WHERE id = ?",
                (amt * sign, now_iso, to_wallet_id),
            )

    def _normalize_occurred_at(self, raw_dt: str | None) -> tuple[str, str]:
        if raw_dt:
            text = raw_dt.strip()
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(text[:19], fmt)
                    aware = parsed.replace(tzinfo=self.tz)
                    return aware.isoformat(timespec="seconds"), aware.strftime("%Y-%m")
                except ValueError:
                    continue
            try:
                parsed_iso = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if parsed_iso.tzinfo is None:
                    parsed_iso = parsed_iso.replace(tzinfo=self.tz)
                else:
                    parsed_iso = parsed_iso.astimezone(self.tz)
                return parsed_iso.isoformat(timespec="seconds"), parsed_iso.strftime("%Y-%m")
            except ValueError:
                pass
        now = datetime.now(self.tz)
        return now.isoformat(timespec="seconds"), now.strftime("%Y-%m")

    def _row_to_wallet(self, row: sqlite3.Row) -> dict[str, Any]:
        bal = int(row["balance_idr"])
        wtype = str(row["wallet_type"])
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "wallet_type": wtype,
            "type": wtype,
            "account_group": str(row["account_group"]),
            "account_number": str(row["account_number"] or ""),
            "balance_idr": bal,
            "balance": bal,
            "color": str(row["color"] or "#86B39D"),
            "icon": str(row["icon"] or "wallet"),
            "is_default": bool(row["is_default"]),
            "sort_order": int(row["sort_order"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def _row_to_transaction(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            items = json.loads(data.get("items_json") or "[]")
            if not isinstance(items, list):
                items = []
        except json.JSONDecodeError:
            items = []
        data["items"] = items
        receipt_path = data.get("receipt_path") or ""
        data["receipt_url"] = f"/api/receipts/{receipt_path}" if receipt_path else ""
        tx_type = data.get("tx_type") or "expense"
        data["tx_type"] = tx_type
        data["type"] = tx_type
        data["title"] = data.get("merchant") or ""
        data["amount"] = int(data.get("amount_idr") or 0)
        data["date"] = str(data.get("occurred_at") or "")[:10]
        data["wallet_name"] = data.get("wallet_name") or ""
        data["to_wallet_name"] = data.get("to_wallet_name") or ""
        return data

    # ------------------------------------------------------------------
    # Wallets CRUD
    # ------------------------------------------------------------------
    def list_wallets(self) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM wallets ORDER BY is_default DESC, sort_order ASC, name ASC"
            ).fetchall()
        return [self._row_to_wallet(r) for r in rows]

    def get_wallet(self, wallet_id: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM wallets WHERE id = ?", (wallet_id.strip(),)).fetchone()
        return self._row_to_wallet(row) if row else None

    def get_wallet_totals(self) -> dict[str, int]:
        wallets = self.list_wallets()
        liquid = sum(w["balance_idr"] for w in wallets if w["account_group"] == "liquid")
        invest = sum(w["balance_idr"] for w in wallets if w["account_group"] == "invest")
        return {
            "total_balance_idr": liquid + invest,
            "liquid_balance_idr": liquid,
            "invest_balance_idr": invest,
        }

    def create_wallet(
        self,
        *,
        name: str,
        wallet_type: str = "cash",
        account_group: str | None = None,
        account_number: str = "",
        balance_idr: int = 0,
        color: str = "#86B39D",
        icon: str = "wallet",
        is_default: bool = False,
        wallet_id: str = "",
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()[:64]
        if not clean_name:
            raise ValueError("Nama dompet wajib diisi.")
        clean_type = (wallet_type or "cash").strip().lower()
        if clean_type not in WALLET_TYPES:
            raise ValueError(f"Tipe dompet tidak valid. Pilihan: {', '.join(WALLET_TYPES)}.")
        if account_group:
            clean_group = account_group.strip().lower()
            if clean_group not in ACCOUNT_GROUPS:
                raise ValueError("account_group harus 'liquid' atau 'invest'.")
        else:
            clean_group = "invest" if clean_type == "investment" else "liquid"

        clean_num = (account_number or "").strip()[:48]
        clean_bal = int(balance_idr)
        clean_color = (color or "#86B39D").strip()[:24]
        clean_icon = (icon or "wallet").strip()[:32]
        now_iso = self._now_iso()

        with self._atomic_tx() as conn:
            explicit_id = (wallet_id or "").strip()
            if explicit_id:
                final_id = slugify_wallet(explicit_id)
                exists = conn.execute("SELECT 1 FROM wallets WHERE id = ?", (final_id,)).fetchone()
                if exists:
                    raise ValueError(f"ID dompet '{final_id}' sudah digunakan.")
            else:
                base_id = slugify_wallet(clean_name)
                final_id = base_id
                suffix = 2
                while conn.execute("SELECT 1 FROM wallets WHERE id = ?", (final_id,)).fetchone():
                    final_id = f"{base_id[:28]}-{suffix}"
                    suffix += 1

            max_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM wallets").fetchone()
            next_order = int(max_row["m"]) + 1

            make_default = 1 if is_default else 0
            if make_default:
                conn.execute("UPDATE wallets SET is_default = 0")

            conn.execute(
                """
                INSERT INTO wallets (
                    id, name, wallet_type, account_group, account_number,
                    balance_idr, color, icon, is_default, sort_order, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    final_id,
                    clean_name,
                    clean_type,
                    clean_group,
                    clean_num,
                    clean_bal,
                    clean_color,
                    clean_icon,
                    make_default,
                    next_order,
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute("SELECT * FROM wallets WHERE id = ?", (final_id,)).fetchone()
        return self._row_to_wallet(row)

    def update_wallet(self, wallet_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        clean_id = (wallet_id or "").strip()
        with self._atomic_tx() as conn:
            existing = conn.execute("SELECT * FROM wallets WHERE id = ?", (clean_id,)).fetchone()
            if not existing:
                return None

            updates: dict[str, Any] = {}
            if "name" in fields:
                nm = str(fields["name"]).strip()[:64]
                if not nm:
                    raise ValueError("Nama dompet tidak boleh kosong.")
                updates["name"] = nm

            raw_type = fields.get("wallet_type", fields.get("type"))
            if raw_type is not None:
                wt = str(raw_type).strip().lower()
                if wt not in WALLET_TYPES:
                    raise ValueError(f"Tipe dompet tidak valid. Pilihan: {', '.join(WALLET_TYPES)}.")
                updates["wallet_type"] = wt
                if "account_group" not in fields:
                    updates["account_group"] = "invest" if wt == "investment" else "liquid"

            if "account_group" in fields and fields["account_group"] is not None:
                ag = str(fields["account_group"]).strip().lower()
                if ag not in ACCOUNT_GROUPS:
                    raise ValueError("account_group harus 'liquid' atau 'invest'.")
                updates["account_group"] = ag

            if "account_number" in fields:
                updates["account_number"] = str(fields["account_number"] or "").strip()[:48]

            if "balance_idr" in fields or "balance" in fields:
                raw_bal = fields.get("balance_idr", fields.get("balance"))
                try:
                    updates["balance_idr"] = int(raw_bal)
                except (TypeError, ValueError):
                    raise ValueError("Saldo dompet harus berupa angka bulat.")

            if "color" in fields and fields["color"]:
                updates["color"] = str(fields["color"]).strip()[:24]
            if "icon" in fields and fields["icon"]:
                updates["icon"] = str(fields["icon"]).strip()[:32]
            if "sort_order" in fields and fields["sort_order"] is not None:
                updates["sort_order"] = int(fields["sort_order"])

            if "is_default" in fields:
                want_default = bool(fields["is_default"])
                if want_default:
                    conn.execute("UPDATE wallets SET is_default = 0 WHERE id != ?", (clean_id,))
                    updates["is_default"] = 1
                elif existing["is_default"] == 1:
                    raise ValueError(
                        "Harus selalu ada satu dompet default. Jadikan dompet lain sebagai default terlebih dahulu."
                    )

            if updates:
                updates["updated_at"] = self._now_iso()
                assignments = ", ".join(f"{col} = ?" for col in updates)
                params = list(updates.values()) + [clean_id]
                conn.execute(f"UPDATE wallets SET {assignments} WHERE id = ?", params)

            row = conn.execute("SELECT * FROM wallets WHERE id = ?", (clean_id,)).fetchone()
        return self._row_to_wallet(row)

    def delete_wallet(self, wallet_id: str, *, reassign_default: bool = False) -> bool:
        clean_id = (wallet_id or "").strip()
        with self._atomic_tx() as conn:
            existing = conn.execute("SELECT * FROM wallets WHERE id = ?", (clean_id,)).fetchone()
            if not existing:
                return False
            if int(existing["is_default"]) == 1:
                raise ValueError(
                    "Dompet default tidak dapat dihapus. Pindahkan status default ke dompet lain terlebih dahulu."
                )
            total_wallets = int(conn.execute("SELECT COUNT(*) FROM wallets").fetchone()[0])
            if total_wallets <= 1:
                raise ValueError("Minimal harus ada satu dompet aktif.")

            ref_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM expenses WHERE wallet_id = ? OR to_wallet_id = ?",
                    (clean_id, clean_id),
                ).fetchone()[0]
            )
            if ref_count > 0:
                if not reassign_default:
                    raise ValueError(
                        "Dompet masih memiliki riwayat transaksi. Kirim ?reassign_default=1 untuk memindahkan transaksi ke dompet default sebelum menghapus."
                    )
                default_id = self._get_default_wallet_id(conn)
                conn.execute("UPDATE expenses SET wallet_id = ? WHERE wallet_id = ?", (default_id, clean_id))
                conn.execute("UPDATE expenses SET to_wallet_id = ? WHERE to_wallet_id = ?", (default_id, clean_id))

            conn.execute("DELETE FROM wallets WHERE id = ?", (clean_id,))
        return True

    # ------------------------------------------------------------------
    # Categories CRUD
    # ------------------------------------------------------------------
    def list_categories(self, kind: str = "expense") -> list[dict[str, Any]]:
        clean_kind = (kind or "expense").strip().lower()
        with self._read_conn() as conn:
            if clean_kind == "all":
                rows = conn.execute(
                    "SELECT slug, name, budget_idr, sort_order, kind FROM categories ORDER BY sort_order ASC, name ASC"
                ).fetchall()
            elif clean_kind in CATEGORY_KINDS:
                rows = conn.execute(
                    "SELECT slug, name, budget_idr, sort_order, kind FROM categories WHERE kind = ? ORDER BY sort_order ASC, name ASC",
                    (clean_kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT slug, name, budget_idr, sort_order, kind FROM categories WHERE kind = 'expense' ORDER BY sort_order ASC, name ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def upsert_category(
        self,
        slug: str,
        name: str,
        budget_idr: int = 0,
        kind: str | None = None,
    ) -> dict[str, Any]:
        clean_slug = slugify_category(slug or name)
        clean_name = name.strip()[:48]
        if not clean_name:
            raise ValueError("Nama kategori wajib diisi.")
        budget = max(0, int(budget_idr))
        clean_kind = kind.strip().lower() if kind else None
        if clean_kind is not None and clean_kind not in CATEGORY_KINDS:
            raise ValueError("kind kategori harus 'expense', 'income', atau 'system'.")

        with self._atomic_tx() as conn:
            existing = conn.execute("SELECT sort_order, kind FROM categories WHERE slug = ?", (clean_slug,)).fetchone()
            if existing:
                final_kind = clean_kind or str(existing["kind"] or "expense")
                conn.execute(
                    "UPDATE categories SET name = ?, budget_idr = ?, kind = ? WHERE slug = ?",
                    (clean_name, budget, final_kind, clean_slug),
                )
            else:
                final_kind = clean_kind or "expense"
                max_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM categories").fetchone()
                next_order = int(max_row["m"]) + 1
                conn.execute(
                    "INSERT INTO categories (slug, name, budget_idr, sort_order, kind) VALUES (?, ?, ?, ?, ?)",
                    (clean_slug, clean_name, budget, next_order, final_kind),
                )
            row = conn.execute(
                "SELECT slug, name, budget_idr, sort_order, kind FROM categories WHERE slug = ?",
                (clean_slug,),
            ).fetchone()
        return dict(row)

    def delete_category(self, slug: str) -> bool:
        clean_slug = slug.strip().lower()
        if clean_slug in ("lainnya", "transfer"):
            raise ValueError(f"Kategori default '{clean_slug}' tidak dapat dihapus.")
        with self._atomic_tx() as conn:
            exists = conn.execute("SELECT 1 FROM categories WHERE slug = ?", (clean_slug,)).fetchone()
            if not exists:
                return False
            conn.execute(
                "INSERT OR IGNORE INTO categories (slug, name, budget_idr, sort_order, kind) VALUES ('lainnya', 'Lainnya', 0, 999, 'expense')"
            )
            conn.execute("UPDATE expenses SET category_slug = 'lainnya' WHERE category_slug = ?", (clean_slug,))
            conn.execute("DELETE FROM categories WHERE slug = ?", (clean_slug,))
        return True

    # ------------------------------------------------------------------
    # Unified Transactions & Backward-Compatible Expense Methods
    # ------------------------------------------------------------------
    def _select_tx_sql(self, where_sql: str, order_sql: str = "", limit_sql: str = "") -> str:
        return f"""
            SELECT
                e.*,
                c.name AS category_name,
                w.name AS wallet_name,
                tw.name AS to_wallet_name
            FROM expenses e
            JOIN categories c ON c.slug = e.category_slug
            LEFT JOIN wallets w ON w.id = e.wallet_id
            LEFT JOIN wallets tw ON tw.id = e.to_wallet_id
            WHERE {where_sql}
            {order_sql}
            {limit_sql}
        """

    def create_transaction(
        self,
        *,
        tx_type: str = "expense",
        amount_idr: int,
        merchant: str,
        category_slug: str = "",
        wallet_id: str | None = None,
        to_wallet_id: str | None = None,
        payment_method: str = "Tunai",
        notes: str = "",
        items: list[dict[str, Any]] | None = None,
        source: str = "manual",
        status: str = "confirmed",
        confidence: float = 1.0,
        receipt_path: str = "",
        occurred_at: str | None = None,
        telegram_chat_id: int | None = None,
        telegram_message_id: int | None = None,
    ) -> dict[str, Any]:
        clean_type = (tx_type or "expense").strip().lower()
        if clean_type not in TX_TYPES:
            raise ValueError("Tipe transaksi harus 'expense', 'income', atau 'transfer'.")

        amt = max(0, int(amount_idr))
        default_title = {"expense": "Pengeluaran", "income": "Pemasukan", "transfer": "Pindah Saldo"}[clean_type]
        clean_merchant = (merchant or "").strip()[:120] or default_title
        clean_payment = (payment_method or ("Transfer" if clean_type == "transfer" else "Tunai")).strip()[:32]
        clean_notes = (notes or "").strip()[:500]
        clean_source = source if source in SOURCE_VALUES else "manual"
        clean_status = status if status in STATUS_VALUES else "confirmed"
        clean_conf = max(0.0, min(1.0, float(confidence)))
        occ_iso, month_key = self._normalize_occurred_at(occurred_at)
        now_iso = self._now_iso()
        items_json = json.dumps(items or [], ensure_ascii=False)

        with self._atomic_tx() as conn:
            final_wallet_id = (wallet_id or "").strip() or self._get_default_wallet_id(conn)
            src_wallet = conn.execute("SELECT id, name FROM wallets WHERE id = ?", (final_wallet_id,)).fetchone()
            if not src_wallet:
                raise ValueError(f"Dompet '{final_wallet_id}' tidak ditemukan.")

            final_to_wallet_id: str | None = None
            if clean_type == "transfer":
                if amt <= 0:
                    raise ValueError("Nominal transfer harus lebih besar dari Rp 0.")
                cand_to = (to_wallet_id or "").strip()
                if not cand_to:
                    raise ValueError("Dompet tujuan (to_wallet_id) wajib diisi untuk transfer.")
                if cand_to == final_wallet_id:
                    raise ValueError("Dompet asal dan tujuan tidak boleh sama.")
                dst_wallet = conn.execute("SELECT id, name FROM wallets WHERE id = ?", (cand_to,)).fetchone()
                if not dst_wallet:
                    raise ValueError(f"Dompet tujuan '{cand_to}' tidak ditemukan.")
                final_to_wallet_id = cand_to
                final_cat = "transfer"
            else:
                req_cat = (category_slug or "").strip().lower()
                if req_cat:
                    cat_row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (req_cat,)).fetchone()
                    if cat_row:
                        final_cat = str(cat_row["slug"])
                    else:
                        final_cat = "gaji" if clean_type == "income" else "lainnya"
                else:
                    final_cat = "gaji" if clean_type == "income" else "lainnya"

            cur = conn.execute(
                """
                INSERT INTO expenses (
                    occurred_at, month_key, amount_idr, merchant, category_slug,
                    payment_method, notes, items_json, source, status, confidence,
                    receipt_path, telegram_chat_id, telegram_message_id,
                    created_at, updated_at, tx_type, wallet_id, to_wallet_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    occ_iso,
                    month_key,
                    amt,
                    clean_merchant,
                    final_cat,
                    clean_payment,
                    clean_notes,
                    items_json,
                    clean_source,
                    clean_status,
                    clean_conf,
                    (receipt_path or "").strip(),
                    telegram_chat_id,
                    telegram_message_id,
                    now_iso,
                    now_iso,
                    clean_type,
                    final_wallet_id,
                    final_to_wallet_id,
                ),
            )
            tx_id = int(cur.lastrowid)
            self._apply_wallet_effect(
                conn,
                tx_type=clean_type,
                amount_idr=amt,
                wallet_id=final_wallet_id,
                to_wallet_id=final_to_wallet_id,
                sign=1,
                now_iso=now_iso,
            )
            row = conn.execute(self._select_tx_sql("e.id = ?"), (tx_id,)).fetchone()
        return self._row_to_transaction(row)

    def create_expense(
        self,
        *,
        amount_idr: int,
        merchant: str,
        category_slug: str = "lainnya",
        payment_method: str = "Tunai",
        notes: str = "",
        items: list[dict[str, Any]] | None = None,
        source: str = "manual",
        status: str = "confirmed",
        confidence: float = 1.0,
        receipt_path: str = "",
        occurred_at: str | None = None,
        telegram_chat_id: int | None = None,
        telegram_message_id: int | None = None,
        wallet_id: str | None = None,
    ) -> dict[str, Any]:
        return self.create_transaction(
            tx_type="expense",
            amount_idr=amount_idr,
            merchant=merchant,
            category_slug=category_slug,
            wallet_id=wallet_id,
            payment_method=payment_method,
            notes=notes,
            items=items,
            source=source,
            status=status,
            confidence=confidence,
            receipt_path=receipt_path,
            occurred_at=occurred_at,
            telegram_chat_id=telegram_chat_id,
            telegram_message_id=telegram_message_id,
        )

    def create_transfer(
        self,
        *,
        from_wallet_id: str,
        to_wallet_id: str,
        amount_idr: int,
        notes: str = "",
        occurred_at: str | None = None,
        source: str = "manual",
    ) -> dict[str, Any]:
        src = self.get_wallet(from_wallet_id)
        if not src:
            raise ValueError(f"Dompet asal '{from_wallet_id}' tidak ditemukan.")
        dst = self.get_wallet(to_wallet_id)
        if not dst:
            raise ValueError(f"Dompet tujuan '{to_wallet_id}' tidak ditemukan.")
        tx = self.create_transaction(
            tx_type="transfer",
            amount_idr=amount_idr,
            merchant=f"Transfer {src['name']} ke {dst['name']}",
            category_slug="transfer",
            wallet_id=src["id"],
            to_wallet_id=dst["id"],
            payment_method="Transfer",
            notes=notes,
            source=source,
            status="confirmed",
            occurred_at=occurred_at,
        )
        return {
            "transaction": tx,
            "from_wallet": self.get_wallet(src["id"]),
            "to_wallet": self.get_wallet(dst["id"]),
        }

    def get_transaction(self, tx_id: int) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(self._select_tx_sql("e.id = ?"), (int(tx_id),)).fetchone()
        return self._row_to_transaction(row) if row else None

    def get_expense(self, expense_id: int) -> dict[str, Any] | None:
        return self.get_transaction(expense_id)

    def update_transaction(self, tx_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        with self._atomic_tx() as conn:
            existing = conn.execute("SELECT * FROM expenses WHERE id = ?", (int(tx_id),)).fetchone()
            if not existing:
                return None

            old_type = str(existing["tx_type"] or "expense")
            old_amount = int(existing["amount_idr"])
            old_wallet = existing["wallet_id"]
            old_to_wallet = existing["to_wallet_id"]

            new_type = old_type
            raw_type = fields.get("tx_type", fields.get("type"))
            if raw_type is not None:
                cand_type = str(raw_type).strip().lower()
                if cand_type not in TX_TYPES:
                    raise ValueError("Tipe transaksi harus 'expense', 'income', atau 'transfer'.")
                new_type = cand_type

            new_amount = old_amount
            if "amount_idr" in fields or "amount" in fields:
                raw_amt = fields.get("amount_idr", fields.get("amount"))
                new_amount = max(0, int(raw_amt))

            new_wallet = old_wallet
            if "wallet_id" in fields and fields["wallet_id"]:
                cand_w = str(fields["wallet_id"]).strip()
                if not conn.execute("SELECT 1 FROM wallets WHERE id = ?", (cand_w,)).fetchone():
                    raise ValueError(f"Dompet '{cand_w}' tidak ditemukan.")
                new_wallet = cand_w

            new_to_wallet = old_to_wallet
            if "to_wallet_id" in fields:
                raw_to = fields["to_wallet_id"]
                if raw_to:
                    cand_to = str(raw_to).strip()
                    if not conn.execute("SELECT 1 FROM wallets WHERE id = ?", (cand_to,)).fetchone():
                        raise ValueError(f"Dompet tujuan '{cand_to}' tidak ditemukan.")
                    new_to_wallet = cand_to
                else:
                    new_to_wallet = None

            if new_type == "transfer":
                if not new_to_wallet or new_to_wallet == new_wallet:
                    raise ValueError("Transfer memerlukan dompet asal dan tujuan yang berbeda.")
            else:
                new_to_wallet = None

            updates: dict[str, Any] = {
                "tx_type": new_type,
                "amount_idr": new_amount,
                "wallet_id": new_wallet,
                "to_wallet_id": new_to_wallet,
            }

            raw_merchant = fields.get("merchant", fields.get("title"))
            if raw_merchant is not None:
                updates["merchant"] = str(raw_merchant).strip()[:120] or existing["merchant"]
            if "payment_method" in fields:
                updates["payment_method"] = str(fields["payment_method"]).strip()[:32] or "Tunai"
            if "notes" in fields:
                updates["notes"] = str(fields["notes"]).strip()[:500]
            if "status" in fields and fields["status"] in STATUS_VALUES:
                updates["status"] = fields["status"]
            if "items" in fields and isinstance(fields["items"], list):
                updates["items_json"] = json.dumps(fields["items"], ensure_ascii=False)
            if "receipt_path" in fields:
                updates["receipt_path"] = str(fields["receipt_path"] or "").strip()

            raw_dt = fields.get("occurred_at") or fields.get("date")
            if raw_dt:
                occ_iso, mkey = self._normalize_occurred_at(str(raw_dt))
                updates["occurred_at"] = occ_iso
                updates["month_key"] = mkey

            if new_type == "transfer":
                updates["category_slug"] = "transfer"
            elif "category_slug" in fields and fields["category_slug"]:
                cat = str(fields["category_slug"]).strip().lower()
                cat_row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (cat,)).fetchone()
                if cat_row:
                    updates["category_slug"] = str(cat_row["slug"])

            now_iso = self._now_iso()
            updates["updated_at"] = now_iso

            balance_changed = (
                old_type != new_type
                or old_amount != new_amount
                or old_wallet != new_wallet
                or old_to_wallet != new_to_wallet
            )

            if balance_changed:
                self._apply_wallet_effect(
                    conn,
                    tx_type=old_type,
                    amount_idr=old_amount,
                    wallet_id=old_wallet,
                    to_wallet_id=old_to_wallet,
                    sign=-1,
                    now_iso=now_iso,
                )

            assignments = ", ".join(f"{col} = ?" for col in updates)
            params = list(updates.values()) + [int(tx_id)]
            conn.execute(f"UPDATE expenses SET {assignments} WHERE id = ?", params)

            if balance_changed:
                self._apply_wallet_effect(
                    conn,
                    tx_type=new_type,
                    amount_idr=new_amount,
                    wallet_id=new_wallet,
                    to_wallet_id=new_to_wallet,
                    sign=1,
                    now_iso=now_iso,
                )

            row = conn.execute(self._select_tx_sql("e.id = ?"), (int(tx_id),)).fetchone()
        return self._row_to_transaction(row)

    def update_expense(self, expense_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        return self.update_transaction(expense_id, fields)

    def delete_transaction(self, tx_id: int) -> str | None:
        with self._atomic_tx() as conn:
            row = conn.execute(
                "SELECT tx_type, amount_idr, wallet_id, to_wallet_id, receipt_path FROM expenses WHERE id = ?",
                (int(tx_id),),
            ).fetchone()
            if not row:
                return None

            now_iso = self._now_iso()
            self._apply_wallet_effect(
                conn,
                tx_type=str(row["tx_type"] or "expense"),
                amount_idr=int(row["amount_idr"]),
                wallet_id=row["wallet_id"],
                to_wallet_id=row["to_wallet_id"],
                sign=-1,
                now_iso=now_iso,
            )
            conn.execute("DELETE FROM expenses WHERE id = ?", (int(tx_id),))
            conn.execute("DELETE FROM bot_edit_states WHERE expense_id = ?", (int(tx_id),))
            return str(row["receipt_path"] or "")

    def delete_expense(self, expense_id: int) -> str | None:
        return self.delete_transaction(expense_id)

    def list_transactions(
        self,
        *,
        month_key: str | None = None,
        tx_type: str = "",
        search: str = "",
        category: str = "",
        wallet_id: str = "",
        payment_method: str = "",
        source: str = "",
        status: str = "",
        sort_by: str = "newest",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        where: list[str] = ["1=1"]
        params: list[Any] = []

        if (month_key or "").strip().lower() != "all":
            mkey = validate_month_key(month_key, self.tz)
            where.append("e.month_key = ?")
            params.append(mkey)

        clean_type = (tx_type or "").strip().lower()
        if clean_type in TX_TYPES:
            where.append("e.tx_type = ?")
            params.append(clean_type)

        q = (search or "").strip()
        if q:
            like = f"%{q}%"
            where.append("(e.merchant LIKE ? OR e.notes LIKE ? OR c.name LIKE ? OR COALESCE(w.name, '') LIKE ?)")
            params.extend([like, like, like, like])
        if category:
            where.append("e.category_slug = ?")
            params.append(category.strip().lower())
        if wallet_id:
            wid = wallet_id.strip()
            where.append("(e.wallet_id = ? OR e.to_wallet_id = ?)")
            params.extend([wid, wid])
        if payment_method:
            where.append("LOWER(e.payment_method) = LOWER(?)")
            params.append(payment_method.strip())
        if source in SOURCE_VALUES:
            where.append("e.source = ?")
            params.append(source)
        if status in STATUS_VALUES:
            where.append("e.status = ?")
            params.append(status)

        order_sql = f"ORDER BY {SORT_CLAUSES.get(sort_by, SORT_CLAUSES['newest'])}"
        safe_limit = max(1, min(1000, int(limit)))
        params.append(safe_limit)

        sql = self._select_tx_sql(" AND ".join(where), order_sql=order_sql, limit_sql="LIMIT ?")
        with self._read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_transaction(r) for r in rows]

    def list_expenses(
        self,
        *,
        month_key: str | None = None,
        search: str = "",
        category: str = "",
        payment_method: str = "",
        source: str = "",
        status: str = "",
        sort_by: str = "newest",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        return self.list_transactions(
            month_key=month_key,
            tx_type="expense",
            search=search,
            category=category,
            payment_method=payment_method,
            source=source,
            status=status,
            sort_by=sort_by,
            limit=limit,
        )

    # ------------------------------------------------------------------
    # Settings, Budgets, Summary & Trends
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        with self._read_conn() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}
        return {
            "monthly_budget_idr": max(0, int(raw.get("monthly_budget_idr", self.default_budget_idr) or 0)),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        if "monthly_budget_idr" in updates:
            val = max(0, int(updates["monthly_budget_idr"]))
            with self._atomic_tx() as conn:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('monthly_budget_idr', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(val),),
                )
        return self.get_settings()

    def get_budgets(self, month_key: str | None = None) -> dict[str, Any]:
        mkey = validate_month_key(month_key, self.tz)
        settings = self.get_settings()
        monthly_budget = settings["monthly_budget_idr"]

        with self._read_conn() as conn:
            total_spent = int(
                conn.execute(
                    "SELECT COALESCE(SUM(amount_idr), 0) FROM expenses WHERE month_key = ? AND tx_type = 'expense'",
                    (mkey,),
                ).fetchone()[0]
            )
            cat_rows = conn.execute(
                """
                SELECT
                    c.slug,
                    c.name,
                    c.budget_idr,
                    COALESCE(SUM(e.amount_idr), 0) AS spent_idr,
                    COUNT(e.id) AS tx_count
                FROM categories c
                LEFT JOIN expenses e
                    ON e.category_slug = c.slug
                    AND e.month_key = ?
                    AND e.tx_type = 'expense'
                WHERE c.kind = 'expense'
                GROUP BY c.slug, c.name, c.budget_idr, c.sort_order
                ORDER BY c.sort_order ASC, c.name ASC
                """,
                (mkey,),
            ).fetchall()

        categories = []
        total_cat_budget = 0
        for r in cat_rows:
            spent = int(r["spent_idr"])
            cbudget = int(r["budget_idr"])
            total_cat_budget += cbudget
            categories.append(
                {
                    "slug": str(r["slug"]),
                    "name": str(r["name"]),
                    "budget_idr": cbudget,
                    "spent_idr": spent,
                    "remaining_idr": (cbudget - spent) if cbudget > 0 else None,
                    "tx_count": int(r["tx_count"]),
                    "share_pct": round((spent / total_spent) * 100.0, 1) if total_spent > 0 else 0.0,
                    "budget_pct": round((spent / cbudget) * 100.0, 1) if cbudget > 0 else None,
                }
            )

        return {
            "month_key": mkey,
            "monthly_budget_idr": monthly_budget,
            "total_category_budget_idr": total_cat_budget,
            "total_spent_idr": total_spent,
            "remaining_budget_idr": (monthly_budget - total_spent) if monthly_budget > 0 else None,
            "categories": categories,
        }

    def update_budgets(self, payload: dict[str, Any], month_key: str | None = None) -> dict[str, Any]:
        with self._atomic_tx() as conn:
            if "monthly_budget_idr" in payload and payload["monthly_budget_idr"] is not None:
                val = max(0, int(payload["monthly_budget_idr"]))
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('monthly_budget_idr', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(val),),
                )

            single_slug = str(payload.get("category_slug", payload.get("slug", "")) or "").strip().lower()
            if single_slug and ("budget_idr" in payload or "limit" in payload):
                raw_lim = payload.get("budget_idr", payload.get("limit"))
                lim = max(0, int(raw_lim))
                exists = conn.execute(
                    "SELECT 1 FROM categories WHERE slug = ? AND kind = 'expense'", (single_slug,)
                ).fetchone()
                if not exists:
                    raise ValueError(f"Kategori pengeluaran '{single_slug}' tidak ditemukan.")
                conn.execute("UPDATE categories SET budget_idr = ? WHERE slug = ?", (lim, single_slug))

            batch = payload.get("categories")
            if isinstance(batch, list):
                for item in batch:
                    if not isinstance(item, dict):
                        continue
                    cslug = str(item.get("slug", item.get("category_slug", "")) or "").strip().lower()
                    if not cslug:
                        continue
                    raw_lim = item.get("budget_idr", item.get("limit"))
                    if raw_lim is None:
                        continue
                    lim = max(0, int(raw_lim))
                    exists = conn.execute(
                        "SELECT 1 FROM categories WHERE slug = ? AND kind = 'expense'", (cslug,)
                    ).fetchone()
                    if not exists:
                        raise ValueError(f"Kategori pengeluaran '{cslug}' tidak ditemukan.")
                    conn.execute("UPDATE categories SET budget_idr = ? WHERE slug = ?", (lim, cslug))

        return self.get_budgets(month_key)

    def get_six_month_trends(self, month_key: str | None = None) -> list[dict[str, Any]]:
        end_mkey = validate_month_key(month_key, self.tz)
        months = [_shift_month(end_mkey, offset) for offset in range(-5, 1)]
        placeholders = ",".join("?" for _ in months)
        with self._read_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    month_key,
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount_idr ELSE 0 END), 0) AS expense_idr,
                    COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount_idr ELSE 0 END), 0) AS income_idr,
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN 1 ELSE 0 END), 0) AS expense_count,
                    COUNT(*) AS total_count
                FROM expenses
                WHERE month_key IN ({placeholders})
                GROUP BY month_key
                """,
                months,
            ).fetchall()
        row_map = {
            r["month_key"]: (
                int(r["expense_idr"]),
                int(r["income_idr"]),
                int(r["expense_count"]),
                int(r["total_count"]),
            )
            for r in rows
        }
        result = []
        for m in months:
            exp, inc, exp_cnt, tot_cnt = row_map.get(m, (0, 0, 0, 0))
            result.append(
                {
                    "month_key": m,
                    "total_idr": exp,
                    "expense_idr": exp,
                    "income_idr": inc,
                    "net_idr": inc - exp,
                    "tx_count": exp_cnt,
                    "total_tx_count": tot_cnt,
                }
            )
        return result

    def get_month_summary(self, month_key: str | None = None) -> dict[str, Any]:
        mkey = validate_month_key(month_key, self.tz)
        prev_mkey = _shift_month(mkey, -1)
        year, month = (int(x) for x in mkey.split("-"))
        days_in_month = calendar.monthrange(year, month)[1]
        today = datetime.now(self.tz)
        current_mkey = today.strftime("%Y-%m")
        if mkey == current_mkey:
            remaining_days = max(1, days_in_month - today.day + 1)
        elif mkey > current_mkey:
            remaining_days = days_in_month
        else:
            remaining_days = 1

        settings = self.get_settings()
        monthly_budget = settings["monthly_budget_idr"]

        with self._read_conn() as conn:
            totals_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount_idr ELSE 0 END), 0) AS total_spent,
                    COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount_idr ELSE 0 END), 0) AS total_income,
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN 1 ELSE 0 END), 0) AS expense_count,
                    COALESCE(SUM(CASE WHEN tx_type = 'income' THEN 1 ELSE 0 END), 0) AS income_count,
                    COALESCE(SUM(CASE WHEN tx_type = 'transfer' THEN 1 ELSE 0 END), 0) AS transfer_count,
                    COUNT(*) AS total_tx_count,
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' AND status = 'needs_review' THEN 1 ELSE 0 END), 0) AS needs_review_count,
                    COALESCE(SUM(CASE WHEN tx_type = 'expense' AND status = 'confirmed' THEN 1 ELSE 0 END), 0) AS confirmed_count,
                    COALESCE(SUM(CASE WHEN receipt_path != '' THEN 1 ELSE 0 END), 0) AS receipt_count
                FROM expenses
                WHERE month_key = ?
                """,
                (mkey,),
            ).fetchone()

            prev_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(amount_idr), 0) AS total_spent,
                    COUNT(*) AS tx_count
                FROM expenses
                WHERE month_key = ? AND tx_type = 'expense'
                """,
                (prev_mkey,),
            ).fetchone()

            cat_rows = conn.execute(
                """
                SELECT
                    c.slug,
                    c.name,
                    c.budget_idr,
                    COALESCE(SUM(e.amount_idr), 0) AS spent_idr,
                    COUNT(e.id) AS tx_count
                FROM categories c
                LEFT JOIN expenses e
                    ON e.category_slug = c.slug
                    AND e.month_key = ?
                    AND e.tx_type = 'expense'
                WHERE c.kind = 'expense'
                GROUP BY c.slug, c.name, c.budget_idr, c.sort_order
                ORDER BY spent_idr DESC, c.sort_order ASC
                """,
                (mkey,),
            ).fetchall()

            daily_rows = conn.execute(
                """
                SELECT
                    substr(occurred_at, 1, 10) AS day_date,
                    COALESCE(SUM(amount_idr), 0) AS total_idr,
                    COUNT(*) AS tx_count
                FROM expenses
                WHERE month_key = ? AND tx_type = 'expense'
                GROUP BY substr(occurred_at, 1, 10)
                """,
                (mkey,),
            ).fetchall()

        total_spent = int(totals_row["total_spent"])
        total_income = int(totals_row["total_income"])
        expense_count = int(totals_row["expense_count"])
        income_count = int(totals_row["income_count"])
        transfer_count = int(totals_row["transfer_count"])
        total_tx_count = int(totals_row["total_tx_count"])
        prev_total = int(prev_row["total_spent"])
        prev_count = int(prev_row["tx_count"])

        delta_pct = None
        if prev_count > 0 and prev_total > 0:
            delta_pct = round(((total_spent - prev_total) / prev_total) * 100.0, 1)

        remaining_budget = monthly_budget - total_spent if monthly_budget > 0 else None
        daily_allowance = (
            max(0, remaining_budget) // remaining_days
            if remaining_budget is not None
            else None
        )

        net_cashflow = total_income - total_spent
        saving_ratio_pct = (
            round(max(0.0, min(100.0, ((total_income - total_spent) / total_income) * 100.0)), 1)
            if total_income > 0
            else 0.0
        )

        daily_map = {r["day_date"]: (int(r["total_idr"]), int(r["tx_count"])) for r in daily_rows}
        daily_series = []
        for day_num in range(1, days_in_month + 1):
            date_str = f"{mkey}-{day_num:02d}"
            amt, cnt = daily_map.get(date_str, (0, 0))
            daily_series.append({"day": day_num, "date": date_str, "total_idr": amt, "tx_count": cnt})

        categories = []
        for r in cat_rows:
            spent = int(r["spent_idr"])
            cbudget = int(r["budget_idr"])
            pct_total = round((spent / total_spent) * 100.0, 1) if total_spent > 0 else 0.0
            categories.append(
                {
                    "slug": str(r["slug"]),
                    "name": str(r["name"]),
                    "budget_idr": cbudget,
                    "spent_idr": spent,
                    "tx_count": int(r["tx_count"]),
                    "share_pct": pct_total,
                    "budget_pct": round((spent / cbudget) * 100.0, 1) if cbudget > 0 else None,
                }
            )

        category_breakdown = [c for c in categories if c["spent_idr"] > 0]
        wallets = self.list_wallets()
        liquid_bal = sum(w["balance_idr"] for w in wallets if w["account_group"] == "liquid")
        invest_bal = sum(w["balance_idr"] for w in wallets if w["account_group"] == "invest")
        cashflow_6m = self.get_six_month_trends(mkey)

        return {
            "month_key": mkey,
            "prev_month_key": prev_mkey,
            "total_spent_idr": total_spent,
            "total_expense_idr": total_spent,
            "total_income_idr": total_income,
            "net_cashflow_idr": net_cashflow,
            "saving_ratio_pct": saving_ratio_pct,
            "total_balance_idr": liquid_bal + invest_bal,
            "liquid_balance_idr": liquid_bal,
            "invest_balance_idr": invest_bal,
            "tx_count": expense_count,
            "expense_count": expense_count,
            "income_count": income_count,
            "transfer_count": transfer_count,
            "total_tx_count": total_tx_count,
            "needs_review_count": int(totals_row["needs_review_count"]),
            "confirmed_count": int(totals_row["confirmed_count"]),
            "receipt_count": int(totals_row["receipt_count"]),
            "monthly_budget_idr": monthly_budget,
            "remaining_budget_idr": remaining_budget,
            "daily_allowance_idr": daily_allowance,
            "remaining_days": remaining_days,
            "prev_month_total_idr": prev_total if prev_count > 0 else None,
            "prev_month_tx_count": prev_count,
            "delta_pct": delta_pct,
            "wallets": wallets,
            "cashflow_6m": cashflow_6m,
            "categories": categories,
            "category_breakdown": category_breakdown,
            "daily": daily_series,
        }

    def get_day_summary(self, date_str: str | None = None) -> dict[str, Any]:
        target = date_str or datetime.now(self.tz).strftime("%Y-%m-%d")
        sql = self._select_tx_sql(
            "substr(e.occurred_at, 1, 10) = ? AND e.tx_type = 'expense'",
            order_sql="ORDER BY e.occurred_at DESC, e.id DESC",
        )
        with self._read_conn() as conn:
            rows = conn.execute(sql, (target,)).fetchall()
        items = [self._row_to_transaction(r) for r in rows]
        return {
            "date": target,
            "total_spent_idr": sum(int(x["amount_idr"]) for x in items),
            "tx_count": len(items),
            "expenses": items,
        }

    def search_recent(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        like = f"%{query.strip()}%"
        sql = self._select_tx_sql(
            "(e.merchant LIKE ? OR e.notes LIKE ? OR c.name LIKE ?)",
            order_sql="ORDER BY e.occurred_at DESC, e.id DESC",
            limit_sql="LIMIT ?",
        )
        with self._read_conn() as conn:
            rows = conn.execute(sql, (like, like, like, max(1, min(30, int(limit))))).fetchall()
        return [self._row_to_transaction(r) for r in rows]

    def get_last_expense_for_chat(self, chat_id: int) -> dict[str, Any] | None:
        sql = self._select_tx_sql(
            "e.telegram_chat_id = ?",
            order_sql="ORDER BY e.id DESC",
            limit_sql="LIMIT 1",
        )
        with self._read_conn() as conn:
            row = conn.execute(sql, (int(chat_id),)).fetchone()
        return self._row_to_transaction(row) if row else None

    def set_bot_edit_state(self, chat_id: int, expense_id: int, field: str) -> None:
        with self._atomic_tx() as conn:
            conn.execute(
                """
                INSERT INTO bot_edit_states (chat_id, expense_id, field, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    expense_id = excluded.expense_id,
                    field = excluded.field,
                    updated_at = excluded.updated_at
                """,
                (int(chat_id), int(expense_id), field, self._now_iso()),
            )

    def get_bot_edit_state(self, chat_id: int) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT chat_id, expense_id, field, updated_at FROM bot_edit_states WHERE chat_id = ?",
                (int(chat_id),),
            ).fetchone()
        return dict(row) if row else None

    def clear_bot_edit_state(self, chat_id: int) -> None:
        with self._atomic_tx() as conn:
            conn.execute("DELETE FROM bot_edit_states WHERE chat_id = ?", (int(chat_id),))

    def get_stats(self) -> dict[str, int]:
        with self._read_conn() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_expenses,
                    COALESCE(SUM(CASE WHEN receipt_path != '' THEN 1 ELSE 0 END), 0) AS total_receipts
                FROM expenses
                """
            ).fetchone()
            wallet_count = int(conn.execute("SELECT COUNT(*) FROM wallets").fetchone()[0])
            schema_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        db_size = self.db_path.stat().st_size if self.db_path.is_file() else 0
        return {
            "total_expenses": int(row["total_expenses"]),
            "total_receipts": int(row["total_receipts"]),
            "total_wallets": wallet_count,
            "schema_version": schema_ver,
            "db_size_bytes": int(db_size),
        }

    def export_month_csv(self, month_key: str | None = None) -> str:
        rows = self.list_transactions(month_key=month_key, sort_by="oldest", limit=1000)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "ID",
                "Tanggal (WIB)",
                "Tipe",
                "Merchant",
                "Kategori",
                "Dompet",
                "Dompet Tujuan",
                "Metode Bayar",
                "Nominal (IDR)",
                "Sumber",
                "Status",
                "Catatan",
                "File Struk",
            ]
        )
        for item in rows:
            writer.writerow(
                [
                    item["id"],
                    _safe_csv_cell(item["occurred_at"]),
                    _safe_csv_cell(item["tx_type"]),
                    _safe_csv_cell(item["merchant"]),
                    _safe_csv_cell(item["category_name"]),
                    _safe_csv_cell(item["wallet_name"]),
                    _safe_csv_cell(item["to_wallet_name"]),
                    _safe_csv_cell(item["payment_method"]),
                    item["amount_idr"],
                    _safe_csv_cell(item["source"]),
                    _safe_csv_cell(item["status"]),
                    _safe_csv_cell(item["notes"]),
                    _safe_csv_cell(item["receipt_path"]),
                ]
            )
        return buf.getvalue()
