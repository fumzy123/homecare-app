from uuid import UUID
from app.services.billing_access_service import BillingAccessService
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from supabase_auth.types import User as SupabaseUser
from app.schemas.invitation import AcceptInvitationSchema, INVITE_EXPIRY_SECONDS
from app.schemas.org_member import (
    OrgMemberSearchMatch,
    OrgMemberSearchResponse,
    OrgMemberUpdateSchema,
    OrgMemberSelfUpdateSchema,
)
from app.models.person import Person
from app.models.employment import Employment
from app.core.enums import OrgMemberRole, EmploymentStatus, EmploymentType
from app.core.exceptions import AppError
from app.repositories.person_repository import PersonRepository
from app.repositories.employment_repository import EmploymentRepository
from app.repositories.invitation_repository import InvitationRepository

_DEFAULT_HOURS: dict[EmploymentType, int] = {
    EmploymentType.full_time: 40,
    EmploymentType.part_time: 24,
    # casual has no default cap
}

# Fields that belong to Person vs Employment — used to split update payloads.
# Availability is no longer here — it's edited via the dedicated /availability
# sub-resource (worker_availability_entries), not the big member update.
_PERSON_FIELDS = {
    "first_name", "last_name", "phone_number", "gender", "date_of_birth",
    "street", "city", "province", "postal_code", "languages",
    "pet_tolerance", "preferred_client_types",
    "emergency_contact_name", "emergency_contact_phone", "emergency_contact_relationship",
}
_EMPLOYMENT_FIELDS = {
    "role", "hire_date", "employment_status", "employment_type",
    "has_vehicle", "max_hours_per_week", "pay_rate",
}


def _flat_response(employment: Employment) -> dict:
    """Merge person + employment into the flat dict OrgMemberResponse expects."""
    person = employment.person
    return {
        "id":            employment.id,
        # Person identity
        "first_name":    person.first_name,
        "last_name":     person.last_name,
        "email":         person.email,
        "phone_number":  person.phone_number,
        "gender":        person.gender,
        "date_of_birth": person.date_of_birth,
        "street":        person.street,
        "city":          person.city,
        "province":      person.province,
        "postal_code":   person.postal_code,
        "availability":  sorted(
            person.availability_entries,
            key=lambda e: (e.day_of_week.value, e.start_time),
        ),
        "languages":     person.languages,
        "pet_tolerance": person.pet_tolerance,
        "preferred_client_types":         person.preferred_client_types,
        "emergency_contact_name":         person.emergency_contact_name,
        "emergency_contact_phone":        person.emergency_contact_phone,
        "emergency_contact_relationship": person.emergency_contact_relationship,
        # Employment period
        "role":               employment.role,
        "hire_date":          employment.hire_date,
        "is_active":          employment.employment_status == EmploymentStatus.active,
        "employment_status":  employment.employment_status,
        "employment_type":    employment.employment_type,
        "has_vehicle":        employment.has_vehicle,
        "max_hours_per_week": employment.max_hours_per_week,
        "pay_rate":           employment.pay_rate,
        "org_id":             employment.org_id,
        "created_at":         employment.created_at,
        "updated_at":         employment.updated_at,
    }




