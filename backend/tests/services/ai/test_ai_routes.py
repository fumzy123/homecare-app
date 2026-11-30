import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.api.api import router
from app.api.deps import get_llm_provider, get_shift_service
from app.core import security
from app.core.enums import ADMIN_ROLES, EmploymentStatus, OrgMemberRole
from app.core.exceptions import AppError, app_error_handler, validation_error_handler
from app.db.session import get_db
from app.services.billing_access_service import BillingAccessService
from app.services.org_service import OrgService
from app.services.shift_service import ShiftService
from app.interfaces.ai.llm_provider import LLMReply
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.employment_repository import EmploymentRepository


@pytest.fixture
def endpoint(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    provider = SimpleNamespace(chat=AsyncMock(return_value=LLMReply(content='Generated reply')))
    app.dependency_overrides[get_llm_provider] = lambda: provider
    user = SimpleNamespace(id=uuid4())
    auth = MagicMock()
    auth.auth.get_user.return_value = SimpleNamespace(user=user)
    monkeypatch.setattr(security, 'get_supabase_client', lambda: auth)
    employment = SimpleNamespace(id=uuid4(), role=OrgMemberRole.manager)
    # Exercise the real token and role guards, substituting only their I/O.
    db.query.return_value.filter.return_value.first.return_value = employment
    org_id = uuid4()
    employment.org_id = org_id
    monkeypatch.setattr(OrganizationRepository, 'get_active_employment_for_user', lambda self, user_id: employment)
    resolve_org = MagicMock(return_value=org_id)
    monkeypatch.setattr(OrgService, 'get_user_org_id', resolve_org)
    monkeypatch.setattr(OrganizationRepository, 'get_by_id',
                        lambda self, org_id: SimpleNamespace(billing_timezone='America/St_Johns'))
    write_guard = MagicMock(side_effect=AppError(403, 'BILLING_READ_ONLY', 'Read only'))
    monkeypatch.setattr(BillingAccessService, 'require_write', write_guard)
    with TestClient(app) as client:
        yield SimpleNamespace(app=app, client=client, auth=auth, employment=employment,
                              resolve_org=resolve_org, write_guard=write_guard,
                              user=user, db=db, provider=provider)


def post(endpoint, payload, token='valid'):
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    return endpoint.client.post('/api/ai/chat', json=payload, headers=headers)


def test_missing_credentials(endpoint):
    assert post(endpoint, {'message': 'hello'}, token=None).status_code in (401, 403)
    endpoint.auth.auth.get_user.assert_not_called()
    endpoint.resolve_org.assert_not_called()
    endpoint.provider.chat.assert_not_called()


@pytest.mark.parametrize('failure', ['expired', 'missing_user'])
def test_invalid_credentials(endpoint, failure):
    if failure == 'expired':
        endpoint.auth.auth.get_user.side_effect = Exception('Expired token')
    else:
        endpoint.auth.auth.get_user.return_value = SimpleNamespace(user=None)
    response = post(endpoint, {'message': 'hello'}, token='invalid')
    assert response.status_code == 401
    assert response.json()['error']['code'] == 'UNAUTHORIZED'
    endpoint.resolve_org.assert_not_called()
    endpoint.provider.chat.assert_not_called()


def test_worker_is_forbidden(endpoint):
    endpoint.employment.role = OrgMemberRole.home_support_worker
    assert post(endpoint, {'message': 'hello'}).status_code == 403
    endpoint.resolve_org.assert_not_called()
    endpoint.provider.chat.assert_not_called()


@pytest.mark.parametrize('role', ADMIN_ROLES)
def test_admin_reply_in_read_only_agency(endpoint, role):
    endpoint.employment.role = role
    response = post(endpoint, {'message': ' hello '})
    assert response.status_code == 200
    assert response.json() == {'reply': 'Generated reply'}
    messages = endpoint.provider.chat.call_args.args[0]
    assert len(messages) == 2
    assert messages[1] == {'role': 'user', 'content': 'hello'}
    assert str(endpoint.user.id) not in str(messages)
    endpoint.auth.auth.get_user.assert_called_once_with('valid')
    # Every injected service resolves scope from the same authenticated request.
    assert endpoint.resolve_org.call_args_list
    assert all(c == call(endpoint.user, endpoint.db) for c in endpoint.resolve_org.call_args_list)
    endpoint.write_guard.assert_not_called()
    endpoint.db.commit.assert_not_called()


@pytest.mark.parametrize('payload', [{}, {'message': None}, {'message': 123},
    {'message': ''}, {'message': ' \t\n'}, {'message': 'x' * 4001}])
def test_invalid_messages(endpoint, payload):
    assert post(endpoint, payload).status_code == 422
    endpoint.provider.chat.assert_not_called()


@pytest.mark.parametrize('message', ['x', 'x' * 4000, '  hello  '])
def test_valid_message_boundaries(endpoint, message):
    assert post(endpoint, {'message': message}).status_code == 200


def test_other_writes_remain_billing_guarded(endpoint):
    response = endpoint.client.post('/api/clients', json={},
                                    headers={'Authorization': 'Bearer valid'})
    assert response.status_code == 403
    assert response.json()['error']['code'] == 'BILLING_READ_ONLY'


def test_provider_error_envelope(endpoint):
    endpoint.provider.chat.side_effect = AppError(503, 'AI_UNAVAILABLE', 'AI unavailable')
    response = post(endpoint, {'message': 'Hello'})
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'AI_UNAVAILABLE'


@pytest.mark.parametrize('override_shifts', [False, True])
def test_authenticated_tool_exchange_keeps_read_only_billing_access(endpoint, monkeypatch, override_shifts):
    import json
    query = MagicMock(return_value=[])
    services = []
    if override_shifts:
        shifts = SimpleNamespace(org_id=endpoint.resolve_org.return_value, get_shifts=query, db=endpoint.db)
        endpoint.app.dependency_overrides[get_shift_service] = lambda: shifts
    else:
        def get_shifts(self, *args, **kwargs):
            services.append(self)
            return query(*args, **kwargs)
        monkeypatch.setattr(ShiftService, 'get_shifts', get_shifts)
    endpoint.provider.chat.side_effect = [LLMReply(tool_calls=[{'function': {
        'name': 'search_shifts', 'arguments': {
            'from_date': '2026-11-10', 'to_date': '2026-11-10'}}}]), LLMReply(content='No scheduled visits.')]
    response = post(endpoint, {'message': 'Scheduled visits on November 10, 2026?'})
    assert response.status_code == 200
    assert response.json() == {'reply': 'No scheduled visits.'}
    query.assert_called_once_with(date(2026, 11, 10), date(2026, 11, 10),
                                  worker_id=None, client_id=None, completion_statuses=['scheduled'], calendar_window=True)
    if not override_shifts:
        assert len(services) == 1
        assert services[0].db is endpoint.db
        assert services[0].current_user is endpoint.user
        assert services[0].org_id == endpoint.resolve_org.return_value
    endpoint.auth.auth.get_user.assert_called_once_with('valid')
    assert json.loads(endpoint.provider.chat.call_args.args[0][-1]['content'])['total_count'] == 0
    endpoint.write_guard.assert_not_called()
    endpoint.db.commit.assert_not_called()


@pytest.mark.parametrize('role', ADMIN_ROLES)
def test_streamed_reply_retains_admin_and_read_only_billing_guards(endpoint, role):
    import json
    endpoint.employment.role = role
    async def stream(messages):
        yield 'Hello '
        yield 'there.'
    endpoint.provider.stream = stream
    response = endpoint.client.post('/api/ai/chat', json={'message': 'Hello'},
        headers={'Authorization': 'Bearer valid', 'Accept': 'text/event-stream'})
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert response.headers['cache-control'] == 'no-store'
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert [e['text'] for e in events if e['type'] == 'delta'] == ['Hello ', 'there.']
    assert events[-1] == {'type': 'done'}
    endpoint.write_guard.assert_not_called()
    endpoint.db.commit.assert_not_called()


@pytest.mark.parametrize('mode,status', [('anonymous', 401), ('worker', 403), ('invalid', 422)])
def test_stream_cannot_bypass_auth_or_validation(endpoint, mode, status):
    headers = {'Accept': 'text/event-stream'}
    if mode != 'anonymous':
        headers['Authorization'] = 'Bearer valid'
    if mode == 'worker':
        endpoint.employment.role = OrgMemberRole.home_support_worker
    response = endpoint.client.post('/api/ai/chat', json={} if mode == 'invalid' else {'message': 'Hello'}, headers=headers)
    assert response.status_code == status
    endpoint.provider.chat.assert_not_called()


def test_failed_stream_send_closes_generator_before_request_cleanup():
    import asyncio
    from starlette.requests import ClientDisconnect
    from app.api.routes.ai import AssistantStreamingResponse
    closed = []
    async def body():
        try:
            yield b'first chunk'
            pytest.fail('Must stop after disconnect')
        finally:
            closed.append(True)
    async def send(message):
        if message['type'] == 'http.response.body':
            raise OSError('Client disconnected')
    async def receive():
        return {'type': 'http.request'}
    with pytest.raises(ClientDisconnect):
        asyncio.run(AssistantStreamingResponse(body())(
            {'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send))
    assert closed == [True]


@pytest.mark.parametrize('streaming', [False, True])
def test_registered_worker_search_through_real_dependency_factory(endpoint, monkeypatch, streaming):
    worker_id = uuid4()
    query = MagicMock(return_value=([SimpleNamespace(
        id=worker_id,
        person=SimpleNamespace(first_name='Angela', last_name='Brown'),
        employment_status=EmploymentStatus.on_leave,
    )], 1))
    repositories = []

    def search(self, *args, **kwargs):
        repositories.append(self)
        return query(*args, **kwargs)

    # Keep the real factory, handler and member service; substitute database I/O only.
    monkeypatch.setattr(EmploymentRepository, 'search', search)
    endpoint.provider.chat.side_effect = [LLMReply(tool_calls=[{'function': {
        'name': 'search_workers', 'arguments': {'name': ' Angela '},
    }}]), LLMReply(content='Angela Brown is on leave.')]
    final_messages = []

    async def stream(messages):
        final_messages.extend(messages)
        yield 'Angela Brown is on leave.'

    endpoint.provider.stream = stream
    headers = {'Authorization': 'Bearer valid'}
    if streaming:
        headers['Accept'] = 'text/event-stream'
    response = endpoint.client.post('/api/ai/chat', json={'message': 'Find Angela'}, headers=headers)

    assert response.status_code == 200
    if streaming:
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert [event['text'] for event in events if event['type'] == 'delta'] == ['Angela Brown is on leave.']
        assert events[-1] == {'type': 'done'}
    else:
        assert response.json() == {'reply': 'Angela Brown is on leave.'}
        final_messages = endpoint.provider.chat.call_args.args[0]

    advertised = endpoint.provider.chat.call_args_list[0].kwargs['tools']
    names = {tool['function']['name'] for tool in advertised}
    assert len(names) == 20
    assert {'search_shifts', 'search_workers', 'get_billing_summary'} <= names
    query.assert_called_once_with(
        endpoint.employment.org_id, 'Angela', role=OrgMemberRole.home_support_worker, employment_status=None, limit=10, offset=0,
    )
    assert repositories[0].db is endpoint.db
    assert final_messages[-1]['tool_name'] == 'search_workers'
    assert json.loads(final_messages[-1]['content']) == {
        'members': [{'id': str(worker_id), 'first_name': 'Angela', 'last_name': 'Brown',
                     'employment_status': 'on_leave'}],
        'total_count': 1, 'offset': 0, 'returned_count': 1, 'truncated': False,
    }
    endpoint.auth.auth.get_user.assert_called_once_with('valid')
    endpoint.write_guard.assert_not_called()
    endpoint.db.commit.assert_not_called()


@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('invalid_case, expected_code', [
    ('agency_override', 'AI_INVALID_TOOL_CALL'), ('two_tools', 'AI_TOOL_LIMIT'),
])
def test_registered_search_retains_validation_and_one_call_budget(
    endpoint, monkeypatch, streaming, invalid_case, expected_code,
):
    search = MagicMock()
    visits = MagicMock()
    monkeypatch.setattr(EmploymentRepository, 'search', search)
    monkeypatch.setattr(ShiftService, 'get_shifts', visits)
    arguments = {'name': 'Angela'}
    if invalid_case == 'agency_override':
        arguments['org_id'] = str(uuid4())
    calls = [{'function': {'name': 'search_workers', 'arguments': arguments}}]
    if invalid_case == 'two_tools':
        calls.append({'function': {'name': 'search_shifts', 'arguments': {
            'from_date': '2026-11-25', 'to_date': '2026-11-25',
        }}})
    endpoint.provider.chat.return_value = LLMReply(tool_calls=calls)
    headers = {'Authorization': 'Bearer valid'}
    if streaming:
        headers['Accept'] = 'text/event-stream'
    response = endpoint.client.post('/api/ai/chat', json={'message': 'Find Angela'}, headers=headers)
    if streaming:
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
        assert events[-1] == {'type': 'error', 'code': expected_code}
    else:
        assert response.status_code == 502
        assert response.json()['error']['code'] == expected_code
    search.assert_not_called()
    visits.assert_not_called()
