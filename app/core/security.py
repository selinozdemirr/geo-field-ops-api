"""Firebase ID token authentication for users, and API keys for field devices.

When no Firebase credentials file is configured and ENV is not ``production``,
requests may authenticate with an ``X-Dev-User-Uid`` header instead. This dev
mode is never available in production: there, missing credentials fail startup.
"""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import firebase_admin
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)
_firebase_app: firebase_admin.App | None = None


@dataclass(frozen=True, slots=True)
class AuthUser:
    uid: str
    email: str | None = None


def init_firebase() -> None:
    """Initialise the Firebase Admin SDK once, at application startup."""
    global _firebase_app
    if _firebase_app is not None:
        return

    path = settings.FIREBASE_CREDENTIALS_PATH
    if path and Path(path).is_file():
        _firebase_app = firebase_admin.initialize_app(credentials.Certificate(path))
        return

    if settings.is_production:
        raise RuntimeError("FIREBASE_CREDENTIALS_PATH must point to a service account file in production.")
    logger.warning("Firebase credentials not found: dev auth via the X-Dev-User-Uid header is enabled.")


def _dev_auth_enabled() -> bool:
    return _firebase_app is None and not settings.is_production


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    token: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    x_dev_user_uid: Annotated[str | None, Header()] = None,
) -> AuthUser:
    if _firebase_app is not None:
        if token is None:
            raise _unauthorized()
        try:
            decoded = await run_in_threadpool(firebase_auth.verify_id_token, token.credentials, app=_firebase_app)
        except firebase_auth.CertificateFetchError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Token verification unavailable") from exc
        except (firebase_auth.InvalidIdTokenError, ValueError) as exc:
            raise _unauthorized("Invalid or expired token") from exc
        return AuthUser(uid=decoded["uid"], email=decoded.get("email"))

    if _dev_auth_enabled() and x_dev_user_uid:
        return AuthUser(uid=x_dev_user_uid)

    raise _unauthorized()


CurrentUser = Annotated[AuthUser, Depends(get_current_user)]


DEVICE_KEY_SCHEME = "dk"


def hash_device_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_device_key() -> tuple[str, str, str]:
    """Return (raw key, public prefix, SHA-256 hash). The raw key is shown once and never stored."""
    prefix = f"{DEVICE_KEY_SCHEME}_{secrets.token_hex(4)}"
    raw_key = f"{prefix}_{secrets.token_urlsafe(32)}"
    return raw_key, prefix, hash_device_key(raw_key)
