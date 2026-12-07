"""Citizen JWT checks; staff authentication lives in staff_identity.py."""

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from jwt import InvalidTokenError

from backend.app.actors import Actor
from backend.app.config import Settings, get_settings
from backend.app.security_bearer import bearer_scheme
from backend.app.staff_identity import (
    get_current_analyst_reviewer,
    get_current_escalation_reader,
    get_current_independent_verification_reviewer,
    get_current_monitoring_registrar,
    get_current_resolution_officer,
    get_current_routing_assigner,
    get_current_senior_verification_authority,
    get_current_staff,
    get_current_staff_manager,
)
from backend.app.database import get_session
from backend.app.models import StaffCapabilityGrant
from sqlalchemy import select
from sqlalchemy.orm import Session


def get_current_citizen(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> Actor:
    if credentials is None:
        raise _citizen_unauthorized()
    actor = decode_citizen_token(credentials.credentials, settings)
    if actor is None:
        raise _citizen_unauthorized()
    return actor


def _citizen_unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "authentication_required", "message": "A valid citizen token is required."},
        headers={"WWW-Authenticate": "Bearer"},
    )


def decode_citizen_token(token: str, settings: Settings) -> Actor | None:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["sub", "iss", "aud", "exp"]},
        )
    except InvalidTokenError:
        return None
    subject = claims.get("sub")
    role = claims.get("role")
    if not isinstance(subject, str) or not subject.strip() or role != "citizen":
        return None
    return Actor(subject=subject, role="citizen")


def get_optional_citizen(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> Actor | None:
    if credentials is None:
        return None
    return decode_citizen_token(credentials.credentials, settings)


def get_current_notification_recipient(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> Actor:
    if credentials is None:
        raise HTTPException(status_code=401, detail={"code": "authentication_required", "message": "A valid account sign-in is required."}, headers={"WWW-Authenticate": "Bearer"})
    citizen = decode_citizen_token(credentials.credentials, settings)
    if citizen is not None:
        return citizen
    actor = get_current_staff(credentials, settings, session)
    if "monitoring_notifications:read" not in actor.capabilities:
        raise HTTPException(status_code=403, detail={"code": "permission_required", "message": "The monitoring_notifications:read capability is required."})
    return actor

