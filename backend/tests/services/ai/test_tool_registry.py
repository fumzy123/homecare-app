import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AppError
from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.tools import ScheduledVisitsArguments, SearchWorkersArguments
from app.services.ai.tools.dispatcher import ToolDispatcher
from app.services.ai.tools.registry import (
    ToolRegistry,
    create_scheduled_visits_tool,
    create_search_workers_tool,
)


@pytest.fixture
def registered_tools():
    visits_handler, workers_handler = Mock(), Mock()
    registry = ToolRegistry([
        create_scheduled_visits_tool(visits_handler),
        create_search_workers_tool(workers_handler),
    ])
    context = ToolContext(str(uuid4()), uuid4(), "America/St_Johns")
    return registry, visits_handler, workers_handler, context


def test_registry_advertises_both_tools_with_only_name_as_worker_input(registered_tools):
    registry, _, workers_handler, _ = registered_tools
    # Serialization proves that backend handler objects stay out of model input.
    descriptions = json.loads(json.dumps(registry.model_tools()))
    assert [tool["function"]["name"] for tool in descriptions] == [
        "get_scheduled_visits", "search_workers",
    ]
    workers = descriptions[1]
    assert workers["type"] == "function"
    schema = workers["function"]["parameters"]
    assert set(schema["properties"]) == {"name", "employment_status", "limit", "offset"}
    assert not schema.get("required")
    assert schema["additionalProperties"] is False
    assert schema["properties"]["name"]["anyOf"][0]["minLength"] == 1
    assert schema["properties"]["name"]["anyOf"][0]["maxLength"] == 200
    assert registry.get("search_workers").handler is workers_handler


def test_registered_worker_tool_dispatches_to_its_handler_with_validated_input(registered_tools):
    registry, visits_handler, workers_handler, context = registered_tools
    workers_handler.execute.return_value = {
        "members": [], "returned_count": 0, "truncated": False,
    }
    result = ToolDispatcher(registry).execute({
        "function": {"name": "search_workers", "arguments": {"name": " Angela "}},
    }, context)

    workers_handler.execute.assert_called_once()
    arguments, received_context = workers_handler.execute.call_args.args
    assert isinstance(arguments, SearchWorkersArguments)
    assert arguments.name == "Angela"
    assert received_context is context
    assert result == workers_handler.execute.return_value
    visits_handler.execute.assert_not_called()


def test_visits_schema_advertises_optional_worker_uuid(registered_tools):
    registry, _, _, _ = registered_tools
    schema = registry.model_tools()[0]['function']['parameters']
    assert set(schema['properties']) == {'from_date', 'to_date', 'worker_id'}
    assert set(schema['required']) == {'from_date', 'to_date'}
    assert schema['additionalProperties'] is False
    assert schema['properties']['worker_id']['default'] is None
    assert {'type': 'string', 'format': 'uuid'} in schema['properties']['worker_id']['anyOf']


@pytest.mark.parametrize('worker_id', [None, str(uuid4())])
def test_visits_dispatcher_validates_optional_worker_id(registered_tools, worker_id):
    registry, visits_handler, workers_handler, context = registered_tools
    ToolDispatcher(registry).execute({
        'function': {'name': 'get_scheduled_visits', 'arguments': {
            'from_date': '2026-11-26', 'to_date': '2026-11-26', 'worker_id': worker_id,
        }},
    }, context)
    arguments, received_context = visits_handler.execute.call_args.args
    assert isinstance(arguments, ScheduledVisitsArguments)
    assert (str(arguments.worker_id) if arguments.worker_id else None) == worker_id
    assert received_context is context
    workers_handler.execute.assert_not_called()


@pytest.mark.parametrize('worker_id', ['James', '', 'not-a-uuid', 42, {}])
def test_invalid_worker_id_never_reaches_visits_handler(registered_tools, worker_id):
    registry, visits_handler, workers_handler, context = registered_tools
    with pytest.raises(AppError) as error:
        ToolDispatcher(registry).execute({
            'function': {'name': 'get_scheduled_visits', 'arguments': {
                'from_date': '2026-11-26', 'to_date': '2026-11-26', 'worker_id': worker_id,
            }},
        }, context)
    assert error.value.code == 'AI_INVALID_TOOL_CALL'
    visits_handler.execute.assert_not_called()
    workers_handler.execute.assert_not_called()


@pytest.mark.parametrize("arguments", [
    {"name": " "},
    {"name": "Angela", "org_id": str(uuid4())},
    {"name": "Angela", "role": "owner"},
])
def test_registered_worker_schema_rejects_invalid_calls_before_execution(registered_tools, arguments):
    registry, visits_handler, workers_handler, context = registered_tools
    with pytest.raises(AppError) as error:
        ToolDispatcher(registry).execute({
            "function": {"name": "search_workers", "arguments": arguments},
        }, context)
    assert error.value.code == "AI_INVALID_TOOL_CALL"
    workers_handler.execute.assert_not_called()
    visits_handler.execute.assert_not_called()
