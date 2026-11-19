from datetime import date
from uuid import UUID
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.core.security import require_admin
from app.core.enums import ShiftCompletionStatus
from app.core.exceptions import AppError
from app.schemas.shift import (
    ShiftReplacementSchema,
    ReplacementAvailabilityResponse,
    ShiftCancelFromSchema,
    ShiftCancelSchema,
    ShiftEditFromSchema,
    ShiftCreateSchema,
    ShiftMasterResponse,
    ShiftModificationCreateSchema,
    ShiftModificationUpdateSchema,
    ShiftOccurrenceResponse,
    ShiftStatsResponse,
    CareMetricsResponse,
    ShiftUpdateSchema,
    OvertimeApprovalRequestSchema,
    OvertimeApproveSchema,
    OvertimeRejectSchema,
)
from app.services.shift_service import ShiftService
from app.services.overtime_service import OvertimeService

router = APIRouter(prefix="/shifts", tags=["Shifts"])


def get_shift_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> ShiftService:
    return ShiftService(db, current_user)


def get_overtime_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return OvertimeService(db, current_user)


@router.post("/request-overtime-approval")
def request_overtime_approval(payload: OvertimeApprovalRequestSchema, overtime_service=Depends(get_overtime_service)):
    return overtime_service.request(payload)


@router.get("/overtime-requests/{notification_id}")
def overtime_request(notification_id: UUID, overtime_service=Depends(get_overtime_service)):
    return overtime_service.detail(notification_id)


@router.post("/approve-overtime", response_model=ShiftMasterResponse)
def approve_overtime(payload: OvertimeApproveSchema, overtime_service=Depends(get_overtime_service)):
    return overtime_service.approve(payload)


@router.post("/reject-overtime")
def reject_overtime(payload: OvertimeRejectSchema, overtime_service=Depends(get_overtime_service)):
    return overtime_service.reject(payload)


@router.post("", response_model=ShiftMasterResponse)
def create_shift(
    payload: ShiftCreateSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.create_shift(payload)


# ─────────────────────────────────────────
# 2. Get occurrence counts by status (includes cancelled)
# ─────────────────────────────────────────
@router.get("/stats", response_model=ShiftStatsResponse)
def get_shift_stats(
    from_date: date = Query(..., description="Start of date range (YYYY-MM-DD)"),
    to_date: date = Query(..., description="Inclusive end date (YYYY-MM-DD); up to 366 days including the start date"),
    worker_id: UUID | None = Query(default=None),
    client_id: UUID | None = Query(default=None),
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.get_stats(from_date, to_date, worker_id, client_id)


# ─────────────────────────────────────────
# 2b. Care metrics — scheduled vs delivered, per service
# ─────────────────────────────────────────
@router.get("/care-metrics", response_model=CareMetricsResponse)
def get_care_metrics(
    from_date: date = Query(..., description="Start of date range (YYYY-MM-DD)"),
    to_date: date = Query(..., description="Inclusive end date (YYYY-MM-DD); up to 366 days including the start date"),
    worker_id: UUID | None = Query(default=None),
    client_id: UUID | None = Query(default=None),
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.get_care_metrics(from_date, to_date, worker_id, client_id)


# ─────────────────────────────────────────
# 3. Get expanded occurrences for a date range
# ─────────────────────────────────────────
@router.get("", response_model=list[ShiftOccurrenceResponse])
def get_shifts(
    from_date: date = Query(..., description="Start of date range (YYYY-MM-DD)"),
    to_date: date = Query(..., description="Inclusive end date (YYYY-MM-DD); up to 366 days including the start date"),
    worker_id: UUID | None = Query(default=None),
    client_id: UUID | None = Query(default=None),
    completion_statuses: str | None = Query(default=None, description="Comma-separated statuses to include, e.g. completed,no_show,cancelled"),
    calendar_window: bool = Query(default=False, description="Include visits overlapping the range by effective time, preserving original occurrence dates"),
    shift_service: ShiftService = Depends(get_shift_service),
):
    parsed_statuses = None
    if completion_statuses:
        try:
            parsed_statuses = [ShiftCompletionStatus(value.strip()) for value in completion_statuses.split(",")]
        except ValueError:
            choices = ", ".join(status.value for status in ShiftCompletionStatus)
            raise AppError(422, "INVALID_COMPLETION_STATUS", f"Choose completion statuses from {choices}.") from None
    return shift_service.get_shifts(from_date, to_date, worker_id, client_id, parsed_statuses, calendar_window=calendar_window)


# ─────────────────────────────────────────
# 4. Get a single master shift record
# ─────────────────────────────────────────
@router.get("/{shift_id}", response_model=ShiftMasterResponse)
def get_shift(
    shift_id: UUID,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.get_shift(shift_id)


# ─────────────────────────────────────────
# 5. Update master shift
# ─────────────────────────────────────────
@router.patch("/{shift_id}", response_model=ShiftMasterResponse)
def update_shift(
    shift_id: UUID,
    payload: ShiftUpdateSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.update_shift(shift_id, payload)


# ─────────────────────────────────────────
# 6. Cancel entire shift schedule
# ─────────────────────────────────────────
@router.post("/{shift_id}/cancel")
def cancel_shift(
    shift_id: UUID,
    payload: ShiftCancelSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.cancel_shift(shift_id, payload)


# ─────────────────────────────────────────
# 7. Create a modification for a specific occurrence
# ─────────────────────────────────────────
@router.post("/{shift_id}/modifications")
def create_modification(
    shift_id: UUID,
    payload: ShiftModificationCreateSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.create_modification(shift_id, payload)


# ─────────────────────────────────────────
# 8. Update an existing modification
# ─────────────────────────────────────────
@router.patch("/{shift_id}/modifications/{original_date}")
def update_modification(
    shift_id: UUID,
    original_date: date,
    payload: ShiftModificationUpdateSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.update_modification(shift_id, original_date, payload)


# ─────────────────────────────────────────
# 9. Cancel this occurrence and all following
# ─────────────────────────────────────────
@router.post("/{shift_id}/cancel-from")
def cancel_from_date(
    shift_id: UUID,
    payload: ShiftCancelFromSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.cancel_from_date(shift_id, payload)


# ─────────────────────────────────────────
# 10. Edit this occurrence and all following (splits the series)
# ─────────────────────────────────────────
@router.post("/{shift_id}/edit-from")
def edit_from_date(
    shift_id: UUID,
    payload: ShiftEditFromSchema,
    shift_service: ShiftService = Depends(get_shift_service),
):
    return shift_service.edit_from_date(shift_id, payload)




@router.post("/{shift_id}/occurrences/{day}/replacement")
def replace_dropped_visit(shift_id: UUID, day: date, payload: ShiftReplacementSchema,
                                shift_service: ShiftService = Depends(get_shift_service)):
    return shift_service.replace_dropped_visit(shift_id, day, payload)


@router.get("/{shift_id}/occurrences/{day}/replacement-availability", response_model=ReplacementAvailabilityResponse)
def replacement_availability(shift_id: UUID, day: date,
                             shift_service: ShiftService = Depends(get_shift_service)):
    return shift_service.replacement_availability(shift_id, day)
