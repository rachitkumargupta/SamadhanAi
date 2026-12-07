"""Create the first Samadhan system administrator after an external IdP account exists."""

from sqlalchemy import func, select

from backend.app.config import get_settings
from backend.app.database import SessionLocal
from backend.app.models import StaffAuthorizationAudit, StaffCapabilityGrant, StaffPrincipal


def main() -> None:
    settings = get_settings()
    if not settings.supabase_url:
        raise SystemExit("Set SUPABASE_URL before bootstrapping staff access.")
    issuer = f"{settings.supabase_url}/auth/v1"
    subject = input("Supabase Auth user UUID (sub): ").strip()
    display_name = input("Administrator display name: ").strip()
    if not subject or not display_name:
        raise SystemExit("A subject and display name are required.")

    with SessionLocal() as session:
        count = session.scalar(select(func.count()).select_from(StaffPrincipal)) or 0
        if count:
            raise SystemExit("Bootstrap is disabled because staff principals already exist. Use the protected staff administration API.")
        principal = StaffPrincipal(
            identity_issuer=issuer,
            identity_subject=subject,
            directory_subject=subject,
            display_name=display_name,
            role="system_administrator",
            active=True,
        )
        session.add(principal)
        session.flush()
        session.add(StaffCapabilityGrant(
            staff_principal_id=principal.id,
            capability="staff:manage",
            granted_by_subject="bootstrap:one-time",
            reason="One-time first system-administrator bootstrap.",
        ))
        session.add(StaffAuthorizationAudit(
            actor_subject="bootstrap:one-time",
            target_staff_id=principal.id,
            action="initial_administrator_bootstrapped",
            reason="One-time bootstrap permitted only before any staff principal exists.",
            changes={"role": "system_administrator", "capabilities": ["staff:manage"]},
        ))
        session.commit()
        print(f"Initial administrator mapped: {principal.display_name} ({principal.id})")


if __name__ == "__main__":
    main()
