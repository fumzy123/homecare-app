from datetime import date, datetime, timedelta, timezone, time
import uuid
from sqlalchemy.orm import Session
from supabase_auth.types import User as SupabaseUser
from app.services.billing_evidence_service import BillingEvidenceService
from app.services.billing_cutoff_service import BillingCutoffService
from app.models.shift import Shift
from app.models.shift_modification import ShiftModification
from app.core.enums import ShiftCompletionStatus, ShiftStatus, OVERTIME_APPROVERS
from app.core.exceptions import AppError
from app.schemas.shift import (
    ClientSummary,
    ReplacementOrigin,
    ShiftCancelFromSchema,
    ShiftCancelSchema,
    ShiftEditFromSchema,
    ShiftCreateSchema,
    ShiftModificationCreateSchema,
    ShiftModificationUpdateSchema,
    ShiftOccurrenceResponse,
    ShiftUpdateSchema,
    WorkerSummary,
    WorkerShiftDetailResponse,
)
from app.repositories.shift_repository import ShiftRepository, ShiftModificationRepository
from app.repositories.leave_repository import LeaveRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.employment_repository import EmploymentRepository
from app.repositories.client_repository import ClientRepository
from app.repositories.weekly_care_need_repository import WeeklyCareNeedRepository
from app.services.worker_notification_service import WorkerNotificationService
from app.domain.push import schedule_snapshot, modification_snapshot
from app.domain.scheduling import (
    DEFAULT_RECURRENCE_HORIZON_DAYS,
    SchedulingChecker,
    build_rrule_string,
    calendar_occurrence_dates,
    expand_occurrences,
    expand_rule_to_time_blocks,
    hours_by_week,
    iso_week_range,
    resolve_effective_occurrence,
    shift_has_occurrence_on,
)


def _validate_schedule_window(from_date: date, to_date: date, *, max_days: int):
    if to_date < from_date:
        raise AppError(400, "INVALID_DATE_RANGE", "to_date must be on or after from_date")
    if (to_date - from_date).days >= max_days:
        raise AppError(400, "SHIFT_DATE_RANGE_TOO_LARGE", f"Shift date range cannot exceed {max_days} days")


# The agency attendance report requests a complete calendar year, including leap years.
ADMIN_SCHEDULE_MAX_DAYS = 366


