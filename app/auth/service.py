"""The account rules, independent of HTTP. Tested with `MemoryKV` and an in-memory SQLite file.

Flows
  sign up   -> user row (unverified) + 6-digit code in KV (15 min) + e-mail  -> verify -> signed in
  sign in   -> bcrypt check -> login session token in KV (SESSION_TTL_DAYS)  -> cookie
  forgot    -> one-time token in KV (30 min) + e-mail link                     -> reset -> signed in
  guest     -> throwaway verified user (guest-…@guest.invalid) + short session -> signed in at once

Everything short-lived (codes, tokens, login sessions, rate limits) lives in the key-value
table (app/auth/store.py), so it expires on its own and a restart never logs anyone out.
"""

from __future__ import annotations

import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import bcrypt

from app.auth.email import Mailer, code_email, reset_email
from app.auth.store import KV

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
CODE_TTL = 15 * 60
RESET_TTL = 30 * 60
ATTEMPT_WINDOW = 15 * 60
MAX_ATTEMPTS = 10
GUEST_DOMAIN = "@guest.invalid"  # .invalid can never be a real address, so no one can sign in as a guest
GUESTS_PER_HOUR = 20  # new guest accounts one address may make


class AuthError(ValueError):
    """A message safe to show to the person at the keyboard."""


@dataclass
class User:
    id: str
    email: str
    name: str
    verified: bool

    @property
    def guest(self) -> bool:
        return self.email.endswith(GUEST_DOMAIN)


class UserRepo(Protocol):
    def by_email(self, email: str) -> dict[str, Any] | None: ...
    def by_id(self, user_id: str) -> dict[str, Any] | None: ...
    def create(self, user_id: str, email: str, name: str, password_hash: str) -> None: ...
    def set_password(self, user_id: str, password_hash: str) -> None: ...
    def set_verified(self, user_id: str) -> None: ...
    def guests_before(self, cutoff_iso: str, domain: str) -> list[str]: ...
    def delete(self, user_id: str) -> None: ...


def password_problem(password: str) -> str | None:
    """Why `password` is not acceptable, or None when it is."""
    if len(password) < 8:
        return "Use at least 8 characters."
    if len(password.encode("utf-8")) > 72:  # bcrypt ignores anything after 72 bytes
        return "Use at most 72 characters."
    return None


