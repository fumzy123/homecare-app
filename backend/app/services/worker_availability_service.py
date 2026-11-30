from datetime import time
from uuid import UUID
from sqlalchemy.orm import Session
from supabase_auth.types import User as SupabaseUser
from app.core.exceptions import AppError
from app.core.enums import WeekDay
from app.models.worker_availability import WorkerAvailabilityEntry
from app.repositories.worker_availability_repository import WorkerAvailabilityRepository
from app.repositories.employment_repository import EmploymentRepository
from app.services.org_service import OrgService
from app.schemas.worker_availability import AvailabilityPutSchema, AvailabilityEntryResponse


class WorkerAvailabilityService:
    """A worker's recurring weekly availability. Read/written as a whole set of
    interval entries, and queryable to find who can cover a given time block."""

    def __init__(self, db: Session, current_user: SupabaseUser):
        self.db = db
        self.current_user = current_user
        self.repo = WorkerAvailabilityRepository(db)
        self.employment_repo = EmploymentRepository(db)
        self.org_id = OrgService.get_user_org_id(current_user, db)

    def get_for_member(self, member_id: UUID) -> list[AvailabilityEntryResponse]:
        person_id = self._person_id(member_id)
        return [AvailabilityEntryResponse.model_validate(e) for e in self.repo.list_for_person(person_id)]

    def get_for_worker(self, worker_id: UUID) -> list[AvailabilityEntryResponse]:
        from app.core.enums import OrgMemberRole
        worker = self.employment_repo.get_active_by_id_and_org(worker_id, self.org_id)
        if worker.role != OrgMemberRole.home_support_worker:
            raise AppError(404, 'NOT_FOUND', 'Worker not found')
        return [AvailabilityEntryResponse.model_validate(e) for e in self.repo.list_for_person(worker.person_id)]

    def replace_for_member(self, member_id: UUID, payload: AvailabilityPutSchema) -> list[AvailabilityEntryResponse]:
        person_id = self._person_id(member_id)
        try:
            entries = [
                WorkerAvailabilityEntry(
                    person_id=person_id,
                    day_of_week=e.day_of_week,
                    start_time=e.start_time,
                    end_time=e.end_time,
                )
                for e in payload.entries
            ]
            self.repo.replace_for_person(person_id, entries)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return [AvailabilityEntryResponse.model_validate(e) for e in self.repo.list_for_person(person_id)]

    def available_member_ids(self, day: WeekDay, start: time, end: time) -> list[str]:
        return [str(i) for i in self.repo.available_employment_ids(self.org_id, day, start, end)]

    def find_candidates(self, start_time, end_time, worker_id=None, limit=10, offset=0):
        from types import SimpleNamespace
        from app.core.enums import OrgMemberRole, EmploymentStatus
        from app.domain.availability import availability_covers_care_need
        from app.domain.scheduling import SchedulingChecker
        from app.services.shift_service import ShiftService
        if (start_time.tzinfo or end_time.tzinfo or start_time.date() != end_time.date()
                or end_time <= start_time or not 1 <= limit <= 100 or offset < 0
                or (worker_id is not None and offset != 0)):
            raise AppError(422, 'VALIDATION_ERROR', 'Choose one same-day agency-local interval')
        if worker_id:
            worker = self.employment_repo.get_active_by_id_and_org(worker_id, self.org_id)
            if worker.role != OrgMemberRole.home_support_worker:
                raise AppError(404, 'NOT_FOUND', 'Worker not found')
            workers, total = [worker], 1
        else:
            workers, total = self.employment_repo.search(
                self.org_id, role=OrgMemberRole.home_support_worker,
                employment_status=EmploymentStatus.active, limit=limit, offset=offset,
            )
        checker = SchedulingChecker(self.db, self.org_id)
        scheduling = ShiftService(self.db, self.current_user)
        slot = SimpleNamespace(day_of_week=list(WeekDay)[start_time.weekday()],
                               start_time=start_time.time(), end_time=end_time.time())
        blocks = [(start_time.date(), start_time, end_time)]
        results = []
        for worker in workers:
            availability_ok = availability_covers_care_need(self.repo.list_for_person(worker.person_id), [slot]).covered
            conflicts = checker.find_conflicts(worker.id, blocks)  # Includes recorded leave.
            # Calendar-window reads also cover rescheduled and overnight conflicts.
            visits = scheduling.get_shifts(start_time.date(), end_time.date(), worker_id=worker.id,
                completion_statuses=['scheduled', 'in_progress', 'completed', 'no_show'], calendar_window=True)
            overlaps = any(v.start_time < end_time and v.end_time > start_time and not v.replacement_shift_id for v in visits)
            overtime, cap = checker.find_hours_violations(worker.id, blocks)
            active = worker.employment_status == EmploymentStatus.active
            reasons = []
            if not active:
                reasons.append('Worker is not active')
            if not availability_ok:
                reasons.append('Recorded availability does not cover this interval')
            if conflicts or overlaps:
                reasons.append('Conflicting visit or recorded leave')
            if overtime or cap:
                reasons.append('Proposed visit would exceed a weekly hours limit')
            results.append({'worker_id': worker.id, 'first_name': worker.person.first_name,
                'last_name': worker.person.last_name, 'eligible': not reasons, 'reasons': reasons})
        return {'candidates': results, 'total_workers': total, 'evaluated_count': len(results),
                'offset': offset, 'truncated': offset + len(results) < total,
                'basis': 'One proposed same-day visit. Checks active employment, recorded availability, leave, conflicts and hours. Does not assess clinical suitability, travel time or reserve coverage.'}

    def _person_id(self, member_id: UUID) -> UUID:
        employment = self.employment_repo.get_active_by_id_and_org(member_id, self.org_id)
        if not employment:
            raise AppError(status_code=404, code="NOT_FOUND", message="Member not found")
        return employment.person_id
