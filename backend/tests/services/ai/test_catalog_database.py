"""Real services/repositories against fictional SQLite records; prohibit SQL writes during tools."""
import json
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.models import (Base, Organization, Person, Employment, Client, Shift, ShiftModification,
    ProgressNote, LeaveRecord, Credential, WorkerAvailabilityEntry, WeeklyCareNeed, CareSlot,
    Placement, PlacementInterest, CareSlotAssignment)
from app.core.enums import OrgMemberRole, WeekDay, ComplianceDocumentType
from app.core.exceptions import AppError
from app.api.deps import get_assistant_service
from app.interfaces.ai.tool_handler import ToolContext
from app.services.org_member_service import OrgMemberService
from app.services.shift_service import ShiftService
from app.services.client_service import ClientService
from app.services.assignment_service import AssignmentService
from app.services.weekly_care_need_service import WeeklyCareNeedService
from app.services.placement_service import PlacementService
from app.services.worker_availability_service import WorkerAvailabilityService
from app.services.leave_service import LeaveService
from app.services.credential_service import CredentialService
from app.services.progress_note_service import ProgressNoteService
from app.services.activity_service import ActivityService
from app.services.attention_service import AttentionService


@pytest.fixture
def database_catalog():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        def agency(label):
            user = SimpleNamespace(id=uuid4())
            org = Organization(id=uuid4(), owner_id=user.id, name=label,
                billing_timezone='America/St_Johns', created_at=datetime.now(timezone.utc),
                subscription_status='trialing', trial_starts_at=datetime.now(timezone.utc),
                trial_ends_at=datetime.now(timezone.utc) + timedelta(days=30))
            person = Person(first_name=label, last_name='Owner', supabase_user_id=user.id, email=f'{label}@example.test')
            db.add_all([org, person])
            db.flush()
            owner = Employment(org_id=org.id, person_id=person.id, role=OrgMemberRole.owner)
            client = Client(org_id=org.id, first_name=label, last_name='Client', date_of_birth=date(1950, 1, 1),
                street='PRIVATE', city='PRIVATE', province='NL', postal_code='A1A1A1',
                emergency_contact_name='PRIVATE', emergency_contact_phone='+17095550123', emergency_contact_relationship='Family')
            db.add_all([owner, client])
            db.flush()
            return SimpleNamespace(user=user, org=org, owner=owner, client=client)
        first, other = agency('First'), agency('Foreign')

        def worker(tenant, name):
            person = Person(first_name=name, last_name='Worker', email=f'{uuid4()}@example.test')
            db.add(person)
            db.flush()
            row = Employment(org_id=tenant.org.id, person_id=person.id,
                             role=OrgMemberRole.home_support_worker, max_hours_per_week=40)
            db.add(row)
            db.flush()
            return row
        james, blue, foreign = worker(first, 'James'), worker(first, 'Blue'), worker(other, 'Foreign')
        for i in range(12):
            worker(first, f'Extra{i:02}')

        def visit(tenant, employment, start, end):
            row = Shift(org_id=tenant.org.id, worker_id=employment.id, client_id=tenant.client.id,
                created_by=tenant.owner.id, start_time=datetime.fromisoformat(start), end_time=datetime.fromisoformat(end), notes='PRIVATE')
            db.add(row)
            db.flush()
            return row
        overnight = visit(first, james, '2026-11-25T22:00', '2026-11-26T02:00')
        normal = visit(first, blue, '2026-11-26T09:00', '2026-11-26T11:00')
        foreign_visit = visit(other, foreign, '2026-11-26T09:00', '2026-11-26T11:00')
        # More than one result page: totals must use all 105 occurrences.
        for i in range(105):
            start = datetime(2026, 12, 10, 8) + timedelta(minutes=5 * i)
            visit(first, james, start.isoformat(), (start + timedelta(minutes=5)).isoformat())
        db.add(ShiftModification(shift_id=normal.id, original_date=date(2026, 11, 26), completion_status='completed'))
        db.add(ProgressNote(shift_id=normal.id, occurrence_date=date(2026, 11, 26), entries=[{'time': '09:00', 'content': 'Fictional visit note'}]))
        db.add(ProgressNote(shift_id=foreign_visit.id, occurrence_date=date(2026, 11, 26), entries=[{'time': '09:00', 'content': 'FOREIGN SECRET'}]))
        db.add(LeaveRecord(org_id=first.org.id, worker_id=james.id, recorded_by=first.owner.id,
                          leave_type='vacation', start_date=date(2026, 11, 25), end_date=date(2026, 11, 27), notes='PRIVATE'))
        db.add(Credential(person_id=james.person_id, document_type=ComplianceDocumentType.first_aid_cpr,
                          file_url='PRIVATE', expiry_date=date(2020, 1, 1)))
        db.add(WorkerAvailabilityEntry(person_id=blue.person_id, day_of_week=WeekDay.TH,
                                      start_time=time(8), end_time=time(17)))
        need = WeeklyCareNeed(org_id=first.org.id, client_id=first.client.id, version=1,
                              effective_from=date(2026, 11, 26), created_by=first.owner.id)
        db.add(need)
        db.flush()
        slot = CareSlot(weekly_care_need_id=need.id, client_id=first.client.id, day_of_week=WeekDay.TH,
                        start_time=time(12), end_time=time(14))
        db.add(slot)
        db.flush()
        placement = Placement(org_id=first.org.id, client_id=first.client.id, weekly_care_need_id=need.id,
            created_by=first.owner.id, shift_description='PRIVATE', masked_location='PRIVATE',
            start_date=date(2026, 11, 26), care_slot_snapshot=[{'id': str(slot.id), 'day_of_week': 'TH', 'start_time': '12:00:00', 'end_time': '14:00:00'}])
        db.add(placement)
        db.flush()
        db.add(PlacementInterest(placement_id=placement.id, employment_id=blue.id, care_slot_ids=[str(slot.id)], note='PRIVATE'))
        # A second slot has coverage; the first remains uncovered.
        covered = CareSlot(weekly_care_need_id=need.id, client_id=first.client.id, day_of_week=WeekDay.FR,
                           start_time=time(12), end_time=time(14))
        db.add(covered)
        db.flush()
        db.add(CareSlotAssignment(care_slot_id=covered.id, placement_id=placement.id, employment_id=blue.id,
                                 approved_by=first.owner.id, starts_on=date(2026, 11, 26)))
        db.add(LeaveRecord(org_id=other.org.id, worker_id=foreign.id, recorded_by=other.owner.id,
                          leave_type='vacation', start_date=date(2026, 11, 25), end_date=date(2026, 11, 27)))
        db.add(Credential(person_id=foreign.person_id, document_type=ComplianceDocumentType.first_aid_cpr,
                          file_url='FOREIGN SECRET', expiry_date=date(2020, 1, 1)))
        db.commit()
        user, org_id = first.user, first.org.id
        service = get_assistant_service(current_user=user, db=db, provider=None,
            shift_service=ShiftService(db, user), org_member_service=OrgMemberService(db, user, org_id),
            client_service=ClientService(db, user), assignment_service=AssignmentService(db, user, org_id),
            care_need_service=WeeklyCareNeedService(db, user), placement_service=PlacementService(db, user, org_id),
            availability_service=WorkerAvailabilityService(db, user), leave_service=LeaveService(db, user),
            credential_service=CredentialService(db, user, org_id), note_service=ProgressNoteService(db, user),
            activity_service=ActivityService(db, user), attention_service=AttentionService(db, user))
        context = ToolContext(str(user.id), org_id, 'America/St_Johns')

        def forbid_writes(conn, cursor, statement, params, execution_context, many):
            assert statement.lstrip().upper().startswith('SELECT'), statement
        event.listen(engine, 'before_cursor_execute', forbid_writes)

        def execute(tool_name, **arguments):
            result = service.tool_dispatcher.execute({'function': {'name': tool_name, 'arguments': arguments}}, context)
            assert 'FOREIGN SECRET' not in json.dumps(result)
            assert 'PRIVATE' not in json.dumps(result)
            return result

        yield SimpleNamespace(execute=execute, db=db, first=first, other=other, james=james, blue=blue,
                              foreign=foreign, overnight=overnight, normal=normal,
                              foreign_visit=foreign_visit, placement=placement, service=service)
        event.remove(engine, 'before_cursor_execute', forbid_writes)
    engine.dispose()


