from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.database import Base
from backend.app.models import StaffCapabilityGrant, StaffPrincipal
from backend.app.actors import Actor
from backend.app.staff_identity import get_current_staff, get_current_staff_manager, verify_staff_identity_token


@pytest.fixture
def signing_keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def settings():
    return Settings(
        database_url="sqlite+pysqlite:///:memory:",
        jwt_secret="test-signing-secret-that-is-at-least-32-bytes",
        jwt_issuer="https://citizen.invalid",
        jwt_audience="samadhan-test",
        supabase_url="https://auth-test.supabase.co",
        supabase_jwt_algorithm="RS256",
    )


def token(private_key, *, kid="key-1", alg="RS256", iss="https://auth-test.supabase.co/auth/v1", aud="authenticated", exp=None, sub="user-123"):
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": sub, "iss": iss, "aud": aud, "iat": now, "exp": exp or now + timedelta(minutes=5)},
        private_key,
        algorithm=alg,
        headers={"kid": kid},
    )


class SigningKey:
    def __init__(self, key):
        self.key = key


class LocalJwks:
    def __init__(self, keys):
        self.keys = keys
        self.lookups = []

    def get_signing_key_from_jwt(self, encoded):
        kid = jwt.get_unverified_header(encoded)["kid"]
        self.lookups.append(kid)
        return SigningKey(self.keys[kid])


def test_accepts_provider_signature_and_returns_only_verified_identity(signing_keys):
    client = LocalJwks({"key-1": signing_keys.public_key()})
    encoded = token(signing_keys)
    with patch("backend.app.staff_identity._client_for", return_value=client):
        assert verify_staff_identity_token(encoded, settings()) == (
            "https://auth-test.supabase.co/auth/v1",
            "user-123",
        )
    assert client.lookups == ["key-1"]


@pytest.mark.parametrize("claims", [
    {"iss": "https://attacker.invalid/auth/v1"},
    {"aud": "other-api"},
    {"sub": "   "},
    {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
])
def test_rejects_wrong_or_expired_claims(signing_keys, claims):
    encoded = token(signing_keys, **claims)
    with patch("backend.app.staff_identity._client_for", return_value=LocalJwks({"key-1": signing_keys.public_key()})):
        with pytest.raises(Exception) as error:
            verify_staff_identity_token(encoded, settings())
    assert getattr(error.value, "status_code", None) == 401


def test_rejects_wrong_signature_and_unsupported_algorithm(signing_keys):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    wrong_signature = token(other)
    unsupported_algorithm = jwt.encode(
        {"sub": "user-123", "iss": "https://auth-test.supabase.co/auth/v1", "aud": "authenticated", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        "a-long-test-shared-secret-that-is-not-a-provider-key",
        algorithm="HS256",
        headers={"kid": "key-1"},
    )
    client = LocalJwks({"key-1": signing_keys.public_key()})
    with patch("backend.app.staff_identity._client_for", return_value=client):
        for encoded in (wrong_signature, unsupported_algorithm):
            with pytest.raises(Exception) as error:
                verify_staff_identity_token(encoded, settings())
            assert getattr(error.value, "status_code", None) == 401


def test_key_rotation_selects_the_token_key_id(signing_keys):
    rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = LocalJwks({"old-key": signing_keys.public_key(), "rotated-key": rotated.public_key()})
    encoded = token(rotated, kid="rotated-key")
    with patch("backend.app.staff_identity._client_for", return_value=client):
        assert verify_staff_identity_token(encoded, settings())[1] == "user-123"
    assert client.lookups == ["rotated-key"]


def test_missing_provider_configuration_fails_closed(signing_keys):
    no_provider = settings().model_copy(update={"supabase_url": None})
    with pytest.raises(Exception) as error:
        verify_staff_identity_token(token(signing_keys), no_provider)
    assert getattr(error.value, "status_code", None) == 503


def test_policy_administrator_cannot_manage_staff_accounts():
    actor = Actor(subject="policy-admin", role="policy_administrator", capabilities=frozenset({"policy:manage"}))
    with pytest.raises(HTTPException) as error:
        get_current_staff_manager(actor)
    assert error.value.status_code == 403


def test_system_administrator_requires_explicit_staff_manage_capability():
    actor = Actor(subject="system-admin", role="system_administrator", capabilities=frozenset({"staff:manage"}))
    assert get_current_staff_manager(actor) is actor


def test_database_grants_and_deactivation_are_checked_on_every_request(signing_keys):
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    encoded = jwt.encode(
        {"sub":"staff-1","iss":"https://auth-test.supabase.co/auth/v1","aud":"authenticated","exp":datetime.now(timezone.utc)+timedelta(minutes=5),"role":"system_administrator","permissions":["staff:manage"]},
        signing_keys, algorithm="RS256", headers={"kid":"key-1"},
    )
    client = LocalJwks({"key-1":signing_keys.public_key()})
    with Session(engine) as session:
        principal = StaffPrincipal(identity_issuer="https://auth-test.supabase.co/auth/v1", identity_subject="staff-1", directory_subject="municipal-1", display_name="Staff", role="officer", active=True)
        session.add(principal)
        session.flush()
        grant = StaffCapabilityGrant(staff_principal_id=principal.id, capability="complaint:resolve", granted_by_subject="admin", reason="test grant")
        session.add(grant); session.commit()
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=encoded)
        with patch("backend.app.staff_identity._client_for", return_value=client):
            actor = get_current_staff(credentials, settings(), session)
            assert actor.role == "officer"
            assert actor.capabilities == frozenset({"complaint:resolve"})
            grant.revoked_at = datetime.now(timezone.utc); session.commit()
            assert get_current_staff(credentials, settings(), session).capabilities == frozenset()
            principal.active = False; session.commit()
            with pytest.raises(HTTPException) as error:
                get_current_staff(credentials, settings(), session)
            assert error.value.status_code == 403
    Base.metadata.drop_all(engine)
    engine.dispose()
