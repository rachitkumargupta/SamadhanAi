"""Anonymous complaint access credentials and PostgreSQL-backed throttling."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import and_, case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.models import AnonymousAccessRateLimit, AnonymousComplaintCredential, Complaint


def _key_bytes(settings: Settings) -> bytes:
    if settings.anonymous_access_hmac_key is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "anonymous_access_unavailable", "message": "Complaint access is temporarily unavailable."},
        )
    return settings.anonymous_access_hmac_key.get_secret_value().encode("utf-8")


def new_access_secret() -> str:
    """Return 256 bits of URL-safe secret material. Callers must disclose it once only."""
    return secrets.token_urlsafe(32)


def access_secret_verifier(secret: str, settings: Settings) -> str:
    return hmac.new(_key_bytes(settings), b"complaint-access:v1:" + secret.encode("utf-8"), hashlib.sha256).hexdigest()


def _rate_limit_key(bucket: str, settings: Settings) -> str:
    return hmac.new(_key_bytes(settings), b"rate-limit:v1:" + bucket.encode("utf-8"), hashlib.sha256).hexdigest()


def enforce_rate_limit(
    session: Session,
    *,
    client_host: str,
    bucket: str,
    limit: int,
    settings: Settings,
    now: datetime | None = None,
) -> None:
    """Persist an atomic, process-independent fixed-window rate-limit bucket."""
    now = now or datetime.now(timezone.utc)
    table = AnonymousAccessRateLimit.__table__
    key = _rate_limit_key(f"{bucket}:{client_host}", settings)
    cutoff = now - timedelta(seconds=settings.anonymous_rate_limit_window_seconds)
    session.execute(
        delete(AnonymousAccessRateLimit).where(
            AnonymousAccessRateLimit.window_started_at <= now - timedelta(
                seconds=settings.anonymous_rate_limit_window_seconds * 2
            )
        )
    )
    reset_window = or_(
        table.c.window_started_at <= cutoff,
        and_(table.c.blocked_until.is_not(None), table.c.blocked_until <= now),
    )
    still_blocked = table.c.blocked_until > now
    next_count = case(
        (still_blocked, table.c.attempt_count),
        (reset_window, 1),
        else_=table.c.attempt_count + 1,
    )
    next_block = case(
        (still_blocked, table.c.blocked_until),
        (reset_window, None),
        (table.c.attempt_count >= limit, now + timedelta(seconds=settings.anonymous_rate_limit_window_seconds)),
        else_=None,
    )
    insert_factory = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert_factory(AnonymousAccessRateLimit).values(
        bucket_key=key,
        window_started_at=now,
        attempt_count=1,
        blocked_until=None,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[AnonymousAccessRateLimit.bucket_key],
        set_={
            "window_started_at": case((reset_window, now), else_=table.c.window_started_at),
            "attempt_count": next_count,
            "blocked_until": next_block,
        },
    ).returning(table.c.blocked_until)
    blocked_until = session.execute(statement).scalar_one()
    # Commit this security counter independently so invalid requests and rejected
    # uploads cannot roll back the attempt when their request raises an error.
    session.commit()
    if blocked_until is not None and blocked_until.tzinfo is None:
        blocked_until = blocked_until.replace(tzinfo=timezone.utc)
    if blocked_until is not None and blocked_until > now:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "request_rate_limited", "message": "Too many requests. Try again later."},
            headers={"Retry-After": str(settings.anonymous_rate_limit_window_seconds)},
        )


def find_valid_anonymous_credential(
    session: Session,
    *,
    public_reference: str,
    secret: str,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[Complaint, AnonymousComplaintCredential] | None:
    """Find a credential for this complaint and compare its verifier in constant time."""
    if len(secret) > 128:
        return None
    now = now or datetime.now(timezone.utc)
    candidate = access_secret_verifier(secret, settings)
    rows = session.execute(
        select(Complaint, AnonymousComplaintCredential)
        .join(AnonymousComplaintCredential, AnonymousComplaintCredential.complaint_id == Complaint.id)
        .where(
            Complaint.public_reference == public_reference,
            AnonymousComplaintCredential.key_id == settings.anonymous_access_hmac_key_id,
            AnonymousComplaintCredential.revoked_at.is_(None),
            AnonymousComplaintCredential.expires_at > now,
        )
    ).all()
    for complaint, credential in rows:
        if hmac.compare_digest(credential.token_verifier, candidate):
            return complaint, credential
    return None


def authorized_complaint_by_secret(
    session: Session,
    *,
    public_reference: str,
    secret: str | None,
    client_host: str,
    settings: Settings,
    rate_limit: bool = True,
    now: datetime | None = None,
) -> tuple[Complaint, AnonymousComplaintCredential] | None:
    if rate_limit:
        enforce_rate_limit(
            session,
            client_host=client_host,
            bucket="complaint-access",
            limit=settings.anonymous_access_rate_limit,
            settings=settings,
            now=now,
        )
    if not secret:
        return None
    return find_valid_anonymous_credential(
        session,
        public_reference=public_reference,
        secret=secret,
        settings=settings,
        now=now,
    )
