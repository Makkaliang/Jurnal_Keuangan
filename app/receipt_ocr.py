"""Receipt OCR and bank statement PDF extraction via Gemini API with deterministic fallbacks."""

import base64
from datetime import datetime, timedelta, timezone
import io
import json
import re
import socket
import time
from typing import Any, Callable
import urllib.error
import urllib.request


MAX_STATEMENT_PDF_BYTES = 10 * 1024 * 1024
DEFAULT_GEMINI_FALLBACK_MODEL = "gemini-2.5-flash"
GEMINI_RETRY_DELAYS: tuple[float, ...] = (2.0, 4.0, 6.0)
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


class PdfPasswordRequiredError(ValueError):
    """Raised when an encrypted bank statement PDF requires a valid password."""


class GeminiTemporaryError(RuntimeError):
    """Raised when Gemini API remains unavailable after retries and model fallback."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = int(status_code)


def _friendly_gemini_error(status_code: int | None, *, is_timeout: bool = False) -> str:
    if is_timeout:
        return "Koneksi ke AI Gemini habis waktu (timeout). Silakan coba lagi sebentar lagi."
    if status_code == 503:
        return "Server AI Gemini sedang padat sementara (503). Silakan coba lagi beberapa saat lagi."
    if status_code == 429:
        return "Permintaan AI Gemini sedang penuh (429). Tunggu sebentar lalu coba lagi."
    if status_code in (500, 502, 504):
        return "Layanan AI Gemini mengalami gangguan sementara. Silakan coba lagi beberapa saat lagi."
    if status_code in (401, 403):
        return "Akses API Gemini ditolak. Periksa kembali GEMINI_API_KEY di server."
    return "AI Gemini gagal memproses berkas saat ini. Silakan coba lagi."


def _build_candidate_models(primary_model: str, fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL) -> list[str]:
    candidates: list[str] = []
    for raw in [primary_model or "gemini-3.5-flash-lite"] + (fallback_model or "").split(",") + [DEFAULT_GEMINI_FALLBACK_MODEL]:
        name = raw.strip()
        if name and name not in candidates:
            candidates.append(name)
    return candidates


def _call_gemini_json(
    *,
    payload: dict[str, Any],
    api_key: str,
    primary_model: str,
    fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL,
    timeout: int = 60,
    retry_delays: tuple[float, ...] = GEMINI_RETRY_DELAYS,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[Any, str]:
    """Calls Gemini generateContent with staged auto-retry (2s, 4s, 6s) and automatic fallback model."""
    do_sleep = sleep_fn if sleep_fn is not None else time.sleep
    candidates = _build_candidate_models(primary_model, fallback_model)
    encoded_body = json.dumps(payload).encode("utf-8")
    last_status: int | None = None
    last_timeout = False

    for model_idx, candidate_model in enumerate(candidates):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate_model}:generateContent"
        # Primary model gets full staged retries (2s, 4s, 6s); fallback models get 1 quick retry.
        delays = retry_delays if model_idx == 0 else retry_delays[:1]

        for attempt in range(len(delays) + 1):
            req = urllib.request.Request(
                url,
                data=encoded_body,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text_out = (
                    body.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                parsed = _extract_json_value(text_out)
                if parsed is not None:
                    return parsed, candidate_model
                print(f"[OCR WARN] Gemini ({candidate_model}) returned unparseable JSON.", flush=True)
                last_status = 502
                break
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace").replace("\n", " ")[:220]
                except Exception:
                    pass
                print(
                    f"[OCR WARN] Gemini ({candidate_model}) HTTP {exc.code} (attempt {attempt + 1}/{len(delays) + 1}): {err_body}",
                    flush=True,
                )
                last_status = exc.code
                last_timeout = False
                if exc.code == 404:
                    break
                if exc.code in RETRYABLE_HTTP_CODES:
                    if attempt < len(delays):
                        do_sleep(delays[attempt])
                        continue
                    break
                raise GeminiTemporaryError(_friendly_gemini_error(exc.code), status_code=exc.code)
            except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
                print(
                    f"[OCR WARN] Gemini ({candidate_model}) {type(exc).__name__} (attempt {attempt + 1}/{len(delays) + 1}): {exc}",
                    flush=True,
                )
                last_timeout = isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower()
                last_status = 504 if last_timeout else 503
                if attempt < len(delays):
                    do_sleep(delays[attempt])
                    continue
                break
            except (ValueError, KeyError, IndexError) as exc:
                print(f"[OCR WARN] Gemini ({candidate_model}) parse error: {exc}", flush=True)
                last_status = 502
                break

    raise GeminiTemporaryError(
        _friendly_gemini_error(last_status, is_timeout=last_timeout),
        status_code=last_status or 503,
    )


CATEGORY_KEYWORDS = {
    "makan": ("kopi", "coffee", "cafe", "resto", "warung", "makan", "nasi", "bakso", "mie", "ayam", "sate", "martabak", "boba", "teh", "gofood", "grabfood", "shopeefood", "mcd", "kfc", "mixue", "starbucks", "fore", "kenangan"),
    "transport": ("bensin", "pertamina", "shell", "spbu", "parkir", "tol", "gojek", "grab", "goride", "gocar", "maxim", "bluebird", "kereta", "kai", "krl", "mrt", "transjakarta", "tiket", "ojek"),
    "belanja": ("indomaret", "alfamart", "alfamidi", "superindo", "hypermart", "lotte", "tokopedia", "shopee", "lazada", "blibli", "belanja", "sabun", "beras", "galon", "minimarket"),
    "tagihan": ("pln", "listrik", "token", "pdam", "air", "wifi", "indihome", "biznet", "firstmedia", "telkomsel", "xl", "indosat", "tri", "by.u", "pulsa", "paket data", "bpjs", "cicilan", "sewa", "kost"),
    "kesehatan": ("apotek", "kimia farma", "k24", "guardian", "watson", "klinik", "dokter", "rumah sakit", "rs", "obat", "vitamin", "halodoc"),
    "hiburan": ("bioskop", "xxi", "cgv", "netflix", "spotify", "youtube", "steam", "game", "gym", "karaoke", "wisata", "hotel"),
    "kerja": ("vps", "vultr", "digitalocean", "hetzner", "aws", "cloudflare", "domain", "hosting", "github", "claude", "gemini", "openai", "alat tulis", "atk", "printer", "kertas"),
}

PAYMENT_KEYWORDS = {
    "QRIS": ("qris", "qr"),
    "Transfer": ("transfer", "tf", "va", "virtual account", "bca", "mandiri", "bri", "bni", "jago", "seabank"),
    "E-Wallet": ("gopay", "ovo", "dana", "shopeepay", "linkaja"),
    "Debit": ("debit", "kartu debit", "edc"),
    "Kredit": ("kredit", "credit", "cc", "kartu kredit"),
    "Tunai": ("tunai", "cash", "uang pas"),
}


def parse_indonesian_amount(text: str) -> int:
    """Extracts the primary Indonesian Rupiah amount (integer) from text."""
    if not text:
        return 0
    cleaned = text.lower().strip()

    # Match explicit shorthand like 1.5jt, 1,5jt, 45k, 45rb, 45ribu.
    jt_match = re.search(r"(?:rp\.?\s*)?(\d+(?:[.,]\d+)?)\s*(?:jt|juta)\b", cleaned)
    if jt_match:
        num = float(jt_match.group(1).replace(",", "."))
        return max(0, int(round(num * 1_000_000)))

    k_match = re.search(r"(?:rp\.?\s*)?(\d+(?:[.,]\d+)?)\s*(?:k|rb|ribu)\b", cleaned)
    if k_match:
        num_str = k_match.group(1)
        if "." in num_str and len(num_str.split(".")[-1]) == 3:
            num = float(num_str.replace(".", ""))
        else:
            num = float(num_str.replace(",", "."))
        return max(0, int(round(num * 1_000)))

    # Match dot-separated thousands such as Rp 45.000 or 125.500.
    sep_match = re.search(r"(?:rp\.?\s*)?(\d{1,3}(?:[.,]\d{3})+)(?:\s*(?:,-|idr))?\b", cleaned)
    if sep_match:
        digits = re.sub(r"[^\d]", "", sep_match.group(1))
        if digits:
            return int(digits)

    # Match Rp followed by plain digits such as Rp 45000.
    rp_match = re.search(r"rp\.?\s*(\d{3,10})\b", cleaned)
    if rp_match:
        return int(rp_match.group(1))

    # Fallback: standalone integer >= 100 that does not look like a date year.
    for num_tok in re.findall(r"\b(\d{3,10})\b", cleaned):
        val = int(num_tok)
        if 1990 <= val <= 2099:
            continue
        return val
    return 0


def infer_category(text: str, categories: list[dict[str, Any]]) -> str:
    valid_slugs = {c["slug"] for c in categories}
    lowered = (text or "").lower()

    hashtag = re.search(r"#([a-z0-9_-]+)", lowered)
    if hashtag:
        tag = hashtag.group(1)
        if tag in valid_slugs:
            return tag
        for cat in categories:
            if tag in cat["name"].lower():
                return cat["slug"]

    for slug, keywords in CATEGORY_KEYWORDS.items():
        if slug in valid_slugs and any(kw in lowered for kw in keywords):
            return slug

    for cat in categories:
        if cat["slug"] != "lainnya" and cat["slug"] in lowered:
            return cat["slug"]
    return "lainnya"


def infer_payment_method(text: str) -> str:
    lowered = (text or "").lower()
    for label, keywords in PAYMENT_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(kw)}\b", lowered) for kw in keywords):
            return label
    return "Tunai"


def _strip_tokens_for_merchant(caption: str) -> str:
    text = re.sub(r"#[a-z0-9_-]+", " ", caption or "", flags=re.IGNORECASE)
    text = re.sub(r"(?:rp\.?\s*)?\d+(?:[.,]\d+)?\s*(?:jt|juta|rb|ribu|k)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:rp\.?\s*)?\d{1,3}(?:[.,]\d{3})+(?:,-)?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\brp\.?\s*\d+\b", " ", text, flags=re.IGNORECASE)
    for keywords in PAYMENT_KEYWORDS.values():
        for kw in keywords:
            text = re.sub(rf"\b{re.escape(kw)}\b", " ", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", text).strip(" -,:;")
    return cleaned[:100]


def parse_caption_expense(
    caption: str,
    categories: list[dict[str, Any]],
    now_iso: str,
) -> dict[str, Any]:
    """Deterministic parser for Telegram captions or quick-log messages."""
    amount = parse_indonesian_amount(caption)
    cat_slug = infer_category(caption, categories)
    payment = infer_payment_method(caption)
    merchant = _strip_tokens_for_merchant(caption) or "Catatan Struk"
    needs_review = amount <= 0
    return {
        "amount_idr": amount,
        "merchant": merchant,
        "category_slug": cat_slug,
        "payment_method": payment,
        "occurred_at": now_iso,
        "notes": caption.strip()[:300],
        "items": [],
        "confidence": 0.85 if amount > 0 else 0.25,
        "status": "needs_review" if needs_review else "confirmed",
        "ocr_engine": "caption-fallback",
    }


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def extract_receipt_with_gemini(
    *,
    image_bytes: bytes,
    mime_type: str,
    caption: str,
    categories: list[dict[str, Any]],
    api_key: str,
    model: str,
    now_iso: str,
    fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL,
    retry_delays: tuple[float, ...] = GEMINI_RETRY_DELAYS,
    sleep_fn: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Reads a receipt photo using Gemini Vision API with auto-retry, model fallback, and caption fallback."""
    fallback = parse_caption_expense(caption, categories, now_iso)
    if not api_key or not image_bytes:
        return fallback

    valid_slugs = [c["slug"] for c in categories]
    cat_list = ", ".join(f"{c['slug']} ({c['name']})" for c in categories)
    prompt = (
        "Kamu adalah pembaca struk belanja Indonesia yang sangat teliti.\n"
        f"Waktu saat ini (WIB): {now_iso}\n"
        f"Catatan pengguna dari Telegram: {caption or '(kosong)'}\n"
        f"Kategori yang diizinkan (pilih tepat satu slug): {cat_list}\n\n"
        "Aturan wajib:\n"
        "1. Mata uang IDR selalu bilangan bulat. Pada struk Indonesia, titik sering menjadi pemisah ribuan "
        "(contoh: Rp 45.000 berarti 45000, bukan 45). Ambil GRAND TOTAL / TOTAL BAYAR, bukan uang Tunai atau Kembalian.\n"
        "2. Jika pengguna menulis nominal koreksi di catatan Telegram, utamakan nominal dari catatan pengguna.\n"
        "3. Jika tanggal/jam tidak terbaca di struk, gunakan waktu saat ini.\n"
        "4. payment_method harus salah satu dari: QRIS, Transfer, E-Wallet, Debit, Kredit, Tunai.\n"
        "5. Kembalikan JSON valid saja tanpa markdown.\n"
        "Skema JSON:\n"
        "{\n"
        '  "merchant": "Nama toko/merchant singkat",\n'
        '  "amount_idr": 45000,\n'
        '  "occurred_at": "YYYY-MM-DDTHH:MM:SS+07:00",\n'
        '  "category_slug": "makan",\n'
        '  "payment_method": "QRIS",\n'
        '  "items": [{"name": "Nama item", "qty": 1, "price_idr": 45000}],\n'
        '  "notes": "Ringkasan singkat isi struk",\n'
        '  "confidence": 0.92\n'
        "}"
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inlineData": {
                            "mimeType": mime_type or "image/jpeg",
                            "data": base64.b64encode(image_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    try:
        parsed_raw, used_model = _call_gemini_json(
            payload=payload,
            api_key=api_key,
            primary_model=model,
            fallback_model=fallback_model,
            timeout=60,
            retry_delays=retry_delays,
            sleep_fn=sleep_fn,
        )
    except GeminiTemporaryError as exc:
        return {
            **fallback,
            "ocr_error": str(exc),
            "ocr_status_code": exc.status_code,
        }

    parsed = parsed_raw if isinstance(parsed_raw, dict) else None
    if not parsed:
        return {
            **fallback,
            "ocr_error": "Respons AI tidak dapat dibaca. Silakan coba lagi atau isi manual.",
            "ocr_status_code": 502,
        }

    raw_amount = parsed.get("amount_idr", 0)
    if isinstance(raw_amount, str):
        amount_idr = parse_indonesian_amount(raw_amount)
    elif isinstance(raw_amount, (int, float)):
        amount_idr = max(0, int(round(raw_amount)))
    else:
        amount_idr = 0

    # Let an explicit caption nominal override OCR if user typed one.
    if fallback["amount_idr"] > 0:
        amount_idr = fallback["amount_idr"]

    cat_slug = str(parsed.get("category_slug", "")).strip().lower()
    if cat_slug not in valid_slugs:
        cat_slug = infer_category(f"{parsed.get('merchant', '')} {caption}", categories)
    if "#" in (caption or ""):
        cat_slug = infer_category(caption, categories)

    payment = str(parsed.get("payment_method", "")).strip()
    if payment not in ("QRIS", "Transfer", "E-Wallet", "Debit", "Kredit", "Tunai"):
        payment = infer_payment_method(f"{parsed.get('payment_method', '')} {caption}")

    merchant = str(parsed.get("merchant", "")).strip()[:120] or fallback["merchant"]
    occurred_at = str(parsed.get("occurred_at", "")).strip() or now_iso
    notes = str(parsed.get("notes", "")).strip()[:300]
    if caption.strip():
        notes = f"{caption.strip()} | {notes}".strip(" |")[:300] if notes else caption.strip()[:300]

    clean_items = []
    for item in (parsed.get("items") or [])[:25]:
        if not isinstance(item, dict):
            continue
        iname = str(item.get("name", "")).strip()[:80]
        if not iname:
            continue
        iqty = item.get("qty", 1)
        iprice = item.get("price_idr", 0)
        clean_items.append(
            {
                "name": iname,
                "qty": int(iqty) if isinstance(iqty, (int, float)) else 1,
                "price_idr": max(0, int(round(iprice))) if isinstance(iprice, (int, float)) else parse_indonesian_amount(str(iprice)),
            }
        )

    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.85))))
    except (TypeError, ValueError):
        conf = 0.75

    needs_review = amount_idr <= 0 or conf < 0.75
    return {
        "amount_idr": amount_idr,
        "merchant": merchant,
        "category_slug": cat_slug,
        "payment_method": payment,
        "occurred_at": occurred_at,
        "notes": notes,
        "items": clean_items,
        "confidence": conf,
        "status": "needs_review" if needs_review else "confirmed",
        "ocr_engine": "gemini-vision",
        "model": used_model,
    }


