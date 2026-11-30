from pydantic import JsonValue

from datetime import datetime
from zoneinfo import ZoneInfo

from app.interfaces.ai.tool_handler import ToolContext
from app.schemas.ai.catalog import (WorkerArguments, AvailabilityArguments, LeaveArguments,
    DocumentArguments, VisitNoteArguments, ActivityArguments, AttentionArguments, BillingArguments)
from app.services.worker_availability_service import WorkerAvailabilityService
from app.services.leave_service import LeaveService
from app.services.credential_service import CredentialService
from app.services.progress_note_service import ProgressNoteService
from app.services.activity_service import ActivityService
from app.services.attention_service import AttentionService
from app.services.billing_service import BillingService
from app.services.query_results import fields, page
from app.services.ai.tools.handlers.results import check_scope, json_result
from app.core.exceptions import AppError


class WorkerAvailabilityHandler:
    def __init__(self, availability_service: WorkerAvailabilityService):
        self.service = availability_service

    def execute(self, arguments: WorkerArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        rows = self.service.get_for_worker(arguments.worker_id)
        return json_result({'worker_id': arguments.worker_id, 'timezone': context.timezone,
            'availability': [fields(r, 'day_of_week', 'start_time', 'end_time') for r in rows],
            'basis': 'Recorded recurring availability only; not a check of leave, conflicts or hours.'})


class AvailableWorkersHandler:
    def __init__(self, availability_service: WorkerAvailabilityService):
        self.service = availability_service

    def execute(self, arguments: AvailabilityArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        return json_result(self.service.find_candidates(**arguments.model_dump()))


class SearchLeaveHandler:
    def __init__(self, leave_service: LeaveService):
        self.service = leave_service

    def execute(self, arguments: LeaveArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        rows = self.service.search_records(arguments.from_date, arguments.to_date, arguments.worker_id)
        # Leave notes can contain health information; return dates and category only.
        rows = [fields(r, 'id', 'worker_id', 'leave_type', 'start_date', 'end_date') for r in rows]
        return json_result(page(rows, limit=arguments.limit, offset=arguments.offset))


class WorkerDocumentsHandler:
    def __init__(self, credential_service: CredentialService):
        self.service = credential_service

    def execute(self, arguments: DocumentArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        today = datetime.now(ZoneInfo(context.timezone)).date()
        rows = self.service.search_documents(today, **arguments.model_dump(exclude={'limit', 'offset'}))
        return json_result({'as_of': today, **page(rows, limit=arguments.limit, offset=arguments.offset),
            'basis': 'Stored credential metadata and file presence; missing-type lookup does not establish regulatory requirements. File URLs and document content are excluded.'})


class VisitNoteHandler:
    def __init__(self, note_service: ProgressNoteService):
        self.service = note_service

    def execute(self, arguments: VisitNoteArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        record = self.service.get_note(arguments.shift_id, arguments.occurrence_date)
        entries = record.entries if record else []
        visible = []
        remaining = 6000
        shortened = False
        for entry in entries[:20]:
            text = entry['content']
            content = text[:remaining]
            visible.append({'time': entry['time'], 'content': content})
            shortened = shortened or len(content) < len(text)
            remaining -= len(content)
            if remaining == 0:
                break
        # Explicit truncation prevents a partial note being represented as complete.
        return json_result({'shift_id': arguments.shift_id, 'occurrence_date': arguments.occurrence_date,
            'found': record is not None, 'entries': visible, 'total_entries': len(entries),
            'truncated': shortened or len(visible) < len(entries)})


class SearchActivityHandler:
    def __init__(self, activity_service: ActivityService):
        self.service = activity_service

    def execute(self, arguments: ActivityArguments, context: ToolContext) -> dict[str, JsonValue]:
        # ActivityService holds its authorized scope on the membership object.
        if self.service.member.org_id != context.org_id:
            raise AppError(403, 'FORBIDDEN', 'Agency membership changed. Please try again.')
        result = self.service.list_entries(scope='agency', **arguments.model_dump())
        return json_result({'entries': [fields(r, 'id', 'category', 'kind', 'title', 'detail',
                                             'actor', 'created_at', 'target') for r in result.entries],
                            'next_cursor': result.next_cursor, 'timezone': result.timezone,
                            'truncated': result.next_cursor is not None,
                            'basis': 'Recorded activity only; absence of an event does not prove no change occurred.'})


class AgencyAttentionHandler:
    def __init__(self, attention_service: AttentionService):
        self.service = attention_service

    def execute(self, arguments: AttentionArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        result = self.service.list_items()
        rows = [fields(r, 'id', 'category', 'stage', 'urgency', 'subject', 'detail', 'due_on',
                       'target', 'action_required') for r in result.items
                if arguments.category is None or r.category == arguments.category]
        return json_result({'checked_at': result.checked_at, **page(rows, limit=arguments.limit, offset=arguments.offset)})


class BillingSummaryHandler:
    def __init__(self, billing_service: BillingService):
        self.service = billing_service

    def execute(self, arguments: BillingArguments, context: ToolContext) -> dict[str, JsonValue]:
        check_scope(self.service, context)
        return json_result(self.service.get_read_only_summary())
