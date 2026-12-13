"""Firebase ID token verification in app/core/security.py, with firebase_admin's verify_id_token mocked."""

from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from firebase_admin import auth as firebase_auth

from app.core import security
from app.core.config import settings

pytestmark = pytest.mark.anyio

FIREBASE_APP = object()  # stands in for the initialised firebase_admin.App


def bearer(token: str = "id-token") -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


@pytest.fixture
def verify(monkeypatch) -> Mock:
    """Firebase is configured, and verify_id_token is a mock the test sets up."""
    monkeypatch.setattr(security, "_firebase_app", FIREBASE_APP)
    mock = Mock(return_value={"uid": "user-123", "email": "user@example.com"})
    monkeypatch.setattr(firebase_auth, "verify_id_token", mock)
    return mock


async def test_valid_token_yields_the_firebase_user(verify):
    user = await security.get_current_user(bearer("good-token"), x_dev_user_uid=None)
    assert user == security.AuthUser(uid="user-123", email="user@example.com")
    verify.assert_called_once_with("good-token", app=FIREBASE_APP)


async def test_token_without_email_is_accepted(verify):
    verify.return_value = {"uid": "phone-user"}
    user = await security.get_current_user(bearer(), x_dev_user_uid=None)
    assert user == security.AuthUser(uid="phone-user", email=None)


async def test_missing_token_is_rejected_without_calling_firebase(verify):
    with pytest.raises(HTTPException) as exc:
        await security.get_current_user(None, x_dev_user_uid=None)
    assert exc.value.status_code == 401
    assert exc.value.headers == {"WWW-Authenticate": "Bearer"}
    verify.assert_not_called()


async def test_dev_header_is_ignored_once_firebase_is_configured(verify):
    with pytest.raises(HTTPException) as exc:
        await security.get_current_user(None, x_dev_user_uid="admin-1")
    assert exc.value.status_code == 401
    verify.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        firebase_auth.InvalidIdTokenError("bad signature"),
        firebase_auth.ExpiredIdTokenError("token expired", cause=None),
        ValueError("not a JWT"),
    ],
    ids=["invalid", "expired", "malformed"],
)
async def test_rejected_token_is_401(verify, error):
    verify.side_effect = error
    with pytest.raises(HTTPException) as exc:
        await security.get_current_user(bearer(), x_dev_user_uid=None)
    assert exc.value.status_code == 401
    assert exc.value.detail == "Invalid or expired token"


async def test_unreachable_key_server_is_503_not_401(verify):
    verify.side_effect = firebase_auth.CertificateFetchError("cannot fetch public keys", cause=None)
    with pytest.raises(HTTPException) as exc:
        await security.get_current_user(bearer(), x_dev_user_uid=None)
    assert exc.value.status_code == 503


async def test_invalid_token_over_http(client, verify):
    verify.side_effect = firebase_auth.InvalidIdTokenError("bad signature")
    response = await client.get("/api/v1/work-orders", headers={"Authorization": "Bearer forged"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    verify.assert_called_once_with("forged", app=FIREBASE_APP)


def test_init_firebase_requires_credentials_in_production(monkeypatch):
    monkeypatch.setattr(security, "_firebase_app", None)
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "FIREBASE_CREDENTIALS_PATH", None)
    with pytest.raises(RuntimeError, match="FIREBASE_CREDENTIALS_PATH"):
        security.init_firebase()


def test_init_firebase_loads_the_service_account(monkeypatch, tmp_path):
    key_file = tmp_path / "service-account.json"
    key_file.write_text("{}")
    monkeypatch.setattr(security, "_firebase_app", None)
    monkeypatch.setattr(settings, "FIREBASE_CREDENTIALS_PATH", str(key_file))
    certificate = Mock(return_value="cert")
    initialize_app = Mock(return_value=FIREBASE_APP)
    monkeypatch.setattr(security.credentials, "Certificate", certificate)
    monkeypatch.setattr(security.firebase_admin, "initialize_app", initialize_app)

    security.init_firebase()

    certificate.assert_called_once_with(str(key_file))
    initialize_app.assert_called_once_with("cert")
    assert security._firebase_app is FIREBASE_APP
    assert not security._dev_auth_enabled()