def _extract_json_value(raw_text: str) -> Any:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for pattern in (r"\{.*\}", r"\[.*\]"):
            match = re.search(pattern, text, flags=re.DOTALL)
            if not match:
                continue
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                continue
    return None


def _parse_statement_amount_idr(raw: Any) -> int:
    """Parses bank statement Rupiah values (handling 150,000.00 and 150.000,00 cleanly)."""
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(round(abs(raw))))
    text = str(raw).strip()
    if not text:
        return 0
    cleaned = re.sub(r"(?i)\b(?:rp\.?|idr|db|cr|dr)\b", "", text).strip()
    cleaned = cleaned.lstrip("+-").strip()
    if not cleaned:
        return 0
    # English/bank format: 150,000.00 or 1,250,000.50
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d{1,2}", cleaned):
        return int(cleaned.split(".", 1)[0].replace(",", ""))
    # Indonesian format: 150.000,00 or 1.250.000,50
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", cleaned):
        return int(cleaned.split(",", 1)[0].replace(".", ""))
    # Plain decimal: 150000.00 or 150000,00
    if re.fullmatch(r"\d+\.\d{1,2}", cleaned):
        return int(round(float(cleaned)))
    if re.fullmatch(r"\d+,\d{1,2}", cleaned):
        return int(round(float(cleaned.replace(",", "."))))
    return parse_indonesian_amount(cleaned)


