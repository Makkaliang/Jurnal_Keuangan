"""SQLite persistence layer with WAL mode for concurrent web and Telegram access."""

import calendar
import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any


DEFAULT_CATEGORIES = [
    ("makan", "Makan & Minum", 0, 1),
    ("transport", "Transportasi", 0, 2),
    ("belanja", "Belanja Harian", 0, 3),
    ("tagihan", "Tagihan & Utilitas", 0, 4),
    ("kesehatan", "Kesehatan", 0, 5),
    ("hiburan", "Hiburan & Hobi", 0, 6),
    ("kerja", "Kerja & VPS", 0, 7),
    ("lainnya", "Lainnya", 0, 8),
]

PAYMENT_METHODS = ("QRIS", "Tunai", "Transfer", "Debit", "Kredit", "E-Wallet")
STATUS_VALUES = ("confirmed", "needs_review")
SOURCE_VALUES = ("telegram", "manual")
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


class FinanceDB:
    """Thread-safe SQLite repository shared by the HTTP server and Telegram bot."""

    def __init__(self, db_path: Path, default_budget_idr: int = 0, tz_hours: int = 7) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.default_budget_idr = max(0, int(default_budget_idr))
        self.tz = timezone(timedelta(hours=tz_hours))
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS categories (
                    slug TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    budget_idr INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 100
                );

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
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_expenses_month ON expenses(month_key, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_expenses_cat ON expenses(month_key, category_slug);
                CREATE INDEX IF NOT EXISTS idx_expenses_status ON expenses(month_key, status);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_edit_states (
                    chat_id INTEGER PRIMARY KEY,
                    expense_id INTEGER NOT NULL,
                    field TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            for slug, name, budget_idr, sort_order in DEFAULT_CATEGORIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO categories (slug, name, budget_idr, sort_order)
                    VALUES (?, ?, ?, ?)
                    """,
                    (slug, name, budget_idr, sort_order),
                )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("monthly_budget_idr", str(self.default_budget_idr)),
            )

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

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

    def _row_to_expense(self, row: sqlite3.Row) -> dict[str, Any]:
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
        return data

    def list_categories(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT slug, name, budget_idr, sort_order FROM categories ORDER BY sort_order ASC, name ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_category(self, slug: str, name: str, budget_idr: int = 0) -> dict[str, Any]:
        clean_slug = slugify_category(slug or name)
        clean_name = name.strip()[:48]
        if not clean_name:
            raise ValueError("Nama kategori wajib diisi.")
        budget = max(0, int(budget_idr))
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT sort_order FROM categories WHERE slug = ?", (clean_slug,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE categories SET name = ?, budget_idr = ? WHERE slug = ?",
                    (clean_name, budget, clean_slug),
                )
            else:
                max_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM categories").fetchone()
                next_order = int(max_row["m"]) + 1
                conn.execute(
                    "INSERT INTO categories (slug, name, budget_idr, sort_order) VALUES (?, ?, ?, ?)",
                    (clean_slug, clean_name, budget, next_order),
                )
            row = conn.execute(
                "SELECT slug, name, budget_idr, sort_order FROM categories WHERE slug = ?",
                (clean_slug,),
            ).fetchone()
        return dict(row)

    def delete_category(self, slug: str) -> bool:
        clean_slug = slug.strip().lower()
        if clean_slug == "lainnya":
            raise ValueError("Kategori default 'lainnya' tidak dapat dihapus.")
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM categories WHERE slug = ?", (clean_slug,)).fetchone()
            if not exists:
                return False
            conn.execute(
                "INSERT OR IGNORE INTO categories (slug, name, budget_idr, sort_order) VALUES ('lainnya', 'Lainnya', 0, 999)"
            )
            conn.execute("UPDATE expenses SET category_slug = 'lainnya' WHERE category_slug = ?", (clean_slug,))
            conn.execute("DELETE FROM categories WHERE slug = ?", (clean_slug,))
        return True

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
    ) -> dict[str, Any]:
        amt = max(0, int(amount_idr))
        clean_merchant = (merchant or "").strip()[:120] or "Pengeluaran"
        clean_payment = (payment_method or "Tunai").strip()[:32]
        clean_notes = (notes or "").strip()[:500]
        clean_source = source if source in SOURCE_VALUES else "manual"
        clean_status = status if status in STATUS_VALUES else "confirmed"
        clean_conf = max(0.0, min(1.0, float(confidence)))
        occ_iso, month_key = self._normalize_occurred_at(occurred_at)
        now_iso = self._now_iso()
        items_json = json.dumps(items or [], ensure_ascii=False)

        with self._lock, self._connect() as conn:
            cat_row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (category_slug,)).fetchone()
            final_cat = cat_row["slug"] if cat_row else "lainnya"
            cur = conn.execute(
                """
                INSERT INTO expenses (
                    occurred_at, month_key, amount_idr, merchant, category_slug,
                    payment_method, notes, items_json, source, status, confidence,
                    receipt_path, telegram_chat_id, telegram_message_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    receipt_path.strip(),
                    telegram_chat_id,
                    telegram_message_id,
                    now_iso,
                    now_iso,
                ),
            )
            expense_id = cur.lastrowid
        return self.get_expense(int(expense_id))  # type: ignore[return-value]

    def get_expense(self, expense_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT e.*, c.name AS category_name
                FROM expenses e
                JOIN categories c ON c.slug = e.category_slug
                WHERE e.id = ?
                """,
                (int(expense_id),),
            ).fetchone()
        return self._row_to_expense(row) if row else None

    def update_expense(self, expense_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_expense(expense_id)
        if not existing:
            return None

        updates: dict[str, Any] = {}
        if "amount_idr" in fields:
            updates["amount_idr"] = max(0, int(fields["amount_idr"]))
        if "merchant" in fields:
            updates["merchant"] = (str(fields["merchant"]).strip()[:120]) or existing["merchant"]
        if "payment_method" in fields:
            updates["payment_method"] = (str(fields["payment_method"]).strip()[:32]) or "Tunai"
        if "notes" in fields:
            updates["notes"] = str(fields["notes"]).strip()[:500]
        if "status" in fields and fields["status"] in STATUS_VALUES:
            updates["status"] = fields["status"]
        if "items" in fields and isinstance(fields["items"], list):
            updates["items_json"] = json.dumps(fields["items"], ensure_ascii=False)
        if "occurred_at" in fields and fields["occurred_at"]:
            occ_iso, mkey = self._normalize_occurred_at(str(fields["occurred_at"]))
            updates["occurred_at"] = occ_iso
            updates["month_key"] = mkey

        with self._lock, self._connect() as conn:
            if "category_slug" in fields:
                cat = str(fields["category_slug"]).strip().lower()
                cat_row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (cat,)).fetchone()
                if cat_row:
                    updates["category_slug"] = cat_row["slug"]
            if updates:
                updates["updated_at"] = self._now_iso()
                assignments = ", ".join(f"{col} = ?" for col in updates)
                params = list(updates.values()) + [int(expense_id)]
                conn.execute(f"UPDATE expenses SET {assignments} WHERE id = ?", params)

        return self.get_expense(expense_id)

    def delete_expense(self, expense_id: int) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT receipt_path FROM expenses WHERE id = ?", (int(expense_id),)).fetchone()
            if not row:
                return None
            receipt_path = row["receipt_path"] or ""
            conn.execute("DELETE FROM expenses WHERE id = ?", (int(expense_id),))
            conn.execute("DELETE FROM bot_edit_states WHERE expense_id = ?", (int(expense_id),))
            return receipt_path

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
        mkey = validate_month_key(month_key, self.tz)
        where = ["e.month_key = ?"]
        params: list[Any] = [mkey]

        q = search.strip()
        if q:
            like = f"%{q}%"
            where.append("(e.merchant LIKE ? OR e.notes LIKE ? OR c.name LIKE ?)")
            params.extend([like, like, like])
        if category:
            where.append("e.category_slug = ?")
            params.append(category.strip().lower())
        if payment_method:
            where.append("LOWER(e.payment_method) = LOWER(?)")
            params.append(payment_method.strip())
        if source in SOURCE_VALUES:
            where.append("e.source = ?")
            params.append(source)
        if status in STATUS_VALUES:
            where.append("e.status = ?")
            params.append(status)

        order_sql = SORT_CLAUSES.get(sort_by, SORT_CLAUSES["newest"])
        safe_limit = max(1, min(1000, int(limit)))
        params.append(safe_limit)

        sql = f"""
            SELECT e.*, c.name AS category_name
            FROM expenses e
            JOIN categories c ON c.slug = e.category_slug
            WHERE {' AND '.join(where)}
            ORDER BY {order_sql}
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_expense(r) for r in rows]

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}
        return {
            "monthly_budget_idr": max(0, int(raw.get("monthly_budget_idr", self.default_budget_idr) or 0)),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        if "monthly_budget_idr" in updates:
            val = max(0, int(updates["monthly_budget_idr"]))
            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('monthly_budget_idr', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(val),),
                )
        return self.get_settings()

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

        with self._connect() as conn:
            totals_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(amount_idr), 0) AS total_spent,
                    COUNT(*) AS tx_count,
                    COALESCE(SUM(CASE WHEN status = 'needs_review' THEN 1 ELSE 0 END), 0) AS needs_review_count,
                    COALESCE(SUM(CASE WHEN status = 'confirmed' THEN 1 ELSE 0 END), 0) AS confirmed_count,
                    COALESCE(SUM(CASE WHEN receipt_path != '' THEN 1 ELSE 0 END), 0) AS receipt_count
                FROM expenses
                WHERE month_key = ?
                """,
                (mkey,),
            ).fetchone()

            prev_row = conn.execute(
                "SELECT COALESCE(SUM(amount_idr), 0) AS total_spent, COUNT(*) AS tx_count FROM expenses WHERE month_key = ?",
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
                LEFT JOIN expenses e ON e.category_slug = c.slug AND e.month_key = ?
                GROUP BY c.slug, c.name, c.budget_idr, c.sort_order
                ORDER BY spent_idr DESC, c.sort_order ASC
                """,
                (mkey,),
            ).fetchall()

            daily_rows = conn.execute(
                """
                SELECT substr(occurred_at, 1, 10) AS day_date, COALESCE(SUM(amount_idr), 0) AS total_idr, COUNT(*) AS tx_count
                FROM expenses
                WHERE month_key = ?
                GROUP BY substr(occurred_at, 1, 10)
                """,
                (mkey,),
            ).fetchall()

        total_spent = int(totals_row["total_spent"])
        tx_count = int(totals_row["tx_count"])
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
                    "slug": r["slug"],
                    "name": r["name"],
                    "budget_idr": cbudget,
                    "spent_idr": spent,
                    "tx_count": int(r["tx_count"]),
                    "share_pct": pct_total,
                    "budget_pct": round((spent / cbudget) * 100.0, 1) if cbudget > 0 else None,
                }
            )

        return {
            "month_key": mkey,
            "prev_month_key": prev_mkey,
            "total_spent_idr": total_spent,
            "tx_count": tx_count,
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
            "categories": categories,
            "daily": daily_series,
        }

    def get_six_month_trends(self, month_key: str | None = None) -> list[dict[str, Any]]:
        end_mkey = validate_month_key(month_key, self.tz)
        months = [_shift_month(end_mkey, offset) for offset in range(-5, 1)]
        placeholders = ",".join("?" for _ in months)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT month_key, COALESCE(SUM(amount_idr), 0) AS total_idr, COUNT(*) AS tx_count
                FROM expenses
                WHERE month_key IN ({placeholders})
                GROUP BY month_key
                """,
                months,
            ).fetchall()
        row_map = {r["month_key"]: (int(r["total_idr"]), int(r["tx_count"])) for r in rows}
        return [
            {
                "month_key": m,
                "total_idr": row_map.get(m, (0, 0))[0],
                "tx_count": row_map.get(m, (0, 0))[1],
            }
            for m in months
        ]

    def get_day_summary(self, date_str: str | None = None) -> dict[str, Any]:
        target = date_str or datetime.now(self.tz).strftime("%Y-%m-%d")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, c.name AS category_name
                FROM expenses e
                JOIN categories c ON c.slug = e.category_slug
                WHERE substr(e.occurred_at, 1, 10) = ?
                ORDER BY e.occurred_at DESC, e.id DESC
                """,
                (target,),
            ).fetchall()
        items = [self._row_to_expense(r) for r in rows]
        return {
            "date": target,
            "total_spent_idr": sum(int(x["amount_idr"]) for x in items),
            "tx_count": len(items),
            "expenses": items,
        }

    def search_recent(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        like = f"%{query.strip()}%"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, c.name AS category_name
                FROM expenses e
                JOIN categories c ON c.slug = e.category_slug
                WHERE e.merchant LIKE ? OR e.notes LIKE ? OR c.name LIKE ?
                ORDER BY e.occurred_at DESC, e.id DESC
                LIMIT ?
                """,
                (like, like, like, max(1, min(30, int(limit)))),
            ).fetchall()
        return [self._row_to_expense(r) for r in rows]

    def get_last_expense_for_chat(self, chat_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT e.*, c.name AS category_name
                FROM expenses e
                JOIN categories c ON c.slug = e.category_slug
                WHERE e.telegram_chat_id = ?
                ORDER BY e.id DESC
                LIMIT 1
                """,
                (int(chat_id),),
            ).fetchone()
        return self._row_to_expense(row) if row else None

    def set_bot_edit_state(self, chat_id: int, expense_id: int, field: str) -> None:
        with self._lock, self._connect() as conn:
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
        with self._connect() as conn:
            row = conn.execute(
                "SELECT chat_id, expense_id, field, updated_at FROM bot_edit_states WHERE chat_id = ?",
                (int(chat_id),),
            ).fetchone()
        return dict(row) if row else None

    def clear_bot_edit_state(self, chat_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM bot_edit_states WHERE chat_id = ?", (int(chat_id),))

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_expenses,
                    COALESCE(SUM(CASE WHEN receipt_path != '' THEN 1 ELSE 0 END), 0) AS total_receipts
                FROM expenses
                """
            ).fetchone()
        db_size = self.db_path.stat().st_size if self.db_path.is_file() else 0
        return {
            "total_expenses": int(row["total_expenses"]),
            "total_receipts": int(row["total_receipts"]),
            "db_size_bytes": int(db_size),
        }

    def export_month_csv(self, month_key: str | None = None) -> str:
        rows = self.list_expenses(month_key=month_key, sort_by="oldest", limit=1000)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "ID",
                "Tanggal (WIB)",
                "Merchant",
                "Kategori",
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
                    _safe_csv_cell(item["merchant"]),
                    _safe_csv_cell(item["category_name"]),
                    _safe_csv_cell(item["payment_method"]),
                    item["amount_idr"],
                    _safe_csv_cell(item["source"]),
                    _safe_csv_cell(item["status"]),
                    _safe_csv_cell(item["notes"]),
                    _safe_csv_cell(item["receipt_path"]),
                ]
            )
        return buf.getvalue()
