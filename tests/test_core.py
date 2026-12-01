"""Unit tests for KAS RETRO core database, OCR parsers, auth lockouts, and CSV safety."""

from pathlib import Path
import tempfile
import unittest

from app.auth import AuthManager
from app.config import load_config
from app.db import FinanceDB
from app.receipt_ocr import parse_caption_expense, parse_indonesian_amount
from app.telegram_bot import TelegramReceiptBot


class KasRetroCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = FinanceDB(self.root / "test.db", default_budget_idr=3_000_000, default_cycle_start_day=1)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_indonesian_amount_parsing(self) -> None:
        self.assertEqual(parse_indonesian_amount("Rp 45.000"), 45000)
        self.assertEqual(parse_indonesian_amount("ngopi 28k qris"), 28000)
        self.assertEqual(parse_indonesian_amount("1.5jt bayar sewa"), 1500000)
        self.assertEqual(parse_indonesian_amount("parkir 5rb"), 5000)
        self.assertEqual(parse_indonesian_amount("tidak ada angka"), 0)

    def test_caption_parser_fallback(self) -> None:
        cats = self.db.list_categories()
        parsed = parse_caption_expense("35k kopi kenangan qris #makan", cats, "2026-11-26T10:00:00+07:00")
        self.assertEqual(parsed["amount_idr"], 35000)
        self.assertEqual(parsed["category_slug"], "makan")
        self.assertEqual(parsed["payment_method"], "QRIS")
        self.assertEqual(parsed["status"], "confirmed")

    def test_expense_crud_and_summary(self) -> None:
        created = self.db.create_expense(
            amount_idr=45000,
            merchant="=Warung Sederhana",
            category_slug="makan",
            payment_method="QRIS",
            occurred_at="2026-11-26T12:00:00+07:00",
        )
        self.assertEqual(created["amount_idr"], 45000)
        summary = self.db.get_month_summary("2026-11")
        self.assertEqual(summary["total_spent_idr"], 45000)
        self.assertEqual(summary["remaining_budget_idr"], 2955000)

        csv_out = self.db.export_month_csv("2026-11")
        self.assertIn("'=Warung Sederhana", csv_out)

        deleted_path = self.db.delete_expense(created["id"])
        self.assertEqual(deleted_path, "")
        self.assertIsNone(self.db.get_expense(created["id"]))

    def test_auth_fail_closed_and_lockout(self) -> None:
        no_pin = AuthManager("", self.root / "s1.json")
        self.assertFalse(no_pin.pin_set)
        ok, _, _ = no_pin.login("123456", "127.0.0.1")
        self.assertFalse(ok)

        auth = AuthManager("849201", self.root / "s2.json")
        self.assertTrue(auth.pin_set)
        for _ in range(5):
            ok, _, _ = auth.login("000000", "10.0.0.5")
            self.assertFalse(ok)
        # Even the correct PIN is blocked once the IP hits 5 consecutive failures.
        ok_locked, msg, _ = auth.login("849201", "10.0.0.5")
        self.assertFalse(ok_locked)
        self.assertIn("dikunci", msg.lower())

        ok_valid, _, token = auth.login("849201", "10.0.0.6")
        self.assertTrue(ok_valid)
        self.assertTrue(auth.is_authenticated(f"kas_retro_session={token}"))

    def test_bot_keyboard_hides_confirm_when_confirmed(self) -> None:
        cfg = load_config(self.root)
        bot = TelegramReceiptBot(cfg, self.db)
        review_kb = bot._expense_keyboard({"id": 1, "status": "needs_review"})
        review_callbacks = [btn["callback_data"] for row in review_kb["inline_keyboard"] for btn in row]
        self.assertIn("confirm:1", review_callbacks)
        self.assertIn("editmerch:1", review_callbacks)

        confirmed_kb = bot._expense_keyboard({"id": 1, "status": "confirmed"})
        confirmed_callbacks = [btn["callback_data"] for row in confirmed_kb["inline_keyboard"] for btn in row]
        self.assertNotIn("confirm:1", confirmed_callbacks)
        self.assertIn("editmerch:1", confirmed_callbacks)


if __name__ == "__main__":
    unittest.main()