def test_real_catalog_queries_are_read_only_and_grounded(database_catalog):
    d = database_catalog
    window = {'from_date': '2026-11-26', 'to_date': '2026-11-26'}
    workers = d.execute('search_workers')
    assert workers['total_count'] == 14 and workers['returned_count'] == 10 and workers['truncated']
    assert d.execute('search_workers', offset=10)['returned_count'] == 4
    assert d.execute('search_workers', name='James')['total_count'] == 1
    assert d.execute('get_worker_details', worker_id=str(d.james.id))['first_name'] == 'James'
    assert d.execute('search_clients')['total_count'] == 1
    assert d.execute('get_client_details', client_id=str(d.first.client.id))['status'] == 'active'
    shifts = d.execute('search_shifts', **window)
    assert shifts['total_count'] == 1  # The other local visit is completed, not scheduled.
    totals = d.execute('aggregate_shifts', **window, statuses=['scheduled', 'completed'], group_by='worker')
    assert totals['visit_count'] == 2 and totals['hours'] == 4  # Overnight carry-in contributes two hours.
    assert d.execute('search_assignments', worker_id=str(d.blue.id))['items'][0]['worker_name'] == 'Blue Worker'
    assert d.execute('get_client_care_need', client_id=str(d.first.client.id))['revisions'][0]['version'] == 1
    assert d.execute('search_coverage_gaps')['items'][0]['uncovered_count'] == 1
    assert d.execute('get_worker_availability', worker_id=str(d.blue.id))['availability'][0]['day_of_week'] == 'TH'
    check = d.execute('find_available_workers', worker_id=str(d.blue.id), start_time='2026-11-26T09:00:00', end_time='2026-11-26T10:00:00')
    assert check['candidates'][0]['eligible'] is False
    assert d.execute('search_leave', **window)['total_count'] == 1
    assert d.execute('search_worker_documents', status='expired')['total_count'] == 1
    assert d.execute('search_worker_documents', status='missing', document_type='first_aid_cpr')['total_count'] == 13
    assert d.execute('search_care_requests')['total_count'] == 1
    assert d.execute('get_care_request_details', placement_id=str(d.placement.id))['interests']['total_count'] == 1
    notes = d.execute('search_visit_documentation', **window)
    assert notes['visits'][0]['documentation_status'] == 'submitted'
    assert d.execute('get_visit_note', shift_id=str(d.normal.id), occurrence_date='2026-11-26')['found']
    assert d.execute('search_activity')['entries'] == []
    assert 'checked_at' in d.execute('get_agency_attention')
    assert d.execute('get_billing_summary')['is_trial_active'] is True


