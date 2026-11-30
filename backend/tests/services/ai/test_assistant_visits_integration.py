"""Real SQLite queries and calendar projection; only the LLM is mocked."""
import asyncio
import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.enums import OrgMemberRole, ShiftCompletionStatus, ShiftStatus
from app.interfaces.ai.llm_provider import LLMReply
from app.models.client import Client
from app.models.employment import Employment
from app.models.organization import Organization
from app.models.person import Person
from app.models.shift import Shift
from app.models.shift_modification import ShiftModification
from app.schemas.ai.chat import ChatRequest
from app.services.ai.assistant_service import AssistantService
from app.services.ai.tools.dispatcher import ToolDispatcher
from app.services.ai.tools.handlers.scheduled_visits import ScheduledVisitsHandler
from app.services.ai.tools.registry import ToolRegistry, create_scheduled_visits_tool
from app.services.shift_service import ShiftService


@pytest.mark.parametrize('streaming', [False, True])
def test_real_queries_isolate_agencies_and_project_effective_visits(streaming):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    for model in (Organization, Person, Employment, Client, Shift, ShiftModification):
        model.__table__.create(engine)
    try:
        with Session(engine) as db:
            def agency(label):
                user_id, org_id = uuid4(), uuid4()
                org = Organization(id=org_id, name=label, owner_id=user_id, billing_timezone='America/St_Johns')
                person = Person(supabase_user_id=user_id, first_name=label, last_name='Admin',
                                email=f'{label}@example.test')
                db.add_all([org, person])
                db.flush()
                worker = Employment(person_id=person.id, org_id=org_id, role=OrgMemberRole.manager)
                client = Client(org_id=org_id, first_name=label, last_name='Client',
                    date_of_birth=date(1950, 1, 1), street='Private street', city='City', province='NL',
                    postal_code='A1A1A1', emergency_contact_name='Private contact',
                    emergency_contact_phone='+17095550123', emergency_contact_relationship='Family')
                db.add_all([worker, client])
                db.flush()
                return SimpleNamespace(id=user_id, user_metadata={'org_id': 'untrusted'}), org_id, worker.id, client.id

            first, second = agency('First'), agency('Second')
            # Two workers in one agency distinguish worker filtering from tenant filtering.
            colleague_person = Person(first_name='Colleague', last_name='Worker',
                                      email='colleague@example.test', supabase_user_id=uuid4())
            db.add(colleague_person)
            db.flush()
            colleague = Employment(person_id=colleague_person.id, org_id=first[1],
                                   role=OrgMemberRole.home_support_worker)
            db.add(colleague)
            db.flush()
            colleague_id = colleague.id
            colleague_tenant = (first[0], first[1], colleague_id, first[3])

            def visit(tenant, start, end, **kwargs):
                _, org_id, worker_id, client_id = tenant
                row = Shift(org_id=org_id, worker_id=worker_id, client_id=client_id,
                    created_by=worker_id, start_time=datetime.fromisoformat(start),
                    end_time=datetime.fromisoformat(end), notes='Private notes', **kwargs)
                db.add(row)
                db.flush()
                return row

            overnight = visit(first, '2026-11-09T22:00', '2026-11-10T02:00')
            recurring = visit(first, '2026-11-03T09:00', '2026-11-03T10:00',
                is_recurring=True, recurrence_rule='FREQ=WEEKLY;BYDAY=TU')
            moved_in = visit(first, '2026-11-17T12:00', '2026-11-17T13:00')
            db.add(ShiftModification(shift_id=moved_in.id, original_date=date(2026, 11, 17),
                new_start_time=datetime(2026, 11, 10, 12), new_end_time=datetime(2026, 11, 10, 13)))
            moved_out = visit(first, '2026-11-10T14:00', '2026-11-10T15:00')
            db.add(ShiftModification(shift_id=moved_out.id, original_date=date(2026, 11, 10),
                new_start_time=datetime(2026, 11, 12, 14), new_end_time=datetime(2026, 11, 12, 15)))
            visit(first, '2026-11-10T08:00', '2026-11-10T09:00', status=ShiftStatus.cancelled)
            visit(first, '2026-11-10T08:00', '2026-11-10T09:00', deleted_at=datetime(2026, 11, 9))
            # A predecessor stopped before the range must not reappear.
            visit(first, '2026-11-03T08:00', '2026-11-03T09:00', is_recurring=True,
                  recurrence_rule='FREQ=WEEKLY;BYDAY=TU', recurrence_end_date=date(2026, 11, 9))
            for status in (ShiftCompletionStatus.completed, ShiftCompletionStatus.cancelled,
                           ShiftCompletionStatus.dropped, ShiftCompletionStatus.no_show):
                excluded = visit(first, '2026-11-10T16:00', '2026-11-10T17:00')
                db.add(ShiftModification(shift_id=excluded.id, original_date=date(2026, 11, 10),
                                        completion_status=status))
            other = visit(second, '2026-11-10T09:00', '2026-11-10T10:00')
            colleague_visit = visit(colleague_tenant, '2026-11-10T18:00', '2026-11-10T19:00')
            colleague_visit_id = str(colleague_visit.id)
            expected = {str(row.id) for row in (overnight, recurring, moved_in)}
            other_id = str(other.id)
            db.commit()
            statements = []
            event.listen(engine, 'before_cursor_execute',
                lambda conn, cursor, statement, parameters, context, many: statements.append(statement))

            def ask(tenant, worker_id=None):
                arguments = {'from_date': '2026-11-10', 'to_date': '2026-11-10'}
                if worker_id is not None:
                    arguments['worker_id'] = str(worker_id)
                provider = SimpleNamespace(chat=AsyncMock(side_effect=[LLMReply(tool_calls=[{
                    'function': {'name': 'get_scheduled_visits', 'arguments': arguments}}]), LLMReply(content='Summary')]))
                scheduled_visits_handler = ScheduledVisitsHandler(ShiftService(db, tenant[0]))
                tool_registry = ToolRegistry([create_scheduled_visits_tool(scheduled_visits_handler)])
                service = AssistantService(
                    db, tenant[0], provider,
                    tool_registry=tool_registry, tool_dispatcher=ToolDispatcher(tool_registry),
                )
                if streaming:
                    messages_seen = []
                    async def stream(messages):
                        messages_seen.extend(messages)
                        yield 'Summary'
                    provider.stream = stream
                    async def consume():
                        return [e async for e in service.stream_chat(ChatRequest(message='Visits on November 10, 2026?'))]
                    events = asyncio.run(consume())
                    assert events[-1] == {'type': 'done'}
                    return json.loads(messages_seen[-1]['content'])
                asyncio.run(service.chat(ChatRequest(message='Visits on November 10, 2026?')))
                return json.loads(provider.chat.call_args.args[0][-1]['content'])

            result = ask(first)
            assert result['total_count'] == 4
            assert {row['shift_id'] for row in result['visits']} == expected | {colleague_visit_id}
            moved = next(row for row in result['visits'] if row['shift_id'] == str(moved_in.id))
            assert moved['occurrence_date'] == '2026-11-17'
            assert moved['start_time'] == '2026-11-10T12:00:00'
            assert 'Second' not in json.dumps(result)
            assert 'Private' not in json.dumps(result)
            result_other = ask(second)
            assert {row['shift_id'] for row in result_other['visits']} == {other_id}

            # Exercise the actual schema -> dispatcher -> handler -> service -> SQL
            # path in both response modes, including moved and overnight visits.
            filtered = ask(first, first[2])
            assert {row['shift_id'] for row in filtered['visits']} == expected
            assert filtered['total_count'] == filtered['returned_count'] == 3
            assert filtered['truncated'] is False
            colleague_result = ask(first, colleague_id)
            assert {row['shift_id'] for row in colleague_result['visits']} == {colleague_visit_id}
            assert colleague_result['total_count'] == colleague_result['returned_count'] == 1

            # A valid UUID is a filter, not proof of membership. The trusted agency
            # condition must still prevent access to the other agency's real visit.
            for inaccessible_id in (second[2], uuid4()):
                inaccessible = ask(first, inaccessible_id)
                assert inaccessible['visits'] == []
                assert inaccessible['total_count'] == inaccessible['returned_count'] == 0
                assert inaccessible['truncated'] is False
            assert all(statement.lstrip().upper().startswith('SELECT') for statement in statements)
    finally:
        engine.dispose()
