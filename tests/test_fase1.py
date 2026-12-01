"""Comprehensive Fase 1 unit and HTTP integration tests (migration, backup, atomic wallets, bot, API)."""

import base64
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.auth import AuthManager
from app.config import Config
from app.db import FinanceDB
from app.server import create_server
from app.telegram_bot import TelegramReceiptBot


def _build_legacy_v1_db(db_path: Path) -> None:
    """Creates an authentic pre-Fase-1 (v1) SQLite database with sample expenses."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE categories (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            budget_idr INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 100
        );
        CREATE TABLE expenses (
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
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE bot_edit_states (
            chat_id INTEGER PRIMARY KEY,
            expense_id INTEGER NOT NULL,
            field TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO categories VALUES ('makan', 'Makan & Minum', 1500000, 1);
        INSERT INTO categories VALUES ('transport', 'Transportasi', 800000, 2);
        INSERT INTO categories VALUES ('lainnya', 'Lainnya', 0, 8);
        INSERT INTO settings VALUES ('monthly_budget_idr', '5000000');
        INSERT INTO expenses (
            occurred_at, month_key, amount_idr, merchant, category_slug,
            payment_method, notes, items_json, source, status, confidence,
            receipt_path, telegram_chat_id, telegram_message_id, created_at, updated_at
        ) VALUES
        ('2026-11-26T19:50:00+07:00', '2026-11', 50000, 'SPBU Pertamina', 'transport', 'Tunai', '', '[]', 'telegram', 'confirmed', 0.95, '', 1001, 10, '2026-11-26T19:50:00+07:00', '2026-11-26T19:50:00+07:00'),
        ('2026-11-27T12:15:00+07:00', '2026-11', 35000, 'Kopi Susu', 'makan', 'QRIS', '', '[]', 'manual', 'confirmed', 1.0, '', NULL, NULL, '2026-11-27T12:15:00+07:00', '2026-11-27T12:15:00+07:00');
        PRAGMA user_version = 0;
        """
    )
    conn.commit()
    conn.close()