def _norm_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise AuthError("Enter a valid e-mail address.")
    return email


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def _check(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


def _user(row: dict[str, Any]) -> User:
    return User(
        id=row["id"], email=row["email"], name=row.get("name") or "", verified=row.get("verified_at") is not None
    )


class AuthService:
    def __init__(self, users: UserRepo, kv: KV, mailer: Mailer, base_url: str, session_ttl_days: int = 14) -> None:
        self.users = users
        self.kv = kv
        self.mailer = mailer
        self.base_url = base_url.rstrip("/")
        self.session_ttl = session_ttl_days * 24 * 3600
        self.admin_login = ""

    # --- built-in admin account ----------------------------------------------------
    def ensure_admin(self, login: str, password: str) -> None:
        """Create the admin account from .env (ADMIN_LOGIN / ADMIN_PASSWORD), or bring its password in step.

        It signs in with a plain name instead of an e-mail, is already verified (there is no inbox to
        confirm) and is exempt from the password length rule, because the owner chose it in .env.
        """
        login = (login or "").strip().lower()
        if not login or not password:
            return
        self.admin_login = login
        row = self.users.by_email(login)
        if row is None:
            user_id = uuid.uuid4().hex
            self.users.create(user_id, login, "Admin", _hash(password))
        else:
            user_id = row["id"]
            if not _check(password, row["password_hash"]):
                self.users.set_password(user_id, _hash(password))
        self.users.set_verified(user_id)

    def _login_name(self, email: str) -> str:
        """The sign-in box takes an e-mail, or the admin's login name."""
        name = (email or "").strip().lower()
        return name if self.admin_login and name == self.admin_login else _norm_email(email)

    # --- rate limiting -------------------------------------------------------------
    def _throttle(self, bucket: str, key: str) -> None:
        if self.kv.incr(f"rl:{bucket}:{key}", ATTEMPT_WINDOW) > MAX_ATTEMPTS:
            raise AuthError("Too many attempts. Wait 15 minutes and try again.")

    # --- sign up + e-mail verification ---------------------------------------------
    def _send_code(self, user: User) -> None:
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.kv.set(f"verify:{user.id}", code, CODE_TTL)
        subject, html = code_email(user.name, code)
        if not self.mailer.send(user.email, user.name, subject, html):
            raise AuthError("Could not send the confirmation e-mail. Check the address and try again.")

    def signup(self, email: str, name: str, password: str) -> User:
        """Create (or re-arm) an unverified account and e-mail a 6-digit code. Returns the user."""
        email = _norm_email(email)
        name = (name or "").strip()[:80]
        if problem := password_problem(password):
            raise AuthError(problem)
        self._throttle("signup", email)
        row = self.users.by_email(email)
        if row and row.get("verified_at"):
            raise AuthError("That e-mail already has an account. Sign in instead.")
        if row:  # signed up before but never confirmed: take the new password and send a fresh code
            self.users.set_password(row["id"], _hash(password))
            user = _user({**row, "name": name or row.get("name", "")})
        else:
            user = User(id=uuid.uuid4().hex, email=email, name=name, verified=False)
            self.users.create(user.id, email, name, _hash(password))
        self._send_code(user)
        return user

    def resend_code(self, user_id: str) -> None:
        row = self.users.by_id(user_id)
        if not row or row.get("verified_at"):
            raise AuthError("Nothing to confirm for this account.")
        self._throttle("resend", user_id)
        self._send_code(_user(row))

    def verify(self, user_id: str, code: str) -> str:
        """Check the e-mailed code; on success the account is verified and a login token is returned."""
        self._throttle("verify", user_id)
        expected = self.kv.get(f"verify:{user_id}")
        if not expected or not secrets.compare_digest(expected, (code or "").strip()):
            raise AuthError("That code is wrong or has expired. Request a new one.")
        self.users.set_verified(user_id)
        self.kv.delete(f"verify:{user_id}")
        return self.start_session(user_id)

    # --- sign in / out -------------------------------------------------------------
    def signin(self, email: str, password: str) -> tuple[User, str | None]:
        """(user, token). token is None when the account still needs its e-mail confirmed
        (a fresh code is sent in that case)."""
        email = self._login_name(email)
        self._throttle("signin", email)
        row = self.users.by_email(email)
        if not row or not _check(password or "", row["password_hash"]):
            raise AuthError("Wrong e-mail or password.")
        user = _user(row)
        if not user.verified:
            self._send_code(user)
            return user, None
        return user, self.start_session(user.id)

    def start_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        self.kv.set(f"sess:{token}", user_id, self.session_ttl)
        return token

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        user_id = self.kv.get(f"sess:{token}")
        if not user_id:
            return None
        row = self.users.by_id(user_id)
        return _user(row) if row and row.get("verified_at") else None

    def end_session(self, token: str | None) -> None:
        if token:
            self.kv.delete(f"sess:{token}")

    # --- guests ---------------------------------------------------------------------
    def start_guest(self, client: str, ttl_days: int) -> tuple[User, str]:
        """A throwaway account, signed in at once: (user, token). Nothing to remember, nothing e-mailed.

        `client` (the caller's address) rate-limits how many guests one machine can make. The login lasts
        `ttl_days`; `expired_guests` then lists the account so its work can be removed."""
        if self.kv.incr(f"rl:guest:{client}", 3600) > GUESTS_PER_HOUR:
            raise AuthError("Too many guest sessions from this network. Try again in an hour, or create an account.")
        user_id = uuid.uuid4().hex
        user = User(id=user_id, email=f"guest-{user_id[:12]}{GUEST_DOMAIN}", name="Guest", verified=True)
        self.users.create(user_id, user.email, user.name, _hash(secrets.token_urlsafe(24)))
        self.users.set_verified(user_id)
        token = secrets.token_urlsafe(32)
        self.kv.set(f"sess:{token}", user_id, ttl_days * 24 * 3600)
        return user, token

    def expired_guests(self, ttl_days: int) -> list[str]:
        """Ids of guest accounts older than `ttl_days`: their login has run out, so their work can go."""
        cutoff = datetime.now(UTC) - timedelta(days=ttl_days)
        return self.users.guests_before(cutoff.strftime("%Y-%m-%d %H:%M:%S"), GUEST_DOMAIN)

    def remove_user(self, user_id: str) -> None:
        self.users.delete(user_id)

    # --- forgot / reset ------------------------------------------------------------
    def forgot(self, email: str, base_url: str = "") -> None:
        """Always succeeds from the caller's point of view, so it cannot be used to probe e-mails."""
        email = _norm_email(email)
        self._throttle("forgot", email)
        row = self.users.by_email(email)
        if not row:
            return
        token = secrets.token_urlsafe(32)
        self.kv.set(f"reset:{token}", row["id"], RESET_TTL)
        link = f"{(base_url or self.base_url).rstrip('/')}/auth/reset?token={token}"
        subject, html = reset_email(row.get("name") or "", link)
        self.mailer.send(email, row.get("name") or "", subject, html)

    def reset_valid(self, token: str) -> bool:
        return bool(token and self.kv.get(f"reset:{token}"))

    def reset(self, token: str, password: str) -> str:
        """Set the new password and sign the person in. Returns a login token."""
        user_id = self.kv.get(f"reset:{token}") if token else None
        if not user_id:
            raise AuthError("This reset link is invalid or has expired. Request a new one.")
        if problem := password_problem(password):
            raise AuthError(problem)
        self.users.set_password(user_id, _hash(password))
        self.users.set_verified(user_id)  # they proved they own the inbox
        self.kv.delete(f"reset:{token}")
        return self.start_session(user_id)


__all__ = ["AuthError", "AuthService", "User", "password_problem"]
