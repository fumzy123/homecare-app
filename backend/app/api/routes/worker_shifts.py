from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_worker_shift_service
from app.schemas.shift import ShiftOccurrenceResponse, WorkerShiftDetailResponse
from app.services.shift_service import ShiftService


router = APIRouter(prefix="/me/shifts", tags=["Worker — Shifts"])


@router.get("", response_model=list[ShiftOccurrenceResponse])
def get_my_shifts(
    from_date: date = Query(..., description="Start of date range (YYYY-MM-DD)"),
    to_date: date = Query(..., description="End of date range (YYYY-MM-DD)"),
    shift_service: ShiftService = Depends(get_worker_shift_service),
):
    return shift_service.get_current_worker_shifts(from_date, to_date)


@router.get("/{shift_id}", response_model=WorkerShiftDetailResponse)
def get_my_shift_occurrence(
    shift_id: UUID,
    occurrence_date: date = Query(..., description="Occurrence date (YYYY-MM-DD)"),
    shift_service: ShiftService = Depends(get_worker_shift_service),
):
    return shift_service.get_current_worker_shift_occurrence(
        shift_id,
        occurrence_date,
    )
