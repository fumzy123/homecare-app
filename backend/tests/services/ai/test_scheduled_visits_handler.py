from datetime import date
from unittest.mock import Mock
from uuid import uuid4

from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.tools import ScheduledVisitsArguments
from app.services.ai.tools.handlers.scheduled_visits import ScheduledVisitsHandler


def test_empty_schedule():
    org_id = uuid4()
    shift_service = Mock()
    shift_service.org_id = org_id
    shift_service.get_shifts.return_value = []

    handler = ScheduledVisitsHandler(shift_service)
    context = ToolContext(
        user_id=str(uuid4()),
        org_id=org_id,
        timezone="America/St_Johns",
    )
    arguments = ScheduledVisitsArguments(
        from_date="2026-11-18",
        to_date="2026-11-18",
    )

    result = handler.execute(arguments, context)

    shift_service.get_shifts.assert_called_once_with(
        date(2026, 11, 18),
        date(2026, 11, 18),
        worker_id=None,
        completion_statuses=["scheduled"],
        calendar_window=True,
    )
    assert result["total_count"] == 0
    assert result["returned_count"] == 0
    assert result["truncated"] is False
    assert result["visits"] == []
    assert result["timezone"] == context.timezone
