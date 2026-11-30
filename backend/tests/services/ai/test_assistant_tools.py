import asyncio
import json
from datetime import date, datetime, timezone
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import BaseModel

from app.core.exceptions import AppError
from app.interfaces.ai.llm_provider import LLMReply
from app.schemas.ai.chat import ChatRequest
from app.services.ai.assistant_service import AssistantService
from app.services.ai.tools.dispatcher import ToolDispatcher
from app.services.ai.tools.handlers.scheduled_visits import ScheduledVisitsHandler
from app.services.ai.tools.registry import ToolDefinition, ToolRegistry, create_scheduled_visits_tool


def call(arguments=None, name='get_scheduled_visits'):
    return LLMReply(tool_calls=[{'function': {'name': name, 'arguments': arguments if arguments is not None else {
        'from_date': '2026-11-10', 'to_date': '2026-11-11'}}}])


@pytest.fixture
def context(monkeypatch):
    db, user, org_id = MagicMock(), SimpleNamespace(id=uuid4()), uuid4()
    monkeypatch.setattr('app.services.ai.assistant_service.OrgService.get_user_org_id',
                        lambda current_user, db: org_id)
    monkeypatch.setattr('app.services.ai.assistant_service.OrganizationRepository.get_by_id',
                        lambda self, org_id: SimpleNamespace(billing_timezone='America/St_Johns'))
    provider = SimpleNamespace(chat=AsyncMock(side_effect=[call(), LLMReply(content='No visits.')]))
    shifts = SimpleNamespace(org_id=org_id, get_shifts=MagicMock(return_value=[]))
    scheduled_visits_handler = ScheduledVisitsHandler(shifts)
    tool_registry = ToolRegistry([create_scheduled_visits_tool(scheduled_visits_handler)])
    service = AssistantService(
        db, user, provider,
        tool_registry=tool_registry, tool_dispatcher=ToolDispatcher(tool_registry),
    )
    return service, shifts


def ask(service):
    return asyncio.run(service.chat(ChatRequest(message='Show scheduled visits November 10–11, 2026')))


@pytest.mark.parametrize('streaming', [False, True])
def test_model_receives_descriptions_from_injected_registry(context, monkeypatch, streaming):
    service, _ = context
    expected_tools = service.tool_registry.model_tools()
    model_tools = MagicMock(return_value=expected_tools)
    monkeypatch.setattr(service.tool_registry, 'model_tools', model_tools)
    service.provider.chat.side_effect = [LLMReply(content='Hello')]

    if streaming:
        async def stream(messages):
            yield 'Hello'

        service.provider.stream = stream

        async def consume():
            return [event async for event in service.stream_chat(ChatRequest(message='Hello'))]

        assert asyncio.run(consume())[-1] == {'type': 'done'}
    else:
        assert ask(service).reply == 'Hello'

    model_tools.assert_called_once_with()
    assert service.provider.chat.call_args.kwargs['tools'] == expected_tools


def test_allowlisted_read_with_empty_results(context):
    service, shifts = context
    assert ask(service).reply == 'No visits.'
    assert service.tool_registry.get('get_scheduled_visits').handler.shift_service is shifts
    shifts.get_shifts.assert_called_once_with(date(2026, 11, 10), date(2026, 11, 11),
        worker_id=None, completion_statuses=['scheduled'], calendar_window=True)
    result = json.loads(service.provider.chat.call_args.args[0][-1]['content'])
    assert result['total_count'] == 0 and result['visits'] == []
    assert result['timezone'] == 'America/St_Johns'
    service.db.commit.assert_not_called()
    service.db.add.assert_not_called()
    service.db.delete.assert_not_called()


