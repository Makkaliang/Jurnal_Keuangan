"""Threaded HTTP server serving static dashboard assets and authenticated finance APIs."""

import base64
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_policy_default
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .auth import AuthManager
from .config import Config, _normalize_origin
from .db import FinanceDB
from .receipt_ocr import (
    GeminiTemporaryError,
    MAX_STATEMENT_PDF_BYTES,
    PdfPasswordRequiredError,
    extract_bank_statement_with_gemini,
    extract_receipt_with_gemini,
)


MAX_JSON_BODY = 16 * 1024 * 1024
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_STATEMENT_MULTIPART_BYTES = 12 * 1024 * 1024
MAX_LOGIN_BODY = 4096

RECEIPT_REL_RE = re.compile(r"^\d{4}-\d{2}/[A-Za-z0-9_.-]+$")
ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
EXT_MAP = {
    "image/png": ".png",
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
}

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/mahika": ("mahika.html", "text/html; charset=utf-8"),
    "/mahika.html": ("mahika.html", "text/html; charset=utf-8"),
    "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _parse_multipart_form(content_type: str, raw_body: bytes) -> tuple[bytes, str, str, dict[str, str]]:
    """Parses multipart/form-data without cgi. Returns (file_bytes, filename, mime_type, text_fields)."""
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
    msg = BytesParser(policy=email_policy_default).parsebytes(header + raw_body)
    if not msg.is_multipart():
        raise ValueError("Payload multipart/form-data tidak valid.")

    file_bytes = b""
    file_name = ""
    mime_type = "application/octet-stream"
    fields: dict[str, str] = {}

    for part in msg.iter_parts():
        field_name = (part.get_param("name", header="content-disposition") or "").strip().lower()
        filename = part.get_filename() or ""
        payload = part.get_payload(decode=True) or b""

        if filename or field_name in ("file", "receipt", "image", "statement", "pdf"):
            if payload and not file_bytes:
                file_bytes = payload
                file_name = filename
                ctype = (part.get_content_type() or "").lower()
                if ctype and ctype != "application/octet-stream":
                    mime_type = ctype
                elif filename:
                    guessed, _ = mimetypes.guess_type(filename)
                    if guessed:
                        mime_type = guessed.lower()
        elif field_name:
            fields[field_name] = payload.decode("utf-8", errors="replace").strip()

    return file_bytes, file_name, mime_type, fields


def _parse_multipart_upload(content_type: str, raw_body: bytes) -> tuple[bytes, str, str]:
    """Parses multipart/form-data without deprecated cgi module. Returns (img_bytes, mime, caption)."""
    img_bytes, filename, mime_type, fields = _parse_multipart_form(content_type, raw_body)
    if mime_type not in EXT_MAP:
        guessed, _ = mimetypes.guess_type(filename) if filename else (None, None)
        mime_type = guessed.lower() if (guessed and guessed.lower() in EXT_MAP) else "image/jpeg"
    return img_bytes, mime_type, fields.get("caption", "")


class KasRetroHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        config: Config,
        db: FinanceDB,
        auth: AuthManager,
    ) -> None:
        self.config = config
        self.db = db
        self.auth = auth
        super().__init__(server_address, handler_cls)