class OrgMemberService:

    def __init__(self, db: Session, current_user: SupabaseUser, org_id=None):
        self.db = db
        self.current_user = current_user
        self.person_repo = PersonRepository(db)
        self.employment_repo = EmploymentRepository(db)
        self.invitation_repo = InvitationRepository(db)
        self.org_id = org_id

    # ─────────────────────────────────────────
    # 1. Accept invite — create Person + Employment
    # ─────────────────────────────────────────
    def create_member(self, payload: AcceptInvitationSchema):
        try:
            invitation = self.invitation_repo.get_pending_for_identity(
                self.current_user.id, self.current_user.email, lock=True,
            )
            if not invitation:
                # A retry after a committed acceptance is safe, including when
                # the original response was lost. Never rebind by email here.
                person = self.person_repo.get_by_supabase_user_id(self.current_user.id)
                existing = self.employment_repo.get_active_by_person_id(person.id) if person else None
                if existing and existing.employment_status == EmploymentStatus.active:
                    return _flat_response(existing)
                raise AppError(
                    status_code=404,
                    code="INVITATION_NOT_FOUND",
                    message="No pending invitation found for this email",
                )

            if datetime.now(timezone.utc) > invitation.invited_at + timedelta(seconds=INVITE_EXPIRY_SECONDS):
                raise AppError(
                    status_code=410,
                    code="INVITATION_EXPIRED",
                    message="This invitation has expired — ask an admin to send a new one",
                )

            BillingAccessService(self.db, self.current_user).require_org_write(invitation.org_id)

            role = invitation.role
            org_id = invitation.org_id
            employment_type_str = invitation.employment_type
            employment_type = EmploymentType(employment_type_str) if employment_type_str else None
            max_hours = _DEFAULT_HOURS.get(employment_type) if employment_type else None

            # Re-hire support: find existing Person by email, or create a new one
            person = self.person_repo.get_by_email(self.current_user.email)
            if person:
                # Check they don't already have an active employment in this org
                existing_emp = self.employment_repo.get_active_by_person_id(person.id)
                if existing_emp:
                    raise AppError(
                        status_code=409,
                        code="ALREADY_REGISTERED",
                        message="This person already has an agency membership",
                    )
                # Re-hire: bind new Supabase user id to existing Person and
                # refresh their name from the accept-invite form.
                person.supabase_user_id = self.current_user.id
                person.first_name = payload.first_name
                person.last_name = payload.last_name
            else:
                person = Person(
                    supabase_user_id=self.current_user.id,
                    first_name=payload.first_name,
                    last_name=payload.last_name,
                    email=self.current_user.email,
                )
                self.person_repo.add(person)
                self.db.flush()

            employment = Employment(
                person_id=person.id,
                org_id=org_id,
                role=role,
                employment_status=EmploymentStatus.active,
                employment_type=employment_type,
                max_hours_per_week=max_hours,
            )
            self.employment_repo.add(employment)
            # The invitation has done its job — consume it. History of the join
            # lives on the Employment (created_at), not in the invitations table.
            self.invitation_repo.delete(invitation)

            # Sync the name into Supabase Auth user_metadata so the dashboard
            # "Display name" is populated. The invite token only carried
            # role/org_id/etc — never the worker's name. Preserve role/org_id so
            # the rest of the app (which reads them from the JWT) keeps working.
            from app.db.supabase import get_supabase_client
            supabase = get_supabase_client()
            supabase.auth.admin.update_user_by_id(
                str(self.current_user.id),
                {"user_metadata": {
                    "first_name": payload.first_name,
                    "last_name": payload.last_name,
                    "role": role,
                    "org_id": str(org_id),
                }},
            )

            self.db.commit()
            self.db.refresh(employment)
            return _flat_response(employment)

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 2. List all members — optional ?role= filter
    # ─────────────────────────────────────────
    def get_all_members(self, role: OrgMemberRole | None = None):
        try:
            employments = self.employment_repo.get_all_active_by_org(self.org_id, role)
            rows = [_flat_response(e) for e in employments]
            from app.domain.workforce import Workforce
            statuses = Workforce(self.db, self.org_id).worker_statuses(rows)
            return [{**row, **statuses[row["id"]]} for row in rows]

        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 2b. Search members by name within the authorized agency
    # ─────────────────────────────────────────
    def search_members(
        self,
        name: str | None = None,
        *,
        role: OrgMemberRole | None = None,
        employment_status: EmploymentStatus | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> OrgMemberSearchResponse:
        # The admin dependency supplies org_id. Some other uses of this service
        # have no agency yet, so refuse search in that context before querying.
        if self.org_id is None:
            raise AppError(403, "FORBIDDEN", "An authorized agency is required to search members.")

        name = name.strip() if name is not None else None
        if name is not None and (not name or len(name) > 200):
            raise AppError(
                422, "VALIDATION_ERROR",
                "Search name must contain between 1 and 200 characters.",
            )

        try:
            employments, total = self.employment_repo.search(
                self.org_id, name, role=role, employment_status=employment_status,
                limit=limit, offset=offset,
            )
            # Map only the fields needed to identify a member. The full profile
            # mapper also includes contact, pay and availability data we do not need.
            members = [
                OrgMemberSearchMatch(
                    id=employment.id,
                    first_name=employment.person.first_name,
                    last_name=employment.person.last_name,
                    employment_status=employment.employment_status,
                )
                for employment in employments
            ]
            return OrgMemberSearchResponse(
                members=members,
                total_count=total,
                returned_count=len(members),
                truncated=offset + len(members) < total,
                offset=offset,
            )
        except AppError:
            # Preserve deliberate application errors, including authorization errors.
            raise
        except Exception as exc:
            # Database failures must not expose SQL or private record details.
            raise AppError(
                503, "MEMBER_SEARCH_UNAVAILABLE",
                "Members could not be searched. Please try again.",
            ) from exc

    # ─────────────────────────────────────────
    # 3. Get a single member
    # ─────────────────────────────────────────
    def get_member(self, member_id: UUID):
        try:
            employment = self.employment_repo.get_active_by_id_and_org(member_id, self.org_id)
            from app.domain.workforce import Workforce
            row = _flat_response(employment)
            return {**row, **Workforce(self.db, self.org_id).worker_statuses([row])[row['id']]}

        except AppError:
            raise
        except Exception as e:
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 4. Admin updates any member in their org
    # ─────────────────────────────────────────
    def update_member(self, member_id: UUID, payload: OrgMemberUpdateSchema):
        try:
            employment = self.employment_repo.get_active_by_id_and_org(member_id, self.org_id)
            person = employment.person

            updates = payload.model_dump(exclude_unset=True)
            for field, value in updates.items():
                if field == "is_active":
                    employment.employment_status = (
                        EmploymentStatus.active if value else EmploymentStatus.terminated
                    )
                elif field in _PERSON_FIELDS:
                    setattr(person, field, value)
                elif field in _EMPLOYMENT_FIELDS:
                    setattr(employment, field, value)

            from app.repositories.activity_repository import ActivityRepository
            ActivityRepository(self.db).record_for_user(self.org_id, self.current_user, f'worker:{member_id}', 'workers',
                'Updated worker profile', '', {'kind': 'worker', 'record_id': str(member_id)})
            self.db.commit()
            self.db.refresh(employment)
            return _flat_response(employment)

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 5. Member updates their own profile
    # ─────────────────────────────────────────
    def update_self(self, member_id: UUID, payload: OrgMemberSelfUpdateSchema):
        try:
            employment = self.employment_repo.get_by_id(member_id)
            if not employment:
                raise AppError(status_code=404, code="NOT_FOUND", message="Member not found")

            person = employment.person
            # Verify the caller owns this employment record via supabase_user_id
            if str(person.supabase_user_id) != str(self.current_user.id):
                raise AppError(status_code=403, code="FORBIDDEN", message="You can only edit your own account")

            updates = payload.model_dump(exclude_unset=True)
            for field, value in updates.items():
                setattr(person, field, value)

            from app.db.supabase import get_supabase_client
            supabase = get_supabase_client()
            auth_update: dict = {}
            if payload.email is not None and payload.email != self.current_user.email:
                auth_update["email"] = payload.email
            metadata_update = {}
            if payload.first_name is not None:
                metadata_update["first_name"] = payload.first_name
            if payload.last_name is not None:
                metadata_update["last_name"] = payload.last_name
            if metadata_update:
                auth_update["user_metadata"] = metadata_update
            if auth_update:
                supabase.auth.admin.update_user_by_id(str(person.supabase_user_id), auth_update)

            self.db.commit()
            self.db.refresh(employment)
            return _flat_response(employment)

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))

    # ─────────────────────────────────────────
    # 6. Deactivate a member (admin only)
    #
    # Termination is reversible: we tombstone the employment and BAN (not delete)
    # the auth user, keeping person.supabase_user_id intact so a rehire can reuse
    # the same identity. See create_invitation's returning-worker branch.
    # ─────────────────────────────────────────
    def delete_member(self, member_id: UUID):
        try:
            employment = self.employment_repo.get_active_by_id_and_org(member_id, self.org_id)
            person = employment.person

            supabase_user_id = str(person.supabase_user_id) if person.supabase_user_id else None

            employment.deleted_at = datetime.now(timezone.utc)
            employment.employment_status = EmploymentStatus.terminated
            self.db.commit()

            if supabase_user_id:
                try:
                    from app.db.supabase import get_supabase_client
                    # Ban for ~100 years = effectively permanent until reactivated.
                    get_supabase_client().auth.admin.update_user_by_id(
                        supabase_user_id, {"ban_duration": "876000h"}
                    )
                except Exception:
                    pass

            return {"message": "Member deactivated successfully"}

        except AppError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            raise AppError(status_code=400, code="BAD_REQUEST", message=str(e))