@pytest.mark.parametrize('streaming', [False, True])
def test_dispatches_another_registered_tool_without_scheduling_logic(context, streaming):
    original_service, shifts = context

    class LabelArguments(BaseModel):
        label: str

    # A fictional second tool catches accidental coupling to scheduled-visit names,
    # schemas, or handlers in either assistant response path.
    label_handler = MagicMock()
    label_handler.execute.return_value = {'label': 'sample'}
    label_tool = ToolDefinition(
        name='echo_label', description='Echo a fictional test label.',
        argument_schema=LabelArguments, handler=label_handler,
    )
    registry = ToolRegistry([
        original_service.tool_registry.get('get_scheduled_visits'), label_tool,
    ])
    dispatcher = ToolDispatcher(registry)
    service = AssistantService(
        original_service.db, original_service.current_user, original_service.provider,
        tool_registry=registry, tool_dispatcher=dispatcher,
    )
    service.provider.chat.side_effect = [
        call({'label': 'sample'}, name='echo_label'), LLMReply(content='sample'),
    ]

    if streaming:
        final_messages = []

        async def stream(messages):
            final_messages.extend(messages)
            yield 'sample'

        service.provider.stream = stream

        async def consume():
            return [event async for event in service.stream_chat(ChatRequest(message='Echo sample'))]

        assert asyncio.run(consume())[-1] == {'type': 'done'}
        assert service.provider.chat.await_count == 1
    else:
        assert ask(service).reply == 'sample'
        final_messages = service.provider.chat.call_args.args[0]
        assert service.provider.chat.await_count == 2

    label_handler.execute.assert_called_once()
    arguments, trusted_context = label_handler.execute.call_args.args
    assert isinstance(arguments, LabelArguments)
    assert arguments.label == 'sample'
    assert trusted_context.user_id == str(service.current_user.id)
    assert trusted_context.org_id == service.org_id
    assert trusted_context.timezone == 'America/St_Johns'
    assert final_messages[-1] == {
        'role': 'tool', 'tool_name': 'echo_label', 'content': '{"label": "sample"}',
    }
    shifts.get_shifts.assert_not_called()


@pytest.mark.parametrize('reply, expected_code', [
    (call(name='unknown_tool'), 'AI_INVALID_TOOL_CALL'),
    (LLMReply(tool_calls=[{'function': None}]), 'AI_INVALID_TOOL_CALL'),
    (call({'from_date': 'invalid', 'to_date': '2026-11-19'}), 'AI_INVALID_TOOL_CALL'),
    (LLMReply(tool_calls=call().tool_calls * 2), 'AI_TOOL_LIMIT'),
])
def test_stream_rejects_invalid_calls_before_final_generation(context, reply, expected_code):
    service, shifts = context
    service.provider.chat.side_effect = [reply]
    service.provider.stream = MagicMock()

    async def consume():
        return [event async for event in service.stream_chat(ChatRequest(message='Visits?'))]

    events = asyncio.run(consume())
    assert events[-1] == {'type': 'error', 'code': expected_code}
    assert {'type': 'done'} not in events
    shifts.get_shifts.assert_not_called()
    service.provider.stream.assert_not_called()


@pytest.mark.parametrize('arguments', [
    {'from_date': '2026-11-11', 'to_date': '2026-11-10'},
    {'from_date': '2026-01-01', 'to_date': '2026-02-01'},
    {'from_date': '2026-02-30', 'to_date': '2026-03-01'},
    {'from_date': 1794268800, 'to_date': '2026-11-11'},
    {'from_date': '2026-11-10T00:00:00', 'to_date': '2026-11-11'},
    {'from_date': '2026-11-10', 'to_date': '2026-11-11', 'org_id': 'another-agency'},
    {}, '{}', None,
])
def test_invalid_arguments_never_query(context, arguments):
    service, shifts = context
    reply = call()
    reply.tool_calls[0]['function']['arguments'] = arguments
    service.provider.chat.side_effect = [reply]
    with pytest.raises(AppError) as error:
        ask(service)
    assert error.value.code == 'AI_INVALID_TOOL_CALL'
    shifts.get_shifts.assert_not_called()


@pytest.mark.parametrize('reply', [call(name='delete_shift'), LLMReply(tool_calls=call().tool_calls * 2)])
def test_unknown_or_multiple_tools_rejected(context, reply):
    service, shifts = context
    service.provider.chat.side_effect = [reply]
    with pytest.raises(AppError):
        ask(service)
    shifts.get_shifts.assert_not_called()


def test_repeated_calls_are_bounded(context):
    service, shifts = context
    service.provider.chat.side_effect = [call(), call()]
    with pytest.raises(AppError) as error:
        ask(service)
    assert error.value.code == 'AI_TOOL_LIMIT'
    assert shifts.get_shifts.call_count == 1
    assert service.provider.chat.await_count == 2