class Fase1MigrationAndLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_v1_to_v2_migration_creates_verified_backup_and_preserves_data(self) -> None:
        db_path = self.root / "kas_retro.db"
        backups_dir = self.root / "backups"
        _build_legacy_v1_db(db_path)

        db = FinanceDB(db_path, backups_dir=backups_dir)

        # Automatic pre-migration backup must exist and pass quick_check.
        self.assertIsNotNone(db.last_backup_path)
        assert db.last_backup_path is not None
        self.assertTrue(db.last_backup_path.is_file())
        self.assertGreater(db.last_backup_path.stat().st_size, 0)
        bconn = sqlite3.connect(str(db.last_backup_path))
        try:
            self.assertEqual(bconn.execute("PRAGMA quick_check").fetchone()[0], "ok")
            bcols = {r[1] for r in bconn.execute("PRAGMA table_info(expenses)").fetchall()}
            self.assertNotIn("tx_type", bcols)
            self.assertEqual(bconn.execute("SELECT COUNT(*) FROM expenses").fetchone()[0], 2)
        finally:
            bconn.close()

        # Live DB upgraded cleanly to v2.
        stats = db.get_stats()
        self.assertEqual(stats["schema_version"], 2)
        self.assertEqual(stats["total_expenses"], 2)

        wallets = db.list_wallets()
        self.assertEqual(len(wallets), 1)
        self.assertEqual(wallets[0]["id"], "kas-utama")
        self.assertEqual(wallets[0]["name"], "Kas Utama")
        self.assertEqual(wallets[0]["balance_idr"], 0)
        self.assertTrue(wallets[0]["is_default"])

        # Default Payday Cycle starts on day 25, so 2026-11-26 and 2026-11-27 belong to cycle 2026-12.
        self.assertEqual(db.get_cycle_start_day(), 25)
        txs_cycle = db.list_transactions(month_key="2026-12")
        self.assertEqual(len(txs_cycle), 2)
        for tx in txs_cycle:
            self.assertEqual(tx["tx_type"], "expense")
            self.assertEqual(tx["wallet_id"], "kas-utama")

        budgets_cycle = db.get_budgets("2026-12")
        self.assertEqual(budgets_cycle["monthly_budget_idr"], 5_000_000)
        makan_b = next(c for c in budgets_cycle["categories"] if c["slug"] == "makan")
        self.assertEqual(makan_b["budget_idr"], 1_500_000)
        self.assertEqual(makan_b["spent_idr"], 35_000)

        # Switching to calendar month (day 1) immediately places the same legacy rows into 2026-11.
        db.update_settings({"cycle_start_day": 1})
        txs_cal = db.list_transactions(month_key="2026-11")
        self.assertEqual(len(txs_cal), 2)
        budgets_cal = db.get_budgets("2026-11")
        makan_cal = next(c for c in budgets_cal["categories"] if c["slug"] == "makan")
        self.assertEqual(makan_cal["spent_idr"], 35_000)
        db.update_settings({"cycle_start_day": 25})

        income_cats = db.list_categories(kind="income")
        self.assertTrue(any(c["slug"] == "gaji" for c in income_cats))

        # Re-opening DB is idempotent and does not create a duplicate pre-migration backup.
        before_count = len(list(backups_dir.glob("*.db")))
        db2 = FinanceDB(db_path, backups_dir=backups_dir)
        self.assertIsNone(db2.last_backup_path)
        self.assertEqual(len(list(backups_dir.glob("*.db"))), before_count)

    def test_atomic_wallet_balances_and_bot_compatibility(self) -> None:
        db = FinanceDB(self.root / "ledger.db", default_budget_idr=4_000_000)
        db.update_wallet("kas-utama", {"balance_idr": 1_000_000})
        bca = db.create_wallet(name="BCA Tahapan", wallet_type="bank", balance_idr=5_000_000)
        bibit = db.create_wallet(name="Bibit", wallet_type="investment", balance_idr=2_000_000)
        self.assertEqual(bibit["account_group"], "invest")

        # Telegram bot expense deducts default wallet (kas-utama).
        exp = db.create_expense(
            amount_idr=50_000,
            merchant="SPBU Pertamina",
            category_slug="transport",
            payment_method="Tunai",
            source="telegram",
            telegram_chat_id=999,
            occurred_at="2026-12-01T09:00:00+07:00",
        )
        self.assertEqual(exp["wallet_id"], "kas-utama")
        self.assertEqual(db.get_wallet("kas-utama")["balance_idr"], 950_000)

        # Income increases target wallet.
        inc = db.create_transaction(
            tx_type="income",
            amount_idr=3_000_000,
            merchant="Gaji Desember",
            category_slug="gaji",
            wallet_id=bca["id"],
            occurred_at="2026-12-01T10:00:00+07:00",
        )
        self.assertEqual(db.get_wallet(bca["id"])["balance_idr"], 8_000_000)

        # Atomic transfer moves balance between wallets without inflating income/expense.
        trf_res = db.create_transfer(
            from_wallet_id=bca["id"],
            to_wallet_id="kas-utama",
            amount_idr=500_000,
            notes="Top up kas",
            occurred_at="2026-12-01T11:00:00+07:00",
        )
        self.assertEqual(trf_res["from_wallet"]["balance_idr"], 7_500_000)
        self.assertEqual(trf_res["to_wallet"]["balance_idr"], 1_450_000)

        # Invalid transfer rejected with zero mutation.
        with self.assertRaises(ValueError):
            db.create_transfer(from_wallet_id=bca["id"], to_wallet_id=bca["id"], amount_idr=100_000)
        self.assertEqual(db.get_wallet(bca["id"])["balance_idr"], 7_500_000)

        # Summary & Telegram /hari exclude income & transfer from spending totals.
        summary = db.get_month_summary("2026-12")
        self.assertEqual(summary["total_spent_idr"], 50_000)
        self.assertEqual(summary["total_income_idr"], 3_000_000)
        self.assertEqual(summary["net_cashflow_idr"], 2_950_000)
        self.assertEqual(summary["total_balance_idr"], 10_950_000)
        self.assertEqual(summary["liquid_balance_idr"], 8_950_000)
        self.assertEqual(summary["invest_balance_idr"], 2_000_000)
        self.assertEqual(len(summary["cashflow_6m"]), 6)
        self.assertEqual(summary["cashflow_6m"][-1]["income_idr"], 3_000_000)
        self.assertEqual(summary["cashflow_6m"][-1]["expense_idr"], 50_000)

        day_sum = db.get_day_summary("2026-12-01")
        self.assertEqual(day_sum["total_spent_idr"], 50_000)
        self.assertEqual(day_sum["tx_count"], 1)

        # Telegram catmenu default list_categories() only exposes expense categories.
        bot_cats = db.list_categories()
        self.assertTrue(all(c["kind"] == "expense" for c in bot_cats))
        self.assertFalse(any(c["slug"] in ("gaji", "transfer") for c in bot_cats))

        # Editing expense nominal (as in Telegram editamt) & moving wallet adjusts both balances atomically.
        db.update_expense(exp["id"], {"amount_idr": 80_000, "wallet_id": bca["id"]})
        self.assertEqual(db.get_wallet("kas-utama")["balance_idr"], 1_500_000)
        self.assertEqual(db.get_wallet(bca["id"])["balance_idr"], 7_420_000)

        # Deleting transactions (like /batal or DELETE /api/transactions) restores exact balances.
        db.delete_expense(exp["id"])
        db.delete_transaction(inc["id"])
        db.delete_transaction(trf_res["transaction"]["id"])
        self.assertEqual(db.get_wallet("kas-utama")["balance_idr"], 1_000_000)
        self.assertEqual(db.get_wallet(bca["id"])["balance_idr"], 5_000_000)


