from datetime import date
from sqlalchemy.orm import Session
from app.models.progress_note import ProgressNote
from app.models.shift import Shift
from app.models.employment import Employment
from app.models.client import Client
from app.core.exceptions import AppError
from app.core.enums import ShiftStatus


class ProgressNoteRepository:
    def __init__(self, db: Session):
        self.db = db

    def documented_occurrences(self, org_id, shift_ids):
        if not shift_ids:
            return set()
        # A JSON list's textual empty representation is portable to PostgreSQL/SQLite.
        from sqlalchemy import String, cast
        result = set()
        ids = list(set(shift_ids))
        for start in range(0, len(ids), 500):
            rows = self.db.query(ProgressNote.shift_id, ProgressNote.occurrence_date).join(
                Shift, Shift.id == ProgressNote.shift_id,
            ).filter(Shift.org_id == org_id, Shift.deleted_at.is_(None),
                     Shift.id.in_(ids[start:start + 500]),
                     ProgressNote.entries.is_not(None),
                     cast(ProgressNote.entries, String).notin_(['[]', 'null'])).all()
            result.update((row[0], row[1]) for row in rows)
        return result

    def list_for_worker(self, org_id, worker_id, from_date, to_date):
        return self.db.query(ProgressNote).join(Shift, ProgressNote.shift_id == Shift.id).filter(
            Shift.org_id == org_id, Shift.worker_id == worker_id,
            Shift.deleted_at.is_(None), Shift.status == ShiftStatus.active,
            ProgressNote.occurrence_date >= from_date, ProgressNote.occurrence_date <= to_date,
        ).all()

    def get_shift(self, shift_id, org_id) -> Shift:
        """Fetch a non-deleted shift by primary key scoped to an organisation.

        Raises AppError with 404 if no matching active record exists —
        never returns None.

        Args:
            shift_id: Primary key of the shift to fetch.
            org_id: Organisation the shift must belong to (tenant isolation).

        Returns:
            The matching Shift ORM instance.

        Raises:
            AppError: If no active shift matches shift_id and org_id.
        """
        shift = self.db.query(Shift).filter(
            Shift.id == shift_id,
            Shift.org_id == org_id,
            Shift.deleted_at == None,  # noqa: E711
        ).first()
        if not shift:
            raise AppError(status_code=404, code="NOT_FOUND", message="Shift not found")
        return shift

    def get_client(self, client_id, org_id) -> Client:
        """Fetch a non-deleted client by primary key scoped to an organisation.

        Raises AppError with 404 if no matching active record exists —
        never returns None.

        Args:
            client_id: Primary key of the client to fetch.
            org_id: Organisation the client must belong to (tenant isolation).

        Returns:
            The matching Client ORM instance.

        Raises:
            AppError: If no active client matches client_id and org_id.
        """
        client = self.db.query(Client).filter(
            Client.id == client_id,
            Client.org_id == org_id,
            Client.deleted_at == None,  # noqa: E711
        ).first()
        if not client:
            raise AppError(404, "CLIENT_NOT_FOUND", "Client not found")
        return client

    def get_by_shift_and_date(self, shift_id, occurrence_date: date) -> ProgressNote | None:
        """Fetch a progress note for a specific shift occurrence date.

        Returns None if no note has been created for this occurrence yet —
        does not raise.

        Args:
            shift_id: Primary key of the shift the note belongs to.
            occurrence_date: The specific occurrence date of the shift.

        Returns:
            The matching ProgressNote ORM instance, or None if not found.
        """
        return self.db.query(ProgressNote).filter(
            ProgressNote.shift_id == shift_id,
            ProgressNote.occurrence_date == occurrence_date,
        ).first()

    def get_client_notes_joined(
        self,
        client_id,
        org_id,
        from_date=None,
        to_date=None,
    ) -> list[tuple[ProgressNote, Employment]]:
        query = (
            self.db.query(ProgressNote, Employment)
            .join(Shift, ProgressNote.shift_id == Shift.id)
            .join(Employment, Shift.worker_id == Employment.id)
            .filter(
                Shift.client_id == client_id,
                Shift.org_id == org_id,
            )
        )
        if from_date:
            query = query.filter(ProgressNote.occurrence_date >= from_date)
        if to_date:
            query = query.filter(ProgressNote.occurrence_date <= to_date)
        return query.order_by(ProgressNote.occurrence_date.desc()).all()

    def add(self, note: ProgressNote) -> None:
        """Stage a new ProgressNote for insertion.

        Does not commit — the caller is responsible for calling db.commit().

        Args:
            note: The ProgressNote ORM instance to stage.
        """
        self.db.add(note)