def test_failed_lookup_is_not_reported_as_empty(context):
    service, shifts = context
    shifts.get_shifts.side_effect = RuntimeError('private database details')
    with pytest.raises(AppError) as error:
        ask(service)
    assert error.value.code == 'AI_VISITS_UNAVAILABLE'
    assert 'private' not in error.value.message
    assert service.provider.chat.await_count == 1


def test_injected_service_for_another_agency_fails_closed(context):
    service, shifts = context
    shifts.org_id = uuid4()
    with pytest.raises(AppError) as error:
        ask(service)
    assert error.value.code == 'AI_VISITS_UNAVAILABLE'
    shifts.get_shifts.assert_not_called()
    assert service.provider.chat.await_count == 1


def test_minimal_fields_and_explicit_truncation(context):
    service, shifts = context
    visit = SimpleNamespace(shift_id=uuid4(), date=date(2026, 11, 10),
        start_time=datetime(2026, 11, 10, 9), end_time=datetime(2026, 11, 10, 10),
        replacement_shift_id=None, notes='private care instructions', location='private address',
        client=SimpleNamespace(first_name='Fictional', last_name='Client', email='private@example.test'),
        worker=SimpleNamespace(first_name='Sample', last_name='Worker'))
    shifts.get_shifts.return_value = [visit] * 101
    ask(service)
    content = service.provider.chat.call_args.args[0][-1]['content']
    result = json.loads(content)
    assert result['total_count'] == 101 and result['returned_count'] == 100
    assert result['truncated'] is True
    assert len(result['visits']) == 100
    assert 'private' not in content
    assert set(result['visits'][0]) == {'shift_id', 'occurrence_date', 'start_time', 'end_time', 'client_name', 'worker_name'}


def test_today_uses_agency_timezone(context, monkeypatch):
    service, shifts = context
    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 11, 11, 1, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr('app.services.ai.assistant_service.datetime', Clock)
    service.provider.chat.side_effect = [LLMReply(content='Hello')]
    ask(service)
    shifts.get_shifts.assert_not_called()
    assert 'Today: 2026-11-10' in service.provider.chat.call_args.args[0][0]['content']


def test_inclusive_31_day_boundary(context):
    service, shifts = context
    service.provider.chat.side_effect = [call({'from_date': '2026-01-01', 'to_date': '2026-01-31'}),
                                        LLMReply(content='No visits.')]
    ask(service)
    assert shifts.get_shifts.call_args.args == (date(2026, 1, 1), date(2026, 1, 31))


async def wait_until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


@pytest.mark.parametrize('read', ['timezone', 'visits'])
def test_database_reads_leave_event_loop_responsive(context, monkeypatch, read):
    service, shifts = context
    started, release = Event(), Event()
    worker_threads, provider_threads = [], []

    def blocking_read(*args, **kwargs):
        worker_threads.append(get_ident())
        started.set()
        assert release.wait(3), 'Event loop failed to release the database read'
        return SimpleNamespace(billing_timezone='America/St_Johns') if read == 'timezone' else []

    if read == 'timezone':
        monkeypatch.setattr(service.org_repo, 'get_by_id', blocking_read)
    else:
        shifts.get_shifts.side_effect = blocking_read

    replies = iter([call(), LLMReply(content='No visits.')])

    async def provider_chat(*args, **kwargs):
        provider_threads.append(get_ident())
        return next(replies)

    service.provider.chat.side_effect = provider_chat

    async def scenario():
        loop_thread = get_ident()
        task = asyncio.create_task(service.chat(ChatRequest(message='Scheduled visits?')))
        try:
            await wait_until(started.is_set)
            assert not task.done()
            assert len(worker_threads) == 1
            assert worker_threads[0] != loop_thread
        finally:
            release.set()
            await task
        assert provider_threads == [loop_thread, loop_thread]

    asyncio.run(scenario())


