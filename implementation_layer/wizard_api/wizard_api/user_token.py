"""The signed-in user's own token, checked by the api itself.

The service token (``wizard_api.security``) says that the web app is calling, and
``X-Wizard-User-Id`` which user it acts for. With ``WIZARD_AUTH_MODE=proxy``, set
as on the web app, that name is no longer taken on its own: every call brings the
access token the sign-in service gave the user (``X-Wizard-User-Token``), and
the api checks its signature against the issuer's published keys, its issuer, the
client it was issued to, its expiry and the group, as the web app does
(``solution_wizard_v2/lib/proxy-auth.ts``). The owner id made of the token's
account has to be the one the call names, and only an admin's token makes an
admin's call.

Two callers have no signed-in user: a test run that fetches its package and the
operator commands. They bring a ticket for one address of the api instead
(``services/call_tickets``).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

import jwt
import requests
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from wizard_api import owner_id
from wizard_api.ownership import USER_HEADER
from wizard_api.security import is_exempt

logger = logging.getLogger(__name__)

USER_TOKEN_HEADER = "X-Wizard-User-Token"
TICKET_HEADER = "X-Wizard-Call-Ticket"
ADMIN_HEADER = "X-Wizard-User-Admin"

#: Clock difference between the sign-in service and this pod.
LEEWAY_S = 30
#: How long fetched keys are used before they are fetched again.
KEYS_TTL_S = 600
#: At most one fetch per this interval for an unknown key or after a failure.
KEYS_RETRY_S = 60
FETCH_TIMEOUT_S = 5


class SettingsError(RuntimeError):
    """The check is on and a setting it needs is missing."""


class TokenError(Exception):
    """The token names nobody this api serves; ``code`` goes to the audit record."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Settings:
    issuer: str
    jwks_url: str
    client_id: str
    group: str
    admin: str
    admin_claim: str
    key: str


@dataclass(frozen=True)
class SignedIn:
    """Who a checked token stands for."""

    owner_id: str
    address_owner_id: str
    email: str
    admin: bool


def enabled() -> bool:
    return os.getenv("WIZARD_AUTH_MODE", "").strip() == "proxy"


def settings() -> Settings:
    """The settings, named as on the web app. A missing one refuses, it never lets by."""
    issuer = os.getenv("WIZARD_OIDC_ISSUER", "").strip().rstrip("/")
    client_id = os.getenv("WIZARD_OIDC_CLIENT_ID", "").strip()
    key = owner_id.owner_key()
    missing = [
        name
        for name, value in (
            ("WIZARD_OIDC_ISSUER", issuer),
            ("WIZARD_OIDC_CLIENT_ID", client_id),
            ("WIZARD_PSEUDONYM_KEY", key),
        )
        if not value
    ]
    if missing:
        raise SettingsError(f"WIZARD_AUTH_MODE=proxy needs {', '.join(missing)}")
    return Settings(
        issuer=issuer,
        jwks_url=os.getenv("WIZARD_OIDC_JWKS_URL", "").strip()
        or f"{issuer}/protocol/openid-connect/certs",
        client_id=client_id,
        group=os.getenv("WIZARD_OIDC_GROUP", "").strip() or "wizard-user",
        admin=os.getenv("WIZARD_OIDC_ADMIN", "").strip() or "wizard-admin",
        admin_claim=os.getenv("WIZARD_OIDC_ADMIN_CLAIM", "").strip() or "groups",
        key=key or "",
    )


