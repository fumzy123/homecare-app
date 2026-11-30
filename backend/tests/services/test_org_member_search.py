from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.core.enums import EmploymentStatus, OrgMemberRole
from app.core.exceptions import AppError
from app.repositories.employment_repository import EmploymentRepository
from app.schemas.org_member import OrgMemberSearchResponse
from app.services.org_member_service import OrgMemberService


@pytest.fixture
def service():
    user = SimpleNamespace(id=uuid4())
    value = OrgMemberService(MagicMock(), user, org_id=uuid4())
    value.employment_repo = MagicMock(spec=EmploymentRepository)
    return value


@pytest.mark.parametrize("role", [None, OrgMemberRole.home_support_worker, OrgMemberRole.owner])
def test_search_uses_service_agency_and_returns_only_identity_fields(service, role):
    employment_id, person_id = uuid4(), uuid4()
    service.employment_repo.search.return_value = ([SimpleNamespace(
        id=employment_id,
        person=SimpleNamespace(
            id=person_id, first_name="Angela", last_name="Brown",
            email="private@example.test", phone_number="private phone",
        ),
        employment_status=EmploymentStatus.on_leave,
        pay_rate=30,
    )], 1)

    result = service.search_members("  Angela  ", role=role)

    service.employment_repo.search.assert_called_once_with(
        service.org_id, "Angela", role=role, employment_status=None, limit=10, offset=0,
    )
    assert isinstance(result, OrgMemberSearchResponse)
    # Check the complete serialized contract: no profile fields or Person ID leak.
    assert result.model_dump(mode="json") == {
        "members": [{
            "id": str(employment_id),
            "first_name": "Angela",
            "last_name": "Brown",
            "employment_status": "on_leave",
        }],
        "total_count": 1, "offset": 0, "returned_count": 1,
        "truncated": False,
    }
    service.db.commit.assert_not_called()
    service.db.rollback.assert_not_called()


def test_no_matches_is_a_successful_empty_result(service):
    service.employment_repo.search.return_value = ([], 0)
    assert service.search_members("Nobody").model_dump() == {
        "members": [], "total_count": 0, "offset": 0, "returned_count": 0, "truncated": False,
    }


def test_multiple_matches_preserve_order_and_truncation_without_picking_one(service):
    # Identical names remain separate records for the caller to disambiguate.
    employments = [SimpleNamespace(
        id=uuid4(),
        person=SimpleNamespace(first_name="Angela", last_name="Brown"),
        employment_status=EmploymentStatus.active,
    ) for _ in range(10)]
    service.employment_repo.search.return_value = (employments, 11)

    result = service.search_members("Angela")

    assert [member.id for member in result.members] == [row.id for row in employments]
    assert result.returned_count == 10
    assert result.truncated is True


def test_search_requires_agency_context_before_querying(service):
    service.org_id = None
    with pytest.raises(AppError) as error:
        service.search_members("Angela")
    assert error.value.status_code == 403
    assert error.value.code == "FORBIDDEN"
    service.employment_repo.search.assert_not_called()


@pytest.mark.parametrize("name", ["", " \t\n ", "a" * 201])
def test_invalid_names_are_rejected_before_querying(service, name):
    with pytest.raises(AppError) as error:
        service.search_members(name)
    assert error.value.status_code == 422
    assert error.value.code == "VALIDATION_ERROR"
    service.employment_repo.search.assert_not_called()


def test_maximum_length_name_is_accepted(service):
    service.employment_repo.search.return_value = ([], 0)
    service.search_members("a" * 200)
    service.employment_repo.search.assert_called_once_with(
        service.org_id, "a" * 200, role=None, employment_status=None, limit=10, offset=0,
    )


def test_deliberate_application_error_is_preserved(service):
    original = AppError(403, "FORBIDDEN", "Access denied.")
    service.employment_repo.search.side_effect = original
    with pytest.raises(AppError) as error:
        service.search_members("Angela")
    assert error.value is original


def test_database_error_has_a_safe_application_message(service):
    service.employment_repo.search.side_effect = SQLAlchemyError(
        "private SQL and record details",
    )
    with pytest.raises(AppError) as error:
        service.search_members("Angela")
    assert error.value.status_code == 503
    assert error.value.code == "MEMBER_SEARCH_UNAVAILABLE"
    assert error.value.message == "Members could not be searched. Please try again."
    assert error.value.details is None
    service.db.commit.assert_not_called()