def prepare_pdf_for_gemini(pdf_bytes: bytes, password: str = "") -> bytes:
    """Validates and decrypts a bank statement PDF strictly in memory (never writes to disk)."""
    if not pdf_bytes:
        raise ValueError("File PDF mutasi kosong.")
    if len(pdf_bytes) > MAX_STATEMENT_PDF_BYTES:
        raise ValueError("Ukuran file PDF melebihi batas maksimal 10 MB.")
    if b"%PDF-" not in pdf_bytes[:1024]:
        raise ValueError("File yang diunggah bukan dokumen PDF yang valid.")

    try:
        from pypdf import PdfReader, PdfWriter  # type: ignore
    except ImportError:
        if re.search(rb"/Encrypt\b", pdf_bytes):
            raise PdfPasswordRequiredError("pdf_password_required")
        return pdf_bytes

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise ValueError(f"File PDF tidak dapat dibaca: {exc}")

    if not reader.is_encrypted:
        return pdf_bytes

    pwd = password or ""
    try:
        decrypt_result = reader.decrypt(pwd)
    except Exception as exc:
        msg = str(exc).lower()
        if "cryptography" in msg or "aes" in msg:
            raise RuntimeError("Pustaka dekripsi PDF AES (cryptography) belum terpasang di server.")
        raise PdfPasswordRequiredError("pdf_password_required")

    if not decrypt_result:
        raise PdfPasswordRequiredError("pdf_password_required")

    try:
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        decrypted_bytes = out.getvalue()
    except Exception as exc:
        raise PdfPasswordRequiredError("pdf_password_required") from exc

    if not decrypted_bytes:
        raise ValueError("Gagal mendekripsi konten file PDF.")
    return decrypted_bytes


