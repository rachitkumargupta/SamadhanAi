"""Supabase OIDC verification and Samadhan-owned staff authorization."""

from functools import lru_cache
from threading import Lock

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from jwt import InvalidTokenError, PyJWKClient, PyJWKClientConnectionError, PyJWKClientError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.actors import Actor
from backend.app.config import Settings, get_settings
from backend.app.database import get_session
from backend.app.models import StaffCapabilityGrant, StaffPrincipal, StaffResourceScope
from backend.app.security_bearer import bearer_scheme


_jwks_clients: dict[str, PyJWKClient] = {}
_jwks_lock = Lock()


def _client_for(jwks_url: str) -> PyJWKClient:
    with _jwks_lock:
        client = _jwks_clients.get(jwks_url)
        if client is None:
            client = PyJWKClient(
                jwks_url,
                cache_keys=True,
                cache_jwk_set=True,
                lifespan=300,
                timeout=5,
            )
            _jwks_clients[jwks_url] = client
        return client


def verify_staff_identity_token(token: str, settings: Settings) -> tuple[str, str]:
    """Return the verified (issuer, subject); never trusts token role/grant claims."""
    if not settings.supabase_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "staff_identity_not_configured", "message": "Staff sign-in is not configured."},
        )
    issuer = f"{settings.supabase_url}/auth/v1"
    jwks_url = f"{issuer}/.well-known/jwks.json"
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "invalid_staff_token", "message": "A valid staff sign-in is required."},
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != settings.supabase_jwt_algorithm or not header.get("kid"):
            raise unauthorized
        key = _client_for(jwks_url).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=[settings.supabase_jwt_algorithm],
            issuer=issuer,
            audience=settings.supabase_jwt_audience,
            options={"require": ["sub", "iss", "aud", "exp"]},
        )
    except PyJWKClientConnectionError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "staff_identity_provider_unavailable", "message": "Staff sign-in verification is temporarily unavailable."},
        ) from None
    except (InvalidTokenError, PyJWKClientError, ValueError, TypeError):
        raise unauthorized from None
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise unauthorized
    return issuer, subject


def get_current_staff(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> Actor:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "authentication_required", "message": "A valid staff sign-in is required."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    issuer, subject = verify_staff_identity_token(credentials.credentials, settings)
    principal = session.scalar(select(StaffPrincipal).where(
        StaffPrincipal.identity_issuer == issuer,
        StaffPrincipal.identity_subject == subject,
        StaffPrincipal.active.is_(True),
    ))
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "staff_access_not_provisioned", "message": "This identity has no active Samadhan staff access."},
        )
    capabilities = frozenset(session.scalars(select(StaffCapabilityGrant.capability).where(
        StaffCapabilityGrant.staff_principal_id == principal.id,
        StaffCapabilityGrant.revoked_at.is_(None),
    )))
    scopes = tuple(tuple(row) for row in session.execute(select(
        StaffResourceScope.scope_type,
        StaffResourceScope.jurisdiction_id,
        StaffResourceScope.ward_id,
        StaffResourceScope.department_id,
    ).where(StaffResourceScope.staff_principal_id == principal.id)).all())
    return Actor(
        subject=subject,
        role=principal.role,
        staff_id=principal.id,
        directory_subject=principal.directory_subject,
        capabilities=capabilities,
        scopes=scopes,
    )


def require_capability(capability: str):
    def dependency(actor: Actor = Depends(get_current_staff)) -> Actor:
        if capability not in actor.capabilities:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "permission_required", "message": f"The {capability} capability is required."},
            )
        return actor
    return dependency


get_current_analyst_reviewer = require_capability("complaint_analysis:review")
get_current_resolution_officer = require_capability("complaint:resolve")
get_current_monitoring_registrar = require_capability("complaint:monitoring:register")
get_current_routing_assigner = require_capability("complaint:routing:assign")
get_current_independent_verification_reviewer = require_capability("complaint_verification:review")
get_current_senior_verification_authority = require_capability("complaint_verification:senior_review")
get_current_escalation_reader = require_capability("monitoring:escalation:read")


def get_current_staff_manager(actor: Actor = Depends(require_capability("staff:manage"))) -> Actor:
    if actor.role != "system_administrator":
        raise HTTPException(status_code=403, detail={"code": "role_not_permitted", "message": "Staff provisioning requires a system administrator."})
    return actor


ROLE_CAPABILITIES = {
    "officer": {"complaint:resolve", "monitoring_notifications:read"},
    "department_administrator": {"complaint_analysis:review", "complaint:routing:assign", "complaint:monitoring:register", "monitoring_notifications:read"},
    "independent_reviewer": {"complaint_verification:review", "monitoring_notifications:read"},
    "senior_authority": {"complaint_verification:senior_review", "monitoring:escalation:read", "monitoring_notifications:read"},
    "system_administrator": {"staff:manage"},
    # Policy administration is a separate future workflow. It must not grant
    # account provisioning or operational permissions by implication.
    "policy_administrator": {"policy:manage"},
}

KNOWN_CAPABILITIES = set().union(*ROLE_CAPABILITIES.values())


def require_resource_scope(
    actor: Actor,
    *,
    jurisdiction_id: str | None,
    ward_id: str | None = None,
    department_id: str | None = None,
) -> None:
    if not actor.can_access(jurisdiction_id, ward_id, department_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "The authorized work item was not found."},
        )


def require_staff_role(actor: Actor, *roles: str) -> None:
    if actor.role not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "role_not_permitted", "message": "This staff role cannot perform the requested action."},
        )

