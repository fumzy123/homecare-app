from datetime import date
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import (
    clients,
    invitations,
    leave,
    org_members,
    progress_notes,
    shifts,
    worker_shifts,
)
from app.core.exceptions import AppError, app_error_handler
from app.services.shift_service import ShiftService


@pytest.fixture
def schedule():
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(shifts.router)
    app.include_router(worker_shifts.router)
    service = ShiftService.__new__(ShiftService)
    service.org_id, service.current_employment_id = uuid4(), uuid4()
    service.shift_repo = Mock()
    service.shift_repo.get_shifts_in_range.return_value = []
    app.dependency_overrides[shifts.get_shift_service] = lambda: service
    app.dependency_overrides[worker_shifts.get_worker_shift_service] = lambda: service
    with TestClient(app) as client:
        yield client, service


@pytest.mark.parametrize("path", ["/shifts", "/shifts/stats", "/shifts/care-metrics"])
def test_admin_date_limits_preserve_annual_reporting(schedule, path):
    client, service = schedule
    for end, code in [
        ("2023-12-31", "INVALID_DATE_RANGE"),
        ("2025-01-01", "SHIFT_DATE_RANGE_TOO_LARGE"),
    ]:
        result = client.get(path, params={"from_date": "2024-01-01", "to_date": end})
        assert result.status_code == 400
        assert result.json()["error"]["code"] == code
    service.shift_repo.get_shifts_in_range.assert_not_called()
    result = client.get(
        path, params={"from_date": "2024-01-01", "to_date": "2024-12-31"}
    )
    assert result.status_code == 200


def test_worker_date_limits_still_allow_one_month(schedule):
    client, service = schedule
    path = "/me/shifts"
    assert (
        client.get(
            path, params={"from_date": "2024-01-01", "to_date": "2024-02-01"}
        ).status_code
        == 400
    )
    service.shift_repo.get_shifts_in_range.assert_not_called()
    assert (
        client.get(
            path, params={"from_date": "2024-01-01", "to_date": "2024-01-31"}
        ).status_code
        == 200
    )


def test_schedule_filters_reject_typos_and_preserve_comma_separated_values(schedule):
    client, service = schedule
    params = {"from_date": "2024-01-01", "to_date": "2024-01-02"}
    for field, value in [
        ("worker_id", "invalid"),
        ("client_id", "invalid"),
        ("completion_statuses", "completed, misspelled"),
    ]:
        assert client.get("/shifts", params={**params, field: value}).status_code == 422
    service.shift_repo.get_shifts_in_range.assert_not_called()
    service.get_shifts = Mock(return_value=[])
    worker, person = uuid4(), uuid4()
    assert (
        client.get(
            "/shifts",
            params={
                **params,
                "worker_id": str(worker),
                "client_id": str(person),
                "completion_statuses": "completed, no_show",
            },
        ).status_code
        == 200
    )
    service.get_shifts.assert_called_once_with(
        date(2024, 1, 1),
        date(2024, 1, 2),
        worker,
        person,
        ["completed", "no_show"],
        calendar_window=False,
    )


@pytest.mark.parametrize(
    "module,dependency,method,path",
    [
        (clients, clients.get_client_service, "get", "/clients/invalid"),
        (
            org_members,
            org_members.get_org_member_admin_service,
            "get",
            "/org-members/invalid",
        ),
        (
            invitations,
            invitations.get_invitation_service,
            "delete",
            "/invitations/invalid",
        ),
        (leave, leave.get_leave_service, "get", "/org-members/invalid/leave"),
        (
            leave,
            leave.get_leave_service,
            "delete",
            f"/org-members/{uuid4()}/leave/invalid",
        ),
        (shifts, shifts.get_shift_service, "get", "/shifts/invalid"),
        (
            progress_notes,
            progress_notes.get_progress_note_service,
            "get",
            "/shifts/invalid/notes?occurrence_date=2024-01-01",
        ),
    ],
)
def test_invalid_record_ids_are_rejected_before_service_lookup(
    module, dependency, method, path
):
    app, service = FastAPI(), Mock()
    app.include_router(module.router)
    app.dependency_overrides[dependency] = lambda: service
    with TestClient(app) as client:
        assert client.request(method, path).status_code == 422
    assert not service.mock_calls
