"""Loopback-only session authentication, Host/Origin validation, and CSRF checks."""
from dataclasses import dataclass, field
import hmac
from http.cookies import SimpleCookie
import secrets
import time


SESSION_COOKIE = 'hjyy_gm'
TOKEN_HEADER = 'x-gm-token'
CSRF_HEADER = 'x-gm-csrf'
SESSION_TTL_SECONDS = 12 * 3600
MAX_SESSIONS = 32


@dataclass(slots=True)
class GmSession:
    session_id: str
    csrf_token: str
    created_at: float


@dataclass(slots=True)
class GmAuth:
    launch_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    port: int = 0
    _sessions: dict[str, GmSession] = field(default_factory=dict)

    def allowed_hosts(self) -> frozenset[str]:
        return frozenset((f'127.0.0.1:{self.port}', f'localhost:{self.port}'))

    def allowed_origins(self) -> frozenset[str]:
        return frozenset((f'http://127.0.0.1:{self.port}', f'http://localhost:{self.port}'))

    def check_host(self, headers: dict[str, str]) -> bool:
        host = headers.get('host', '').strip().lower()
        return host in self.allowed_hosts()

    def check_origin(self, headers: dict[str, str]) -> bool:
        origin = headers.get('origin')
        if origin is None:
            return True
        return origin.strip().lower() in self.allowed_origins()

    def check_launch_token(self, token: str | None) -> bool:
        return isinstance(token, str) and bool(token) and hmac.compare_digest(
            token.encode('utf8'), self.launch_token.encode('utf8'))

    def _prune(self, now: float) -> None:
        expired = [k for k, s in self._sessions.items() if now - s.created_at > SESSION_TTL_SECONDS]
        for k in expired:
            self._sessions.pop(k, None)
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions, key=lambda k: self._sessions[k].created_at)
            self._sessions.pop(oldest, None)

    def issue_session(self) -> GmSession:
        now = time.time()
        self._prune(now)
        sid = secrets.token_urlsafe(32)
        session = GmSession(sid, secrets.token_urlsafe(24), now)
        self._sessions[sid] = session
        return session

    def cookie_session(self, headers: dict[str, str]) -> GmSession | None:
        raw = headers.get('cookie', '')
        if not raw or len(raw) > 4096:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get(SESSION_COOKIE)
        if morsel is None:
            return None
        now = time.time()
        self._prune(now)
        token = morsel.value
        for sid, session in self._sessions.items():
            if hmac.compare_digest(sid.encode('utf8'), token.encode('utf8')):
                return session
        return None

    def bearer_or_header_token(self, headers: dict[str, str]) -> str | None:
        direct = headers.get(TOKEN_HEADER)
        if direct:
            return direct.strip()
        auth = headers.get('authorization', '')
        if auth.lower().startswith('bearer '):
            return auth[7:].strip()
        return None

    def authenticate(self, headers: dict[str, str], *, mutating: bool = False) -> tuple[bool, GmSession | None]:
        """All writes check Origin. Cookie-authenticated writes also require CSRF."""
        if mutating and not self.check_origin(headers):
            return False, None
        header_token = self.bearer_or_header_token(headers)
        if header_token is not None:
            return self.check_launch_token(header_token), None
        session = self.cookie_session(headers)
        if session is None:
            return False, None
        if mutating:
            csrf = headers.get(CSRF_HEADER, '').strip()
            if not csrf or not hmac.compare_digest(csrf.encode('utf8'),
                                                   session.csrf_token.encode('utf8')):
                return False, session
        return True, session

    def session_cookie_header(self, session: GmSession) -> str:
        return (f'{SESSION_COOKIE}={session.session_id}; HttpOnly; SameSite=Strict; '
                f'Path=/; Max-Age={SESSION_TTL_SECONDS}')