class ShiftService:

    def __init__(self, db: Session, current_user: SupabaseUser):
        self.db = db
        self.current_user = current_user
        self.shift_repo = ShiftRepository(db)
        self.leave_repo = LeaveRepository(db)
        self.modification_repo = ShiftModificationRepository(db)
        self.employment_repo = EmploymentRepository(db)
        self.client_repo = ClientRepository(db)
        self.care_need_repo = WeeklyCareNeedRepository(db)
        org_repo = OrganizationRepository(db)
        current_employment = org_repo.get_active_employment_for_user(current_user.id)
        if not current_employment:
            raise AppError(status_code=404, code="NOT_FOUND", message="Member record not found")
        self.org_id = current_employment.org_id
        self.current_employment_id = current_employment.id
        self.current_member_role = current_employment.role
        self.current_employment = current_employment
        self.checker = SchedulingChecker(self.db, self.org_id)
        self.evidence_service = BillingEvidenceService(db, self.org_id)
        self.cutoff_service = BillingCutoffService(db)

    # ─────────────────────────────────────────
    # Internal helpers
    # ─────────────────────────────────────────

    def _worker_notifications(self):
        return WorkerNotificationService(self.db, self.org_id, self.current_employment_id)

    def _get_active_shift(self, shift_id: uuid.UUID) -> Shift:
        return self.shift_repo.get_active_shift(shift_id, self.org_id)

    def _check_coverage_bounds(self, shift, start, end_date, recurring, client_id=None, worker_id=None):
        if getattr(shift, 'assignment_id', None):
            assignment = shift.assignment
            if worker_id and str(worker_id) != str(assignment.employment_id):
                raise AppError(409, 'MANAGE_ASSIGNMENT_REQUIRED', 'End the recurring assignment and approve a replacement in Care requests to change its worker')
            if start.date() < assignment.starts_on:
                raise AppError(409, 'ASSIGNMENT_NOT_STARTED', 'Visits cannot start before this assignment')
            stop = assignment.ends_before
            if stop and (start.date() >= stop or (recurring and (end_date is None or end_date >= stop))):
                raise AppError(409, 'ASSIGNMENT_ENDED', 'This assignment ends before that visit; approve new coverage in Care requests')
            if recurring and end_date and (shift.recurrence_end_date is None or end_date < shift.recurrence_end_date):
                raise AppError(409, 'MANAGE_ASSIGNMENT_REQUIRED', 'Use Manage assignment on the worker profile or client Weekly care request to end recurring care slots')
        need_id = getattr(shift, 'weekly_care_need_id', None)
        if not need_id:
            return
        need = self.care_need_repo.get(need_id, self.org_id)
        if not need:
            raise AppError(409, 'CARE_NEED_NOT_FOUND', 'The source Weekly care request could not be found')
        if client_id and str(client_id) != str(need.client_id):
            raise AppError(409, 'CARE_NEED_CLIENT_MISMATCH', 'Create a separate shift for a different client')
        if need.scheduled_from and start.date() < need.scheduled_from:
            raise AppError(409, 'CARE_NEED_NOT_STARTED', 'This shift cannot start before its approved Weekly care request')
        if need.ends_on and (start.date() > need.ends_on or (recurring and (end_date is None or end_date > need.ends_on))):
            raise AppError(409, 'CARE_NEED_ENDED', 'This Weekly care request has ended; schedule against the replacement version')

    def _validate_shift_participants(self, client_id, worker_id):
        """Resolve shift participants within the authenticated organization.

        Both lookups deliberately return not-found for foreign-tenant IDs so a
        caller cannot use this endpoint to discover another agency's records.
        """
        client = self.client_repo.get_active_client(client_id, self.org_id)
        self.employment_repo.get_active_by_id_and_org(worker_id, self.org_id)
        return client

    @staticmethod
    def _build_rrule_string(recurrence) -> str:
        """Convert RecurrenceSchema into an RRULE pattern string."""
        return build_rrule_string(recurrence.frequency, recurrence.days_of_week)

    def _can_approve_overtime(self) -> bool:
        return self.current_member_role in OVERTIME_APPROVERS

    def _raise_overtime_violation(self, violations: list[dict]) -> None:
        """Approvers see WORKER_WOULD_ENTER_OVERTIME (409) and can re-submit with override.
        Non-approvers see OVERTIME_APPROVAL_REQUIRED (403) and must request manager approval."""
        first = violations[0]
        if self._can_approve_overtime():
            raise AppError(
                status_code=409,
                code="WORKER_WOULD_ENTER_OVERTIME",
                message=f"{first['worker_name']} would be scheduled for {first['total_hours']}h "
                        f"the week of {first['week_start']} — over the 40h overtime threshold.",
                details=violations,
            )
        raise AppError(
            status_code=403,
            code="OVERTIME_APPROVAL_REQUIRED",
            message=f"{first['worker_name']} would require overtime approval for the week of {first['week_start']}.",
            details=violations,
        )

    def _enforce_scheduling_rules(
        self,
        *,
        worker_id,
        proposed_time_blocks: list[tuple[date, datetime, datetime]],
        exclude_shift_id=None,
        override_hours_check: bool = False,
    ) -> None:
        """Apply the shared conflict, overtime, and weekly-cap policy.

        SchedulingChecker owns the calculations. This service helper owns how
        violations are exposed to callers and who may approve overtime.
        """
        conflicts = self.checker.find_conflicts(
            worker_id=worker_id,
            proposed_time_blocks=proposed_time_blocks,
            exclude_shift_id=exclude_shift_id,
        )
        if conflicts:
            first = conflicts[0]
            raise AppError(
                status_code=409,
                code="WORKER_ALREADY_SCHEDULED_AT_THIS_TIME_BLOCK",
                message=f"Worker already scheduled on {first['date']} ({first['start']}–{first['end']}) for {first['client_name']}.",
                details=conflicts,
            )

        if override_hours_check:
            if not self._can_approve_overtime():
                raise AppError(
                    status_code=403,
                    code="OVERTIME_APPROVAL_REQUIRED",
                    message="Only managers and owners can approve overtime.",
                )
            return

        overtime_violations, cap_violations = self.checker.find_hours_violations(
            worker_id=worker_id,
            proposed_time_blocks=proposed_time_blocks,
            exclude_shift_id=exclude_shift_id,
        )
        if overtime_violations:
            self._raise_overtime_violation(overtime_violations)
        if cap_violations:
            first = cap_violations[0]
            raise AppError(
                status_code=409,
                code="WORKER_WOULD_EXCEED_WEEKLY_CAP",
                message=f"{first['worker_name']} would be scheduled for {first['total_hours']}h the week of {first['week_start']} — over their {first['max_hours']}h/week cap.",
                details=cap_violations,
            )

    @staticmethod
    def _build_occurrence_response(shift: Shift, occurrence_date: date, mod: ShiftModification | None, origin: ShiftModification | None = None) -> ShiftOccurrenceResponse:
        """Merge master shift data with an optional modification for one occurrence."""
        effective = resolve_effective_occurrence(shift, occurrence_date, mod)

        recurrence_frequency    = None
        recurrence_days_of_week = None
        if shift.is_recurring and shift.recurrence_rule:
            rule_upper = shift.recurrence_rule.upper()
            if "FREQ=DAILY" in rule_upper:
                recurrence_frequency = "daily"
            elif "FREQ=WEEKLY" in rule_upper:
                recurrence_frequency = "weekly"
                for part in rule_upper.split(";"):
                    if part.startswith("BYDAY="):
                        recurrence_days_of_week = part[len("BYDAY="):].split(",")

        worker = shift.worker
        return ShiftOccurrenceResponse(
            shift_id=shift.id,
            modification_id=mod.id if mod else None,
            absence_kind=('recorded_leave' if effective.completion_status in (ShiftCompletionStatus.dropped, ShiftCompletionStatus.cancelled) and getattr(mod, 'dropped_reason', None) and mod.dropped_reason.startswith('Worker on leave')
                          else 'unspecified_drop' if effective.completion_status == ShiftCompletionStatus.dropped or getattr(mod, 'replacement_shift_id', None)
                          else None),
            replacement_for=ReplacementOrigin(
                shift_id=origin.shift_id, occurrence_date=origin.original_date,
                worker=WorkerSummary(id=origin.shift.worker.id, first_name=origin.shift.worker.person.first_name,
                                     last_name=origin.shift.worker.person.last_name, email=origin.shift.worker.person.email),
                reason='On leave' if (origin.dropped_reason or '').startswith('Worker on leave') else 'Dropped visit',
            ) if origin else None,
            dropped_reason=getattr(mod, "dropped_reason", None),
            replacement_shift_id=getattr(mod, "replacement_shift_id", None),
            date=occurrence_date,
            start_time=effective.start_time,
            end_time=effective.end_time,
            completion_status=effective.completion_status,
            is_modification=mod is not None,
            has_visit_changes=effective.has_visit_changes,
            is_recurring=shift.is_recurring,
            worker=WorkerSummary(
                id=worker.id,
                first_name=worker.person.first_name,
                last_name=worker.person.last_name,
                email=worker.person.email,
            ),
            client=ClientSummary.model_validate(shift.client),
            location=effective.location,
            notes=effective.instructions,
            recurrence_end_date=shift.recurrence_end_date,
            recurrence_frequency=recurrence_frequency,
            recurrence_days_of_week=recurrence_days_of_week,
        )

    # ─────────────────────────────────────────
    # 1. Create a single or recurring shift
    # ─────────────────────────────────────────
    def create_shift(self, payload: ShiftCreateSchema, *, commit=True):
        try:
            self.cutoff_service.seal_due(self.org_id)
            client = self._validate_shift_participants(
                payload.client_id,
                payload.worker_id,
            )
            is_recurring = payload.recurrence is not None
            recurrence_rule = None
            recurrence_end_date = None

            if is_recurring:
                recurrence_rule = self._build_rrule_string(payload.recurrence)
                recurrence_end_date = payload.recurrence.recurrence_end_date

            if not is_recurring:
                proposed_time_blocks = [(payload.start_time.date(), payload.start_time, payload.end_time)]
            else:
                cap_date = recurrence_end_date or (payload.start_time.date() + timedelta(days=DEFAULT_RECURRENCE_HORIZON_DAYS))
                duration = payload.end_time - payload.start_time
                proposed_time_blocks = expand_rule_to_time_blocks(recurrence_rule, payload.start_time, duration, cap_date)

            self._enforce_scheduling_rules(
                worker_id=payload.worker_id,
                proposed_time_blocks=proposed_time_blocks,
                override_hours_check=payload.override_hours_check,
            )

            if payload.location:
                location = payload.location
            else:
                location = f"{client.street}, {client.city}, {client.province} {client.postal_code}"

            shift = Shift(
                org_id=self.org_id,
                worker_id=payload.worker_id,
                client_id=payload.client_id,
                created_by=self.current_employment_id,
                start_time=payload.start_time,
                end_time=payload.end_time,
                is_recurring=is_recurring,
                recurrence_rule=recurrence_rule,
                recurrence_end_date=recurrence_end_date,
                location=location,
                notes=payload.notes,
                overtime_approved=payload.override_hours_check or False,
            )
            self.shift_repo.add(shift)
            self.db.flush()
            self._worker_notifications().schedule('shift_assigned', shift.worker_id, shift.id, shift.start_time.date())
            if commit:
                from app.repositories.activity_repository import ActivityRepository
                ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift.id}:{payload.start_time.date()}', 'schedule',
                    'Scheduled care', f'{client.first_name} {client.last_name}',
                    {'kind': 'visit', 'record_id': str(shift.id), 'occurrence_date': payload.start_time.date().isoformat()})
                self.db.commit()
                self.db.refresh(shift)
            return shift

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 2a. Get occurrence counts by status (includes cancelled)
    # ─────────────────────────────────────────
    def get_stats(
        self,
        from_date: date,
        to_date: date,
        worker_id: uuid.UUID | None = None,
        client_id: uuid.UUID | None = None,
    ) -> dict:
        _validate_schedule_window(from_date, to_date, max_days=ADMIN_SCHEDULE_MAX_DAYS)
        try:
            shifts = self.shift_repo.get_shifts_in_range(self.org_id, to_date, worker_id, client_id)

            counts: dict[str, int] = {"scheduled": 0, "in_progress": 0, "completed": 0, "cancelled": 0}

            for shift in shifts:
                mod_map = {m.original_date: m for m in shift.modifications}
                occurrences = expand_occurrences(shift, from_date, to_date)

                for occ_date in occurrences:
                    mod = mod_map.get(occ_date)
                    status = mod.completion_status.value if mod else "scheduled"
                    counts[status] = counts.get(status, 0) + 1

            counts["total"] = sum(counts.values())
            return counts

        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 2b. Worker stats — hours and overtime
    # ─────────────────────────────────────────
    def _calculate_hours_in_range(self, worker_id: uuid.UUID, from_date: date, to_date: date) -> float:
        """Total scheduled hours for a worker between from_date and to_date (inclusive)."""
        shifts = self.shift_repo.get_shifts_in_range(self.org_id, to_date, worker_id=worker_id)
        hours = sum(hours_by_week(shifts, from_date, to_date).values())
        return round(hours, 2)

    def _calculate_overtime_in_range(self, worker_id: uuid.UUID, from_date: date, to_date: date, weekly_cap: int) -> float:
        """Sum of hours exceeding weekly_cap for each ISO week that overlaps from_date..to_date."""
        shifts = self.shift_repo.get_shifts_in_range(self.org_id, to_date, worker_id=worker_id)
        week_hours = hours_by_week(shifts, from_date, to_date)
        overtime = sum(max(0.0, h - weekly_cap) for h in week_hours.values())
        return round(overtime, 2)

    def get_worker_stats(self, worker_id: uuid.UUID) -> dict:
        today = date.today()
        week_sun, week_sat = iso_week_range(today)
        month_start = today.replace(day=1)
        year_start = today.replace(month=1, day=1)

        worker = self.employment_repo.get_active_by_id_and_org(worker_id, self.org_id)
        cap = worker.max_hours_per_week if worker else None

        hours_this_week = self._calculate_hours_in_range(worker_id, week_sun, week_sat)
        hours_mtd = self._calculate_hours_in_range(worker_id, month_start, today)
        hours_ytd = self._calculate_hours_in_range(worker_id, year_start, today)

        overtime_mtd = self._calculate_overtime_in_range(worker_id, month_start, today, cap) if cap else 0.0
        overtime_ytd = self._calculate_overtime_in_range(worker_id, year_start, today, cap) if cap else 0.0

        return {
            "hours_this_week":    hours_this_week,
            "weekly_hour_cap":    cap,
            "hours_mtd":          hours_mtd,
            "hours_ytd":          hours_ytd,
            "overtime_mtd":       overtime_mtd,
            "overtime_ytd":       overtime_ytd,
            "punctuality_streak": None,
            "care_log_streak":    None,
        }

    # ─────────────────────────────────────────
    # 2c. Care metrics — scheduled vs delivered
    # ─────────────────────────────────────────
    def get_care_metrics(
        self,
        from_date: date,
        to_date: date,
        worker_id: uuid.UUID | None = None,
        client_id: uuid.UUID | None = None,
    ) -> dict:
        """Period totals of scheduled care (every non-cancelled occurrence) vs
        delivered care (completed occurrences). Delivered
        is provisional — derived from completed shifts until EVV lands."""
        try:
            occurrences = self.get_shifts(from_date, to_date, worker_id, client_id)

            def hours(o) -> float:
                return (o.end_time - o.start_time).total_seconds() / 3600.0

            sched_shifts = sched_hours = deliv_shifts = deliv_hours = 0.0
            for o in occurrences:
                h = hours(o)
                sched_shifts += 1
                sched_hours += h
                if o.completion_status == ShiftCompletionStatus.completed:
                    deliv_shifts += 1
                    deliv_hours += h

            return {
                "scheduled_shifts": int(sched_shifts),
                "scheduled_hours": round(sched_hours, 2),
                "delivered_shifts": int(deliv_shifts),
                "delivered_hours": round(deliv_hours, 2),
            }

        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 2. Get expanded occurrences for a date range
    # ─────────────────────────────────────────
    def get_shifts(
        self,
        from_date: date,
        to_date: date,
        worker_id: uuid.UUID | None = None,
        client_id: uuid.UUID | None = None,
        completion_statuses: list[str] | None = None,
        calendar_window: bool = False,
    ) -> list[ShiftOccurrenceResponse]:
        """Synchronous query and projection, also used by the assistant's worker thread."""
        _validate_schedule_window(from_date, to_date, max_days=ADMIN_SCHEDULE_MAX_DAYS)
        try:
            shifts = self.shift_repo.get_shifts_in_range(
                self.org_id, to_date, worker_id, client_id,
                **({'include_rescheduled': True} if calendar_window else {}),
            )

            origins = self.shift_repo.replacement_origins(self.org_id, [s.id for s in shifts])
            results = []
            for shift in shifts:
                mod_map = {m.original_date: m for m in shift.modifications}
                occurrences = (calendar_occurrence_dates(shift, from_date, to_date) if calendar_window
                               else expand_occurrences(shift, from_date, to_date))

                for occurrence_date in occurrences:
                    mod = mod_map.get(occurrence_date)
                    effective_status = mod.completion_status if mod else ShiftCompletionStatus.scheduled

                    if completion_statuses is not None:
                        if effective_status.value not in completion_statuses:
                            continue
                    else:
                        if effective_status == ShiftCompletionStatus.cancelled:
                            continue

                    results.append(
                        self._build_occurrence_response(shift, occurrence_date, mod, origins.get(shift.id))
                    )

            results.sort(key=lambda o: o.start_time)
            return results

        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    def get_current_worker_shifts(
        self,
        from_date: date,
        to_date: date,
    ) -> list[ShiftOccurrenceResponse]:
        """Return occurrences for the signed-in worker only."""
        _validate_schedule_window(from_date, to_date, max_days=31)
        return self.get_shifts(
            from_date,
            to_date,
            worker_id=self.current_employment_id,
        )

    def get_current_worker_shift_occurrence(
        self,
        shift_id: uuid.UUID,
        occurrence_date: date,
    ) -> WorkerShiftDetailResponse:
        """Return one effective occurrence assigned to the signed-in worker."""
        shift = self.shift_repo.get_active_shift_for_worker(
            shift_id,
            self.org_id,
            self.current_employment_id,
        )
        if not shift_has_occurrence_on(shift, occurrence_date):
            raise AppError(
                status_code=404,
                code="NOT_FOUND",
                message="Shift occurrence not found",
            )

        modification = next(
            (m for m in shift.modifications if m.original_date == occurrence_date),
            None,
        )
        effective = resolve_effective_occurrence(shift, occurrence_date, modification)
        return WorkerShiftDetailResponse(
            shift_id=effective.shift_id,
            occurrence_date=effective.occurrence_date,
            modification_id=effective.modification_id,
            start_time=effective.start_time,
            end_time=effective.end_time,
            completion_status=effective.completion_status,
            client=ClientSummary.model_validate(shift.client),
            location=effective.location,
            instructions=effective.instructions,
            is_modified=effective.is_modified,
        )

    # ─────────────────────────────────────────
    # 3. Get master shift record
    # ─────────────────────────────────────────
    def get_shift(self, shift_id: uuid.UUID):
        try:
            return self._get_active_shift(shift_id)
        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 4. Update master shift (affects all future occurrences)
    # ─────────────────────────────────────────
    def update_shift(self, shift_id: uuid.UUID, payload: ShiftUpdateSchema, *, commit=True):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            shift = self._get_active_shift(shift_id)
            self.evidence_service.preserve(shift)

            before = schedule_snapshot(shift)
            updates = payload.model_dump(exclude_unset=True, exclude={"override_hours_check"})

            new_worker_id = payload.worker_id or shift.worker_id
            if payload.worker_id is not None or payload.client_id is not None:
                self._validate_shift_participants(
                    payload.client_id or shift.client_id,
                    new_worker_id,
                )
            new_start_time = payload.start_time or shift.start_time
            new_end_time = payload.end_time or shift.end_time
            if new_end_time <= new_start_time:
                raise AppError(
                    status_code=400,
                    code="INVALID_SHIFT_TIME_RANGE",
                    message="end_time must be after start_time",
                )

            new_rule = shift.recurrence_rule
            if payload.recurrence and shift.is_recurring:
                new_rule = self._build_rrule_string(payload.recurrence)

            if "recurrence_end_date" in payload.model_fields_set:
                new_end_date = payload.recurrence_end_date
            elif payload.recurrence and payload.recurrence.recurrence_end_date is not None:
                new_end_date = payload.recurrence.recurrence_end_date
            else:
                new_end_date = shift.recurrence_end_date

            if shift.is_recurring:
                cap_date = new_end_date or (
                    new_start_time.date() + timedelta(days=DEFAULT_RECURRENCE_HORIZON_DAYS)
                )
                proposed_time_blocks = expand_rule_to_time_blocks(
                    new_rule,
                    new_start_time,
                    new_end_time - new_start_time,
                    cap_date,
                )
            else:
                proposed_time_blocks = [
                    (new_start_time.date(), new_start_time, new_end_time)
                ]

            self._check_coverage_bounds(shift, new_start_time, new_end_date, shift.is_recurring, payload.client_id, payload.worker_id)
            schedule_changed = (
                new_worker_id != shift.worker_id
                or new_start_time != shift.start_time
                or new_end_time != shift.end_time
                or new_rule != shift.recurrence_rule
                or new_end_date != shift.recurrence_end_date
            )
            if schedule_changed:
                self._enforce_scheduling_rules(
                    worker_id=new_worker_id,
                    proposed_time_blocks=proposed_time_blocks,
                    exclude_shift_id=shift_id,
                    override_hours_check=payload.override_hours_check,
                )

            if "recurrence" in updates:
                recurrence = updates.pop("recurrence")
                if recurrence and shift.is_recurring:
                    new_rule = self._build_rrule_string(payload.recurrence)
                    shift.recurrence_rule = new_rule
                    if payload.recurrence.recurrence_end_date:
                        shift.recurrence_end_date = payload.recurrence.recurrence_end_date
                    self.shift_repo.delete_modifications_from_date(shift_id, date.today())

            for field, value in updates.items():
                setattr(shift, field, value)

            if schedule_changed and payload.override_hours_check:
                shift.overtime_approved = True
            self._worker_notifications().changed(before, shift, shift.start_time.date())

            from app.repositories.activity_repository import ActivityRepository
            activity_day = getattr(payload, 'occurrence_date', None) or getattr(payload, 'original_date', None) or shift.start_time.date()
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Updated visit schedule', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            if commit:
                self.db.commit()
            self.db.flush()
            self.db.refresh(shift)
            return shift

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 5. Cancel entire shift schedule (soft delete)
    # ─────────────────────────────────────────
    def cancel_shift(self, shift_id: uuid.UUID, payload: ShiftCancelSchema):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            shift = self._get_active_shift(shift_id)
            if getattr(shift, 'assignment_id', None):
                raise AppError(409, 'MANAGE_ASSIGNMENT_REQUIRED', 'Use Manage assignment on the worker profile or client Weekly care request to end recurring care slots and preserve their history')
            self.evidence_service.preserve(shift)

            self._worker_notifications().schedule('shift_cancelled', shift.worker_id, shift.id)
            shift.status = ShiftStatus.cancelled
            shift.deleted_at = datetime.now(timezone.utc)
            shift.cancellation_reason = payload.cancellation_reason
            from app.repositories.activity_repository import ActivityRepository
            activity_day = getattr(payload, 'occurrence_date', None) or getattr(payload, 'original_date', None) or shift.start_time.date()
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Cancelled visit series', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            self.db.commit()

            return {"message": "Shift cancelled successfully"}

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 6. Create a modification for a specific occurrence
    # ─────────────────────────────────────────
    def create_modification(self, shift_id: uuid.UUID, payload: ShiftModificationCreateSchema, *, commit=True):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            master = self._get_active_shift(shift_id)
            evidence = self.evidence_service.preserve(master)

            if payload.new_start_time or payload.new_end_time:
                duration = master.end_time - master.start_time
                new_start = payload.new_start_time or datetime.combine(
                    payload.original_date, master.start_time.timetz()
                )
                new_end = payload.new_end_time or (new_start + duration)
                self._check_coverage_bounds(master, new_start, new_start.date(), False)
                self._enforce_scheduling_rules(
                    worker_id=master.worker_id,
                    proposed_time_blocks=[(payload.original_date, new_start, new_end)],
                    exclude_shift_id=shift_id,
                    override_hours_check=payload.override_hours_check,
                )

            existing = self.modification_repo.get_by_shift_and_date(shift_id, payload.original_date)
            self._guard_leave_occurrence(master, existing, payload)
            before = modification_snapshot(existing)

            if existing:
                updates = payload.model_dump(exclude_unset=True, exclude={"original_date", "override_hours_check"})
                for field, value in updates.items():
                    setattr(existing, field, value)
                if payload.completion_status == ShiftCompletionStatus.cancelled and not existing.cancelled_at:
                    existing.cancelled_at = datetime.now(timezone.utc)
            else:
                dump = payload.model_dump(exclude={"override_hours_check"})
                existing = ShiftModification(
                    shift_id=shift_id,
                    **dump,
                )
                if payload.completion_status == ShiftCompletionStatus.cancelled:
                    existing.cancelled_at = datetime.now(timezone.utc)
                self.modification_repo.add(existing)

            self.db.flush()
            self.evidence_service.correct(master, existing, evidence, payload.model_fields_set)
            if before != modification_snapshot(existing):
                kind = 'shift_cancelled' if existing.completion_status == ShiftCompletionStatus.cancelled else 'shift_updated'
                self._worker_notifications().schedule(kind, master.worker_id, master.id, payload.original_date)
            from app.repositories.activity_repository import ActivityRepository
            activity_day = payload.original_date
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Updated visit', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            if commit:
                self.db.commit()
            self.db.flush()
            self.db.refresh(existing)
            return existing

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 7. Update an existing modification
    # ─────────────────────────────────────────
    def update_modification(
        self,
        shift_id: uuid.UUID,
        original_date: date,
        payload: ShiftModificationUpdateSchema,
    ):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            master = self._get_active_shift(shift_id)
            evidence = self.evidence_service.preserve(master)
            mod = self.modification_repo.get_modification_by_shift_and_date_required(shift_id, original_date)
            self._guard_leave_occurrence(master, mod, payload)
            before = modification_snapshot(mod)

            if payload.new_start_time or payload.new_end_time:
                duration = master.end_time - master.start_time
                new_start = payload.new_start_time or mod.new_start_time or datetime.combine(
                    original_date, master.start_time.timetz()
                )
                new_end = payload.new_end_time or mod.new_end_time or (new_start + duration)
                self._check_coverage_bounds(master, new_start, new_start.date(), False)
                self._enforce_scheduling_rules(
                    worker_id=master.worker_id,
                    proposed_time_blocks=[(original_date, new_start, new_end)],
                    exclude_shift_id=shift_id,
                    override_hours_check=payload.override_hours_check,
                )

            updates = payload.model_dump(exclude_unset=True, exclude={"override_hours_check"})
            for field, value in updates.items():
                setattr(mod, field, value)

            self.db.flush()
            self.evidence_service.correct(master, mod, evidence, payload.model_fields_set)
            if before != modification_snapshot(mod):
                kind = 'shift_cancelled' if mod.completion_status == ShiftCompletionStatus.cancelled else 'shift_updated'
                self._worker_notifications().schedule(kind, master.worker_id, master.id, original_date)
            from app.repositories.activity_repository import ActivityRepository
            activity_day = original_date
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Updated visit', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            self.db.commit()
            self.db.refresh(mod)
            return mod

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 8. Cancel this occurrence and all following
    # Truncates recurrence_end_date; cancels all if first occurrence
    # ─────────────────────────────────────────
    def cancel_from_date(self, shift_id: uuid.UUID, payload: ShiftCancelFromSchema):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            shift = self._get_active_shift(shift_id)
            if getattr(shift, 'assignment_id', None):
                raise AppError(409, 'MANAGE_ASSIGNMENT_REQUIRED', 'Use Manage assignment on the worker profile or client Weekly care request to end recurring care slots and request replacement coverage')
            self.evidence_service.preserve(shift)
            occurrence_date = payload.occurrence_date
            self._worker_notifications().schedule('shift_cancelled', shift.worker_id, shift.id, occurrence_date)

            if occurrence_date <= shift.start_time.date():
                shift.status = ShiftStatus.cancelled
                shift.deleted_at = datetime.now(timezone.utc)
                shift.cancellation_reason = payload.cancellation_reason
            else:
                shift.recurrence_end_date = occurrence_date - timedelta(days=1)
                shift.cancellation_reason = payload.cancellation_reason
                self.shift_repo.delete_modifications_from_date(shift_id, occurrence_date)

            from app.repositories.activity_repository import ActivityRepository
            activity_day = getattr(payload, 'occurrence_date', None) or getattr(payload, 'original_date', None) or shift.start_time.date()
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Ended visit schedule', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            self.db.commit()
            return {"message": "Occurrences cancelled successfully"}

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 9. Edit this occurrence and all following (splits the series)
    # ─────────────────────────────────────────
    def edit_from_date(self, shift_id: uuid.UUID, payload: ShiftEditFromSchema, *, commit=True):
        try:
            self.cutoff_service.seal_due(self.org_id)
            self.shift_repo.lock_shift(shift_id, self.org_id)
            shift = self._get_active_shift(shift_id)
            self.evidence_service.preserve(shift)
            occurrence_date = payload.occurrence_date
            before = schedule_snapshot(shift)

            if payload.worker_id is not None or payload.client_id is not None:
                self._validate_shift_participants(
                    payload.client_id or shift.client_id,
                    payload.worker_id or shift.worker_id,
                )

            if occurrence_date <= shift.start_time.date():
                new_worker_id = payload.worker_id or shift.worker_id
                new_start_time = payload.new_start_time or shift.start_time
                new_end_time = payload.new_end_time or shift.end_time
                new_end_date = payload.recurrence_end_date or shift.recurrence_end_date

                cap_date = new_end_date or (new_start_time.date() + timedelta(days=DEFAULT_RECURRENCE_HORIZON_DAYS))
                if shift.is_recurring:
                    new_rule = self._build_rrule_string(payload.recurrence) if payload.recurrence else shift.recurrence_rule
                    duration = new_end_time - new_start_time
                    proposed_time_blocks = expand_rule_to_time_blocks(new_rule, new_start_time, duration, cap_date)
                else:
                    proposed_time_blocks = [(new_start_time.date(), new_start_time, new_end_time)]

                self._check_coverage_bounds(shift, new_start_time, new_end_date, shift.is_recurring, payload.client_id, payload.worker_id)
                self._enforce_scheduling_rules(
                    worker_id=new_worker_id,
                    proposed_time_blocks=proposed_time_blocks,
                    exclude_shift_id=shift_id,
                    override_hours_check=payload.override_hours_check,
                )

                if payload.override_hours_check:
                    shift.overtime_approved = True

                if payload.new_start_time:
                    shift.start_time = payload.new_start_time
                if payload.new_end_time:
                    shift.end_time = payload.new_end_time
                if payload.worker_id:
                    shift.worker_id = payload.worker_id
                if payload.client_id:
                    shift.client_id = payload.client_id

                if payload.location is not None:
                    shift.location = payload.location
                if payload.recurrence_end_date is not None:
                    shift.recurrence_end_date = payload.recurrence_end_date
                if payload.notes is not None:
                    shift.notes = payload.notes
                self._worker_notifications().changed(before, shift, occurrence_date)
                from app.repositories.activity_repository import ActivityRepository
                activity_day = getattr(payload, 'occurrence_date', None) or getattr(payload, 'original_date', None) or shift.start_time.date()
                ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                    'Updated visit schedule', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
                if commit:
                    self.db.commit()
                return {"message": "Shift updated"}

            original_end_date = shift.recurrence_end_date

            if payload.new_start_time:
                new_start = datetime.combine(occurrence_date, payload.new_start_time.timetz())
            else:
                new_start = datetime.combine(occurrence_date, shift.start_time.timetz())

            if payload.new_end_time:
                new_end = datetime.combine(occurrence_date, payload.new_end_time.timetz())
            else:
                delta = shift.end_time - shift.start_time
                new_end = new_start + delta

            new_rule = self._build_rrule_string(payload.recurrence) if payload.recurrence else shift.recurrence_rule
            new_end_date = (
                payload.recurrence.recurrence_end_date if payload.recurrence and payload.recurrence.recurrence_end_date is not None
                else payload.recurrence_end_date if payload.recurrence_end_date is not None
                else original_end_date
            )

            new_worker_id = payload.worker_id or shift.worker_id
            cap_date = new_end_date or (new_start.date() + timedelta(days=DEFAULT_RECURRENCE_HORIZON_DAYS))
            if shift.is_recurring:
                duration = new_end - new_start
                proposed_time_blocks = expand_rule_to_time_blocks(new_rule, new_start, duration, cap_date)
            else:
                proposed_time_blocks = [(new_start.date(), new_start, new_end)]

            self._enforce_scheduling_rules(
                worker_id=new_worker_id,
                proposed_time_blocks=proposed_time_blocks,
                exclude_shift_id=shift_id,
                override_hours_check=payload.override_hours_check,
            )

            self._check_coverage_bounds(shift, new_start, new_end_date, shift.is_recurring, payload.client_id, payload.worker_id)
            shift.recurrence_end_date = occurrence_date - timedelta(days=1)
            self.shift_repo.delete_modifications_from_date(shift_id, occurrence_date)

            new_shift = Shift(
                id=uuid.uuid4(),
                org_id=shift.org_id,
                weekly_care_need_id=shift.weekly_care_need_id,
                care_slot_id=shift.care_slot_id,
                assignment_id=shift.assignment_id,
                worker_id=new_worker_id,
                client_id=payload.client_id or shift.client_id,
                created_by=self.current_employment_id,
                start_time=new_start,
                end_time=new_end,
                is_recurring=shift.is_recurring,
                recurrence_rule=new_rule,
                recurrence_end_date=new_end_date,
                location=payload.location if payload.location is not None else shift.location,
                notes=payload.notes if payload.notes is not None else shift.notes,
                overtime_approved=payload.override_hours_check or False,
            )
            self.shift_repo.add(new_shift)
            self._worker_notifications().changed(before, new_shift, occurrence_date)
            from app.repositories.activity_repository import ActivityRepository
            activity_day = getattr(payload, 'occurrence_date', None) or getattr(payload, 'original_date', None) or shift.start_time.date()
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{shift_id}:{activity_day}', 'schedule',
                'Updated visit schedule', str(activity_day), {'kind': 'visit', 'record_id': str(shift_id), 'occurrence_date': activity_day.isoformat()})
            if commit:
                self.db.commit()
            return {"message": "Shift updated from this occurrence"}

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))


    def replacement_availability(self, shift_id, day):
        from app.domain.leave import leave_overlaps
        from app.schemas.shift import ReplacementAvailabilityResponse

        master = self._get_active_shift(shift_id)
        if not shift_has_occurrence_on(master, day):
            raise AppError(404, 'NOT_FOUND', 'Shift occurrence not found')
        mod = next((m for m in master.modifications if m.original_date == day), None)
        effective = resolve_effective_occurrence(master, day, mod)
        leaves = self.leave_repo.leaves_in_date_range(
            self.org_id, effective.start_time.date(), effective.end_time.date())
        worker_ids = {leave.worker_id for leave in leaves
                      if leave_overlaps(effective.start_time, effective.end_time, leave)}
        return ReplacementAvailabilityResponse(on_leave_worker_ids=sorted(worker_ids, key=str))

    def replace_dropped_visit(self, shift_id, day, payload):
        from app.repositories.leave_repository import LeaveRepository
        from app.repositories.worker_availability_repository import WorkerAvailabilityRepository
        from app.core.enums import WeekDay
        try:
            OrganizationRepository(self.db).lock_by_id(self.org_id)
            master = self.shift_repo.lock_shift(shift_id, self.org_id)
            mod = self.modification_repo.get_modification_by_shift_and_date_required(shift_id, day)
            if mod.completion_status != ShiftCompletionStatus.dropped or mod.replacement_shift_id:
                raise AppError(409, 'VISIT_ALREADY_RESOLVED', 'This visit no longer needs replacement. Refresh the schedule.')
            if not shift_has_occurrence_on(master, day):
                raise AppError(409, 'VISIT_ENDED', 'This occurrence is no longer part of the care schedule.')
            effective = resolve_effective_occurrence(master, day, mod)
            from zoneinfo import ZoneInfo
            org = OrganizationRepository(self.db).get_by_id(self.org_id)
            now = datetime.now(ZoneInfo(org.billing_timezone or 'America/St_Johns')).replace(tzinfo=None)
            if effective.start_time < now or LeaveRepository(self.db).documented_occurrences([master.id]).intersection({(master.id, day)}):
                raise AppError(409, 'VISIT_HISTORY_PROTECTED', 'Elapsed or documented visits must retain their history.')
            if not payload.confirm_arranged:
                raise AppError(422, 'COVERAGE_CONFIRMATION_REQUIRED', 'Confirm that you arranged this visit with the replacement worker.')
            worker = self.employment_repo.get_active_by_id_and_org(payload.worker_id, self.org_id)
            from app.core.enums import OrgMemberRole, EmploymentStatus
            if worker.role != OrgMemberRole.home_support_worker or worker.employment_status != EmploymentStatus.active:
                raise AppError(409, 'WORKER_INACTIVE', 'Choose an active home support worker.')
            availability = WorkerAvailabilityRepository(self.db).list_for_person(worker.person_id)
            cursor = effective.start_time
            while availability and cursor < effective.end_time:
                boundary = min(datetime.combine(cursor.date() + timedelta(days=1), time.min), effective.end_time)
                weekday = list(WeekDay)[cursor.weekday()]
                windows = sorted((a for a in availability if a.day_of_week == weekday), key=lambda a: a.start_time)
                covered_until = cursor
                for window in windows:
                    start = datetime.combine(cursor.date(), window.start_time)
                    end = datetime.combine(cursor.date(), window.end_time)
                    if start <= covered_until < end:
                        covered_until = end
                if covered_until < boundary:
                    raise AppError(409, 'WORKER_UNAVAILABLE', 'The replacement visit falls outside recorded worker availability.')
                cursor = boundary
            replacement = self.create_shift(ShiftCreateSchema(worker_id=payload.worker_id, client_id=master.client_id,
                start_time=effective.start_time, end_time=effective.end_time, location=effective.location,
                notes=effective.instructions), commit=False)
            replacement.weekly_care_need_id = master.weekly_care_need_id
            replacement.care_slot_id = master.care_slot_id
            mod.replacement_shift_id = replacement.id
            mod.completion_status = ShiftCompletionStatus.cancelled
            mod.cancelled_at = datetime.now(timezone.utc)
            mod.cancellation_reason = 'Replacement coverage arranged; original worker retained in history.'
            from app.repositories.activity_repository import ActivityRepository
            ActivityRepository(self.db).record(self.org_id, self.current_employment_id, f'visit:{master.id}:{day}', 'schedule',
                'Arranged replacement coverage', str(day), {'kind': 'visit', 'record_id': str(replacement.id), 'occurrence_date': effective.start_time.date().isoformat()})
            self.db.commit()
            return {'replacement_shift_id': str(replacement.id)}
        except Exception:
            self.db.rollback()
            raise


    def _guard_leave_occurrence(self, master, mod, payload):
        if mod is None:
            return
        if mod.replacement_shift_id:
            raise AppError(409, 'VISIT_REPLACED', 'Edit the replacement visit. The original visit is retained as history.')
        if mod.dropped_reason and payload.completion_status in (ShiftCompletionStatus.scheduled, ShiftCompletionStatus.in_progress):
            effective = resolve_effective_occurrence(master, mod.original_date, mod)
            self._enforce_scheduling_rules(worker_id=master.worker_id,
                proposed_time_blocks=[(mod.original_date, payload.new_start_time or effective.start_time, payload.new_end_time or effective.end_time)],
                exclude_shift_id=master.id)
