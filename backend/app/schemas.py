from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from backend.app.agents.complaint_analyst import ComplaintAnalysis


ComplaintDescription = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=5000),
]
LocationText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
]


class ComplaintCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: ComplaintDescription | None = None
    location_text: LocationText | None = None


class MonitoringCaseRegistration(BaseModel):
    """Agent 2's validated routing and SLA values for Agent 3 monitoring."""
    model_config = ConfigDict(extra="forbid")

    jurisdiction_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    jurisdiction_timezone: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    department_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    assigned_officer_subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    sla_policy_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    sla_policy_version: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    sla_deadline_at: datetime

    @field_validator("jurisdiction_timezone")
    @classmethod
    def validate_jurisdiction_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("jurisdiction_timezone must be a valid IANA timezone name") from None
        return value


class RoutingAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    department_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    officer_subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    sla_policy_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    override_reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None


class ComplaintRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_reference: str
    description: str | None
    location_text: str | None
    jurisdiction_id: str | None = None
    ward_id: str | None = None
    status: str
    created_at: datetime


class ComplaintListPage(BaseModel):
    items: list[ComplaintRead]
    limit: int
    offset: int
    next_offset: int | None


class ComplaintEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_type: str
    occurred_at: datetime


class ComplaintEventPage(BaseModel):
    items: list[ComplaintEventRead]
    limit: int
    offset: int
    next_offset: int | None


class ComplaintSubmissionRead(BaseModel):
    public_reference: str
    description: str | None
    location_text: str | None
    jurisdiction_id: str | None = None
    ward_id: str | None = None
    status: str
    analysis_status: str
    created_at: datetime
    access_secret: str


class ComplaintAnalysisStatusRead(BaseModel):
    public_reference: str
    status: str
    run_id: str | None = None
    result: ComplaintAnalysis | None = None
    human_review_required: bool
    message: str | None = None


class ComplaintAnalysisReviewItem(BaseModel):
    public_reference: str
    description: str | None
    location_text: str | None
    submitted_at: datetime
    analysis_status: str
    image_url: str
    result: ComplaintAnalysis | None = None


class ComplaintAnalysisReviewPage(BaseModel):
    items: list[ComplaintAnalysisReviewItem]
    limit: int
    offset: int
    next_offset: int | None


class ResolutionProofSubmissionRead(BaseModel):
    public_reference: str
    complaint_status: str
    work_status: str
    verification_status: str
    verification_deadline_at: datetime
    verification_timezone: str
    timezone_fallback_used: bool
    citizen_proof_url: str


class CitizenVerificationDecision(BaseModel):
    decision: Literal["confirm", "dispute"]
    reason: str | None = Field(default=None, max_length=2000)


VerificationReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class VerificationAuthorityDecision(BaseModel):
    outcome: Literal["confirm_completed", "return_for_work"]
    reason: VerificationReason


class VerificationDecisionRead(BaseModel):
    public_reference: str
    work_status: str
    verification_status: str
    action: str
    message: str


class VerificationReviewContextRead(BaseModel):
    public_reference: str
    complaint_status: str
    description: str | None
    location_text: str | None
    work_status: str
    verification_status: str
    verification_deadline_at: datetime | None
    assigned_officer_subject: str
    resolution_proof_url: str
    citizen_dispute_reason: str | None = None
    late_citizen_responses: list[dict] = Field(default_factory=list)
    complaint_events: list[dict] = Field(default_factory=list)


class NotificationRead(BaseModel):
    notification_id: str
    notification_type: str
    payload: dict
    created_at: datetime
    read_at: datetime | None = None


class NotificationPage(BaseModel):
    items: list[NotificationRead]
    limit: int
    offset: int
    next_offset: int | None


class StaffResourceScopeInput(BaseModel):
    scope_type: Literal["jurisdiction", "ward", "department"]
    jurisdiction_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    ward_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    department_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None

    @model_validator(mode="after")
    def validate_scope_shape(self):
        valid = (
            self.scope_type == "jurisdiction" and self.ward_id is None and self.department_id is None
            or self.scope_type == "ward" and self.ward_id is not None and self.department_id is None
            or self.scope_type == "department" and self.ward_id is None and self.department_id is not None
        )
        if not valid:
            raise ValueError("Scope fields must match the selected scope_type")
        return self


class StaffPrincipalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity_subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    directory_subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] | None = None
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    role: Literal["officer", "department_administrator", "independent_reviewer", "senior_authority", "system_administrator", "policy_administrator"]
    capabilities: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list)
    scopes: list[StaffResourceScopeInput] = Field(default_factory=list)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class StaffPrincipalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    role: Literal["officer", "department_administrator", "independent_reviewer", "senior_authority", "system_administrator", "policy_administrator"] | None = None
    active: bool | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class StaffCapabilityGrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class StaffReviewDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accepted_as_recommendation", "requires_follow_up", "manual_review"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class RoutingReviewDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    decision: Literal["approve", "reject"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
