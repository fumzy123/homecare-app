from uuid import UUID
from datetime import date
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.core.security import require_admin
from app.schemas.progress_note import ProgressNoteUpsertSchema, ProgressNoteResponse, NoteEntryCreate
from app.services.progress_note_service import ProgressNoteService

router = APIRouter(prefix="/shifts", tags=["Progress Notes"])


def get_progress_note_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> ProgressNoteService:
    return ProgressNoteService(db, current_user)


@router.post("/{shift_id}/notes/entries", response_model=ProgressNoteResponse)
def append_progress_note(
    shift_id: UUID,
    payload: NoteEntryCreate,
    note_service: ProgressNoteService = Depends(get_progress_note_service),
):
    return note_service.append_entry(shift_id, payload)


# ─────────────────────────────────────────
# 1. Get progress note for an occurrence
# Returns None if none exists yet
# ─────────────────────────────────────────
@router.get("/{shift_id}/notes", response_model=ProgressNoteResponse | None)
def get_progress_note(
    shift_id: UUID,
    date: date = Query(..., description="Occurrence date (YYYY-MM-DD)"),
    note_service: ProgressNoteService = Depends(get_progress_note_service),
):
    return note_service.get_note(shift_id, date)


# ─────────────────────────────────────────
# 2. Upsert progress note entries
# Creates or fully replaces the entries array
# ─────────────────────────────────────────
@router.put("/{shift_id}/notes", response_model=ProgressNoteResponse)
def upsert_progress_note(
    shift_id: UUID,
    payload: ProgressNoteUpsertSchema,
    note_service: ProgressNoteService = Depends(get_progress_note_service),
):
    return note_service.upsert_note(shift_id, payload)
