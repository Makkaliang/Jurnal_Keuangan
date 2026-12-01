"""Configuration loader reading environment variables and .env file."""

from dataclasses import dataclass
from datetime import timedelta, timezone
import os
from pathlib import Path
from urllib.parse import urlsplit


DEFAULT_CORS_ORIGINS = "https://makkaliang.github.io"


def _read_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip()
        if len(clean_val) >= 2 and (
            (clean_val[0] == '"' and clean_val[-1] == '"')
            or (clean_val[0] == "'" and clean_val[-1] == "'")
        ):
            clean_val = clean_val[1:-1]
        if clean_key:
            values[clean_key] = clean_val
    return values


def _parse_int(raw: str, default: int) -> int:
    try:
        return int(raw.strip())
    except (ValueError, AttributeError):
        return default


def _parse_bool(raw: str, default: bool = False) -> bool:
    val = (raw or "").strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _parse_int_set(raw: str) -> frozenset[int]:
    items: set[int] = set()
    for part in (raw or "").split(","):
        cleaned = part.strip()
        if cleaned and cleaned.lstrip("-").isdigit():
            items.add(int(cleaned))
    return frozenset(items)


def _normalize_origin(raw: str) -> str:
    text = (raw or "").strip().rstrip("/")
    if not text or text == "*":
        return ""
    parts = urlsplit(text)
    if parts.scheme in ("http", "https") and parts.netloc:
        return f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    return ""


def _parse_origin_tuple(raw: str) -> tuple[str, ...]:
    origins: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").split(","):
        norm = _normalize_origin(part)
        if norm and norm not in seen:
            seen.add(norm)
            origins.append(norm)
    return tuple(origins)


@dataclass(frozen=True)
class Config:
    base_dir: Path
    web_dir: Path
    data_dir: Path
    receipts_dir: Path
    backups_dir: Path
    db_path: Path
    sessions_path: Path
    offset_path: Path
    host: str
    port: int
    dashboard_pin: str
    api_bearer_token: str
    cors_allowed_origins: tuple[str, ...]
    telegram_bot_token: str
    allowed_telegram_ids: frozenset[int]
    gemini_api_key: str
    gemini_model: str
    default_budget_idr: int
    timezone_offset_hours: int
    public_base_url: str
    cookie_secure: bool
    gemini_fallback_model: str = "gemini-2.5-flash"

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.timezone_offset_hours))


def load_config(base_dir: Path | None = None) -> Config:
    root = (base_dir or Path(__file__).resolve().parent.parent).resolve()
    env_file = _read_env_file(root / ".env")

    def get(key: str, default: str = "") -> str:
        if key in os.environ and os.environ[key].strip() != "":
            return os.environ[key].strip()
        return env_file.get(key, default).strip()

    data_raw = get("DATA_DIR", "data")
    data_dir = Path(data_raw)
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()

    receipts_dir = data_dir / "receipts"
    backups_dir = data_dir / "backups"
    data_dir.mkdir(parents=True, exist_ok=True)
    receipts_dir.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)

    cors_raw = get("CORS_ALLOWED_ORIGINS", DEFAULT_CORS_ORIGINS)

    return Config(
        base_dir=root,
        web_dir=root / "web",
        data_dir=data_dir,
        receipts_dir=receipts_dir,
        backups_dir=backups_dir,
        db_path=data_dir / "kas_retro.db",
        sessions_path=data_dir / "sessions.json",
        offset_path=data_dir / "tg_offset.txt",
        host=get("HOST", "127.0.0.1"),
        port=_parse_int(get("PORT", "8787"), 8787),
        dashboard_pin=get("DASHBOARD_PIN", ""),
        api_bearer_token=get("API_BEARER_TOKEN", ""),
        cors_allowed_origins=_parse_origin_tuple(cors_raw),
        telegram_bot_token=get("TELEGRAM_BOT_TOKEN", ""),
        allowed_telegram_ids=_parse_int_set(get("ALLOWED_TELEGRAM_IDS", "")),
        gemini_api_key=get("GEMINI_API_KEY", ""),
        gemini_model=get("GEMINI_MODEL", "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite",
        gemini_fallback_model=get("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash",
        default_budget_idr=max(0, _parse_int(get("DEFAULT_BUDGET_IDR", "0"), 0)),
        timezone_offset_hours=_parse_int(get("TIMEZONE_OFFSET_HOURS", "7"), 7),
        public_base_url=get("PUBLIC_BASE_URL", "").rstrip("/"),
        cookie_secure=_parse_bool(get("COOKIE_SECURE", "false"), False),
    )
