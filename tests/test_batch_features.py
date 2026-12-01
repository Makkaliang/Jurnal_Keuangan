"""Unit & HTTP tests for Payday Cycle, Bank Statement PDF Parser, Duplicate Detection, and Batch Save."""

from datetime import date
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.auth import AuthManager
from app.config import Config
from app.db import (
    FinanceDB,
    compute_cycle_bounds,
    get_active_period_key_for_date,
)
from app.receipt_ocr import (
    GeminiTemporaryError,
    PdfPasswordRequiredError,
    _parse_statement_amount_idr,
    extract_bank_statement_with_gemini,
    extract_receipt_with_gemini,
    prepare_pdf_for_gemini,
)
import urllib.error
from app.server import create_server
from app.telegram_bot import TelegramReceiptBot


MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
    b"xref\n0 4\n0000000000 65535 f \n"
    b"0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n"
    b"trailer << /Size 4 /Root 1 0 R >>\nstartxref\n182\n%%EOF\n"
)

FAKE_ENCRYPTED_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n"
    b"3 0 obj << /Filter /Standard /V 2 /R 3 /Length 128 >> endobj\n"
    b"xref\n0 4\n0000000000 65535 f \n"
    b"0000000009 00000 n \n0000000058 00000 n \n0000000109 00000 n \n"
    b"trailer << /Size 4 /Root 1 0 R /Encrypt 3 0 R >>\nstartxref\n171\n%%EOF\n"
)


def _make_encrypted_pdf(password: str = "rahasia123") -> tuple[bytes, bool]:
    """Builds a real password-encrypted PDF via pypdf when installed, else returns fallback bytes."""
    try:
        from pypdf import PdfWriter  # type: ignore

        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt(password)
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue(), True
    except ImportError:
        return FAKE_ENCRYPTED_PDF, False


class PaydayCycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = FinanceDB(self.root / "cycle.db", default_budget_idr=3_000_000)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cycle_bounds_standard_cross_year_and_february(self) -> None:
        # Default cycle_start_day = 25: 2026-12 covers 2026-11-25 .. 2026-12-24
        s, e, lbl = compute_cycle_bounds("2026-12", 25)
        self.assertEqual(s, date(2026, 11, 25))
        self.assertEqual(e, date(2026, 12, 24))
        self.assertEqual(lbl, "25 Nov - 24 Des")

        # Cross-year boundary: 2027-01 covers 2026-12-25 .. 2027-01-24
        s_ny, e_ny, lbl_ny = compute_cycle_bounds("2027-01", 25)
        self.assertEqual(s_ny, date(2026, 12, 25))
        self.assertEqual(e_ny, date(2027, 1, 24))
        self.assertEqual(lbl_ny, "25 Des 2026 - 24 Jan 2027")

        # Non-leap February with day 28: no gaps or overlaps around Feb 28
        s_f2, e_f2, _ = compute_cycle_bounds("2026-02", 28)
        s_f3, e_f3, _ = compute_cycle_bounds("2026-03", 28)
        self.assertEqual((s_f2, e_f2), (date(2026, 1, 28), date(2026, 2, 27)))
        self.assertEqual((s_f3, e_f3), (date(2026, 2, 28), date(2026, 3, 27)))

        # Leap February 2028 with day 25: Feb 29 lands inside 2028-03
        s_leap, e_leap, _ = compute_cycle_bounds("2028-03", 25)
        self.assertEqual((s_leap, e_leap), (date(2028, 2, 25), date(2028, 3, 24)))
        self.assertTrue(s_leap <= date(2028, 2, 29) <= e_leap)

        # Calendar month mode (day 1)
        s_cal, e_cal, _ = compute_cycle_bounds("2026-02", 1)
        self.assertEqual((s_cal, e_cal), (date(2026, 2, 1), date(2026, 2, 28)))

    def test_active_period_auto_advances_on_payday(self) -> None:
        self.assertEqual(get_active_period_key_for_date(date(2026, 11, 24), 25), "2026-11")
        self.assertEqual(get_active_period_key_for_date(date(2026, 11, 25), 25), "2026-12")
        self.assertEqual(get_active_period_key_for_date(date(2026, 11, 26), 25), "2026-12")
        self.assertEqual(get_active_period_key_for_date(date(2026, 12, 24), 25), "2026-12")
        self.assertEqual(get_active_period_key_for_date(date(2026, 12, 25), 25), "2027-01")
        self.assertEqual(get_active_period_key_for_date(date(2026, 11, 26), 1), "2026-11")

    def test_summary_budgets_trends_and_bot_respect_payday_cycle(self) -> None:
        self.assertEqual(self.db.get_cycle_start_day(), 25)

        # Nov 24 belongs to 2026-11; Nov 25 & Dec 24 belong to 2026-12; Dec 25 belongs to 2027-01.
        self.db.create_expense(amount_idr=100_000, merchant="Nov 24", category_slug="makan", occurred_at="2026-11-24T10:00:00+07:00")
        self.db.create_expense(amount_idr=200_000, merchant="Nov 25", category_slug="makan", occurred_at="2026-11-25T10:00:00+07:00")
        self.db.create_expense(amount_idr=300_000, merchant="Dec 24", category_slug="transport", occurred_at="2026-12-24T18:00:00+07:00")
        self.db.create_expense(amount_idr=400_000, merchant="Dec 25", category_slug="belanja", occurred_at="2026-12-25T09:00:00+07:00")
        self.db.create_transaction(tx_type="income", amount_idr=10_000_000, merchant="Gaji", category_slug="gaji", occurred_at="2026-11-25T08:00:00+07:00")

        # On ref_date = 2026-11-26, default summary (month_key=None) resolves to 2026-12.
        summary = self.db.get_month_summary(ref_date=date(2026, 11, 26))
        self.assertEqual(summary["month_key"], "2026-12")
        self.assertEqual(summary["cycle_start_date"], "2026-11-25")
        self.assertEqual(summary["cycle_end_date"], "2026-12-24")
        self.assertEqual(summary["total_spent_idr"], 500_000)
        self.assertEqual(summary["total_income_idr"], 10_000_000)
        # Nov 26 through Dec 24 inclusive = 29 days. Remaining budget = 2,500,000.
        self.assertEqual(summary["remaining_days"], 29)
        self.assertEqual(summary["daily_allowance_idr"], 2_500_000 // 29)
        self.assertEqual(len(summary["daily"]), 30)  # Nov 25 .. Dec 24 = 30 days
        self.assertEqual(summary["daily"][0]["date"], "2026-11-25")
        self.assertEqual(summary["daily"][-1]["date"], "2026-12-24")

        # Budgets & transactions align with the same cycle window.
        budgets = self.db.get_budgets("2026-12")
        self.assertEqual(budgets["total_spent_idr"], 500_000)
        txs_dec = self.db.list_transactions(month_key="2026-12")
        self.assertEqual(len(txs_dec), 3)  # Gaji Nov 25 + Nov 25 + Dec 24

        # Cross-year cycle 2027-01 captures Dec 25.
        summary_jan = self.db.get_month_summary("2027-01", ref_date=date(2026, 12, 26))
        self.assertEqual(summary_jan["total_spent_idr"], 400_000)
        self.assertEqual(summary_jan["cycle_label"], "25 Des 2026 - 24 Jan 2027")

        # cashflow_6m ends at 2027-01 and reflects exact cycle totals.
        cf = summary_jan["cashflow_6m"]
        self.assertEqual(cf[-1]["month_key"], "2027-01")
        self.assertEqual(cf[-1]["expense_idr"], 400_000)
        self.assertEqual(cf[-2]["month_key"], "2026-12")
        self.assertEqual(cf[-2]["expense_idr"], 500_000)
        self.assertEqual(cf[-2]["income_idr"], 10_000_000)
        self.assertEqual(cf[-3]["month_key"], "2026-11")
        self.assertEqual(cf[-3]["expense_idr"], 100_000)

        # Telegram /bulan outputs cycle range header.
        cfg = Config(
            base_dir=self.root,
            web_dir=self.root,
            data_dir=self.root,
            receipts_dir=self.root,
            backups_dir=self.root,
            db_path=self.root / "cycle.db",
            sessions_path=self.root / "s.json",
            offset_path=self.root / "o.txt",
            host="127.0.0.1",
            port=0,
            dashboard_pin="123456",
            api_bearer_token="",
            cors_allowed_origins=(),
            telegram_bot_token="",
            allowed_telegram_ids=frozenset(),
            gemini_api_key="",
            gemini_model="gemini-3.5-flash-lite",
            default_budget_idr=3_000_000,
            timezone_offset_hours=7,
            public_base_url="",
            cookie_secure=False,
        )
        bot = TelegramReceiptBot(cfg, self.db)
        sent: list[str] = []
        with patch.object(bot, "_send_message", side_effect=lambda cid, txt, **kw: sent.append(txt)):
            bot._handle_command(100, 1, "/bulan 2026-12")
        self.assertEqual(len(sent), 1)
        self.assertIn("REKAP SIKLUS 2026-12 (25 Nov - 24 Des)", sent[0])
        self.assertIn("Rp 500.000", sent[0])

    def test_cycle_start_day_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.db.update_settings({"cycle_start_day": 0})
        with self.assertRaises(ValueError):
            self.db.update_settings({"cycle_start_day": 29})
        with self.assertRaises(ValueError):
            self.db.update_settings({"cycle_start_day": "bukan-angka"})
        with self.assertRaises(ValueError):
            self.db.update_settings({"cycle_start_day": True})
        updated = self.db.update_settings({"cycle_start_day": 1})
        self.assertEqual(updated["cycle_start_day"], 1)


class PdfParserAndBatchAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.web_dir = self.root / "web"
        self.data_dir = self.root / "data"
        self.receipts_dir = self.data_dir / "receipts"
        self.backups_dir = self.data_dir / "backups"
        self.web_dir.mkdir(parents=True)
        (self.web_dir / "assets").mkdir(parents=True)
        self.receipts_dir.mkdir(parents=True)
        self.backups_dir.mkdir(parents=True)
        (self.web_dir / "index.html").write_text("<html><body>Mahika</body></html>", encoding="utf-8")
        (self.web_dir / "manifest.json").write_text('{"short_name":"Mahika"}', encoding="utf-8")
        (self.web_dir / "assets" / "favicon-32.png").write_bytes(b"\x89PNG\r\n\x1a\nFAV32")
        (self.web_dir / "assets" / "logo-master-dark.png").write_bytes(b"\x89PNG\r\n\x1a\nLOGO")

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
            cors_allowed_origins=(),
            telegram_bot_token="",
            allowed_telegram_ids=frozenset(),
            gemini_api_key="test-key",
            gemini_model="gemini-3.5-flash-lite",
            default_budget_idr=5_000_000,
            timezone_offset_hours=7,
            public_base_url="",
            cookie_secure=False,
        )
        self.db = FinanceDB(self.cfg.db_path, default_budget_idr=5_000_000, backups_dir=self.backups_dir)
        self.auth = AuthManager(self.cfg.dashboard_pin, self.cfg.sessions_path)
        self.server = create_server(self.cfg, self.db, self.auth)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        status, body, _ = self._req("POST", "/api/login", body={"pin": "123456"})
        self.assertEqual(status, 200)
        self.token = body["token"]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        *,
        body: dict | bytes | None = None,
        headers: dict[str, str] | None = None,
        use_auth: bool = True,
    ) -> tuple[int, dict, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        req_headers = dict(headers or {})
        if use_auth and hasattr(self, "token"):
            req_headers.setdefault("Authorization", f"Bearer {self.token}")
        payload: bytes | None = None
        if isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, bytes):
            payload = body
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = {"_raw_len": len(raw)}
        return resp.status, parsed, resp_headers

    def _build_multipart_pdf(self, pdf_bytes: bytes, wallet_id: str, password: str = "") -> tuple[bytes, str]:
        boundary = "----MahikaPdfBoundary9876"
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"wallet_id\"\r\n\r\n{wallet_id}\r\n".encode("utf-8"),
        ]
        if password:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\n{password}\r\n".encode("utf-8")
            )
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"mutasi.pdf\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n".encode("utf-8")
            + pdf_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(parts), f"multipart/form-data; boundary={boundary}"

    def test_statement_amount_and_pdf_guard(self) -> None:
        self.assertEqual(_parse_statement_amount_idr("150,000.00"), 150_000)
        self.assertEqual(_parse_statement_amount_idr("150.000,00"), 150_000)
        self.assertEqual(_parse_statement_amount_idr("Rp 1.250.000"), 1_250_000)
        self.assertEqual(_parse_statement_amount_idr("-45000.00"), 45_000)

        with self.assertRaises(ValueError):
            prepare_pdf_for_gemini(b"not-a-pdf")

        enc_pdf, has_pypdf = _make_encrypted_pdf("rahasia123")
        with self.assertRaises(PdfPasswordRequiredError):
            prepare_pdf_for_gemini(enc_pdf, password="")
        if has_pypdf:
            with self.assertRaises(PdfPasswordRequiredError):
                prepare_pdf_for_gemini(enc_pdf, password="salah")
            decrypted = prepare_pdf_for_gemini(enc_pdf, password="rahasia123")
            self.assertTrue(decrypted.startswith(b"%PDF-"))

    def test_parse_statement_encrypted_returns_422_password_required(self) -> None:
        enc_pdf, _ = _make_encrypted_pdf("rahasia123")
        mp_body, mp_ctype = self._build_multipart_pdf(enc_pdf, "kas-utama")
        status, body, _ = self._req(
            "POST",
            "/api/import/parse-statement",
            body=mp_body,
            headers={"Content-Type": mp_ctype},
        )
        self.assertEqual(status, 422)
        self.assertEqual(body.get("error"), "pdf_password_required")

    def test_parse_statement_mock_gemini_duplicate_detection_and_no_disk_write(self) -> None:
        bca = self.db.create_wallet(name="BCA Tahapan", wallet_type="bank", balance_idr=5_000_000)
        # Existing Telegram bot entry on default wallet (kas-utama) on 2026-11-26 for Rp 35,000.
        self.db.create_expense(
            amount_idr=35_000,
            merchant="Kopi Kenangan",
            category_slug="makan",
            source="telegram",
            occurred_at="2026-11-26T10:15:00+07:00",
        )

        mock_gemini_json = json.dumps(
            {
                "bank_name": "BCA",
                "statement_period": "Nov 2026",
                "transactions": [
                    {
                        "date": "2026-11-26",
                        "title": "QRIS KOPI KENANGAN",
                        "amount_idr": "35,000.00",
                        "tx_type": "expense",
                        "category_slug": "makan",
                        "payment_method": "QRIS",
                        "notes": "QRIS 26/11",
                    },
                    {
                        "date": "2026-11-25",
                        "title": "GAJI BULANAN PT MAJU",
                        "amount_idr": "12,000,000.00",
                        "tx_type": "income",
                        "category_slug": "gaji",
                        "payment_method": "Transfer",
                        "notes": "Payroll",
                    },
                    {
                        "date": "2026-11-27",
                        "title": "TOPUP GOPAY",
                        "amount_idr": "250,000.00",
                        "tx_type": "transfer",
                        "category_slug": "transfer",
                        "payment_method": "Transfer",
                        "notes": "VA GoPay",
                    },
                ],
            }
        )
        fake_http_resp = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": mock_gemini_json}]}}]}
        ).encode("utf-8")

        class _FakeResp:
            def read(self) -> bytes:
                return fake_http_resp

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        before_files = set(self.data_dir.rglob("*"))
        mp_body, mp_ctype = self._build_multipart_pdf(MINIMAL_PDF, bca["id"])
        with patch("app.receipt_ocr.urllib.request.urlopen", return_value=_FakeResp()):
            status, body, _ = self._req(
                "POST",
                "/api/import/parse-statement",
                body=mp_body,
                headers={"Content-Type": mp_ctype},
            )
        after_files = set(self.data_dir.rglob("*"))

        self.assertEqual(status, 200)
        self.assertEqual(body["bank_name"], "BCA")
        self.assertEqual(body["total_extracted"], 3)
        self.assertEqual(body["duplicate_count"], 1)

        items = body["items"]
        self.assertTrue(items[0]["is_possible_duplicate"])
        self.assertEqual(items[0]["amount_idr"], 35_000)
        self.assertIn("Kopi Kenangan", items[0]["duplicate_hint"])

        self.assertFalse(items[1]["is_possible_duplicate"])
        self.assertEqual(items[1]["tx_type"], "income")
        self.assertEqual(items[1]["amount_idr"], 12_000_000)
        self.assertEqual(items[1]["category_slug"], "gaji")

        self.assertFalse(items[2]["is_possible_duplicate"])
        self.assertEqual(items[2]["tx_type"], "transfer")
        self.assertEqual(items[2]["category_slug"], "transfer")

        # Bank statement PDF MUST NOT be persisted anywhere in data_dir or receipts_dir.
        new_pdf_files = [p for p in (after_files - before_files) if p.suffix.lower() == ".pdf"]
        self.assertEqual(new_pdf_files, [])
        self.assertEqual(list(self.receipts_dir.rglob("*")), [])

    def test_batch_transactions_atomic_commit_and_full_rollback(self) -> None:
        bca = self.db.create_wallet(name="BCA", wallet_type="bank", balance_idr=1_000_000)
        gopay = self.db.create_wallet(name="GoPay", wallet_type="ewallet", balance_idr=100_000)

        # Invalid batch (item #2 transfers to same wallet) must rollback item #1 completely.
        bad_payload = {
            "wallet_id": bca["id"],
            "items": [
                {
                    "tx_type": "income",
                    "title": "Gaji",
                    "amount_idr": 5_000_000,
                    "date": "2026-11-25",
                    "category_slug": "gaji",
                },
                {
                    "tx_type": "transfer",
                    "title": "Transfer Invalid",
                    "amount_idr": 200_000,
                    "date": "2026-11-26",
                    "to_wallet_id": bca["id"],
                },
            ],
        }
        status_bad, err_body, _ = self._req("POST", "/api/transactions/batch", body=bad_payload)
        self.assertEqual(status_bad, 400)
        self.assertIn("Item #2", err_body["error"])
        self.assertEqual(self.db.get_wallet(bca["id"])["balance_idr"], 1_000_000)
        self.assertEqual(len(self.db.list_transactions(month_key="all")), 0)

        # Valid mixed batch commits all 3 items and updates both wallets accurately.
        good_payload = {
            "wallet_id": bca["id"],
            "items": [
                {
                    "tx_type": "income",
                    "title": "Gaji November",
                    "amount_idr": 5_000_000,
                    "date": "2026-11-25",
                    "category_slug": "gaji",
                },
                {
                    "tx_type": "expense",
                    "title": "PLN Pascabayar",
                    "amount_idr": 350_000,
                    "date": "2026-11-26",
                    "category_slug": "tagihan",
                },
                {
                    "tx_type": "transfer",
                    "title": "Topup GoPay",
                    "amount_idr": 500_000,
                    "date": "2026-11-27",
                    "to_wallet_id": gopay["id"],
                },
            ],
        }
        status_ok, res_ok, _ = self._req("POST", "/api/transactions/batch", body=good_payload)
        self.assertEqual(status_ok, 201)
        self.assertEqual(res_ok["created_count"], 3)
        # BCA: 1,000,000 + 5,000,000 - 350,000 - 500,000 = 5,150,000
        self.assertEqual(self.db.get_wallet(bca["id"])["balance_idr"], 5_150_000)
        # GoPay: 100,000 + 500,000 = 600,000
        self.assertEqual(self.db.get_wallet(gopay["id"])["balance_idr"], 600_000)

        # Settings API validates cycle_start_day properly.
        st_bad, _, _ = self._req("PATCH", "/api/settings", body={"cycle_start_day": 31})
        self.assertEqual(st_bad, 400)
        st_ok, set_body, _ = self._req("PATCH", "/api/settings", body={"cycle_start_day": 25})
        self.assertEqual(st_ok, 200)
        self.assertEqual(set_body["cycle_start_day"], 25)

    def test_public_assets_favicon_and_manifest_without_auth(self) -> None:
        # Must all return 200 without Authorization header or session cookie.
        st_man, man_body, hdr_man = self._req("GET", "/manifest.json", use_auth=False)
        self.assertEqual(st_man, 200)
        self.assertEqual(man_body.get("short_name"), "Mahika")
        self.assertIn("application/manifest+json", hdr_man.get("content-type", ""))

        st_fav, _, hdr_fav = self._req("GET", "/favicon.ico", use_auth=False)
        self.assertEqual(st_fav, 200)
        self.assertIn("image/png", hdr_fav.get("content-type", ""))

        st_logo, _, hdr_logo = self._req("GET", "/assets/logo-master-dark.png", use_auth=False)
        self.assertEqual(st_logo, 200)
        self.assertIn("image/png", hdr_logo.get("content-type", ""))

        # Path traversal attempt must return 404.
        st_trav, _, _ = self._req("GET", "/assets/..%2Findex.html", use_auth=False)
        self.assertEqual(st_trav, 404)
        st_sub, _, _ = self._req("GET", "/assets/sub/file.png", use_auth=False)
        self.assertEqual(st_sub, 404)

    def test_telegram_photo_processes_in_memory_without_disk_storage(self) -> None:
        bot = TelegramReceiptBot(self.cfg, self.db)
        fake_ocr = {
            "amount_idr": 42_000,
            "merchant": "Fore Coffee",
            "category_slug": "makan",
            "payment_method": "QRIS",
            "occurred_at": "2026-12-01T11:00:00+07:00",
            "notes": "Latte",
            "items": [],
            "confidence": 0.95,
            "status": "confirmed",
            "ocr_engine": "gemini-vision",
        }
        with (
            patch.object(bot, "_send_message", return_value=101),
            patch.object(bot, "_edit_message"),
            patch.object(bot, "_download_file", return_value=(b"\xff\xd8\xff\xe0FAKEJPEG", ".jpg")),
            patch("app.telegram_bot.extract_receipt_with_gemini", return_value=fake_ocr),
        ):
            bot._handle_photo_message(12345, 77, "file-1", "image/jpeg", "#makan")

        txs = self.db.list_transactions(month_key="2026-12")
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["merchant"], "Fore Coffee")
        self.assertEqual(txs[0]["receipt_path"], "")
        self.assertEqual(list(self.receipts_dir.rglob("*")), [])

    def test_gemini_503_auto_retry_staged_delays_and_fallback_model(self) -> None:
        cats = self.db.list_categories(kind="all")
        called_urls: list[str] = []
        sleeps: list[float] = []

        ok_json = json.dumps(
            {
                "bank_name": "BCA",
                "statement_period": "Des 2026",
                "transactions": [
                    {
                        "date": "2026-12-01",
                        "title": "Tokopedia",
                        "amount_idr": 85000,
                        "tx_type": "expense",
                        "category_slug": "belanja",
                        "payment_method": "Transfer",
                    }
                ],
            }
        )

        class _FakeResp:
            def __init__(self, text_json: str) -> None:
                self._raw = json.dumps(
                    {"candidates": [{"content": {"parts": [{"text": text_json}]}}]}
                ).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=60):
            called_urls.append(req.full_url)
            # Fail all 4 attempts (1 initial + 3 retries) on primary model with HTTP 503.
            if "gemini-3.5-flash-lite" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b'{"error":{"status":"UNAVAILABLE"}}')
                )
            # Succeed on fallback model!
            return _FakeResp(ok_json)

        with patch("app.receipt_ocr.urllib.request.urlopen", side_effect=_fake_urlopen):
            res = extract_bank_statement_with_gemini(
                pdf_bytes=MINIMAL_PDF,
                categories=cats,
                api_key="test-key",
                model="gemini-3.5-flash-lite",
                fallback_model="gemini-2.5-flash",
                sleep_fn=sleeps.append,
            )

        # Primary tried 4 times (1 + 3 retries with delays 2s, 4s, 6s), then fallback succeeded!
        self.assertEqual(sleeps, [2.0, 4.0, 6.0])
        self.assertEqual(len(called_urls), 5)
        self.assertTrue(all("gemini-3.5-flash-lite" in u for u in called_urls[:4]))
        self.assertIn("gemini-2.5-flash", called_urls[4])
        self.assertEqual(res["model"], "gemini-2.5-flash")
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["amount_idr"], 85_000)

        # Persistent 503 across BOTH primary & fallback returns friendly HTTP 503 message from API.
        all_503_sleeps: list[float] = []

        def _always_503(req, timeout=60):
            raise urllib.error.HTTPError(
                req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b"UNAVAILABLE")
            )

        mp_body, mp_ctype = self._build_multipart_pdf(MINIMAL_PDF, "kas-utama")
        with (
            patch("app.receipt_ocr.urllib.request.urlopen", side_effect=_always_503),
            patch("app.receipt_ocr.time.sleep", side_effect=all_503_sleeps.append),
        ):
            st_pdf, body_pdf, _ = self._req(
                "POST",
                "/api/import/parse-statement",
                body=mp_body,
                headers={"Content-Type": mp_ctype},
            )
            st_ocr, body_ocr, _ = self._req(
                "POST",
                "/api/scan-receipt",
                body={"image_base64": "ZmFrZS1qcGVn", "mime_type": "image/jpeg"},
            )

        self.assertEqual(st_pdf, 503)
        self.assertIn("503", body_pdf["error"])
        self.assertIn("padat", body_pdf["error"].lower())
        self.assertEqual(st_ocr, 503)
        self.assertIn("503", body_ocr["error"])
        # Primary (2,4,6) + fallback (2) for PDF, plus same for OCR.
        self.assertEqual(all_503_sleeps, [2.0, 4.0, 6.0, 2.0, 2.0, 4.0, 6.0, 2.0])

        # Timeout on attempt 1 recovers on retry #1 after 2s delay without needing fallback.
        rec_sleeps: list[float] = []
        rec_calls = {"n": 0}
        ocr_ok = json.dumps(
            {
                "merchant": "Alfamart",
                "amount_idr": 27000,
                "occurred_at": "2026-12-01T14:00:00+07:00",
                "category_slug": "belanja",
                "payment_method": "QRIS",
                "items": [],
                "notes": "Snack",
                "confidence": 0.9,
            }
        )

        def _timeout_then_ok(req, timeout=60):
            rec_calls["n"] += 1
            if rec_calls["n"] == 1:
                raise TimeoutError("timed out")
            return _FakeResp(ocr_ok)

        with patch("app.receipt_ocr.urllib.request.urlopen", side_effect=_timeout_then_ok):
            parsed = extract_receipt_with_gemini(
                image_bytes=b"\xff\xd8\xff\xe0TEST",
                mime_type="image/jpeg",
                caption="",
                categories=self.db.list_categories(kind="expense"),
                api_key="test-key",
                model="gemini-3.5-flash-lite",
                fallback_model="gemini-2.5-flash",
                now_iso="2026-12-01T14:00:00+07:00",
                sleep_fn=rec_sleeps.append,
            )
        self.assertEqual(rec_sleeps, [2.0])
        self.assertEqual(parsed["amount_idr"], 27_000)
        self.assertEqual(parsed["merchant"], "Alfamart")
        self.assertEqual(parsed["model"], "gemini-3.5-flash-lite")


if __name__ == "__main__":
    unittest.main()