def _normalize_statement_date(raw_date: Any, fallback_date: str) -> str:
    text = str(raw_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text[:10]):
        try:
            datetime.strptime(text[:10], "%Y-%m-%d")
            return text[:10]
        except ValueError:
            pass
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text[:20], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return fallback_date


def _normalize_statement_tx_type(raw_type: Any, title: str, notes: str) -> str:
    val = str(raw_type or "").strip().lower()
    if val in ("expense", "debit", "db", "dr", "out", "keluar", "pengeluaran"):
        return "expense"
    if val in ("income", "credit", "kredit", "cr", "in", "masuk", "pemasukan"):
        return "income"
    if val in ("transfer", "pindah", "topup", "top-up", "top up", "mutasi"):
        return "transfer"
    combined = f"{title} {notes}".lower()
    if any(kw in combined for kw in ("topup", "top up", "top-up", "pindah dana")):
        return "transfer"
    return "expense"


def extract_bank_statement_with_gemini(
    *,
    pdf_bytes: bytes,
    categories: list[dict[str, Any]],
    api_key: str,
    model: str,
    tz_offset_hours: int = 7,
    password: str = "",
    fallback_date: str = "",
    fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL,
    retry_delays: tuple[float, ...] = GEMINI_RETRY_DELAYS,
    sleep_fn: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Extracts structured bank statement transactions from a PDF strictly in memory using Gemini."""
    clean_pdf = prepare_pdf_for_gemini(pdf_bytes, password=password)
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY belum dikonfigurasi di server.")

    tz = timezone(timedelta(hours=tz_offset_hours))
    now_dt = datetime.now(tz)
    default_date = fallback_date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", fallback_date or "") else now_dt.strftime("%Y-%m-%d")
    tz_sign = "+" if tz_offset_hours >= 0 else "-"
    tz_suffix = f"{tz_sign}{abs(int(tz_offset_hours)):02d}:00"

    expense_cats = [c for c in categories if c.get("kind", "expense") == "expense"]
    income_cats = [c for c in categories if c.get("kind") == "income"]
    expense_slugs = {c["slug"] for c in expense_cats}
    income_slugs = {c["slug"] for c in income_cats}

    exp_list = ", ".join(f"{c['slug']} ({c['name']})" for c in expense_cats) or "lainnya (Lainnya)"
    inc_list = ", ".join(f"{c['slug']} ({c['name']})" for c in income_cats) or "gaji (Gaji)"

    prompt = (
        "Kamu adalah analis mutasi rekening bank Indonesia (BCA, Mandiri, BNI, BRI, Jago, SeaBank, Jenius, BSI) "
        "yang sangat akurat.\n"
        f"Tanggal referensi hari ini: {default_date}.\n"
        f"Kategori pengeluaran (tx_type='expense'): {exp_list}.\n"
        f"Kategori pemasukan (tx_type='income'): {inc_list}.\n"
        "Kategori pindah dana (tx_type='transfer'): transfer.\n\n"
        "Aturan ekstraksi wajib:\n"
        "1. Ekstrak SEMUA baris transaksi mutasi yang ada di seluruh halaman PDF secara berurutan.\n"
        "2. ABAIKAN baris Saldo Awal (Opening Balance), Saldo Akhir (Ending Balance), Total Mutasi Debit/Kredit, dan header/footer halaman.\n"
        "3. amount_idr wajib bilangan bulat positif IDR tanpa sen (contoh: 150,000.00 atau 150.000,00 menjadi 150000).\n"
        "4. tx_type: 'expense' untuk Debit / DB / uang keluar, 'income' untuk Kredit / CR / uang masuk, "
        "'transfer' hanya jika jelas merupakan top-up e-wallet (GoPay/OVO/DANA/ShopeePay) atau pindah dana ke rekening sendiri.\n"
        "5. Format date wajib YYYY-MM-DD. Jika baris hanya memuat tanggal/bulan (mis. 25/11), ambil tahun dari periode header mutasi.\n"
        "6. Buat title yang ringkas dan mudah dibaca manusia (nama merchant, pengirim, atau tujuan utama), simpan detail kode/referensi di notes.\n"
        "7. payment_method salah satu dari: Transfer, QRIS, Debit, E-Wallet, Kredit, Tunai.\n"
        "8. Kembalikan JSON valid saja tanpa penjelasan atau markdown.\n"
        "Skema JSON:\n"
        "{\n"
        '  "bank_name": "Nama Bank",\n'
        '  "statement_period": "Periode mutasi",\n'
        '  "transactions": [\n'
        "    {\n"
        '      "date": "2026-11-26",\n'
        '      "title": "Nama merchant atau keterangan singkat",\n'
        '      "amount_idr": 150000,\n'
        '      "tx_type": "expense",\n'
        '      "category_slug": "makan",\n'
        '      "payment_method": "QRIS",\n'
        '      "notes": "Detail mutasi singkat"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inlineData": {
                            "mimeType": "application/pdf",
                            "data": base64.b64encode(clean_pdf).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    parsed, used_model = _call_gemini_json(
        payload=payload,
        api_key=api_key,
        primary_model=model,
        fallback_model=fallback_model,
        timeout=120,
        retry_delays=retry_delays,
        sleep_fn=sleep_fn,
    )

    if isinstance(parsed, list):
        raw_items = parsed
        bank_name = ""
        statement_period = ""
    elif isinstance(parsed, dict):
        raw_items = parsed.get("transactions") or parsed.get("items") or []
        bank_name = str(parsed.get("bank_name", "") or "").strip()[:80]
        statement_period = str(parsed.get("statement_period", "") or "").strip()[:80]
    else:
        raise RuntimeError("Format JSON mutasi bank dari AI tidak valid.")

    if not isinstance(raw_items, list):
        raise RuntimeError("Daftar transaksi hasil analisa PDF tidak valid.")

    normalized_items: list[dict[str, Any]] = []
    for raw in raw_items[:500]:
        if not isinstance(raw, dict):
            continue
        amount_idr = _parse_statement_amount_idr(raw.get("amount_idr", raw.get("amount", 0)))
        if amount_idr <= 0:
            continue

        raw_title = str(raw.get("title") or raw.get("merchant") or raw.get("description") or "").strip()
        notes = str(raw.get("notes") or "").strip()[:300]
        tx_type = _normalize_statement_tx_type(raw.get("tx_type", raw.get("type")), raw_title, notes)

        date_str = _normalize_statement_date(raw.get("date") or raw.get("occurred_at"), default_date)
        occurred_at = f"{date_str}T12:00:00{tz_suffix}"

        title = raw_title[:120] or {
            "expense": "Pengeluaran Bank",
            "income": "Pemasukan Bank",
            "transfer": "Pindah Saldo",
        }[tx_type]

        raw_cat = str(raw.get("category_slug") or raw.get("category") or "").strip().lower()
        if tx_type == "transfer":
            cat_slug = "transfer"
        elif tx_type == "income":
            if raw_cat in income_slugs:
                cat_slug = raw_cat
            elif any(kw in f"{title} {notes}".lower() for kw in ("dividen", "bunga", "kupon", "invest")):
                cat_slug = "dividen" if "dividen" in income_slugs else (next(iter(income_slugs), "gaji"))
            elif any(kw in f"{title} {notes}".lower() for kw in ("bonus", "freelance", "project", "proyek")):
                cat_slug = "freelance" if "freelance" in income_slugs else (next(iter(income_slugs), "gaji"))
            else:
                cat_slug = "gaji" if "gaji" in income_slugs else (next(iter(income_slugs), "gaji"))
        else:
            if raw_cat in expense_slugs:
                cat_slug = raw_cat
            else:
                cat_slug = infer_category(f"{title} {notes}", expense_cats)

        payment = str(raw.get("payment_method") or "").strip()
        if payment not in ("QRIS", "Transfer", "E-Wallet", "Debit", "Kredit", "Tunai"):
            inferred_pay = infer_payment_method(f"{payment} {title} {notes}")
            payment = "Transfer" if inferred_pay == "Tunai" else inferred_pay

        normalized_items.append(
            {
                "date": date_str,
                "occurred_at": occurred_at,
                "title": title,
                "merchant": title,
                "amount_idr": amount_idr,
                "tx_type": tx_type,
                "category_slug": cat_slug,
                "payment_method": payment,
                "notes": notes,
            }
        )

    return {
        "bank_name": bank_name,
        "statement_period": statement_period,
        "model": used_model,
        "items": normalized_items,
    }
