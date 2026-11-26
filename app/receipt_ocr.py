"""Receipt OCR with Gemini Vision API and deterministic Indonesian caption fallback."""

import base64
from datetime import datetime
import json
import re
from typing import Any
import urllib.error
import urllib.request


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
) -> dict[str, Any]:
    """Reads a receipt photo using Gemini Vision API with deterministic caption fallback."""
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

    candidate_models = [model or "gemini-3.5-flash-lite"]
    if candidate_models[0] != "gemini-3.5-flash-lite":
        candidate_models.append("gemini-3.5-flash-lite")

    parsed = None
    used_model = candidate_models[0]
    for candidate_model in candidate_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate_model}:generateContent"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            text_out = (
                body.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            parsed = _extract_json_object(text_out)
            used_model = candidate_model
            if parsed:
                break
            print(f"[OCR WARN] Gemini ({candidate_model}) returned unparseable JSON.", flush=True)
            return fallback
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace").replace("\n", " ")[:240]
            except Exception:
                pass
            print(f"[OCR WARN] Gemini ({candidate_model}) HTTP {exc.code}: {err_body}", flush=True)
            if exc.code == 404 and candidate_model != candidate_models[-1]:
                continue
            return fallback
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
            print(f"[OCR WARN] Gemini ({candidate_model}) {type(exc).__name__}: {exc}", flush=True)
            return fallback

    if not parsed:
        return fallback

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
    }
