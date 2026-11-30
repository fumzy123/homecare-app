from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, contains_eager
from app.models.employment import Employment
from app.models.person import Person
from app.core.enums import OrgMemberRole, ADMIN_ROLES, OVERTIME_APPROVERS
from app.core.exceptions import AppError


class EmploymentRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_active_by_person_id(self, person_id) -> Employment | None:
        return self.db.query(Employment).filter(
            Employment.person_id == person_id,
            Employment.deleted_at.is_(None),
        ).first()

    def get_by_id(self, employment_id) -> Employment | None:
        return self.db.query(Employment).filter(Employment.id == employment_id).first()

    def get_active_by_id_and_org(self, employment_id, org_id) -> Employment:
        employment = self.db.query(Employment).filter(
            Employment.id == employment_id,
            Employment.org_id == org_id,
            Employment.deleted_at.is_(None),
        ).first()
        if not employment:
            raise AppError(status_code=404, code="NOT_FOUND", message="Member not found")
        return employment

    def get_all_active_by_org(self, org_id, role: OrgMemberRole | None = None) -> list[Employment]:
        query = self.db.query(Employment).filter(
            Employment.org_id == org_id,
            Employment.deleted_at.is_(None),
        )
        if role is not None:
            query = query.filter(Employment.role == role)
        return query.all()

    def search_by_name(
        self,
        org_id: UUID,
        name: str,
        *,
        role: OrgMemberRole | None = None,
        limit: int = 10,
    ) -> tuple[list[Employment], bool]:
        """Compatibility wrapper for existing callers that only need truncation."""
        name = name.strip()
        if not name or len(name) > 200:
            raise ValueError("Name must contain between 1 and 200 characters")
        rows, total = self.search(org_id, name, role=role, limit=limit)
        return rows, total > len(rows)

    def search(self, org_id, name=None, *, role=None, employment_status=None, limit=10, offset=0):
        """Count all matching memberships, then fetch one stable, bounded page."""
        if org_id is None:
            raise ValueError('An organization is required for member search')
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError('Search limit must be positive, at most 100, with nonnegative offset')
        query = self.db.query(Employment).join(Employment.person).filter(
            Employment.org_id == org_id, Employment.deleted_at.is_(None),
        )
        if role is not None:
            query = query.filter(Employment.role == role)
        if employment_status is not None:
            query = query.filter(Employment.employment_status == employment_status)
        if name is not None:
            for word in name.lower().split():
                query = query.filter(or_(
                    func.lower(Person.first_name).contains(word, autoescape=True),
                    func.lower(Person.last_name).contains(word, autoescape=True),
                ))
        total = query.count()
        rows = query.options(contains_eager(Employment.person)).order_by(
            func.lower(Person.first_name), func.lower(Person.last_name), Employment.id,
        ).offset(offset).limit(limit).all()
        return rows, total

    def get_active_admin_ids_for_org(self, org_id) -> list:
        rows = self.db.query(Employment.id).filter(
            Employment.org_id == org_id,
            Employment.role.in_(ADMIN_ROLES),
            Employment.deleted_at.is_(None),
        ).all()
        return [r.id for r in rows]

    def get_active_approver_ids_for_org(self, org_id) -> list:
        rows = self.db.query(Employment.id).filter(
            Employment.org_id == org_id,
            Employment.role.in_(OVERTIME_APPROVERS),
            Employment.deleted_at.is_(None),
        ).all()
        return [r.id for r in rows]

    def add(self, employment: Employment) -> None:
        self.db.add(employment)