@pytest.mark.parametrize('cancellation', ['cancel', 'timeout'])
@pytest.mark.parametrize('failed_read', [False, True])
def test_cancellation_waits_for_session_read_before_cleanup(context, monkeypatch, cancellation, failed_read):
    service, shifts = context
    started, release, finished, closed = Event(), Event(), Event(), Event()
    if cancellation == 'timeout':
        monkeypatch.setattr('app.services.ai.assistant_service.settings.ollama_timeout_seconds', 0.05)

    def blocking_read(*args, **kwargs):
        started.set()
        try:
            assert release.wait(3)
            assert not closed.is_set(), 'Request closed the session during its database read'
            if failed_read:
                raise RuntimeError('private database details')
            return []
        finally:
            finished.set()

    shifts.get_shifts.side_effect = blocking_read

    async def request():
        try:
            return await service.chat(ChatRequest(message='Scheduled visits?'))
        finally:
            closed.set()  # Simulate request dependency cleanup.

    async def scenario():
        task = asyncio.create_task(request())
        try:
            await wait_until(started.is_set)
            if cancellation == 'cancel':
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()  # A repeated cancellation must not abandon the read.
            await wait_until(lambda: task.cancelling() > 0)
            await asyncio.sleep(0)
            assert not task.done()
            assert not closed.is_set()
        finally:
            release.set()
            if cancellation == 'cancel':
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(AppError) as error:
                    await task
                assert error.value.code == 'AI_TIMEOUT'
        assert finished.is_set() and closed.is_set()
        assert service.provider.chat.await_count == 1

    asyncio.run(scenario())


@pytest.mark.parametrize('lookup', [False, True])
def test_stream_keeps_planning_private_and_forwards_final_deltas(context, lookup):
    service, shifts = context
    service.provider.chat.side_effect = [call() if lookup else LLMReply(content='Private draft')]
    streamed_messages = []
    async def stream(messages):
        streamed_messages.extend(messages)
        yield 'Final '
        yield 'answer.'
    service.provider.stream = stream
    async def consume():
        return [event async for event in service.stream_chat(ChatRequest(message='Hello'))]
    events = asyncio.run(consume())
    assert [event['text'] for event in events if event['type'] == 'delta'] == ['Final ', 'answer.']
    assert events[-1] == {'type': 'done'}
    assert 'Private draft' not in json.dumps(events)
    assert service.provider.chat.await_count == 1
    assert shifts.get_shifts.call_count == int(lookup)
    if lookup:
        assert {'type': 'status', 'stage': 'looking_up_visits'} in events
        assert streamed_messages[-1]['role'] == 'tool'
    else:
        assert len(streamed_messages) == 2


def test_stream_reports_partial_failure_and_closes_provider(context):
    service, _ = context
    closed = []
    async def stream(messages):
        try:
            yield 'Partial'
            raise AppError(503, 'AI_UNAVAILABLE', 'private details')
        finally:
            closed.append(True)
    service.provider.stream = stream
    async def consume():
        return [event async for event in service.stream_chat(ChatRequest(message='Hello'))]
    events = asyncio.run(consume())
    assert events[-1] == {'type': 'error', 'code': 'AI_UNAVAILABLE'}
    assert {'type': 'done'} not in events
    assert 'private' not in json.dumps(events)
    assert closed == [True]


def test_stream_rejects_foreign_agency_before_final_generation(context):
    service, shifts = context
    shifts.org_id = uuid4()
    service.provider.stream = MagicMock()
    async def consume():
        return [event async for event in service.stream_chat(ChatRequest(message='Visits?'))]
    events = asyncio.run(consume())
    assert events[-1] == {'type': 'error', 'code': 'AI_VISITS_UNAVAILABLE'}
    shifts.get_shifts.assert_not_called()
    service.provider.stream.assert_not_called()


@pytest.mark.parametrize('finish', ['timeout', 'cancel'])
def test_stream_timeout_or_cancellation_closes_upstream(context, monkeypatch, finish):
    service, _ = context
    closed = []
    if finish == 'timeout':
        monkeypatch.setattr('app.services.ai.assistant_service.settings.ollama_timeout_seconds', .05)
    async def scenario():
        started = asyncio.Event()
        async def stream(messages):
            try:
                yield 'Partial'
                started.set()
                await asyncio.Event().wait()
            finally:
                closed.append(True)
        service.provider.stream = stream
        events = []
        async def consume():
            async for event in service.stream_chat(ChatRequest(message='Hello')):
                events.append(event)
        task = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), 1)
        if finish == 'cancel':
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await asyncio.wait_for(task, 1)
            assert events[-1] == {'type': 'error', 'code': 'AI_TIMEOUT'}
        assert {'type': 'done'} not in events
        assert closed == [True]
    asyncio.run(scenario())
