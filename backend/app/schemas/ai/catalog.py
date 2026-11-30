"""Validated inputs for read-only tools. Identity and agency are never model inputs."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.enums import ClientStatus, ComplianceDocumentType, PlacementStatus, ShiftCompletionStatus
from app.schemas.ai.tools import ScheduledVisitsArguments


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class PageArguments(ToolArguments):
    limit: int = Field(default=10, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000, strict=True)


class WorkerArguments(ToolArguments):
    worker_id: UUID


class ClientArguments(ToolArguments):
    client_id: UUID


class SearchClientsArguments(PageArguments):
    name: str | None = Field(default=None, min_length=1, max_length=200, strict=True)
    status: ClientStatus | None = None


class ShiftFilterArguments(ScheduledVisitsArguments):
    client_id: UUID | None = None
    statuses: list[ShiftCompletionStatus] = Field(
        default_factory=lambda: [ShiftCompletionStatus.scheduled], min_length=1, max_length=6,
        description='Occurrence statuses to include; defaults to scheduled only.',
    )


class SearchShiftsArguments(ShiftFilterArguments):
    limit: int = Field(default=100, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000, strict=True)


class AggregateShiftsArguments(ShiftFilterArguments):
    # Aggregations always use every match, independently of list pagination.
    group_by: Literal['none', 'worker', 'client', 'status'] = 'none'


class AssignmentArguments(PageArguments):
    worker_id: UUID | None = None
    client_id: UUID | None = None
    status: Literal['active', 'scheduled', 'ending', 'ended'] | None = None

    @model_validator(mode='after')
    def needs_filter(self):
        if not self.worker_id and not self.client_id:
            raise ValueError('Choose a worker or client')
        return self


class CareNeedArguments(ClientArguments):
    version: int | None = Field(default=None, ge=1, strict=True)


class CoverageArguments(PageArguments):
    client_id: UUID | None = None


class AvailabilityArguments(PageArguments):
    start_time: datetime
    end_time: datetime
    worker_id: UUID | None = None

    @model_validator(mode='after')
    def local_interval(self):
        # The scheduling domain uses agency-local wall-clock datetimes.
        if self.start_time.tzinfo or self.end_time.tzinfo:
            raise ValueError('Use agency-local times without a UTC offset')
        if self.start_time.date() != self.end_time.date() or self.end_time <= self.start_time:
            raise ValueError('Choose one same-day interval with end after start')
        if self.worker_id and self.offset:
            raise ValueError('A single worker lookup cannot have a page offset')
        return self


class LeaveArguments(ScheduledVisitsArguments):
    limit: int = Field(default=100, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000, strict=True)


class DocumentArguments(PageArguments):
    worker_id: UUID | None = None
    document_type: ComplianceDocumentType | None = None
    status: Literal['all', 'missing', 'expired', 'expiring', 'unverified'] = 'all'
    within_days: int = Field(default=30, ge=0, le=366, strict=True)

    @model_validator(mode='after')
    def missing_needs_type(self):
        if self.status == 'missing' and self.document_type is None:
            raise ValueError('Specify the document type to check for missing files')
        return self


class CareRequestsArguments(PageArguments):
    client_id: UUID | None = None
    status: PlacementStatus | None = None


class CareRequestArguments(ToolArguments):
    placement_id: UUID


class DocumentationArguments(SearchShiftsArguments):
    statuses: list[ShiftCompletionStatus] = Field(
        default_factory=lambda: [ShiftCompletionStatus.completed], min_length=1, max_length=6,
    )
    documentation_status: Literal['all', 'missing', 'submitted'] = 'all'


class VisitNoteArguments(ToolArguments):
    shift_id: UUID
    occurrence_date: date

    @field_validator('occurrence_date', mode='before')
    @classmethod
    def iso_day(cls, value):
        return ScheduledVisitsArguments.iso_date_only(value)


class ActivityArguments(ToolArguments):
    day: date | None = None
    situation: str | None = Field(default=None, max_length=200)
    kind: Literal['all', 'completed', 'update'] = 'all'
    cursor: str | None = Field(default=None, max_length=300)
    limit: int = Field(default=30, ge=1, le=100, strict=True)


class AttentionArguments(PageArguments):
    category: Literal['coverage', 'credentials', 'schedule', 'workers', 'clients', 'documentation', 'billing'] | None = None


class BillingArguments(ToolArguments):
    pass
