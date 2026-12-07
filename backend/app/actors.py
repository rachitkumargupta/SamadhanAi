from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True)
class Actor:
    subject: str
    role: str
    staff_id: UUID | None = None
    directory_subject: str | None = None
    capabilities: frozenset[str] = field(default_factory=frozenset)
    scopes: tuple[tuple[str, str, str | None, str | None], ...] = ()

    def can_access(self, jurisdiction_id: str | None, ward_id: str | None = None, department_id: str | None = None) -> bool:
        if not jurisdiction_id:
            return False
        for scope_type, scope_jurisdiction, scope_ward, scope_department in self.scopes:
            if scope_jurisdiction != jurisdiction_id:
                continue
            if scope_type == "jurisdiction":
                return True
            if scope_type == "ward" and ward_id and scope_ward == ward_id:
                return True
            if scope_type == "department" and department_id and scope_department == department_id:
                return True
        return False