class Fase1HTTPAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.web_dir = self.root / "web"
        self.data_dir = self.root / "data"
        self.receipts_dir = self.data_dir / "receipts"
        self.backups_dir = self.data_dir / "backups"
        self.web_dir.mkdir(parents=True)
        self.receipts_dir.mkdir(parents=True)
        self.backups_dir.mkdir(parents=True)
        (self.web_dir / "index.html").write_text("<html><body>KAS</body></html>", encoding="utf-8")
        (self.web_dir / "mahika.html").write_text("<html><body>Mahika</body></html>", encoding="utf-8")

        self.cfg = Config(
            base_dir=self.root,
            web_dir=self.web_dir,
            data_dir=self.data_dir,
            receipts_dir=self.receipts_dir,
            backups_dir=self.backups_dir,
            db_path=self.data_dir / "kas_retro.db",
            sessions_path=self.data_dir / "sessions.json",
            offset_path=self.data_dir / "tg_offset.txt",
            host="127.0.0.1",
            port=0,
            dashboard_pin="123456",
            api_bearer_token="",
            cors_allowed_origins=("https://makkaliang.github.io",),
            telegram_bot_token="",
            allowed_telegram_ids=frozenset(),
            gemini_api_key="",
            gemini_model="gemini-3.5-flash-lite",
            default_budget_idr=3_000_000,
            timezone_offset_hours=7,
            public_base_url="",
            cookie_secure=False,
        )
        self.db = FinanceDB(self.cfg.db_path, default_budget_idr=3_000_000, backups_dir=self.backups_dir)
        self.auth = AuthManager(self.cfg.dashboard_pin, self.cfg.sessions_path, cookie_secure=False)
        self.server = create_server(self.cfg, self.db, self.auth)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: bytes | dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload: bytes | None = None
        if isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, bytes):
            payload = body
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, resp_hdrs, raw

    def _login(self) -> tuple[str, str]:
        status, hdrs, raw = self._req("POST", "/api/login", {"pin": "123456"})
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        token = data["token"]
        cookie = hdrs.get("set-cookie", "")
        # Plain HTTP login must NOT set Secure flag so same-origin /mahika works over HTTP.
        self.assertIn("HttpOnly", cookie)
        self.assertNotIn("Secure", cookie)
        return token, cookie.split(";", 1)[0]

    def test_auth_bearer_cookie_cors_and_static_mahika(self) -> None:
        # Static /mahika served directly.
        st, _, raw = self._req("GET", "/mahika")
        self.assertEqual(st, 200)
        self.assertIn(b"Mahika", raw)

        # Unauthenticated rejected.
        st, _, _ = self._req("GET", "/api/wallets")
        self.assertEqual(st, 401)

        # CORS preflight: allowed vs disallowed origin.
        st, hdrs, _ = self._req("OPTIONS", "/api/summary", headers={"Origin": "https://makkaliang.github.io"})
        self.assertEqual(st, 204)
        self.assertEqual(hdrs.get("access-control-allow-origin"), "https://makkaliang.github.io")
        self.assertIn("Authorization", hdrs.get("access-control-allow-headers", ""))

        st, hdrs_bad, _ = self._req("OPTIONS", "/api/summary", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 204)
        self.assertNotIn("access-control-allow-origin", hdrs_bad)

        # Login works with both Bearer and Cookie.
        token, cookie_pair = self._login()
        st, hdrs_ok, raw = self._req(
            "GET",
            "/api/session",
            headers={"Authorization": f"Bearer {token}", "Origin": "https://makkaliang.github.io"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["auth"])
        self.assertEqual(hdrs_ok.get("access-control-allow-origin"), "https://makkaliang.github.io")

        st, _, _ = self._req("GET", "/api/wallets", headers={"Cookie": cookie_pair})
        self.assertEqual(st, 200)

        # Logout revokes Bearer token.
        st, _, _ = self._req("POST", "/api/logout", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(st, 200)
        st, _, _ = self._req("GET", "/api/wallets", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(st, 401)

    def test_wallets_default_delete_protection_and_categories_kind(self) -> None:
        token, _ = self._login()
        auth_h = {"Authorization": f"Bearer {token}"}

        # Default wallet cannot be deleted even if another wallet exists.
        st, _, raw = self._req(
            "POST",
            "/api/wallets",
            {"name": "BCA", "wallet_type": "bank", "balance_idr": 2_000_000},
            headers=auth_h,
        )
        self.assertEqual(st, 201)
        bca_id = json.loads(raw)["wallet"]["id"]

        st, _, raw = self._req("DELETE", "/api/wallets/kas-utama", headers=auth_h)
        self.assertEqual(st, 400)
        self.assertIn("default", json.loads(raw)["error"].lower())

        # Switch default to BCA, then deleting kas-utama succeeds.
        st, _, _ = self._req("PATCH", f"/api/wallets/{bca_id}", {"is_default": True}, headers=auth_h)
        self.assertEqual(st, 200)
        st, _, _ = self._req("DELETE", "/api/wallets/kas-utama", headers=auth_h)
        self.assertEqual(st, 200)

        # Category kind filters.
        st, _, raw_exp = self._req("GET", "/api/categories?kind=expense", headers=auth_h)
        self.assertEqual(st, 200)
        exp_cats = json.loads(raw_exp)["categories"]
        self.assertTrue(all(c["kind"] == "expense" for c in exp_cats))

        st, _, raw_inc = self._req("GET", "/api/categories?kind=income", headers=auth_h)
        self.assertEqual(st, 200)
        inc_cats = json.loads(raw_inc)["categories"]
        self.assertTrue(all(c["kind"] == "income" for c in inc_cats))
        self.assertTrue(any(c["slug"] == "gaji" for c in inc_cats))

        st, _, raw_all = self._req("GET", "/api/categories?kind=all", headers=auth_h)
        self.assertEqual(st, 200)
        all_kinds = {c["kind"] for c in json.loads(raw_all)["categories"]}
        self.assertEqual(all_kinds, {"expense", "income", "system"})

    def test_scan_receipt_multipart_json_and_strict_receipt_path_validation(self) -> None:
        token, _ = self._login()
        auth_h = {"Authorization": f"Bearer {token}"}
        fake_ocr = {
            "amount_idr": 78000,
            "merchant": "Kopi Kenangan Sudirman",
            "category_slug": "makan",
            "payment_method": "QRIS",
            "occurred_at": "2026-12-01T14:20:00+07:00",
            "notes": "2x kopi",
            "items": [{"name": "Kopi Kenangan Mantan", "qty": 2, "price_idr": 78000}],
            "confidence": 0.94,
            "status": "confirmed",
            "ocr_engine": "gemini-vision",
        }
        fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

        # 1) Multipart upload scan-receipt does NOT insert DB row.
        boundary = "----KasBoundary7f61"
        mp_body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="struk.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8") + fake_jpeg + (
            f"\r\n--{boundary}\r\n"
            'Content-Disposition: form-data; name="caption"\r\n\r\n'
            "#makan qris"
            f"\r\n--{boundary}--\r\n"
        ).encode("utf-8")

        with patch("app.server.extract_receipt_with_gemini", return_value=fake_ocr):
            st, _, raw = self._req(
                "POST",
                "/api/scan-receipt",
                body=mp_body,
                headers={**auth_h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
        self.assertEqual(st, 200)
        scan_data = json.loads(raw)
        self.assertEqual(scan_data["title"], "Kopi Kenangan Sudirman")
        self.assertEqual(scan_data["amount"], 78000)
        self.assertEqual(scan_data["category"], "Makan & Minum")
        self.assertEqual(scan_data["date"], "2026-12-01")
        self.assertEqual(len(scan_data["items"]), 1)
        self.assertEqual(scan_data["receipt_path"], "")
        self.assertEqual(scan_data["receipt_url"], "")
        # Policy: receipt photos must NOT be persisted to disk in data/receipts/.
        self.assertEqual(list(self.receipts_dir.rglob("*")), [])
        # Confirm zero DB rows inserted during scan.
        self.assertEqual(self.db.get_stats()["total_expenses"], 0)

        # 2) JSON base64 scan-receipt also works strictly in memory without disk writes.
        with patch("app.server.extract_receipt_with_gemini", return_value=fake_ocr):
            st, _, raw_b64 = self._req(
                "POST",
                "/api/scan-receipt",
                {"image_base64": base64.b64encode(fake_jpeg).decode("ascii"), "mime_type": "image/jpeg"},
                headers=auth_h,
            )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw_b64)["amount"], 78000)
        self.assertEqual(list(self.receipts_dir.rglob("*")), [])

        # 3) Path traversal & non-existent receipt_path strictly rejected with 400.
        for bad_path in (
            "../kas_retro.db",
            "2026-12/../../kas_retro.db",
            "/etc/passwd",
            "2026-12\\file.jpg",
            "2026-12/not_found.jpg",
        ):
            st, _, _ = self._req(
                "POST",
                "/api/transactions",
                {"type": "expense", "amount": 50000, "title": "Test", "receipt_path": bad_path},
                headers=auth_h,
            )
            self.assertEqual(st, 400, f"Expected 400 for receipt_path={bad_path!r}")

        # 4) Saving scanned transaction with empty receipt_path updates wallet, budgets, and summary.
        self._req("PATCH", "/api/wallets/kas-utama", {"balance_idr": 500_000}, headers=auth_h)
        st, _, raw_tx = self._req(
            "POST",
            "/api/transactions",
            {
                "type": "expense",
                "title": scan_data["title"],
                "amount": scan_data["amount"],
                "category_slug": scan_data["category_slug"],
                "wallet_id": "kas-utama",
                "payment_method": "QRIS",
                "date": scan_data["occurred_at"],
                "items": scan_data["items"],
                "receipt_path": scan_data["receipt_path"],
            },
            headers=auth_h,
        )
        self.assertEqual(st, 201)
        created = json.loads(raw_tx)["transaction"]
        self.assertEqual(created["receipt_path"], "")
        self.assertEqual(json.loads(raw_tx)["wallet"]["balance_idr"], 422_000)

        # Budgets PATCH & GET.
        st, _, raw_b = self._req(
            "PATCH",
            "/api/budgets?month=2026-12",
            {"monthly_budget_idr": 6_000_000, "categories": [{"slug": "makan", "budget_idr": 2_000_000}]},
            headers=auth_h,
        )
        self.assertEqual(st, 200)
        bdata = json.loads(raw_b)
        self.assertEqual(bdata["monthly_budget_idr"], 6_000_000)
        makan_b = next(c for c in bdata["categories"] if c["slug"] == "makan")
        self.assertEqual(makan_b["budget_idr"], 2_000_000)
        self.assertEqual(makan_b["spent_idr"], 78_000)

        # Summary contract check.
        st, _, raw_sum = self._req("GET", "/api/summary?month=2026-12", headers=auth_h)
        self.assertEqual(st, 200)
        sdata = json.loads(raw_sum)
        self.assertEqual(sdata["total_spent_idr"], 78_000)
        self.assertEqual(sdata["total_balance_idr"], 422_000)
        self.assertEqual(len(sdata["cashflow_6m"]), 6)

        # Deleting transaction restores wallet balance with zero leftover files.
        st, _, _ = self._req("DELETE", f"/api/transactions/{created['id']}", headers=auth_h)
        self.assertEqual(st, 200)
        self.assertEqual(self.db.get_wallet("kas-utama")["balance_idr"], 500_000)
        self.assertEqual(list(self.receipts_dir.rglob("*")), [])

    def test_http_transfers_transaction_filters_and_patch_validation(self) -> None:
        token, _ = self._login()
        auth_h = {"Authorization": f"Bearer {token}"}

        self._req("PATCH", "/api/wallets/kas-utama", {"balance_idr": 1_000_000}, headers=auth_h)
        st, _, raw_w = self._req(
            "POST",
            "/api/wallets",
            {"name": "GoPay", "wallet_type": "ewallet", "balance_idr": 250_000},
            headers=auth_h,
        )
        self.assertEqual(st, 201)
        gopay_id = json.loads(raw_w)["wallet"]["id"]

        # Create income + expense + atomic transfer via HTTP.
        st, _, raw_inc = self._req(
            "POST",
            "/api/transactions",
            {
                "type": "income",
                "title": "Bonus Proyek",
                "amount": 1_500_000,
                "category_slug": "freelance",
                "wallet_id": "kas-utama",
                "date": "2026-12-01T08:00:00+07:00",
            },
            headers=auth_h,
        )
        self.assertEqual(st, 201)
        inc_id = json.loads(raw_inc)["transaction"]["id"]

        st, _, raw_trf = self._req(
            "POST",
            "/api/transfers",
            {
                "from_wallet_id": "kas-utama",
                "to_wallet_id": gopay_id,
                "amount_idr": 300_000,
                "notes": "Isi GoPay",
                "occurred_at": "2026-12-01T09:00:00+07:00",
            },
            headers=auth_h,
        )
        self.assertEqual(st, 201)
        trf_data = json.loads(raw_trf)
        self.assertEqual(trf_data["from_wallet"]["balance_idr"], 2_200_000)
        self.assertEqual(trf_data["to_wallet"]["balance_idr"], 550_000)

        # Filter transactions by type and wallet_id.
        st, _, raw_list = self._req("GET", f"/api/transactions?month=2026-12&wallet_id={gopay_id}", headers=auth_h)
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw_list)["transactions"]), 1)
        self.assertEqual(json.loads(raw_list)["transactions"][0]["type"], "transfer")

        st, _, raw_inc_list = self._req("GET", "/api/transactions?month=2026-12&type=income&q=Bonus", headers=auth_h)
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw_inc_list)["transactions"]), 1)

        # PATCH transaction updates nominal atomically and rejects traversal receipt_path.
        st, _, _ = self._req(
            "PATCH",
            f"/api/transactions/{inc_id}",
            {"receipt_path": "../kas_retro.db"},
            headers=auth_h,
        )
        self.assertEqual(st, 400)

        st, _, _ = self._req(
            "PATCH",
            f"/api/transactions/{inc_id}",
            {"amount": 2_000_000},
            headers=auth_h,
        )
        self.assertEqual(st, 200)
        self.assertEqual(self.db.get_wallet("kas-utama")["balance_idr"], 2_700_000)


if __name__ == "__main__":
    unittest.main()
