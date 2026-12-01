"""Fail-closed PIN authentication, Bearer token support, lockout protection, and session store."""

import hmac
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import secrets
import threading
import time


SESSION_COOKIE_NAME = "kas_retro_session"
SESSION_TTL_SEC = 30 * 86400
MAX_SESSIONS = 10
IP_MAX_FAIL = 5
IP_LOCK_SEC = 15 * 60
GLOBAL_MAX_FAIL = 20
GLOBAL_WINDOW_SEC = 3600
GLOBAL_LOCK_SEC = 3600


class AuthManager:
    """Manages PIN verification, brute-force lockouts, and persistent Cookie/Bearer session tokens."""

    def __init__(
        self,
        pin: str,
        sessions_path: Path,
        cookie_secure: bool = False,
        static_bearer_token: str = "",
    ) -> None:
        self.pin = (pin or "").strip()
        self.static_bearer_token = (static_bearer_token or "").strip()
        self.sessions_path = Path(sessions_path)
        self.sessions_path.parent.mkdir(parents=True, exist_ok=True)
        self.cookie_secure = bool(cookie_secure)
        self._lock = threading.Lock()
        self._fail_ip: dict[str, list[float]] = {}
        self._fail_global: list[float] = []
        self._global_lock_until = 0.0
        self._sessions: dict[str, float] = self._load_sessions()

    @property
    def pin_set(self) -> bool:
        return len(self.pin) >= 6

    @property
    def static_token_set(self) -> bool:
        return len(self.static_bearer_token) >= 16

    def _load_sessions(self) -> dict[str, float]:
        if not self.sessions_path.is_file():
            return {}
        try:
            data = json.loads(self.sessions_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                now = time.time()
                return {
                    str(k): float(v)
                    for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, (int, float)) and float(v) > now
                }
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def _save_sessions(self) -> None:
        now = time.time()
        active = {k: v for k, v in self._sessions.items() if v > now}
        if len(active) > MAX_SESSIONS:
            newest = sorted(active.items(), key=lambda kv: kv[1], reverse=True)[:MAX_SESSIONS]
            active = dict(newest)
        self._sessions = active
        tmp = self.sessions_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(active), encoding="utf-8")
        tmp.replace(self.sessions_path)
        try:
            os.chmod(self.sessions_path, 0o600)
        except OSError:
            pass

    def extract_token(self, cookie_header: str) -> str:
        if not cookie_header:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(cookie_header)
        except Exception:
            return ""
        morsel = jar.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else ""

    def extract_bearer_token(self, auth_header: str) -> str:
        raw = (auth_header or "").strip()
        if not raw:
            return ""
        scheme, _, value = raw.partition(" ")
        if scheme.lower() != "bearer":
            return ""
        return value.strip()

    def _is_valid_session_token(self, token: str) -> bool:
        if not token:
            return False
        with self._lock:
            exp = self._sessions.get(token)
            if not exp:
                return False
            if exp <= time.time():
                self._sessions.pop(token, None)
                self._save_sessions()
                return False
            return True

    def is_authenticated(self, cookie_header: str = "", auth_header: str = "") -> bool:
        if not self.pin_set and not self.static_token_set:
            return False

        bearer = self.extract_bearer_token(auth_header)
        if bearer:
            if self.static_token_set and hmac.compare_digest(bearer, self.static_bearer_token):
                return True
            if self.pin_set and self._is_valid_session_token(bearer):
                return True

        if self.pin_set:
            cookie_tok = self.extract_token(cookie_header)
            if cookie_tok and self._is_valid_session_token(cookie_tok):
                return True

        return False

    def login(self, candidate_pin: str, client_ip: str) -> tuple[bool, str, str | None]:
        """Returns (ok, error_message, session_token)."""
        if not self.pin_set:
            return False, "DASHBOARD_PIN belum diatur (minimal 6 karakter) di .env VPS.", None

        now = time.time()
        with self._lock:
            if self._global_lock_until > now:
                mins = max(1, int((self._global_lock_until - now + 59) // 60))
                return False, f"Login dikunci sementara karena terlalu banyak percobaan. Coba lagi dalam {mins} menit.", None

            ip_state = self._fail_ip.get(client_ip)
            if ip_state and ip_state[1] > now:
                mins = max(1, int((ip_state[1] - now + 59) // 60))
                return False, f"IP ini dikunci sementara. Coba lagi dalam {mins} menit.", None

            if hmac.compare_digest(candidate_pin.strip(), self.pin):
                self._fail_ip.pop(client_ip, None)
                token = secrets.token_urlsafe(32)
                self._sessions[token] = now + SESSION_TTL_SEC
                self._save_sessions()
                return True, "", token

            # Record failure for per-IP and global brute-force protection.
            count, _ = self._fail_ip.get(client_ip, [0.0, 0.0])
            count += 1
            lock_until = now + IP_LOCK_SEC if count >= IP_MAX_FAIL else 0.0
            self._fail_ip[client_ip] = [0.0 if lock_until else count, lock_until]

            self._fail_global = [t for t in self._fail_global if now - t < GLOBAL_WINDOW_SEC]
            self._fail_global.append(now)
            if len(self._fail_global) >= GLOBAL_MAX_FAIL:
                self._global_lock_until = now + GLOBAL_LOCK_SEC
                self._fail_global.clear()

            if lock_until > now:
                return False, "PIN salah 5 kali. Akses dari IP ini dikunci selama 15 menit.", None
            sisa = max(0, int(IP_MAX_FAIL - count))
            return False, f"PIN salah. Sisa percobaan sebelum kunci sementara: {sisa}.", None

    def logout(self, cookie_header: str = "", auth_header: str = "") -> None:
        tokens = [
            self.extract_token(cookie_header),
            self.extract_bearer_token(auth_header),
        ]
        removed = False
        with self._lock:
            for tok in tokens:
                if tok and tok in self._sessions:
                    self._sessions.pop(tok, None)
                    removed = True
            if removed:
                self._save_sessions()

    def build_set_cookie(self, token: str, is_https: bool = False) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}={token}",
            "HttpOnly",
            "SameSite=Lax",
            "Path=/",
            f"Max-Age={SESSION_TTL_SEC}",
        ]
        if self.cookie_secure or is_https:
            parts.append("Secure")
        return "; ".join(parts)

    def build_clear_cookie(self, is_https: bool = False) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}=",
            "HttpOnly",
            "SameSite=Lax",
            "Path=/",
            "Max-Age=0",
        ]
        if self.cookie_secure or is_https:
            parts.append("Secure")
        return "; ".join(parts)