class _Keys:
    """The issuer's signing keys, kept for a while. As ``lib/proxy-auth.ts`` keeps them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.forget()

    def forget(self) -> None:
        self._url = ""
        self._keys: dict[str, Any] = {}
        self._fetched = self._tried = float("-inf")

    def get(self, kid: str, url: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            if url != self._url:
                self.forget()
                self._url = url
            stale = now - self._fetched > KEYS_TTL_S
            if (stale or kid not in self._keys) and now - self._tried > KEYS_RETRY_S:
                # A failed fetch keeps the keys there are: the sign-in service
                # restarting must not turn every user away. Without keys nobody passes.
                self._tried = now
                try:
                    self._keys = _fetch_keys(url)
                    self._fetched = now
                except Exception as exc:  # noqa: BLE001 - refused below without a key
                    logger.warning("the sign-in service's keys: %s", type(exc).__name__)
                    if not self._keys:
                        # Nobody gets in without keys, so it is tried again soon.
                        self._tried = now - KEYS_RETRY_S + FETCH_TIMEOUT_S
            return self._keys.get(kid)


def _fetch_keys(url: str) -> dict[str, Any]:
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(url, timeout=FETCH_TIMEOUT_S, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}")
    keys: dict[str, Any] = {}
    for entry in response.json().get("keys") or []:
        if entry.get("kty") != "RSA" or not entry.get("kid"):
            continue
        if entry.get("use", "sig") != "sig" or entry.get("alg", "RS256") != "RS256":
            continue
        keys[entry["kid"]] = jwt.PyJWK(entry, algorithm="RS256").key
    return keys


keys = _Keys()


def _names(value: Any) -> list[str]:
    """A claim's group or role names, a group path's leading slash left out."""
    if not isinstance(value, list):
        return []
    return [v.removeprefix("/") for v in value if isinstance(v, str)]


def _claim(claims: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(claims, dict):
            return None
        claims = claims.get(part)
    return claims


def verify(token: str, conf: Settings | None = None) -> SignedIn:
    """Who ``token`` stands for; raises ``TokenError`` for one that is not good here."""
    conf = conf or settings()
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError:
        raise TokenError("user_token_invalid") from None
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str):
        raise TokenError("user_token_invalid")
    key = keys.get(kid, conf.jwks_url)
    if key is None:
        raise TokenError("user_token_key_unknown")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=conf.issuer,
            leeway=LEEWAY_S,
            # Which client it was issued to is azp, checked below.
            options={"require": ["exp", "iss", "sub"], "verify_aud": False},
        )
    except jwt.ExpiredSignatureError:
        raise TokenError("user_token_expired") from None
    except jwt.InvalidTokenError:
        raise TokenError("user_token_invalid") from None
    account = claims["sub"].strip()
    email = claims.get("email")
    email = email.strip().lower() if isinstance(email, str) else ""
    if claims.get("azp") != conf.client_id or not account:
        raise TokenError("user_token_invalid")
    if not email or claims.get("email_verified") is not True:
        raise TokenError("user_token_invalid")
    if conf.group not in _names(claims.get("groups")):
        raise TokenError("user_not_admitted")
    return SignedIn(
        owner_id=owner_id.account_owner_id(account, conf.key),
        address_owner_id=owner_id.owner_id(email, conf.key),
        email=email,
        admin=conf.admin in _names(_claim(claims, conf.admin_claim)),
    )


def _check(request: Request) -> SignedIn | None:
    """The call's user, or None for a ticket's call; raises ``TokenError``."""
    named = request.headers.get(USER_HEADER, "").strip()
    as_admin = request.headers.get(ADMIN_HEADER, "").strip() == "1"
    token = request.headers.get(USER_TOKEN_HEADER, "").strip()
    if token:
        user = verify(token)
        if named != user.owner_id:
            raise TokenError("user_mismatch")
        if as_admin and not user.admin:
            raise TokenError("not_an_admin")
        return user
    ticket = request.headers.get(TICKET_HEADER, "").strip()
    if not ticket:
        raise TokenError("user_token_missing")
    from wizard_api.services import call_tickets

    if as_admin or not call_tickets.valid(ticket, named, request.method, request.url.path):
        raise TokenError("ticket_invalid")
    return None


class UserTokenMiddleware(BaseHTTPMiddleware):
    """Middleware for the reason ``ServiceTokenMiddleware`` is: no route can forget it."""

    async def dispatch(self, request: Request, call_next):
        if not enabled() or is_exempt(request):
            return await call_next(request)
        try:
            request.state.signed_in = await run_in_threadpool(_check, request)
        except TokenError as exc:
            from wizard_api import audit

            logger.warning(
                "refused a call without its user's sign-in path=%s method=%s reason=%s",
                request.url.path,
                request.method,
                exc.code,
            )
            audit.write_account(
                audit.TOKEN_REJECTED,
                None,
                # The user it names is what could not be shown.
                audit.Caller("service"),
                outcome="denied",
                code=exc.code,
                **{"gaik.http.method": request.method},
            )
            return JSONResponse(
                {"detail": "The call does not carry its user's valid sign-in."}, status_code=401
            )
        return await call_next(request)


def signed_in(request: Request) -> SignedIn | None:
    """Route dependency: who the call's token names; None while the check is off."""
    if not enabled():
        return None
    user = getattr(request.state, "signed_in", None)
    if user is None:
        raise HTTPException(status_code=403, detail="Only a signed-in user may do this.")
    return user


def start() -> None:
    """Said at start, and refused when the check is on without its settings."""
    if not enabled():
        logger.info("users' sign-in tokens are not checked (WIZARD_AUTH_MODE is not proxy)")
        return
    conf = settings()
    logger.info("users' sign-in tokens are checked: issuer %s", conf.issuer)
