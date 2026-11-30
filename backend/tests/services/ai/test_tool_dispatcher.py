from datetime import date
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AppError
from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.tools import ScheduledVisitsArguments
from app.services.ai.tools.dispatcher import ToolDispatcher
from app.services.ai.tools.registry import ToolRegistry, create_scheduled_visits_tool


@pytest.fixture
def dispatch_context():
    scheduled_visits_handler = Mock()
    registry = ToolRegistry([create_scheduled_visits_tool(scheduled_visits_handler)])
    context = ToolContext(str(uuid4()), uuid4(), "America/St_Johns")
    return ToolDispatcher(registry), scheduled_visits_handler, context


def visit_call(**arguments):
    return {"function": {"name": "get_scheduled_visits", "arguments": arguments}}


def test_executes_with_validated_dates_and_trusted_context(dispatch_context):
    dispatcher, scheduled_visits_handler, context = dispatch_context
    scheduled_visits_handler.execute.return_value = {"total_count": 0, "visits": []}

    result = dispatcher.execute(
        visit_call(from_date="2026-11-19", to_date="2026-11-20"), context,
    )

    scheduled_visits_handler.execute.assert_called_once()
    arguments, received_context = scheduled_visits_handler.execute.call_args.args
    assert isinstance(arguments, ScheduledVisitsArguments)
    assert arguments.from_date == date(2026, 11, 19)
    assert arguments.to_date == date(2026, 11, 20)
    assert received_context is context
    assert result == {"total_count": 0, "visits": []}


@pytest.mark.parametrize("tool_call", [
    {},
    {"function": None},
    {"function": {"name": []}},
    {"function": {"name": "unknown_tool", "arguments": {}}},
    {"function": {"name": "get_scheduled_visits"}},
    visit_call(from_date="invalid", to_date="2026-11-20"),
    visit_call(from_date="2026-11-20", to_date="2026-11-19"),
    visit_call(from_date="2026-11-01", to_date="2026-12-02"),
    visit_call(from_date="2026-11-19", to_date="2026-11-20", org_id="other-agency"),
])
def test_invalid_requests_never_execute_handler(dispatch_context, tool_call):
    dispatcher, scheduled_visits_handler, context = dispatch_context

    with pytest.raises(AppError) as error:
        dispatcher.execute(tool_call, context)

    assert error.value.status_code == 502
    assert error.value.code == "AI_INVALID_TOOL_CALL"
    scheduled_visits_handler.execute.assert_not_called()


@pytest.mark.parametrize("failure", [
    AppError(503, "AI_VISITS_UNAVAILABLE", "Visits unavailable"),
    ValueError("handler failure"),
])
def test_handler_errors_propagate_without_validation_wrapping(dispatch_context, failure):
    dispatcher, scheduled_visits_handler, context = dispatch_context
    scheduled_visits_handler.execute.side_effect = failure

    with pytest.raises(type(failure)) as error:
        dispatcher.execute(
            visit_call(from_date="2026-11-19", to_date="2026-11-20"), context,
        )

    assert error.value is failure
