"""Threaded HTTP server serving static retro dashboard assets and authenticated finance APIs."""

import base64
from datetime import datetime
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
from .config import Config
from .db import FinanceDB
from .receipt_ocr import extract_receipt_with_gemini


MAX_JSON_BODY = 16 * 1024 * 1024
MAX_LOGIN_BODY = 4096

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


class KasRetroHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_cls: type[BaseHTTPRequestHandler], *, config: Config, db: FinanceDB, auth: AuthManager) -> None:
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

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")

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

    def _read_json_body(self, max_bytes: int = MAX_JSON_BODY) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("Content-Length tidak valid.")
        if length <= 0 or length > max_bytes:
            raise ValueError("Ukuran payload di luar batas.")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Body JSON harus berupa objek.")
        return data

    def _require_auth(self) -> bool:
        if self.server.auth.is_authenticated(self.headers.get("Cookie", "")):
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Sesi belum aktif. Silakan masuk dengan PIN."})
        return False

    def _handle_receipt_file(self, rel_path: str) -> None:
        if not self._require_auth():
            return
        clean_rel = unquote(rel_path).lstrip("/")
        if not re.fullmatch(r"\d{4}-\d{2}/[A-Za-z0-9_.-]+", clean_rel):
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

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in STATIC_FILES:
            filename, ctype = STATIC_FILES[path]
            target = self.server.config.web_dir / filename
            if not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Aset tidak ditemukan."})
                return
            self._send_bytes(HTTPStatus.OK, ctype, target.read_bytes(), cache_control="no-cache")
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "kas-retro"})
            return

        if path == "/api/session":
            cookie_hdr = self.headers.get("Cookie", "")
            self._send_json(
                HTTPStatus.OK,
                {
                    "auth": self.server.auth.is_authenticated(cookie_hdr),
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
            self._send_json(HTTPStatus.OK, {"categories": self.server.db.list_categories()})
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
                    "whitelist_count": len(cfg.allowed_telegram_ids),
                    "timezone": f"UTC+{cfg.timezone_offset_hours}" if cfg.timezone_offset_hours >= 0 else f"UTC{cfg.timezone_offset_hours}",
                    **stats,
                },
            )
            return

        if path == "/api/export.csv":
            csv_text = self.server.db.export_month_csv(month)
            mkey = re.sub(r"[^0-9-]", "", month) or "bulan-ini"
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
            self._send_json(HTTPStatus.OK, {"ok": True, "auth": True}, [("Set-Cookie", cookie)])
            return

        if path == "/api/logout":
            self.server.auth.logout(self.headers.get("Cookie", ""))
            cookie = self.server.auth.build_clear_cookie(self._is_https())
            self._send_json(HTTPStatus.OK, {"ok": True, "auth": False}, [("Set-Cookie", cookie)])
            return

        if not self._require_auth():
            return

        try:
            body = self._read_json_body(MAX_JSON_BODY)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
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
            created = self.server.db.create_expense(
                amount_idr=amount,
                merchant=merchant,
                category_slug=str(body.get("category_slug", "lainnya")),
                payment_method=str(body.get("payment_method", "Tunai")),
                notes=str(body.get("notes", "")),
                source="manual",
                status=str(body.get("status", "confirmed")),
                occurred_at=str(body.get("occurred_at", "") or ""),
            )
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
            if not img_bytes or len(img_bytes) > 12 * 1024 * 1024:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Ukuran foto struk harus antara 1 byte dan 12 MB."})
                return

            mime = str(body.get("mime_type", "image/jpeg")).lower()
            ext_map = {"image/png": ".png", "image/webp": ".webp", "image/jpeg": ".jpg", "image/jpg": ".jpg"}
            ext = ext_map.get(mime, ".jpg")

            now = datetime.now(self.server.config.tz)
            mkey = now.strftime("%Y-%m")
            dest_dir = self.server.config.receipts_dir / mkey
            dest_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{now.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}{ext}"
            (dest_dir / fname).write_bytes(img_bytes)
            rel_path = f"{mkey}/{fname}"

            caption = str(body.get("caption", "")).strip()
            categories = self.server.db.list_categories()
            parsed = extract_receipt_with_gemini(
                image_bytes=img_bytes,
                mime_type=mime if mime in ext_map else "image/jpeg",
                caption=caption,
                categories=categories,
                api_key=self.server.config.gemini_api_key,
                model=self.server.config.gemini_model,
                now_iso=now.isoformat(timespec="seconds"),
            )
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
                receipt_path=rel_path,
                occurred_at=parsed["occurred_at"],
            )
            self._send_json(HTTPStatus.CREATED, {"expense": created, "ocr_engine": parsed.get("ocr_engine", "")})
            return

        if path == "/api/categories":
            try:
                cat = self.server.db.upsert_category(
                    slug=str(body.get("slug", "")),
                    name=str(body.get("name", "")),
                    budget_idr=int(body.get("budget_idr", 0) or 0),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"category": cat})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})

    def do_PUT(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        try:
            body = self._read_json_body(MAX_JSON_BODY)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path.startswith("/api/expenses/"):
            raw_id = path[len("/api/expenses/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            updated = self.server.db.update_expense(int(raw_id), body)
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
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"category": cat})
            return

        if path == "/api/settings":
            try:
                updated = self.server.db.update_settings(body)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Nilai pengaturan tidak valid."})
                return
            self._send_json(HTTPStatus.OK, updated)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint tidak ditemukan."})

    def do_DELETE(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path

        if path.startswith("/api/expenses/"):
            raw_id = path[len("/api/expenses/"):]
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ID transaksi tidak valid."})
                return
            rel_path = self.server.db.delete_expense(int(raw_id))
            if rel_path is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Transaksi tidak ditemukan."})
                return
            if rel_path:
                root = self.server.config.receipts_dir.resolve()
                target = (root / rel_path).resolve()
                if root in target.parents and target.is_file():
                    try:
                        target.unlink()
                    except OSError:
                        pass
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