def test_totals_include_records_beyond_the_first_page(database_catalog):
    d = database_catalog
    window = {'from_date': '2026-12-10', 'to_date': '2026-12-10'}
    first = d.execute('search_shifts', **window)
    assert (first['total_count'], first['returned_count'], first['truncated']) == (105, 100, True)
    last = d.execute('search_shifts', **window, offset=100)
    assert (last['total_count'], last['returned_count'], last['truncated']) == (105, 5, False)
    totals = d.execute('aggregate_shifts', **window)
    assert (totals['visit_count'], totals['hours']) == (105, 8.75)


def test_availability_uses_actual_conflicts_leave_and_recorded_hours(database_catalog):
    d = database_catalog
    def candidate(worker, start, end):
        return d.execute('find_available_workers', worker_id=str(worker.id),
                         start_time=start, end_time=end)['candidates'][0]
    assert candidate(d.blue, '2026-11-26T12:00', '2026-11-26T13:00')['eligible']
    assert not candidate(d.blue, '2026-11-26T07:00', '2026-11-26T09:00')['eligible']
    assert 'Conflicting visit or recorded leave' in candidate(d.james, '2026-11-26T12:00', '2026-11-26T13:00')['reasons']
    # No owner/admin can accidentally be returned as a worker.
    for tool in ('get_worker_details', 'get_worker_availability'):
        with pytest.raises(AppError) as error:
            d.execute(tool, worker_id=str(d.first.owner.id))
        assert error.value.status_code == 404


@pytest.mark.parametrize('tool,id_kind', [
    ('get_worker_details', 'worker'), ('get_worker_availability', 'worker'),
    ('get_client_details', 'client'), ('get_client_care_need', 'client'), ('get_visit_note', 'shift'),
])
def test_cross_agency_detail_ids_are_rejected(database_catalog, tool, id_kind):
    d = database_catalog
    arguments = ({'worker_id': str(d.foreign.id)} if id_kind == 'worker' else
                 {'client_id': str(d.other.client.id)} if id_kind == 'client' else
                 {'shift_id': str(d.foreign_visit.id), 'occurrence_date': '2026-11-26'})
    with pytest.raises(AppError) as error:
        d.execute(tool, **arguments)
    assert error.value.status_code == 404


def test_foreign_filter_ids_cannot_expand_query_scope(database_catalog):
    d = database_catalog
    window = {'from_date': '2026-11-26', 'to_date': '2026-11-26'}
    for tool in ('search_shifts', 'search_leave', 'search_visit_documentation'):
        assert d.execute(tool, **window, worker_id=str(d.foreign.id))['total_count'] == 0
    assert d.execute('aggregate_shifts', **window, worker_id=str(d.foreign.id))['visit_count'] == 0
    assert d.execute('search_worker_documents', worker_id=str(d.foreign.id))['total_count'] == 0
    assert d.execute('search_care_requests', client_id=str(d.other.client.id))['total_count'] == 0
