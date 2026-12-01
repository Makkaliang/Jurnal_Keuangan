"""Telegram long-polling bot for receipt photo ingestion, confirmation, and quick recaps."""

from datetime import datetime
import json
from pathlib import Path
import secrets
import shutil
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .config import Config
from .db import FinanceDB
from .receipt_ocr import extract_receipt_with_gemini, parse_caption_expense, parse_indonesian_amount


MAX_RECEIPT_BYTES = 15 * 1024 * 1024


def format_idr(amount: int) -> str:
    return f"Rp {int(amount):,}".replace(",", ".")


class TelegramReceiptBot:
    """Polls Telegram Bot API updates and logs receipt photos into FinanceDB."""

    def __init__(self, config: Config, db: FinanceDB) -> None:
        self.config = config
        self.db = db
        self._stop = False
        self._offset = self._load_offset()

    @property
    def api_base(self) -> str:
        return f"https://api.telegram.org/bot{self.config.telegram_bot_token}"

    @property
    def file_base(self) -> str:
        return f"https://api.telegram.org/file/bot{self.config.telegram_bot_token}"

    def stop(self) -> None:
        self._stop = True

    def _load_offset(self) -> int:
        if not self.config.offset_path.is_file():
            return 0
        try:
            return int(self.config.offset_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return 0

    def _save_offset(self, offset: int) -> None:
        self._offset = offset
        try:
            self.config.offset_path.write_text(str(offset), encoding="utf-8")
        except OSError:
            pass

    def _tg_call(self, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
        url = f"{self.api_base}/{method}"
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _download_file(self, file_id: str) -> tuple[bytes, str]:
        meta = self._tg_call("getFile", {"file_id": file_id}, timeout=20)
        file_path = meta.get("result", {}).get("file_path", "")
        if not file_path:
            raise ValueError("Path file Telegram tidak tersedia.")
        url = f"{self.file_base}/{file_path}"
        with urllib.request.urlopen(url, timeout=30) as resp:
            content_len = resp.headers.get("Content-Length")
            if content_len and int(content_len) > MAX_RECEIPT_BYTES:
                raise ValueError("Ukuran file foto melebihi batas 15 MB.")
            raw = resp.read(MAX_RECEIPT_BYTES + 1)
            if len(raw) > MAX_RECEIPT_BYTES:
                raise ValueError("Ukuran file foto melebihi batas 15 MB.")
        ext = Path(file_path).suffix.lower() or ".jpg"
        return raw, ext

    def _save_receipt_image(self, raw_bytes: bytes, ext: str) -> str:
        now = datetime.now(self.config.tz)
        month_dir = self.config.receipts_dir / now.strftime("%Y-%m")
        month_dir.mkdir(parents=True, exist_ok=True)
        safe_ext = ext if ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
        filename = f"{now.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}{safe_ext}"
        dest = month_dir / filename
        dest.write_bytes(raw_bytes)
        return f"{now.strftime('%Y-%m')}/{filename}"

    def _remove_receipt_file(self, rel_path: str) -> None:
        if not rel_path:
            return
        try:
            target = (self.config.receipts_dir / rel_path).resolve()
            if self.config.receipts_dir.resolve() in target.parents and target.is_file():
                target.unlink()
        except OSError:
            pass

    def _is_authorized(self, chat_id: int, user_id: int | None) -> bool:
        allowed = self.config.allowed_telegram_ids
        if not allowed:
            return True
        return chat_id in allowed or (user_id is not None and user_id in allowed)

    def _expense_keyboard(self, expense: dict[str, Any]) -> dict[str, Any]:
        eid = expense["id"]
        if expense.get("status") == "needs_review":
            rows = [
                [
                    {"text": "Konfirmasi", "callback_data": f"confirm:{eid}"},
                    {"text": "Ganti Kategori", "callback_data": f"catmenu:{eid}"},
                ],
                [
                    {"text": "Ubah Nominal", "callback_data": f"editamt:{eid}"},
                    {"text": "Ubah Merchant", "callback_data": f"editmerch:{eid}"},
                ],
                [
                    {"text": "Hapus", "callback_data": f"del:{eid}"},
                ],
            ]
        else:
            rows = [
                [
                    {"text": "Ganti Kategori", "callback_data": f"catmenu:{eid}"},
                    {"text": "Ubah Nominal", "callback_data": f"editamt:{eid}"},
                ],
                [
                    {"text": "Ubah Merchant", "callback_data": f"editmerch:{eid}"},
                    {"text": "Hapus", "callback_data": f"del:{eid}"},
                ],
            ]
        return {"inline_keyboard": rows}

    def _format_expense_reply(self, expense: dict[str, Any], engine_label: str = "") -> str:
        status_txt = "Terkonfirmasi" if expense["status"] == "confirmed" else "Perlu Cek Ulang"
        lines = [
            f"TERCATAT #{expense['id']} [{status_txt}]",
            f"Merchant : {expense['merchant']}",
            f"Nominal  : {format_idr(expense['amount_idr'])}",
            f"Kategori : {expense.get('category_name', expense['category_slug'])}",
            f"Metode   : {expense['payment_method']}",
            f"Waktu    : {expense['occurred_at'][:16].replace('T', ' ')} WIB",
        ]
        if expense.get("notes"):
            lines.append(f"Catatan  : {expense['notes']}")
        if engine_label:
            lines.append(f"Pembaca  : {engine_label}")
        if self.config.public_base_url:
            lines.append(f"Dashboard: {self.config.public_base_url}")
        return "\n".join(lines)

    def _send_message(
        self,
        chat_id: int,
        text: str,
        reply_to: int | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> int | None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_to:
            payload["reply_to_message_id"] = reply_to
        if reply_markup:
            payload["reply_markup"] = reply_markup
        res = self._tg_call("sendMessage", payload)
        return res.get("result", {}).get("message_id")

    def _edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            self._tg_call("editMessageText", payload)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code == 400 and "message is not modified" in err_body.lower():
                return
            print(f"[BOT WARN] editMessageText HTTP {exc.code}: {err_body[:200]}", flush=True)

    def _handle_command(self, chat_id: int, message_id: int, text: str) -> None:
        cmd, _, arg = text.strip().partition(" ")
        cmd = cmd.split("@")[0].lower()

        if cmd in ("/start", "/help"):
            help_text = (
                "KAS RETRO - Bot Rekap Struk & Pengeluaran\n\n"
                "Cara pakai:\n"
                "1. Kirim FOTO struk langsung (boleh tambah caption seperti '#makan qris').\n"
                "2. Atau ketik pengeluaran cepat: '35k kopi susu qris #makan'.\n\n"
                "Perintah:\n"
                "/hari - Ringkasan pengeluaran hari ini\n"
                "/bulan - Ringkasan bulan berjalan & sisa anggaran\n"
                "/rekap - Alias untuk /bulan\n"
                "/cari <kata> - Cari transaksi berdasarkan merchant/catatan\n"
                "/batal - Hapus transaksi terakhir yang Anda kirim\n"
                "/status - Cek status bot, Gemini OCR, dan database\n"
                "/id - Lihat Chat ID Telegram Anda"
            )
            self._send_message(chat_id, help_text, reply_to=message_id)
            return

        if cmd == "/hari":
            day = self.db.get_day_summary()
            lines = [
                f"REKAP HARI INI ({day['date']})",
                f"Total    : {format_idr(day['total_spent_idr'])}",
                f"Transaksi: {day['tx_count']} catatan",
            ]
            for item in day["expenses"][:8]:
                lines.append(f"- {item['merchant']}: {format_idr(item['amount_idr'])} ({item['category_name']})")
            self._send_message(chat_id, "\n".join(lines), reply_to=message_id)
            return

        if cmd in ("/bulan", "/rekap"):
            req_month = arg.strip() if arg.strip() else None
            summary = self.db.get_month_summary(req_month)
            cycle_day = int(summary.get("cycle_start_day", 1) or 1)
            cycle_label = summary.get("cycle_label", "")
            header = (
                f"REKAP SIKLUS {summary['month_key']} ({cycle_label})"
                if cycle_day > 1 and cycle_label
                else f"REKAP BULAN {summary['month_key']}" + (f" ({cycle_label})" if cycle_label else "")
            )
            lines = [
                header,
                f"Pengeluaran    : {format_idr(summary['total_spent_idr'])}",
            ]
            if summary.get("total_income_idr", 0) > 0:
                lines.append(f"Pemasukan      : {format_idr(summary['total_income_idr'])}")
            lines.append(
                f"Jumlah Catatan : {summary['tx_count']} pengeluaran (Perlu cek: {summary['needs_review_count']})"
            )
            if summary["monthly_budget_idr"] > 0 and summary["remaining_budget_idr"] is not None:
                lines.append(f"Anggaran       : {format_idr(summary['monthly_budget_idr'])}")
                lines.append(f"Sisa Anggaran  : {format_idr(summary['remaining_budget_idr'])}")
                lines.append(
                    f"Batas Harian   : {format_idr(summary['daily_allowance_idr'])} / hari ({summary['remaining_days']} hari tersisa)"
                )
            top_cats = [c for c in summary["categories"] if c["spent_idr"] > 0][:5]
            if top_cats:
                lines.append("\nKategori Terbesar:")
                for c in top_cats:
                    lines.append(f"- {c['name']}: {format_idr(c['spent_idr'])} ({c['share_pct']}%)")
            self._send_message(chat_id, "\n".join(lines), reply_to=message_id)
            return

        if cmd == "/cari":
            if not arg.strip():
                self._send_message(chat_id, "Gunakan format: /cari indomaret", reply_to=message_id)
                return
            hits = self.db.search_recent(arg, limit=8)
            if not hits:
                self._send_message(chat_id, f"Tidak ada transaksi dengan kata kunci '{arg.strip()}'.", reply_to=message_id)
                return
            lines = [f"HASIL PENCARIAN '{arg.strip()}' ({len(hits)}):"]
            for h in hits:
                lines.append(f"- #{h['id']} {h['occurred_at'][:10]} | {h['merchant']} | {format_idr(h['amount_idr'])}")
            self._send_message(chat_id, "\n".join(lines), reply_to=message_id)
            return

        if cmd == "/batal":
            last_exp = self.db.get_last_expense_for_chat(chat_id)
            if not last_exp:
                self._send_message(chat_id, "Belum ada catatan dari chat ini untuk dibatalkan.", reply_to=message_id)
                return
            rel = self.db.delete_expense(last_exp["id"])
            if rel:
                self._remove_receipt_file(rel)
            self._send_message(
                chat_id,
                f"Transaksi #{last_exp['id']} ({last_exp['merchant']} - {format_idr(last_exp['amount_idr'])}) telah dihapus.",
                reply_to=message_id,
            )
            return

        if cmd == "/status":
            stats = self.db.get_stats()
            gemini_state = (
                f"Aktif ({self.config.gemini_model} -> {self.config.gemini_fallback_model})"
                if self.config.gemini_api_key
                else "Nonaktif (mode caption manual)"
            )
            disk_free_mb = shutil.disk_usage(self.config.data_dir).free // (1024 * 1024)
            lines = [
                "STATUS MAHIKA",
                f"Gemini OCR     : {gemini_state}",
                f"Mode Struk     : Memori saja (tanpa arsip disk)",
                f"Total Catatan  : {stats['total_expenses']}",
                f"Ukuran DB      : {stats['db_size_bytes'] // 1024} KB",
                f"Ruang Disk Sisa: {disk_free_mb} MB",
            ]
            self._send_message(chat_id, "\n".join(lines), reply_to=message_id)
            return

        self._send_message(chat_id, "Perintah tidak dikenali. Ketik /help untuk daftar perintah.", reply_to=message_id)

    def _handle_photo_message(
        self,
        chat_id: int,
        message_id: int,
        file_id: str,
        mime_type: str,
        caption: str,
    ) -> None:
        progress_id = self._send_message(chat_id, "Membaca foto struk...", reply_to=message_id)
        raw_bytes = b""
        try:
            raw_bytes, _ = self._download_file(file_id)
            categories = self.db.list_categories()
            now_iso = datetime.now(self.config.tz).isoformat(timespec="seconds")
            parsed = extract_receipt_with_gemini(
                image_bytes=raw_bytes,
                mime_type=mime_type,
                caption=caption,
                categories=categories,
                api_key=self.config.gemini_api_key,
                model=self.config.gemini_model,
                fallback_model=self.config.gemini_fallback_model,
                now_iso=now_iso,
            )
            expense = self.db.create_expense(
                amount_idr=parsed["amount_idr"],
                merchant=parsed["merchant"],
                category_slug=parsed["category_slug"],
                payment_method=parsed["payment_method"],
                notes=parsed["notes"],
                items=parsed["items"],
                source="telegram",
                status=parsed["status"],
                confidence=parsed["confidence"],
                receipt_path="",
                occurred_at=parsed["occurred_at"],
                telegram_chat_id=chat_id,
                telegram_message_id=message_id,
            )
            reply_text = self._format_expense_reply(expense, parsed.get("ocr_engine", ""))
            if parsed.get("ocr_error") and parsed.get("amount_idr", 0) <= 0:
                reply_text += f"\nInfo AI  : {parsed['ocr_error']}"
            markup = self._expense_keyboard(expense)
            if progress_id:
                self._edit_message(chat_id, progress_id, reply_text, reply_markup=markup)
            else:
                self._send_message(chat_id, reply_text, reply_to=message_id, reply_markup=markup)
        except Exception as exc:
            err_msg = f"Gagal memproses foto struk: {exc}"
            if progress_id:
                self._edit_message(chat_id, progress_id, err_msg)
            else:
                self._send_message(chat_id, err_msg, reply_to=message_id)
        finally:
            # Release receipt bytes immediately; never persist receipt photos to disk.
            raw_bytes = b""

    def _handle_callback(self, callback: dict[str, Any]) -> None:
        cb_id = callback["id"]
        data = callback.get("data", "")
        msg = callback.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        message_id = msg.get("message_id")
        user_id = callback.get("from", {}).get("id")

        if not chat_id or not self._is_authorized(chat_id, user_id):
            self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Akses ditolak."})
            return

        parts = data.split(":")
        action = parts[0] if parts else ""

        try:
            if action == "confirm" and len(parts) == 2 and parts[1].isdigit():
                eid = int(parts[1])
                updated = self.db.update_expense(eid, {"status": "confirmed"})
                if updated:
                    self._edit_message(
                        chat_id,
                        message_id,
                        self._format_expense_reply(updated),
                        reply_markup=self._expense_keyboard(updated),
                    )
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Terkonfirmasi dan tersimpan di dashboard."})
                else:
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Catatan tidak ditemukan."})
                return

            if action == "catmenu" and len(parts) == 2 and parts[1].isdigit():
                eid = int(parts[1])
                cats = self.db.list_categories()
                keyboard = []
                row = []
                for c in cats:
                    row.append({"text": c["name"], "callback_data": f"setcat:{eid}:{c['slug']}"})
                    if len(row) == 2:
                        keyboard.append(row)
                        row = []
                if row:
                    keyboard.append(row)
                self._tg_call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id, "reply_markup": {"inline_keyboard": keyboard}})
                self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
                return

            if action == "setcat" and len(parts) == 3 and parts[1].isdigit():
                eid = int(parts[1])
                slug = parts[2]
                updated = self.db.update_expense(eid, {"category_slug": slug, "status": "confirmed"})
                if updated:
                    self._edit_message(
                        chat_id,
                        message_id,
                        self._format_expense_reply(updated),
                        reply_markup=self._expense_keyboard(updated),
                    )
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": f"Kategori diubah ke {updated['category_name']}."})
                else:
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Catatan tidak ditemukan."})
                return

            if action == "editamt" and len(parts) == 2 and parts[1].isdigit():
                eid = int(parts[1])
                self.db.set_bot_edit_state(chat_id, eid, "amount_idr")
                self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
                self._send_message(chat_id, f"Kirim nominal baru (Rupiah) untuk catatan #{eid}, contoh: 52500 atau 52.5k", reply_to=message_id)
                return

            if action == "editmerch" and len(parts) == 2 and parts[1].isdigit():
                eid = int(parts[1])
                self.db.set_bot_edit_state(chat_id, eid, "merchant")
                self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
                self._send_message(chat_id, f"Kirim nama merchant baru untuk catatan #{eid}, contoh: SPBU Pertamina Cimahi", reply_to=message_id)
                return

            if action == "del" and len(parts) == 2 and parts[1].isdigit():
                eid = int(parts[1])
                rel = self.db.delete_expense(eid)
                if rel is not None:
                    if rel:
                        self._remove_receipt_file(rel)
                    self._edit_message(chat_id, message_id, f"Catatan #{eid} telah dihapus.")
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Dihapus."})
                else:
                    self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Sudah terhapus."})
                return

            self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
        except Exception as exc:
            print(f"[BOT ERROR] callback {action}: {exc}", flush=True)
            try:
                self._tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Gagal memproses tombol, coba lagi."})
            except Exception:
                pass

    def process_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
            return

        msg = update.get("message")
        if not msg:
            return
        chat_id = msg.get("chat", {}).get("id")
        message_id = msg.get("message_id")
        user_id = msg.get("from", {}).get("id")
        if not chat_id:
            return

        text = (msg.get("text") or "").strip()
        if text.split("@")[0].lower() == "/id":
            self._send_message(chat_id, f"Chat ID Telegram Anda: {chat_id}", reply_to=message_id)
            return

        if not self._is_authorized(chat_id, user_id):
            self._send_message(
                chat_id,
                f"Chat ID {chat_id} belum terdaftar di ALLOWED_TELEGRAM_IDS pada VPS.",
                reply_to=message_id,
            )
            return

        caption = (msg.get("caption") or "").strip()
        photos = msg.get("photo") or []
        if photos:
            best = max(photos, key=lambda p: p.get("file_size", 0))
            self._handle_photo_message(chat_id, message_id, best["file_id"], "image/jpeg", caption)
            return

        doc = msg.get("document") or {}
        if doc and str(doc.get("mime_type", "")).startswith("image/"):
            self._handle_photo_message(chat_id, message_id, doc["file_id"], doc["mime_type"], caption)
            return

        if not text:
            return

        if text.startswith("/"):
            self.db.clear_bot_edit_state(chat_id)
            self._handle_command(chat_id, message_id, text)
            return

        # Complete pending nominal or merchant edit requested from inline keyboard.
        pending = self.db.get_bot_edit_state(chat_id)
        if pending and pending["field"] == "amount_idr":
            new_amt = parse_indonesian_amount(text)
            if new_amt > 0:
                self.db.clear_bot_edit_state(chat_id)
                updated = self.db.update_expense(pending["expense_id"], {"amount_idr": new_amt, "status": "confirmed"})
                if updated:
                    self._send_message(
                        chat_id,
                        self._format_expense_reply(updated),
                        reply_to=message_id,
                        reply_markup=self._expense_keyboard(updated),
                    )
                    return
        elif pending and pending["field"] == "merchant":
            new_merch = text.strip()[:120]
            if new_merch:
                self.db.clear_bot_edit_state(chat_id)
                updated = self.db.update_expense(pending["expense_id"], {"merchant": new_merch, "status": "confirmed"})
                if updated:
                    self._send_message(
                        chat_id,
                        self._format_expense_reply(updated),
                        reply_to=message_id,
                        reply_markup=self._expense_keyboard(updated),
                    )
                    return

        categories = self.db.list_categories()
        now_iso = datetime.now(self.config.tz).isoformat(timespec="seconds")
        parsed = parse_caption_expense(text, categories, now_iso)
        if parsed["amount_idr"] <= 0:
            self._send_message(
                chat_id,
                "Nominal tidak terbaca. Kirim foto struk atau ketik format seperti: 35k nasi padang qris",
                reply_to=message_id,
            )
            return

        expense = self.db.create_expense(
            amount_idr=parsed["amount_idr"],
            merchant=parsed["merchant"],
            category_slug=parsed["category_slug"],
            payment_method=parsed["payment_method"],
            notes=parsed["notes"],
            items=[],
            source="telegram",
            status="confirmed",
            confidence=1.0,
            receipt_path="",
            occurred_at=now_iso,
            telegram_chat_id=chat_id,
            telegram_message_id=message_id,
        )
        self._send_message(
            chat_id,
            self._format_expense_reply(expense, "catatan teks"),
            reply_to=message_id,
            reply_markup=self._expense_keyboard(expense),
        )

    def run_forever(self) -> None:
        if not self.config.telegram_bot_token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN belum diisi di .env.")
        backoff = 2
        print("[BOT] KAS RETRO Telegram polling aktif.", flush=True)
        while not self._stop:
            try:
                res = self._tg_call(
                    "getUpdates",
                    {"offset": self._offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=35,
                )
                backoff = 2
                for upd in res.get("result", []):
                    uid = int(upd["update_id"])
                    try:
                        self.process_update(upd)
                    except Exception as exc:
                        print(f"[BOT ERROR] update {uid}: {exc}", flush=True)
                    finally:
                        self._save_offset(uid + 1)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if self._stop:
                    break
                print(f"[BOT WARN] Koneksi polling tertunda ({exc}); mencoba lagi dalam {backoff}d.", flush=True)
                time.sleep(backoff)
                backoff = min(30, backoff * 2)
            except Exception as exc:
                if self._stop:
                    break
                print(f"[BOT ERROR] {exc}", flush=True)
                time.sleep(5)