class KasRetroHandler(BaseHTTPRequestHandler):
    server: KasRetroHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return forwarded or self.client_address[0]

    def _is_https(self) -> bool:
        return self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _cors_headers(self) -> list[tuple[str, str]]:
        raw_origin = self.headers.get("Origin", "")
        norm_origin = _normalize_origin(raw_origin)
        if not norm_origin or norm_origin not in self.server.config.cors_allowed_origins:
            return []
        return [
            ("Access-Control-Allow-Origin", norm_origin),
            ("Access-Control-Allow-Credentials", "true"),
            ("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS"),
            ("Access-Control-Allow-Headers", "Content-Type, Authorization"),
            ("Access-Control-Max-Age", "600"),
            ("Vary", "Origin"),
        ]

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in self._cors_headers():
            self.send_header(k, v)

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        data: bytes,
        cache_control: str = "no-cache",
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_raw_body(self, max_bytes: int = MAX_JSON_BODY) -> bytes:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("Content-Length tidak valid.")
        if length <= 0 or length > max_bytes:
            raise ValueError("Ukuran payload di luar batas.")
        return self.rfile.read(length)

    def _read_json_body(self, max_bytes: int = MAX_JSON_BODY) -> dict[str, Any]:
        raw = self._read_raw_body(max_bytes=max_bytes)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Body JSON tidak valid.")
        if not isinstance(data, dict):
            raise ValueError("Body JSON harus berupa objek.")
        return data

    def _is_authenticated(self) -> bool:
        return self.server.auth.is_authenticated(
            cookie_header=self.headers.get("Cookie", ""),
            auth_header=self.headers.get("Authorization", ""),
        )

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Sesi belum aktif. Silakan masuk dengan PIN atau Bearer token."})
        return False

    def _validate_receipt_path(self, raw_path: Any) -> str:
        """Strictly validates receipt_path against path traversal and confirms file exists in data/receipts/."""
        if raw_path is None:
            return ""
        text = str(raw_path).strip()
        if not text:
            return ""
        if "\\" in text or ".." in text or "\x00" in text or not RECEIPT_REL_RE.fullmatch(text):
            raise ValueError("receipt_path tidak valid.")
        root = self.server.config.receipts_dir.resolve()
        target = (root / text).resolve()
        if root not in target.parents or not target.is_file():
            raise ValueError("receipt_path tidak ditemukan di direktori data/receipts/.")
        return text

    def _unlink_receipt_if_present(self, rel_path: str) -> None:
        if not rel_path:
            return
        root = self.server.config.receipts_dir.resolve()
        target = (root / rel_path).resolve()
        if root in target.parents and target.is_file():
            try:
                target.unlink()
            except OSError:
                pass

    def _validate_receipt_image_in_memory(self, img_bytes: bytes, mime_type: str) -> tuple[str, datetime]:
        if not img_bytes or len(img_bytes) > MAX_UPLOAD_BYTES:
            raise ValueError("Ukuran foto struk harus antara 1 byte dan 12 MB.")
        clean_mime = mime_type.lower() if mime_type.lower() in EXT_MAP else "image/jpeg"
        return clean_mime, datetime.now(self.server.config.tz)

    def _handle_receipt_file(self, rel_path: str) -> None:
        if not self._require_auth():
            return
        clean_rel = unquote(rel_path).lstrip("/")
        if ".." in clean_rel or not RECEIPT_REL_RE.fullmatch(clean_rel):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Berkas struk tidak ditemukan."})
            return
        root = self.server.config.receipts_dir.resolve()
        target = (root / clean_rel).resolve()
        if root not in target.parents or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Berkas struk tidak ditemukan."})
            return
        ctype, _ = mimetypes.guess_type(target.name)
        self._send_bytes(
            HTTPStatus.OK,
            ctype or "image/jpeg",
            target.read_bytes(),
            cache_control="private, max-age=86400",
        )

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in STATIC_FILES:
            filename, ctype = STATIC_FILES[path]
            target = self.server.config.web_dir / filename
            if not target.is_file() and filename == "mahika.html":
                target = self.server.config.web_dir / "index.html"
            if not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Aset '{filename}' tidak ditemukan."})
                return
            self._send_bytes(HTTPStatus.OK, ctype, target.read_bytes(), cache_control="no-cache")
            return

        if path == "/favicon.ico":
            fav_target = self.server.config.web_dir / "assets" / "favicon-32.png"
            if not fav_target.is_file():
                fav_target = self.server.config.web_dir / "assets" / "favicon-64.png"
            if not fav_target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Favicon tidak ditemukan."})
                return
            self._send_bytes(HTTPStatus.OK, "image/png", fav_target.read_bytes(), cache_control="public, max-age=86400")
            return

        if path.startswith("/assets/"):
            raw_name = unquote(path[len("/assets/"):])
            if "/" in raw_name or "\\" in raw_name or ".." in raw_name or not ASSET_NAME_RE.fullmatch(raw_name):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Aset tidak ditemukan."})
                return
            assets_root = (self.server.config.web_dir / "assets").resolve()
            target = (assets_root / raw_name).resolve()
            if assets_root not in target.parents or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Aset tidak ditemukan."})
                return
            ctype, _ = mimetypes.guess_type(target.name)
            self._send_bytes(
                HTTPStatus.OK,
                ctype or "application/octet-stream",
                target.read_bytes(),
                cache_control="public, max-age=86400",
            )
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "kas-retro"})
            return

        if path == "/api/session":
            self._send_json(
                HTTPStatus.OK,
                {
                    "auth": self._is_authenticated(),
                    "pin_set": self.server.auth.pin_set,
                },
            )
            return

        if path.startswith("/api/receipts/"):
            self._handle_receipt_file(path[len("/api/receipts/"):])
            return

        if not self._require_auth():
            return

        month = qs.get("month", [""])[0]

        if path == "/api/summary":
            self._send_json(HTTPStatus.OK, self.server.db.get_month_summary(month))
            return

        if path == "/api/wallets":
            wallets = self.server.db.list_wallets()
            totals = self.server.db.get_wallet_totals()
            self._send_json(HTTPStatus.OK, {"wallets": wallets, **totals})
            return

        if path == "/api/transactions":
            raw_limit = qs.get("limit", ["500"])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                limit = 500
            items = self.server.db.list_transactions(
                month_key=month,
                tx_type=qs.get("type", [""])[0],
                search=qs.get("q", [""])[0],
                category=qs.get("category", [""])[0],
                wallet_id=qs.get("wallet_id", [""])[0],
                payment_method=qs.get("payment", [""])[0],
                source=qs.get("source", [""])[0],
                status=qs.get("status", [""])[0],
                sort_by=qs.get("sort", ["newest"])[0],
                limit=limit,
            )
            self._send_json(HTTPStatus.OK, {"transactions": items})
            return

        if path.startswith("/api/transactions/"):
            raw_id = path[len("/api/transactions/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            item = self.server.db.get_transaction(int(raw_id))
            if not item:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            self._send_json(HTTPStatus.OK, {"transaction": item})
            return

        if path == "/api/budgets":
            self._send_json(HTTPStatus.OK, self.server.db.get_budgets(month))
            return

        if path == "/api/expenses":
            items = self.server.db.list_expenses(
                month_key=month,
                search=qs.get("q", [""])[0],
                category=qs.get("category", [""])[0],
                payment_method=qs.get("payment", [""])[0],
                source=qs.get("source", [""])[0],
                status=qs.get("status", [""])[0],
                sort_by=qs.get("sort", ["newest"])[0],
            )
            self._send_json(HTTPStatus.OK, {"expenses": items})
            return

        if path == "/api/trends":
            self._send_json(HTTPStatus.OK, {"months": self.server.db.get_six_month_trends(month)})
            return

        if path == "/api/categories":
            kind = qs.get("kind", ["expense"])[0]
            self._send_json(HTTPStatus.OK, {"categories": self.server.db.list_categories(kind=kind)})
            return

        if path == "/api/settings":
            self._send_json(HTTPStatus.OK, self.server.db.get_settings())
            return

        if path == "/api/status":
            stats = self.server.db.get_stats()
            cfg = self.server.config
            self._send_json(
                HTTPStatus.OK,
                {
                    "telegram_configured": bool(cfg.telegram_bot_token),
                    "gemini_configured": bool(cfg.gemini_api_key),
                    "gemini_model": cfg.gemini_model,
                    "gemini_fallback_model": cfg.gemini_fallback_model,
                    "whitelist_count": len(cfg.allowed_telegram_ids),
                    "timezone": f"UTC+{cfg.timezone_offset_hours}" if cfg.timezone_offset_hours >= 0 else f"UTC{cfg.timezone_offset_hours}",
                    **stats,
                },
            )
            return

        if path == "/api/export.csv":
            csv_text = self.server.db.export_month_csv(month)
            mkey = re.sub(r"[^0-9-]", "", month) or self.server.db.get_active_period_key()
            self._send_bytes(
                HTTPStatus.OK,
                "text/csv; charset=utf-8",
                ("\ufeff" + csv_text).encode("utf-8"),
                cache_control="no-store",
                extra_headers=[("Content-Disposition", f'attachment; filename="kas-retro-{mkey}.csv"')],
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})

    def do_POST(self) -> None:
        path = urlparse(self.path).path

        if path == "/api/login":
            try:
                body = self._read_json_body(MAX_LOGIN_BODY)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            pin = str(body.get("pin", ""))
            ok, err, token = self.server.auth.login(pin, self._client_ip())
            if not ok or not token:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": err})
                return
            cookie = self.server.auth.build_set_cookie(token, self._is_https())
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "auth": True, "token": token},
                [("Set-Cookie", cookie)],
            )
            return

        if path == "/api/logout":
            self.server.auth.logout(
                cookie_header=self.headers.get("Cookie", ""),
                auth_header=self.headers.get("Authorization", ""),
            )
            cookie = self.server.auth.build_clear_cookie(self._is_https())
            self._send_json(HTTPStatus.OK, {"ok": True, "auth": False}, [("Set-Cookie", cookie)])
            return

        if not self._require_auth():
            return

        if path == "/api/scan-receipt":
            self._handle_scan_receipt()
            return

        if path == "/api/import/parse-statement":
            self._handle_parse_statement()
            return

        try:
            body = self._read_json_body(MAX_JSON_BODY)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/transactions/batch":
            items = body.get("items")
            if not isinstance(items, list) or len(items) == 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Daftar transaksi (items) tidak boleh kosong."})
                return
            wallet_id = str(body.get("wallet_id", "") or "").strip()
            try:
                result = self.server.db.create_transactions_batch(
                    wallet_id=wallet_id,
                    items=items,
                    source="manual",
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        if path == "/api/wallets":
            try:
                raw_bal = body.get("balance_idr", body.get("balance", 0))
                balance = int(raw_bal if raw_bal is not None else 0)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Saldo dompet harus berupa angka bulat."})
                return
            try:
                created = self.server.db.create_wallet(
                    name=str(body.get("name", "")),
                    wallet_type=str(body.get("wallet_type", body.get("type", "cash")) or "cash"),
                    account_group=body.get("account_group"),
                    account_number=str(body.get("account_number", "") or ""),
                    balance_idr=balance,
                    color=str(body.get("color", "#86B39D") or "#86B39D"),
                    icon=str(body.get("icon", "wallet") or "wallet"),
                    is_default=bool(body.get("is_default", False)),
                    wallet_id=str(body.get("id", "") or ""),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            totals = self.server.db.get_wallet_totals()
            self._send_json(HTTPStatus.CREATED, {"wallet": created, **totals})
            return

        if path == "/api/transfers":
            try:
                raw_amt = body.get("amount_idr", body.get("amount", 0))
                amount = int(raw_amt)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal transfer harus berupa angka bulat."})
                return
            if amount <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal transfer harus lebih besar dari Rp 0."})
                return
            from_wid = str(body.get("from_wallet_id", body.get("wallet_id", "")) or "").strip()
            to_wid = str(body.get("to_wallet_id", "") or "").strip()
            if not from_wid or not to_wid:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "from_wallet_id dan to_wallet_id wajib diisi."})
                return
            try:
                result = self.server.db.create_transfer(
                    from_wallet_id=from_wid,
                    to_wallet_id=to_wid,
                    amount_idr=amount,
                    notes=str(body.get("notes", "") or ""),
                    occurred_at=str(body.get("occurred_at", body.get("date", "")) or ""),
                    source="manual",
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        if path == "/api/transactions":
            raw_amt = body.get("amount_idr", body.get("amount", 0))
            try:
                amount = int(raw_amt)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal harus berupa angka bulat."})
                return
            if amount <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal harus lebih besar dari Rp 0."})
                return
            tx_type = str(body.get("type", body.get("tx_type", "expense")) or "expense").strip().lower()
            merchant = str(body.get("merchant", body.get("title", "")) or "").strip()
            if tx_type != "transfer" and not merchant:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nama merchant atau judul transaksi wajib diisi."})
                return
            try:
                receipt_path = self._validate_receipt_path(body.get("receipt_path"))
                items = body.get("items") if isinstance(body.get("items"), list) else []
                created = self.server.db.create_transaction(
                    tx_type=tx_type,
                    amount_idr=amount,
                    merchant=merchant,
                    category_slug=str(body.get("category_slug", body.get("category", "")) or ""),
                    wallet_id=body.get("wallet_id"),
                    to_wallet_id=body.get("to_wallet_id"),
                    payment_method=str(body.get("payment_method", "Tunai") or "Tunai"),
                    notes=str(body.get("notes", "") or ""),
                    items=items,
                    source="manual",
                    status=str(body.get("status", "confirmed") or "confirmed"),
                    receipt_path=receipt_path,
                    occurred_at=str(body.get("occurred_at", body.get("date", "")) or ""),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            wallet = self.server.db.get_wallet(created["wallet_id"]) if created.get("wallet_id") else None
            self._send_json(HTTPStatus.CREATED, {"transaction": created, "wallet": wallet})
            return

        if path == "/api/expenses":
            try:
                amount = int(body.get("amount_idr", 0))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal harus berupa angka bulat."})
                return
            if amount <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nominal harus lebih besar dari Rp 0."})
                return
            merchant = str(body.get("merchant", "")).strip()
            if not merchant:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nama merchant atau keperluan wajib diisi."})
                return
            try:
                receipt_path = self._validate_receipt_path(body.get("receipt_path"))
                created = self.server.db.create_expense(
                    amount_idr=amount,
                    merchant=merchant,
                    category_slug=str(body.get("category_slug", "lainnya")),
                    payment_method=str(body.get("payment_method", "Tunai")),
                    notes=str(body.get("notes", "")),
                    source="manual",
                    status=str(body.get("status", "confirmed")),
                    receipt_path=receipt_path,
                    occurred_at=str(body.get("occurred_at", "") or ""),
                    wallet_id=body.get("wallet_id"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"expense": created})
            return

        if path == "/api/upload-receipt":
            b64 = str(body.get("image_base64", ""))
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            try:
                img_bytes = base64.b64decode(b64, validate=True)
            except Exception:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Data foto struk tidak valid."})
                return
            try:
                clean_mime, now = self._validate_receipt_image_in_memory(
                    img_bytes, str(body.get("mime_type", "image/jpeg"))
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            caption = str(body.get("caption", "")).strip()
            categories = self.server.db.list_categories(kind="expense")
            try:
                parsed = extract_receipt_with_gemini(
                    image_bytes=img_bytes,
                    mime_type=clean_mime,
                    caption=caption,
                    categories=categories,
                    api_key=self.server.config.gemini_api_key,
                    model=self.server.config.gemini_model,
                    fallback_model=self.server.config.gemini_fallback_model,
                    now_iso=now.isoformat(timespec="seconds"),
                )
            finally:
                img_bytes = b""
            created = self.server.db.create_expense(
                amount_idr=parsed["amount_idr"],
                merchant=parsed["merchant"],
                category_slug=parsed["category_slug"],
                payment_method=parsed["payment_method"],
                notes=parsed["notes"],
                items=parsed["items"],
                source="manual",
                status=parsed["status"],
                confidence=parsed["confidence"],
                receipt_path="",
                occurred_at=parsed["occurred_at"],
                wallet_id=body.get("wallet_id"),
            )
            self._send_json(HTTPStatus.CREATED, {"expense": created, "ocr_engine": parsed.get("ocr_engine", "")})
            return

        if path == "/api/categories":
            try:
                cat = self.server.db.upsert_category(
                    slug=str(body.get("slug", "")),
                    name=str(body.get("name", "")),
                    budget_idr=int(body.get("budget_idr", 0) or 0),
                    kind=body.get("kind"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"category": cat})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})

    def _handle_scan_receipt(self) -> None:
        """Accepts multipart/form-data or JSON base64 image, runs Gemini OCR strictly in memory (never saves to disk)."""
        ctype = self.headers.get("Content-Type", "")
        img_bytes = b""
        try:
            if ctype.lower().startswith("multipart/form-data"):
                raw = self._read_raw_body(MAX_JSON_BODY)
                img_bytes, mime_type, caption = _parse_multipart_upload(ctype, raw)
            else:
                body = self._read_json_body(MAX_JSON_BODY)
                b64 = str(body.get("image_base64", ""))
                if "," in b64 and b64.startswith("data:"):
                    header_part, b64 = b64.split(",", 1)
                    if ";base64" in header_part and ":" in header_part:
                        guessed_mime = header_part.split(":", 1)[1].split(";", 1)[0].strip().lower()
                        if guessed_mime in EXT_MAP and not body.get("mime_type"):
                            body["mime_type"] = guessed_mime
                try:
                    img_bytes = base64.b64decode(b64, validate=True)
                except Exception:
                    raise ValueError("Data foto struk base64 tidak valid.")
                mime_type = str(body.get("mime_type", "image/jpeg") or "image/jpeg")
                caption = str(body.get("caption", "") or "").strip()

            clean_mime, now = self._validate_receipt_image_in_memory(img_bytes, mime_type)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        categories = self.server.db.list_categories(kind="expense")
        cat_name_map = {c["slug"]: c["name"] for c in categories}
        try:
            parsed = extract_receipt_with_gemini(
                image_bytes=img_bytes,
                mime_type=clean_mime,
                caption=caption,
                categories=categories,
                api_key=self.server.config.gemini_api_key,
                model=self.server.config.gemini_model,
                fallback_model=self.server.config.gemini_fallback_model,
                now_iso=now.isoformat(timespec="seconds"),
            )
        finally:
            img_bytes = b""

        if parsed.get("ocr_error") and int(parsed.get("amount_idr") or 0) <= 0:
            err_code = int(parsed.get("ocr_status_code") or HTTPStatus.SERVICE_UNAVAILABLE)
            http_status = HTTPStatus.SERVICE_UNAVAILABLE if err_code in (429, 503, 504) else HTTPStatus.BAD_GATEWAY
            self._send_json(http_status, {"error": parsed["ocr_error"]})
            return

        cat_slug = parsed["category_slug"]
        cat_name = cat_name_map.get(cat_slug, "Lainnya")
        occ = parsed["occurred_at"]
        self._send_json(
            HTTPStatus.OK,
            {
                "title": parsed["merchant"],
                "merchant": parsed["merchant"],
                "amount": parsed["amount_idr"],
                "amount_idr": parsed["amount_idr"],
                "category": cat_name,
                "category_slug": cat_slug,
                "payment_method": parsed["payment_method"],
                "date": occ[:10],
                "occurred_at": occ,
                "items": parsed["items"],
                "notes": parsed["notes"],
                "confidence": parsed["confidence"],
                "status": parsed["status"],
                "receipt_path": "",
                "receipt_url": "",
                "ocr_engine": parsed.get("ocr_engine", ""),
                "model": parsed.get("model", ""),
            },
        )

    def _handle_parse_statement(self) -> None:
        """Parses an uploaded bank statement PDF strictly in memory via Gemini and checks duplicates."""
        ctype = self.headers.get("Content-Type", "")
        try:
            if ctype.lower().startswith("multipart/form-data"):
                raw = self._read_raw_body(MAX_STATEMENT_MULTIPART_BYTES)
                pdf_bytes, _, _, fields = _parse_multipart_form(ctype, raw)
                wallet_id = fields.get("wallet_id", "").strip()
                password = fields.get("password", "")
            else:
                body = self._read_json_body(MAX_JSON_BODY)
                b64 = str(body.get("pdf_base64", "") or "")
                if "," in b64 and b64.startswith("data:"):
                    b64 = b64.split(",", 1)[1]
                try:
                    pdf_bytes = base64.b64decode(b64, validate=True)
                except Exception:
                    raise ValueError("Data PDF base64 tidak valid.")
                wallet_id = str(body.get("wallet_id", "") or "").strip()
                password = str(body.get("password", "") or "")

            if not pdf_bytes:
                raise ValueError("File PDF mutasi wajib diunggah.")
            if len(pdf_bytes) > MAX_STATEMENT_PDF_BYTES:
                raise ValueError("Ukuran file PDF melebihi batas maksimal 10 MB.")
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        wallets = self.server.db.list_wallets()
        target_wallet = None
        if wallet_id:
            target_wallet = next((w for w in wallets if w["id"] == wallet_id), None)
            if not target_wallet:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Dompet '{wallet_id}' tidak ditemukan."})
                return
        else:
            target_wallet = next((w for w in wallets if w.get("is_default")), wallets[0] if wallets else None)
            if not target_wallet:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Belum ada dompet yang tersedia."})
                return

        categories = self.server.db.list_categories(kind="all")
        cat_name_map = {c["slug"]: c["name"] for c in categories}

        try:
            extracted = extract_bank_statement_with_gemini(
                pdf_bytes=pdf_bytes,
                categories=categories,
                api_key=self.server.config.gemini_api_key,
                model=self.server.config.gemini_model,
                fallback_model=self.server.config.gemini_fallback_model,
                tz_offset_hours=self.server.config.timezone_offset_hours,
                password=password,
            )
        except PdfPasswordRequiredError:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {
                    "error": "pdf_password_required",
                    "message": "PDF terkunci password. Masukkan password e-statement lalu coba lagi.",
                },
            )
            return
        except GeminiTemporaryError as exc:
            http_status = (
                HTTPStatus.SERVICE_UNAVAILABLE
                if exc.status_code in (429, 503, 504)
                else HTTPStatus.BAD_GATEWAY
            )
            self._send_json(http_status, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except RuntimeError as exc:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            return
        finally:
            # Ensure PDF bytes reference is released immediately; never written to disk.
            pdf_bytes = b""

        enriched_items = []
        dup_count = 0
        for item in extracted.get("items", []):
            dup = self.server.db.find_possible_duplicate(
                date_str=item["date"],
                amount_idr=item["amount_idr"],
                tx_type=item["tx_type"],
                wallet_id=target_wallet["id"],
            )
            is_dup = dup is not None
            if is_dup:
                dup_count += 1
            dup_hint = (
                f"Mirip #{dup['id']} ({dup['date']}, {dup['merchant']} via {dup['source']})"
                if dup
                else ""
            )
            enriched_items.append(
                {
                    **item,
                    "category_name": cat_name_map.get(item["category_slug"], item["category_slug"]),
                    "is_possible_duplicate": is_dup,
                    "duplicate_match": dup,
                    "duplicate_hint": dup_hint,
                }
            )

        self._send_json(
            HTTPStatus.OK,
            {
                "wallet_id": target_wallet["id"],
                "wallet_name": target_wallet["name"],
                "bank_name": extracted.get("bank_name", ""),
                "statement_period": extracted.get("statement_period", ""),
                "model": extracted.get("model", ""),
                "total_extracted": len(enriched_items),
                "duplicate_count": dup_count,
                "items": enriched_items,
            },
        )

    def _handle_update(self) -> None:
        if not self._require_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        qs = parse_qs(parsed_url.query)
        try:
            body = self._read_json_body(MAX_JSON_BODY)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path.startswith("/api/wallets/"):
            wid = unquote(path[len("/api/wallets/"):]).strip()
            if not wid:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID dompet tidak valid."})
                return
            try:
                updated = self.server.db.update_wallet(wid, body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not updated:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Dompet tidak ditemukan."})
                return
            totals = self.server.db.get_wallet_totals()
            self._send_json(HTTPStatus.OK, {"wallet": updated, **totals})
            return

        if path.startswith("/api/transactions/"):
            raw_id = path[len("/api/transactions/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            try:
                if "receipt_path" in body:
                    body = dict(body)
                    body["receipt_path"] = self._validate_receipt_path(body.get("receipt_path"))
                updated = self.server.db.update_transaction(int(raw_id), body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not updated:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            self._send_json(HTTPStatus.OK, {"transaction": updated})
            return

        if path == "/api/budgets":
            month = qs.get("month", [""])[0] or str(body.get("month", "") or "")
            try:
                updated = self.server.db.update_budgets(body, month_key=month or None)
            except (TypeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, updated)
            return

        if path.startswith("/api/expenses/"):
            raw_id = path[len("/api/expenses/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            try:
                if "receipt_path" in body:
                    body = dict(body)
                    body["receipt_path"] = self._validate_receipt_path(body.get("receipt_path"))
                updated = self.server.db.update_expense(int(raw_id), body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not updated:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            self._send_json(HTTPStatus.OK, {"expense": updated})
            return

        if path.startswith("/api/categories/"):
            slug = unquote(path[len("/api/categories/"):]).strip().lower()
            try:
                cat = self.server.db.upsert_category(
                    slug=slug,
                    name=str(body.get("name", slug)),
                    budget_idr=int(body.get("budget_idr", 0) or 0),
                    kind=body.get("kind"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"category": cat})
            return

        if path == "/api/settings":
            try:
                updated = self.server.db.update_settings(body)
            except (TypeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or "Nilai pengaturan tidak valid."})
                return
            self._send_json(HTTPStatus.OK, updated)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})

    def do_PUT(self) -> None:
        self._handle_update()

    def do_PATCH(self) -> None:
        self._handle_update()

    def do_DELETE(self) -> None:
        if not self._require_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        qs = parse_qs(parsed_url.query)

        if path.startswith("/api/wallets/"):
            wid = unquote(path[len("/api/wallets/"):]).strip()
            if not wid:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID dompet tidak valid."})
                return
            reassign = qs.get("reassign_default", ["0"])[0].lower() in ("1", "true", "yes")
            try:
                deleted = self.server.db.delete_wallet(wid, reassign_default=reassign)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not deleted:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Dompet tidak ditemukan."})
                return
            totals = self.server.db.get_wallet_totals()
            self._send_json(HTTPStatus.OK, {"ok": True, **totals})
            return

        if path.startswith("/api/transactions/"):
            raw_id = path[len("/api/transactions/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            rel_path = self.server.db.delete_transaction(int(raw_id))
            if rel_path is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            self._unlink_receipt_if_present(rel_path)
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path.startswith("/api/expenses/"):
            raw_id = path[len("/api/expenses/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            rel_path = self.server.db.delete_expense(int(raw_id))
            if rel_path is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            self._unlink_receipt_if_present(rel_path)
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path.startswith("/api/categories/"):
            slug = unquote(path[len("/api/categories/"):]).strip().lower()
            try:
                deleted = self.server.db.delete_category(slug)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not deleted:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Kategori tidak ditemukan."})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})


def create_server(config: Config, db: FinanceDB, auth: AuthManager) -> KasRetroHTTPServer:
    return KasRetroHTTPServer((config.host, config.port), KasRetroHandler, config=config, db=db, auth=auth)
