from datetime import date
from uuid import UUID
from app.core.enums import EmploymentStatus

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ScheduledVisitsArguments(BaseModel):
    # Reject extra model-supplied fields, including attempts to provide an org_id.
    model_config = ConfigDict(extra='forbid')

    from_date: date
    to_date: date
    # Omission preserves agency-wide queries; a supplied ID narrows the results.
    worker_id: UUID | None = Field(
        default=None,
        description=(
            "Optional worker employment ID to filter visits. "
            "Use a known ID; never invent one."
        ),
    )

    @field_validator('from_date', 'to_date', mode='before')
    @classmethod
    def iso_date_only(cls, value):
        # Check the raw input before Pydantic converts it, enforcing YYYY-MM-DD strings.
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError('Use YYYY-MM-DD dates')
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError('Use YYYY-MM-DD dates')
        return parsed

    @model_validator(mode='after')
    def bounded_range(self):
        # Both endpoints count, so 30 days between them means 31 inclusive days.
        if not 0 <= (self.to_date - self.from_date).days <= 30:
            raise ValueError('Choose an ordered range of at most 31 inclusive days')
        # Calendar projection needs the next midnight to represent the end.
        if self.to_date == date.max:
            raise ValueError('Date is outside the supported calendar range')
        return self


class SearchWorkersArguments(BaseModel):
    # The model supplies search filters and pagination. Agency identity comes from trusted context,
    # and the handler chooses the worker role. Reject attempts to override either.
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    name: str | None = Field(
        default=None,
        strict=True,
        min_length=1,
        max_length=200,
        description="Worker name or name parts to search for in the authorized agency.",
    )
    employment_status: EmploymentStatus | None = None
    limit: int = Field(default=10, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000, strict=True)
