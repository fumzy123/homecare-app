import json
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.enums import EmploymentStatus, OrgMemberRole
from app.core.exceptions import AppError
from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.tools import SearchWorkersArguments
from app.schemas.org_member import OrgMemberSearchMatch, OrgMemberSearchResponse
from app.services.ai.tools.handlers.search_workers import SearchWorkersHandler
from app.services.org_member_service import OrgMemberService


@pytest.fixture
def worker_search():
    context = ToolContext(
        user_id=str(uuid4()), org_id=uuid4(), timezone="America/St_Johns",
    )
    service = Mock(spec=OrgMemberService)
    service.org_id = context.org_id
    return SearchWorkersHandler(service), service, context


def test_arguments_trim_whitespace_and_accept_maximum_length():
    assert SearchWorkersArguments(name="  Angela Brown \t").name == "Angela Brown"
    assert SearchWorkersArguments(name=" " + "a" * 200 + " ").name == "a" * 200


@pytest.mark.parametrize("name", ["", " \t\n ", "a" * 201, 123, True, [], {}, b"Angela"])
def test_arguments_reject_blank_oversized_and_nonstring_names(name):
    with pytest.raises(ValidationError):
        SearchWorkersArguments(name=name)


def test_omitted_or_null_name_lists_workers():
    assert SearchWorkersArguments.model_validate({}).name is None
    assert SearchWorkersArguments(name=None).name is None


@pytest.mark.parametrize("extra", [
    {"org_id": str(uuid4())},
    {"user_id": str(uuid4())},
    {"role": "owner"},
    {"limit": 1000},
])
def test_arguments_reject_model_attempts_to_override_search_scope(extra):
    with pytest.raises(ValidationError):
        SearchWorkersArguments.model_validate({"name": "Angela", **extra})


def test_handler_delegates_worker_search_and_returns_json_identity_fields(worker_search):
    handler, service, context = worker_search
    worker_id = uuid4()
    service.search_members.return_value = OrgMemberSearchResponse(
        members=[OrgMemberSearchMatch(
            id=worker_id, first_name="Angela", last_name="Brown",
            employment_status=EmploymentStatus.on_leave,
        )],
        total_count=1, returned_count=1,
        truncated=False,
    )

    result = handler.execute(SearchWorkersArguments(name=" Angela "), context)

    service.search_members.assert_called_once_with(
        "Angela", role=OrgMemberRole.home_support_worker, employment_status=None, limit=10, offset=0,
    )
    # Exact output verifies the narrow contract and JSON-compatible UUID/status.
    assert result == {
        "members": [{
            "id": str(worker_id), "first_name": "Angela", "last_name": "Brown",
            "employment_status": "on_leave",
        }],
        "total_count": 1, "offset": 0, "returned_count": 1,
        "truncated": False,
    }
    assert json.loads(json.dumps(result)) == result


def test_no_matches_returns_an_empty_result(worker_search):
    handler, service, context = worker_search
    service.search_members.return_value = OrgMemberSearchResponse(
        members=[], total_count=0, returned_count=0, truncated=False,
    )
    assert handler.execute(SearchWorkersArguments(name="Nobody"), context) == {
        "members": [], "total_count": 0, "offset": 0, "returned_count": 0, "truncated": False,
    }


def test_ambiguous_matches_and_truncation_are_preserved(worker_search):
    handler, service, context = worker_search
    # Identical names must stay separate; the handler must not choose a worker.
    members = [OrgMemberSearchMatch(
        id=uuid4(), first_name="Angela", last_name="Brown",
        employment_status=EmploymentStatus.active,
    ) for _ in range(10)]
    service.search_members.return_value = OrgMemberSearchResponse(
        members=members, total_count=11, returned_count=10, truncated=True,
    )

    result = handler.execute(SearchWorkersArguments(name="Angela"), context)

    assert [row["id"] for row in result["members"]] == [str(member.id) for member in members]
    assert result["returned_count"] == 10
    assert result["truncated"] is True


@pytest.mark.parametrize("service_org_id", [None, uuid4()])
def test_missing_or_mismatched_service_agency_prevents_search(worker_search, service_org_id):
    handler, service, context = worker_search
    service.org_id = service_org_id
    with pytest.raises(AppError) as error:
        handler.execute(SearchWorkersArguments(name="Angela"), context)
    assert error.value.status_code == 403
    assert error.value.code == "FORBIDDEN"
    service.search_members.assert_not_called()


@pytest.mark.parametrize("status, code", [(403, "FORBIDDEN"), (503, "MEMBER_SEARCH_UNAVAILABLE")])
def test_service_errors_are_preserved(worker_search, status, code):
    handler, service, context = worker_search
    original = AppError(status, code, "Safe application error.")
    service.search_members.side_effect = original
    with pytest.raises(AppError) as error:
        handler.execute(SearchWorkersArguments(name="Angela"), context)
    assert error.value is original
